# Chrome to Safari Bookmark Synchroniser

A robust, zero-dependency Python script that performs a direct, one-way native synchronisation of Google Chrome bookmarks to Apple Safari on macOS. 

This tool bypasses third-party cloud services by parsing Chrome's local JSON bookmark databases (`Bookmarks` and `AccountBookmarks`) and surgically injecting them into Safari's binary `Bookmarks.plist`. It is designed for users who want to use Chrome as their primary browser on macOS but maintain a perfectly mirrored, native bookmark experience in Safari (and by extension, iOS Safari via iCloud).

## ✨ Key Features

* **Interactive Profile Selection with Bookmark Counts:** If you use multiple Chrome profiles, the script dynamically reads Chrome's `Local State` file and displays a clean terminal menu showing your profile names along with both **Local** (`Bookmarks`) and **Google Account** (`AccountBookmarks`) bookmark counts.
* **Local & Google Account Bookmark Support:** Modern Chrome splits local bookmarks (`Bookmarks`) from signed-in Google Account bookmarks (`AccountBookmarks`). The script automatically reads and merges both files, plus Chrome's `synced` (*Mobile Bookmarks*) folder.
* **Deep iCloud & CloudKit Metadata Preservation (`SafariNodePool`):** Modern Safari attaches hidden `Sync` dictionaries (`ServerID` and `Data` / `WBBookmarkSyncData` CloudKit CRDT tokens) to every individual bookmark and folder – not just the root containers. When a bookmark or folder remains in the same folder with the same title, its full dictionary is preserved intact. When an item is **moved to another folder or renamed**, the script keeps its `WebBookmarkUUID` and `ServerID` but strips the stale `Data` (`ParentRecordID` / `WBSCRDTPosition`) blob and resets `CloudKitMigrationState = 0` so `SafariBookmarksSyncAgent` pushes the updated position instead of reverting the move.
* **Path-Aware UUID Matching (Zero Collisions):** Safari requires a globally unique `WebBookmarkUUID` for every item. The script indexes existing nodes by their full folder hierarchy path first (falling back to unclaimed URLs/titles if you moved an item) and tracks claimed UUIDs so duplicate URLs or identically named folders never share the same UUID.
* **Sync Daemon & Cache Management:** In addition to closing `Safari`, the script stops macOS's background `SafariBookmarksSyncAgent` before reading/writing so the in-memory CloudKit daemon cannot overwrite your changes. It then performs an atomic file replacement (`Bookmarks.plist.tmp` -> `Bookmarks.plist`) and resets both `SafariBookmarksSyncAgent` and `cfprefsd`.
* **Automatic Backups & Sync Summary:** Before modifying anything, the script creates a timestamped backup of your existing Safari bookmarks in `~/Library/Safari/Bookmarks_Backup/` and prints a breakdown of unchanged, moved/renamed, and newly created bookmarks and folders.
* **Zero Dependencies:** Built entirely with standard Python 3 libraries (`copy`, `collections`, `json`, `plistlib`, `subprocess`, `uuid`). No `pip install` required.

## ⚠️ Important: Full Disk Access

Because modern macOS heavily sandboxes and protects browser data, your terminal emulator **must** have Full Disk Access to modify Safari's preference files. If you skip this step, the script will abort with a "Permission Denied" error.

1. Open **System Settings** -> **Privacy & Security** -> **Full Disk Access**.
2. Toggle the switch to **On** for the terminal application you are using (e.g., Terminal, iTerm2).

## 🚀 How to Use

1. Clone or download this repository to your Mac.
2. **Crucial:** Ensure you have opened Safari at least once so it generates its default bookmark structure and iCloud metadata. If the `Bookmarks.plist` file is completely missing, the script will prompt you to open Safari first.
3. Open your terminal and run the script:

```bash
python3 chrome_to_safari.py
```

4. You will be prompted to select which Chrome profile you want to use as the source.
5. The script will safely close `Safari` and `SafariBookmarksSyncAgent`, back up your current `Bookmarks.plist`, index existing nodes and CloudKit metadata, and perform the synchronisation.
6. Review the **Synchronisation Summary** in the terminal (showing unchanged, moved/renamed, and newly added bookmarks/folders), then launch Safari.

## 🧠 How It Works Under the Hood

The script reads Chrome's bookmark JSON files located at `~/Library/Application Support/Google/Chrome/[Profile]/Bookmarks` (local) and `AccountBookmarks` (signed-in Google Account sync).

It indexes Safari's existing `BookmarksBar` and `BookmarksMenu` trees via `SafariNodePool` and maps Chrome's `url` and `folder` nodes to Safari's `WebBookmarkTypeLeaf` and `WebBookmarkTypeList` dictionary structures (automatically recreating `BookmarksBar` or `BookmarksMenu` root containers if they were deleted). Unchanged items keep their full dictionary (including CloudKit `Sync` metadata and `WebBookmarkUUID`). Moved or renamed items retain their `WebBookmarkUUID` and `ServerID` while clearing stale CloudKit position data, and brand-new items receive a guaranteed-unique `WebBookmarkUUID`. When structural changes are detected, `CloudKitMigrationState` is set to `0` and the updated plist is written atomically in binary format (`plistlib.FMT_BINARY`) while `SafariBookmarksSyncAgent` is halted, ensuring a clean reconciliation with iCloud.

## 🛑 Limitations & Disclaimers

* **One-Way Sync:** This is a destructive overwrite from Chrome – to – Safari (`BookmarksBar` and `BookmarksMenu`). Chrome acts as the absolute master list. If you manually create a bookmark in Safari, it will be wiped out the next time you run this script (Safari's *Reading List* is left untouched).
* **Use at your own risk:** While the script automatically backs up your previous plist, modifying macOS browser databases directly carries inherent risks.

**Made with AI, Tested by Human.**