import json
import plistlib
import os
import uuid
import shutil
import subprocess
import time
from datetime import datetime

# Define static file paths
safari_path = os.path.expanduser('~/Library/Safari/Bookmarks.plist')
backup_dir = os.path.expanduser('~/Library/Safari/Bookmarks_Backup')
chrome_base_dir = os.path.expanduser('~/Library/Application Support/Google/Chrome')

# Global maps to prevent iCloud churn
url_to_uuid = {}
folder_to_uuid = {}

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
            profiles.append({'folder': folder_name, 'name': display_name})
        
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
        print(f"{i + 1}. {p['name']}  (System Folder: {p['folder']})")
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

def build_uuid_maps(node):
    """Recursively scan existing Safari bookmarks to map URLs and Folders to their existing UUIDs."""
    if not isinstance(node, dict):
        return

    node_type = node.get('WebBookmarkType')
    bookmark_uuid = node.get('WebBookmarkUUID')

    if node_type == 'WebBookmarkTypeLeaf':
        url = node.get('URLString')
        if url and bookmark_uuid:
            url_to_uuid[url] = bookmark_uuid
    elif node_type == 'WebBookmarkTypeList':
        title = node.get('Title')
        if title and bookmark_uuid:
            folder_to_uuid[title] = bookmark_uuid
        
        for child in node.get('Children', []):
            build_uuid_maps(child)

def generate_uuid():
    """Fallback UUID generation for entirely new bookmarks."""
    return str(uuid.uuid4()).upper()

def parse_chrome_node(node):
    """Map Chrome structure to Safari, reusing UUIDs where possible."""
    if node['type'] == 'url':
        url = node['url']
        return {
            'WebBookmarkType': 'WebBookmarkTypeLeaf',
            'URIDictionary': {'title': node['name']},
            'URLString': url,
            'WebBookmarkUUID': url_to_uuid.get(url, generate_uuid())
        }
    elif node['type'] == 'folder':
        title = node['name']
        children = [parse_chrome_node(c) for c in node.get('children', [])]
        children = [c for c in children if c]
        return {
            'WebBookmarkType': 'WebBookmarkTypeList',
            'Title': title,
            'Children': children,
            'WebBookmarkUUID': folder_to_uuid.get(title, generate_uuid())
        }
    return None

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
    chrome_path = os.path.join(chrome_base_dir, selected_folder, 'Bookmarks')

    # Phase 2: Safely shut down Safari
    print("\nStopping Safari to release database locks...")
    # DEVNULL hides the error if Safari is already closed
    subprocess.run(['killall', 'Safari'], stderr=subprocess.DEVNULL)
    time.sleep(1) # Give macOS a brief moment to fully release the file

    # Phase 3: Data Parsing and UUID Mapping
    print("Mapping existing Safari UUIDs (preventing iCloud churn)...")
    if os.path.exists(safari_path):
        try:
            with open(safari_path, 'rb') as f:
                safari_data = plistlib.load(f, fmt=plistlib.FMT_BINARY)
                build_uuid_maps(safari_data)
        except Exception as e:
            pass # Fails silently if file is empty or missing

    print(f"Reading Chrome bookmarks from {selected_folder}...")
    try:
        with open(chrome_path, 'r', encoding='utf-8') as f:
            chrome_data = json.load(f)
    except FileNotFoundError:
        print(f"Error: Chrome bookmarks not found at {chrome_path}")
        return

    # Automatic Backup Strategy
    if os.path.exists(safari_path):
        os.makedirs(backup_dir, exist_ok=True)
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup_path = os.path.join(backup_dir, f"Bookmarks_{timestamp}.plist")
        shutil.copy2(safari_path, backup_path)

    # Build the root Safari plist structure
    safari_bookmarks = {
        'WebBookmarkFileVersion': 1,
        'WebBookmarkType': 'WebBookmarkTypeList',
        'Title': '',
        'Children': [
            {
                'Title': 'BookmarksBar',
                'WebBookmarkType': 'WebBookmarkTypeList',
                'Children': [parse_chrome_node(c) for c in chrome_data['roots']['bookmark_bar']['children'] if parse_chrome_node(c)],
                'WebBookmarkUUID': folder_to_uuid.get('BookmarksBar', generate_uuid())
            },
            {
                'Title': 'BookmarksMenu',
                'WebBookmarkType': 'WebBookmarkTypeList',
                'Children': [parse_chrome_node(c) for c in chrome_data['roots']['other']['children'] if parse_chrome_node(c)],
                'WebBookmarkUUID': folder_to_uuid.get('BookmarksMenu', generate_uuid())
            }
        ]
    }

    # Phase 4: Write and Reset
    print("Writing to Safari Bookmarks.plist...")
    with open(safari_path, 'wb') as f:
        plistlib.dump(safari_bookmarks, f, fmt=plistlib.FMT_BINARY)
    
    print("Restarting macOS preference daemon to clear old cache...")
    subprocess.run(['killall', 'cfprefsd'], stderr=subprocess.DEVNULL)
    time.sleep(1) # Ensure daemon has fully reset

    print("\nSynchronisation complete! You can now launch Safari.")

if __name__ == '__main__':
    sync_bookmarks()
