import copy
import json
import plistlib
import os
import uuid
import shutil
import subprocess
import time
from collections import defaultdict
from datetime import datetime

# Define static file paths
safari_path = os.path.expanduser('~/Library/Safari/Bookmarks.plist')
backup_dir = os.path.expanduser('~/Library/Safari/Bookmarks_Backup')
chrome_base_dir = os.path.expanduser('~/Library/Application Support/Google/Chrome')


class SafariNodePool:
    """
    Indexes existing Safari bookmark & folder nodes from Bookmarks.plist so we can:
    1. Reuse the ENTIRE existing Safari dictionary (preserving 'Sync', 'ServerID',
       'ServerData', 'WebBookmarkUUID', etc.) instead of stripping CloudKit metadata.
    2. Match by exact folder path first, then fall back to unclaimed nodes with the
       same URL/Title (handling moved bookmarks gracefully).
    3. Never assign the same WebBookmarkUUID to two nodes (even if a URL or folder
       name appears multiple times in Chrome).
    """

    def __init__(self, safari_root):
        self.leaves_by_path = defaultdict(list)   # (path_tuple, url) -> [node_dict, ...]
        self.leaves_by_url = defaultdict(list)    # url -> [node_dict, ...]
        self.folders_by_path = defaultdict(list)  # (path_tuple, title) -> [node_dict, ...]
        self.folders_by_title = defaultdict(list) # title -> [node_dict, ...]
        self.claimed_uuids = set()

        self.total_indexed_bookmarks = 0
        self.total_indexed_folders = 0

        self.stats = {
            'reused_bookmarks': 0,
            'moved_bookmarks': 0,
            'new_bookmarks': 0,
            'reused_folders': 0,
            'moved_folders': 0,
            'new_folders': 0,
        }

        self._index_root(safari_root)

    def _index_root(self, safari_root):
        if not isinstance(safari_root, dict):
            return

        for root_child in safari_root.get('Children', []):
            identifier = root_child.get('WebBookmarkIdentifier')
            title = root_child.get('Title')

            # Reserve the root container UUIDs so they can never be reused by child folders
            root_uuid = root_child.get('WebBookmarkUUID')
            if root_uuid:
                self.claimed_uuids.add(root_uuid)

            # Only index inside BookmarksBar and BookmarksMenu (leave Reading List etc. untouched)
            if identifier == 'BookmarksBar' or title == 'BookmarksBar':
                for child in root_child.get('Children', []):
                    self._index_node(child, ('BookmarksBar',))
            elif identifier == 'BookmarksMenu' or title == 'BookmarksMenu':
                for child in root_child.get('Children', []):
                    self._index_node(child, ('BookmarksMenu',))

    def _index_node(self, node, parent_path):
        if not isinstance(node, dict):
            return

        node_type = node.get('WebBookmarkType')
        bookmark_uuid = node.get('WebBookmarkUUID')
        if not bookmark_uuid:
            return

        if node_type == 'WebBookmarkTypeLeaf':
            url = node.get('URLString')
            if url:
                self.total_indexed_bookmarks += 1
                self.leaves_by_path[(parent_path, url)].append(node)
                self.leaves_by_url[url].append(node)
        elif node_type == 'WebBookmarkTypeList':
            title = node.get('Title', '')
            if title:
                self.total_indexed_folders += 1
                self.folders_by_path[(parent_path, title)].append(node)
                self.folders_by_title[title].append(node)
            current_path = parent_path + (title,)
            for child in node.get('Children', []):
                self._index_node(child, current_path)

    def _pop_unclaimed(self, candidates):
        for candidate in candidates:
            uid = candidate.get('WebBookmarkUUID')
            if uid and uid not in self.claimed_uuids:
                self.claimed_uuids.add(uid)
                return copy.deepcopy(candidate)
        return None

    def _generate_unique_uuid(self):
        while True:
            new_uid = str(uuid.uuid4()).upper()
            if new_uid not in self.claimed_uuids:
                self.claimed_uuids.add(new_uid)
                return new_uid

    @staticmethod
    def _invalidate_cloudkit_position(node):
        """
        Strips cached CloudKit CKRecord system fields ('Data' / 'ServerData') when a node
        moves to a new parent folder or changes title, while keeping its 'ServerID' if present
        so CloudKit updates the existing record's ParentRecordID instead of reverting the move.
        """
        sync_dict = node.get('Sync')
        if isinstance(sync_dict, dict):
            sync_dict.pop('Data', None)
            sync_dict.pop('ServerData', None)

    def acquire_leaf(self, parent_path, title, url):
        """Returns an updated Safari leaf node (preserving Sync metadata if unchanged)."""
        same_path_match = self._pop_unclaimed(self.leaves_by_path.get((parent_path, url), []))
        moved_match = None if same_path_match is not None else self._pop_unclaimed(self.leaves_by_url.get(url, []))
        existing = same_path_match or moved_match

        if existing is not None:
            uri_dict = existing.get('URIDictionary')
            if not isinstance(uri_dict, dict):
                uri_dict = {}
            old_title = uri_dict.get('title')
            uri_dict['title'] = title
            existing['URIDictionary'] = uri_dict
            existing['URLString'] = url
            existing['WebBookmarkType'] = 'WebBookmarkTypeLeaf'

            if moved_match is not None or old_title != title:
                self.stats['moved_bookmarks'] += 1
                self._invalidate_cloudkit_position(existing)
            else:
                self.stats['reused_bookmarks'] += 1
            return existing

        self.stats['new_bookmarks'] += 1
        return {
            'WebBookmarkType': 'WebBookmarkTypeLeaf',
            'URIDictionary': {'title': title},
            'URLString': url,
            'WebBookmarkUUID': self._generate_unique_uuid(),
        }

    def acquire_folder(self, parent_path, title, children):
        """Returns an updated Safari folder node (preserving Sync metadata if unchanged)."""
        same_path_match = self._pop_unclaimed(self.folders_by_path.get((parent_path, title), []))
        moved_match = None if same_path_match is not None else self._pop_unclaimed(self.folders_by_title.get(title, []))
        existing = same_path_match or moved_match

        if existing is not None:
            existing['WebBookmarkType'] = 'WebBookmarkTypeList'
            existing['Title'] = title
            existing['Children'] = children

            if moved_match is not None:
                self.stats['moved_folders'] += 1
                self._invalidate_cloudkit_position(existing)
            else:
                self.stats['reused_folders'] += 1
            return existing

        self.stats['new_folders'] += 1
        return {
            'WebBookmarkType': 'WebBookmarkTypeList',
            'Title': title,
            'Children': children,
            'WebBookmarkUUID': self._generate_unique_uuid(),
        }

    def has_structural_changes(self):
        """Returns True if any bookmarks or folders were added, moved/renamed, or deleted."""
        total_kept_bm = self.stats['reused_bookmarks'] + self.stats['moved_bookmarks']
        total_kept_fl = self.stats['reused_folders'] + self.stats['moved_folders']
        deleted_bm = max(0, self.total_indexed_bookmarks - total_kept_bm)
        deleted_fl = max(0, self.total_indexed_folders - total_kept_fl)
        return any([
            self.stats['new_bookmarks'] > 0,
            self.stats['moved_bookmarks'] > 0,
            self.stats['new_folders'] > 0,
            self.stats['moved_folders'] > 0,
            deleted_bm > 0,
            deleted_fl > 0,
        ])


def count_chrome_nodes(node):
    """Recursively count URL bookmarks inside a Chrome bookmark node."""
    if not isinstance(node, dict):
        return 0
    if node.get('type') == 'url':
        return 1
    return sum(count_chrome_nodes(c) for c in node.get('children', []))


def count_file_bookmarks(filepath):
    """Returns total URL bookmark count inside a Chrome Bookmarks JSON file."""
    if not os.path.exists(filepath):
        return 0
    try:
        with open(filepath, 'r', encoding='utf-8') as f:
            data = json.load(f)
        roots = data.get('roots', {})
        return sum(count_chrome_nodes(v) for v in roots.values() if isinstance(v, dict))
    except Exception:
        return 0


def get_chrome_profiles():
    """Reads Chrome's Local State file to map generic folder names to user display names."""
    local_state_path = os.path.join(chrome_base_dir, 'Local State')
    try:
        with open(local_state_path, 'r', encoding='utf-8') as f:
            local_state = json.load(f)
        
        info_cache = local_state.get('profile', {}).get('info_cache', {})
        profiles = []
        for folder_name, info in info_cache.items():
            display_name = info.get('name', 'Unknown')
            prof_dir = os.path.join(chrome_base_dir, folder_name)
            bm_count = count_file_bookmarks(os.path.join(prof_dir, 'Bookmarks'))
            acct_count = count_file_bookmarks(os.path.join(prof_dir, 'AccountBookmarks'))
            profiles.append({
                'folder': folder_name,
                'name': display_name,
                'bm_count': bm_count,
                'acct_count': acct_count,
            })
        
        return sorted(profiles, key=lambda x: x['name'].lower())
    except Exception as e:
        print(f"Could not read Chrome profiles from Local State: {e}")
        return None


def select_profile(profiles):
    """Presents an interactive menu in the terminal for profile selection."""
    if not profiles:
        print("No profiles found. Defaulting to 'Default' folder.")
        return 'Default'
    
    print("\n--- Available Google Chrome Profiles ---")
    for i, p in enumerate(profiles):
        counts = f"Local: {p['bm_count']}, Account: {p['acct_count']}"
        print(f"{i + 1}. {p['name']}  (Folder: {p['folder']} | Bookmarks -> {counts})")
    print("----------------------------------------")
    
    while True:
        try:
            choice = input(f"\nSelect the profile you wish to synchronise (1-{len(profiles)}): ")
            choice_idx = int(choice) - 1
            if 0 <= choice_idx < len(profiles):
                selected = profiles[choice_idx]
                print(f"\nSelected: {selected['name']}")
                return selected['folder']
            else:
                print("Invalid selection. Please choose a number from the list.")
        except ValueError:
            print("Please enter a valid number.")


def parse_chrome_node(node, pool, parent_path):
    """Map Chrome structure to Safari, preserving existing Safari node dictionaries and Sync metadata."""
    node_type = node.get('type')
    if node_type == 'url':
        url = node.get('url', '')
        if not url:
            return None
        title = node.get('name', url)
        return pool.acquire_leaf(parent_path, title, url)

    elif node_type == 'folder':
        title = node.get('name', 'Untitled Folder')
        current_path = parent_path + (title,)
        children = []
        for c in node.get('children', []):
            parsed = parse_chrome_node(c, pool, current_path)
            if parsed is not None:
                children.append(parsed)
        return pool.acquire_folder(parent_path, title, children)

    return None


def convert_chrome_children(chrome_children, pool, root_name):
    """Converts a list of Chrome bookmark nodes under a specific Safari root."""
    converted = []
    parent_path = (root_name,)
    for c in chrome_children:
        parsed = parse_chrome_node(c, pool, parent_path)
        if parsed is not None:
            converted.append(parsed)
    return converted


def load_chrome_roots(profile_dir):
    """
    Loads Chrome bookmarks from both 'Bookmarks' (local) and 'AccountBookmarks'
    (used by modern Chrome when signed into a Google Account) and merges their roots.
    """
    bar_children = []
    other_children = []
    synced_children = []

    for filename in ('Bookmarks', 'AccountBookmarks'):
        filepath = os.path.join(profile_dir, filename)
        if not os.path.exists(filepath):
            continue
        try:
            with open(filepath, 'r', encoding='utf-8') as f:
                data = json.load(f)
            roots = data.get('roots', {})
            b_bar = roots.get('bookmark_bar', {}).get('children', [])
            b_other = roots.get('other', {}).get('children', [])
            b_synced = roots.get('synced', {}).get('children', [])
            print(f"  -> Found in {filename}: bookmark_bar={len(b_bar)} top-level items, other={len(b_other)}, synced={len(b_synced)}")
            bar_children.extend(b_bar)
            other_children.extend(b_other)
            synced_children.extend(b_synced)
        except Exception as e:
            print(f"  -> Warning: Could not read {filename}: {e}")

    if synced_children:
        other_children.append({
            'type': 'folder',
            'name': 'Mobile Bookmarks',
            'children': synced_children,
        })

    return bar_children, other_children


def stop_safari_daemons():
    """Safely stops Safari and background bookmark sync agents so they don't overwrite our edit."""
    print("\nStopping Safari and SafariBookmarksSyncAgent to release database locks...")
    for proc in ('Safari', 'SafariBookmarksSyncAgent'):
        subprocess.run(['killall', proc], stderr=subprocess.DEVNULL)
    time.sleep(1.5)


def sync_bookmarks():
    print("Checking macOS permissions...")
    safari_dir = os.path.dirname(safari_path)
    if not os.access(safari_dir, os.W_OK) or (os.path.exists(safari_path) and not os.access(safari_path, os.W_OK)):
        print("\n[!] PERMISSION DENIED: Cannot write to Safari bookmarks.")
        print("Please ensure your Terminal has 'Full Disk Access' in macOS System Settings.")
        return

    # Phase 1: Interactive Selection
    profiles = get_chrome_profiles()
    selected_folder = select_profile(profiles)
    profile_dir = os.path.join(chrome_base_dir, selected_folder)

    # Phase 2: Safely shut down Safari & SafariBookmarksSyncAgent
    stop_safari_daemons()

    if not os.path.exists(safari_path):
        print("Error: Safari Bookmarks.plist not found! Please open Safari once to let it generate the default file, then run this script again.")
        return

    # Phase 3: Surgical Injection of Data
    print("\nBacking up and loading existing Safari Bookmarks.plist...")
    os.makedirs(backup_dir, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_path = os.path.join(backup_dir, f"Bookmarks_{timestamp}.plist")
    shutil.copy2(safari_path, backup_path)
    print(f"Backup saved to: {backup_path}")

    with open(safari_path, 'rb') as f:
        safari_data = plistlib.load(f, fmt=plistlib.FMT_BINARY)

    print("Indexing existing Safari nodes and CloudKit Sync metadata...")
    pool = SafariNodePool(safari_data)

    print(f"Reading Chrome bookmarks from {selected_folder}...")
    bar_children, other_children = load_chrome_roots(profile_dir)

    if not bar_children and not other_children:
        print("\n[!] No Chrome bookmarks were found in this profile (`Bookmarks` and `AccountBookmarks` are both empty).")
        print("Aborting write so Safari Bookmarks.plist is not modified.")
        return

    print("Injecting Chrome bookmarks into Safari's structure...")
    if 'Children' not in safari_data or not isinstance(safari_data['Children'], list):
        safari_data['Children'] = []

    existing_roots = [
        f"{r.get('Title')!r} (id={r.get('WebBookmarkIdentifier')!r})"
        for r in safari_data['Children']
        if isinstance(r, dict)
    ]
    print(f"  -> Existing Safari root containers: {', '.join(existing_roots) if existing_roots else 'None'}")

    found_bar = False
    found_menu = False

    # Find Safari's existing root folders and replace only their children
    for root_folder in safari_data['Children']:
        if not isinstance(root_folder, dict):
            continue
        identifier = root_folder.get('WebBookmarkIdentifier')
        title = root_folder.get('Title')

        # Inject into Safari's Favorites/Bookmarks Bar
        if identifier == 'BookmarksBar' or title == 'BookmarksBar':
            root_folder['Children'] = convert_chrome_children(bar_children, pool, 'BookmarksBar')
            found_bar = True

        # Inject into Safari's standard Bookmarks Menu
        elif identifier == 'BookmarksMenu' or title == 'BookmarksMenu':
            root_folder['Children'] = convert_chrome_children(other_children, pool, 'BookmarksMenu')
            found_menu = True

    # If Safari's Bookmarks.plist is missing BookmarksBar or BookmarksMenu, create them cleanly
    if not found_bar:
        print("  -> Creating missing 'BookmarksBar' root container in Safari plist...")
        safari_data['Children'].insert(0, {
            'Title': 'BookmarksBar',
            'WebBookmarkIdentifier': 'BookmarksBar',
            'WebBookmarkType': 'WebBookmarkTypeList',
            'WebBookmarkUUID': pool._generate_unique_uuid(),
            'Children': convert_chrome_children(bar_children, pool, 'BookmarksBar'),
        })

    if not found_menu:
        print("  -> Creating missing 'BookmarksMenu' root container in Safari plist...")
        insert_idx = 1 if len(safari_data['Children']) >= 1 else 0
        safari_data['Children'].insert(insert_idx, {
            'Title': 'BookmarksMenu',
            'WebBookmarkIdentifier': 'BookmarksMenu',
            'WebBookmarkType': 'WebBookmarkTypeList',
            'WebBookmarkUUID': pool._generate_unique_uuid(),
            'Children': convert_chrome_children(other_children, pool, 'BookmarksMenu'),
        })

    # If any bookmark/folder was added, moved, renamed, or deleted, reset CloudKitMigrationState
    # to 0 so SafariBookmarksSyncAgent reconciles the changes with CloudKit immediately.
    if pool.has_structural_changes() and isinstance(safari_data.get('Sync'), dict):
        safari_data['Sync']['CloudKitMigrationState'] = 0

    # Phase 4: Atomic Write and Daemon Reset
    print("Writing modified data back to Safari Bookmarks.plist...")
    temp_path = safari_path + '.tmp'
    with open(temp_path, 'wb') as f:
        plistlib.dump(safari_data, f, fmt=plistlib.FMT_BINARY)
    os.replace(temp_path, safari_path)

    print("Resetting SafariBookmarksSyncAgent and cfprefsd caches...")
    for proc in ('SafariBookmarksSyncAgent', 'cfprefsd'):
        subprocess.run(['killall', proc], stderr=subprocess.DEVNULL)
    time.sleep(1)

    print("\n--- Synchronisation Summary ---")
    print(f"Bookmarks unchanged (iCloud Sync preserved): {pool.stats['reused_bookmarks']}")
    print(f"Bookmarks moved/renamed (Sync updated):      {pool.stats['moved_bookmarks']}")
    print(f"Bookmarks added  (new UUID generated):       {pool.stats['new_bookmarks']}")
    print(f"Folders unchanged   (iCloud Sync preserved): {pool.stats['reused_folders']}")
    print(f"Folders moved       (Sync updated):          {pool.stats['moved_folders']}")
    print(f"Folders added       (new UUID generated):    {pool.stats['new_folders']}")
    print("-------------------------------")
    print("\nSynchronisation complete! You can now launch Safari.")


if __name__ == '__main__':
    sync_bookmarks()