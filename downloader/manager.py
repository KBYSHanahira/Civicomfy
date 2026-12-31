# ================================================
# File: downloader/manager.py
# ================================================
import threading
import time
import datetime
import os
import json                     
import requests
import subprocess
import platform
import re
import shutil
import sys
from typing import List, Dict, Any, Optional, TYPE_CHECKING

if TYPE_CHECKING:
    from .chunk_downloader import ChunkDownloader

from ..config import (
    MAX_CONCURRENT_DOWNLOADS, DOWNLOAD_HISTORY_LIMIT, DEFAULT_CONNECTIONS,
    METADATA_SUFFIX, PREVIEW_SUFFIX, METADATA_DOWNLOAD_TIMEOUT, PLUGIN_ROOT 
)
import folder_paths
from ..utils.helpers import load_dir_overrides

# --- Define History File Path ---
# Place it in the root of the extension directory
HISTORY_FILE_PATH = os.path.join(PLUGIN_ROOT, "download_history.json")

# ChunkDownloader's temporary names: "<file>.<download id>.part" and ".<file>.parts_<download id>".
_PART_FILE = re.compile(r".+\.dl_\d+_\d+_.{0,10}\.part$")
_PARTS_DIR = re.compile(r"^\..+\.parts_dl_\d+_\d+_.{0,10}$")

class DownloadManager:
    """Manages a queue of downloads, running them concurrently and saving metadata."""

    def __init__(self, max_concurrent: int = MAX_CONCURRENT_DOWNLOADS):
        self.queue: List[Dict[str, Any]] = []
        self.active_downloads: Dict[str, Dict[str, Any]] = {} # {download_id: download_info}
        # History now stores more complete dictionaries for retry functionality
        self.history: List[Dict[str, Any]] = []
        self._retrying: set = set() # original ids being retried, so a double click queues one download
        self.lock: threading.Lock = threading.Lock()
        self.max_concurrent: int = max(1, max_concurrent)
        self.running: bool = True
        self._load_history_from_file()
        self._process_thread: threading.Thread = threading.Thread(target=self._process_queue, daemon=True)
        print(f"Civitai Download Manager starting (Max Concurrent: {self.max_concurrent}).")
        self._process_thread.start()
        threading.Thread(target=self._remove_stale_partials, daemon=True).start()

    def _remove_stale_partials(self):
        """Delete .part files and .parts_ folders left by a download that never finished (ComfyUI was killed
        mid-download). Only names carrying a download id are touched, and only once they are an hour old, so a
        download still running in another ComfyUI on the same folders is left alone."""
        roots = [p for name, (paths, _exts) in folder_paths.folder_names_and_paths.items()
                 if name not in ("custom_nodes", "configs") for p in paths]
        roots.append(folder_paths.models_dir)
        roots.extend(load_dir_overrides().values())
        cutoff = time.time() - 3600
        seen = set()
        for root in roots:
            for dirpath, dirnames, filenames in os.walk(root):
                real = os.path.realpath(dirpath)
                if real in seen:
                    dirnames[:] = []
                    continue
                seen.add(real)
                stale = [n for n in filenames if _PART_FILE.match(n)] + [n for n in dirnames if _PARTS_DIR.match(n)]
                for name in stale:
                    path = os.path.join(dirpath, name)
                    try:
                        # A part folder's own mtime stops changing once its part files exist; they keep growing.
                        is_dir = os.path.isdir(path)
                        mtimes = [os.path.getmtime(path)]
                        if is_dir:
                            mtimes += [os.path.getmtime(os.path.join(path, f)) for f in os.listdir(path)]
                        if max(mtimes) > cutoff:
                            continue
                        if is_dir:
                            shutil.rmtree(path)
                        else:
                            os.remove(path)
                        print(f"[Manager] Removed unfinished download left behind: {path}")
                    except OSError as e:
                        print(f"[Manager] Warning: Could not remove unfinished download {path}: {e}")
                dirnames[:] = [n for n in dirnames if not _PARTS_DIR.match(n)]

    # --- add_to_queue remains largely the same, ensuring all necessary fields are initialized ---
    def add_to_queue(self, download_info: Dict[str, Any]) -> str:
        """Adds a download task to the queue."""
        with self.lock:
            # Generate a unique ID
            timestamp = int(time.time() * 1000)
            file_hint = os.path.basename(download_info.get('output_path', 'file'))[:10].rstrip('. ')  # Windows drops these from a folder name
            unique_num = sum(1 for item in self.queue if file_hint in item.get("id", "") or any(file_hint in h.get("id","") for h in self.history)) # Check history too
            download_id = f"dl_{timestamp}_{unique_num}_{file_hint}"

            # Set initial status and info
            download_info["id"] = download_id
            download_info["status"] = "queued"
            download_info["added_time"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
            download_info["progress"] = 0
            download_info["speed"] = 0
            download_info["error"] = None
            download_info["start_time"] = None
            download_info["end_time"] = None
            download_info["connection_type"] = "N/A"

            # --- Ensure all fields potentially needed for retry exist ---
            # (Most were likely already filled by the calling route, but double-check)
            required_for_retry = [
                'url', 'output_path', 'num_connections', 'api_key', 'known_size',
                'civitai_model_info', 'civitai_version_info', 'civitai_primary_file',
                'thumbnail', 'filename', 'model_url_or_id', 'model_version_id', 'model_type',
                'custom_filename', 'force_redownload' # Add force_redownload too
            ]
            for key in required_for_retry:
                if key not in download_info:
                    # Add default or None if missing. More robust handling might be needed
                    # depending on how routes.py prepares the dict.
                    if key in ['civitai_model_info', 'civitai_version_info', 'civitai_primary_file']:
                        download_info[key] = {}
                    elif key == 'num_connections':
                        download_info[key] = DEFAULT_CONNECTIONS
                    elif key == 'force_redownload':
                        download_info[key] = False # Default for new downloads
                    else:
                        download_info[key] = None
                    print(f"[Manager Warning] Queued item '{download_id}' missing '{key}', added default.")

            self.queue.append(download_info)
            print(f"[Manager] Queued: {download_info.get('filename', 'N/A')} (ID: {download_id}, Size: {download_info.get('known_size', 'Unknown')})")
            return download_id

    def is_pending(self, output_path: str) -> bool:
        """True while a queued, paused or running download is going to write this file."""
        target = os.path.normcase(os.path.abspath(output_path))
        with self.lock:
            return any(
                os.path.normcase(os.path.abspath(item["output_path"])) == target
                for item in [*self.queue, *self.active_downloads.values()]
                if item.get("status") not in ("completed", "failed", "cancelled")
            )

    # --- cancel_download remains the same ---
    def cancel_download(self, download_id: str) -> bool:
        """Requests cancellation of a queued or active download."""
        # ... (no changes needed here) ...
        print(f"[Manager] Received cancellation request for: {download_id}") # Moved print earlier
        downloader_to_cancel: Optional['ChunkDownloader'] = None
        found_in_active = False

        with self.lock:
            # 1. Check queue first (can be fully handled under lock)
            self._requeue_paused()
            for i, item in enumerate(self.queue):
                if item["id"] == download_id:
                    cancelled_info = self.queue.pop(i)
                    try:  # a paused download leaves its incomplete file behind
                        os.remove(f"{cancelled_info['output_path']}.{download_id}.part")
                    except OSError:
                        pass
                    cancelled_info["status"] = "cancelled"
                    cancelled_info["end_time"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
                    cancelled_info["error"] = "Cancelled from queue"
                    self._add_to_history(cancelled_info) # _add_to_history is safe under lock
                    print(f"[Manager] Cancelled queued download: {download_id}")
                    return True # Cancelled from queue, we are done

            # 2. Check active downloads - Find the instance *under lock*
            if download_id in self.active_downloads:
                found_in_active = True
                active_info = self.active_downloads[download_id]
                downloader_to_cancel = active_info.get("downloader_instance")
                current_status = active_info.get("status")

                # If downloader instance doesn't exist yet (status 'starting')
                # or if already terminal, handle it here under lock
                if not downloader_to_cancel and current_status == "starting":
                    print(f"[Manager] Marking 'starting' download as cancelled: {download_id}")
                    # Mark as cancelled, it won't start or will be caught by wrapper
                    active_info["status"] = "cancelled"
                    if not active_info.get("end_time"):
                        active_info["end_time"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
                    active_info["error"] = "Cancelled before download thread fully started"
                    # Don't assign downloader_to_cancel, let process_queue clean it up
                    downloader_to_cancel = None # Explicitly clear
                    # Indicate we handled it (or attempted to)
                    return True # Exit, processed within lock
                elif current_status in ["completed", "failed", "cancelled"]:
                    print(f"[Manager] Download {download_id} is already in terminal state '{current_status}'. Cannot cancel.")
                    # Indicate we don't need to proceed further outside the lock
                    downloader_to_cancel = None # Explicitly clear
                    return False # Already finished/cancelled

                # If we found an instance and it's potentially running,
                # store it to call cancel *after* releasing the lock.
                print(f"[Manager] Found active downloader instance for {download_id}. Will signal outside lock.")

            # Lock is released automatically here when exiting 'with'

        # 3. Signal the downloader instance *outside* the lock
        if downloader_to_cancel:
            try:
                # Check if already cancelled (to avoid duplicate logs/actions) - This check is thread-safe
                if not downloader_to_cancel.cancelled_by_user:
                    print(f"[Manager] Calling downloader.cancel() for {download_id}")
                    downloader_to_cancel.cancel() # This can now call _update_download_status safely
                    print(f"[Manager] Signalled downloader.cancel() for {download_id}")
                    # Let the download thread's final status update handle moving to history
                    return True # Signal sent
                else:
                    print(f"[Manager] Active download {download_id} was already cancelling.")
                    return True # Already in cancelling state is considered a success here
            except Exception as e:
                print(f"[Manager] Error calling downloader.cancel() for {download_id}: {e}")
                # Update status to failed maybe? Or just log.
                # Use _update_download_status directly here as we are outside the lock
                self._update_download_status(download_id, status="failed", error=f"Error during cancel signaling: {e}")
                return False # Failed to signal

        # 4. Handle cases where it wasn't in queue and wasn't running/starting
        if not found_in_active:
            print(f"[Manager] Could not cancel - ID not found in queue or active: {download_id}")
            return False # Not found

        # It was found in active but was already terminal or couldn't be signalled
        # Return value determined above
        return False # Should have returned True earlier if successful

    def _requeue_paused(self):
        """Moves paused downloads out of the active slots. Call with the lock held."""
        for dl_id in [i for i, info in self.active_downloads.items() if info.get("status") == "paused"]:
            paused_info = self.active_downloads.pop(dl_id)
            paused_info.pop("downloader_instance", None)
            self.queue.insert(0, paused_info)

    def pause_download(self, download_id: str) -> bool:
        """Holds a queued download, or stops a running one keeping what it has."""
        with self.lock:
            queued = next((i for i in self.queue if i["id"] == download_id), None)
            if queued:
                queued["status"] = "paused"
                return True
            active = self.active_downloads.get(download_id, {})
            downloader = active.get("downloader_instance") if active.get("status") == "downloading" else None
        if not downloader:
            return False
        downloader.pause()  # outside the lock: it reports its status through us
        return True

    def resume_download(self, download_id: str) -> bool:
        with self.lock:
            self._requeue_paused()
            item = next((i for i in self.queue if i["id"] == download_id and i["status"] == "paused"), None)
            if item:
                item["status"] = "queued"
                item["end_time"] = None
            return item is not None

    # --- get_status remains the same (still strips data for UI) ---
    def get_status(self) -> Dict[str, List[Dict[str, Any]]]:
        """Returns the current state of the queue, active downloads, and history.
           Strips sensitive/large data for UI efficiency."""
        with self.lock:
            # Fields to exclude when sending status to UI
            exclude_fields_for_ui = [
                'downloader_instance', 'civitai_model_info', 'civitai_version_info',
                'api_key', # Don't send API key to frontend status
                # Large potentially redundant fields:
                'url', 'output_path', 'custom_filename', 'model_url_or_id',
                # Keep 'thumbnail', 'filename', 'model_name', 'version_name' etc for display
            ]

            def _strip(item_data):
                # Strip excluded fields, but expose the target directory (derived
                # from output_path) so the UI can show where the file is saved.
                stripped = {k: v for k, v in item_data.items() if k not in exclude_fields_for_ui}
                output_path = item_data.get('output_path')
                if output_path:
                    stripped['output_dir'] = os.path.dirname(output_path)
                return stripped

            # Prepare active downloads list
            active_list = [
                _strip(item_data)
                for item_id, item_data in self.active_downloads.items()
            ]

            # Prepare history list similarly
            history_list = [
                _strip(item_data)
                for item_data in self.history[:DOWNLOAD_HISTORY_LIMIT]
            ]

            # Return copies
            return {
                "queue": [_strip(item) for item in self.queue],
                "active": active_list,
                "history": history_list,
            }

    def _load_history_from_file(self):
        """Loads download history from the JSON file."""
        # No lock needed here as it's called during __init__ before the thread starts
        if not os.path.exists(HISTORY_FILE_PATH):
            print(f"[Manager] History file not found ({HISTORY_FILE_PATH}). Starting with empty history.")
            self.history = []
            return

        try:
            with open(HISTORY_FILE_PATH, 'r', encoding='utf-8') as f:
                loaded_data = json.load(f)

            if isinstance(loaded_data, list):
                # Basic validation: Ensure items have IDs (optional but good)
                validated_history = [item for item in loaded_data if isinstance(item, dict) and 'id' in item]
                invalid_count = len(loaded_data) - len(validated_history)
                if invalid_count > 0:
                    print(f"[Manager Warning] {invalid_count} items removed from loaded history due to missing 'id'.")

                # Ensure history limit
                self.history = validated_history[:DOWNLOAD_HISTORY_LIMIT]
                print(f"[Manager] Successfully loaded {len(self.history)} items from {HISTORY_FILE_PATH}.")
            else:
                print(f"[Manager Warning] History file ({HISTORY_FILE_PATH}) contained invalid data (not a list). Starting fresh.")
                self.history = []
                # Optionally try to delete the corrupted file?
                # try: os.remove(HISTORY_FILE_PATH) except Exception: pass

        except json.JSONDecodeError as e:
             print(f"[Manager Error] Failed to parse history file ({HISTORY_FILE_PATH}): {e}. Starting fresh.")
             self.history = []
             # Optionally try to delete the corrupted file?
        except Exception as e:
            print(f"[Manager Error] Failed to read history file ({HISTORY_FILE_PATH}): {e}. Starting fresh.")
            self.history = []

    # --- Save History Method ---
    def _save_history_to_file(self):
        """Saves the current in-memory history list to the JSON file."""
        # Assumes self.lock is HELD when this is called
        # api_key stays in memory for in-session retries but is never written to disk.
        history_to_save = [{k: v for k, v in item.items() if k != 'api_key'} for item in self.history[:DOWNLOAD_HISTORY_LIMIT]]
        # Bound before the try: the error handler below inspects it, and raising a
        # NameError there would kill the queue thread that called us.
        temp_file_path = HISTORY_FILE_PATH + ".tmp"

        try:
            # Ensure directory exists (should already, but belt-and-suspenders)
            os.makedirs(os.path.dirname(HISTORY_FILE_PATH), exist_ok=True)

            # Write atomically (write to temp then rename) to reduce corruption risk
            with open(temp_file_path, 'w', encoding='utf-8') as f:
                json.dump(history_to_save, f, indent=2, ensure_ascii=False) # Pretty print

            os.replace(temp_file_path, HISTORY_FILE_PATH) # Atomic rename/replace
            # print(f"[Manager] Saved {len(history_to_save)} items to history file.") # Can be noisy

        except Exception as e:
             # Log error, but don't crash the manager
             print(f"[Manager Error] Failed to save history file ({HISTORY_FILE_PATH}): {e}")
             # Attempt to remove temp file if it exists
             if os.path.exists(temp_file_path):
                  try: os.remove(temp_file_path)
                  except Exception: pass

    # --- Updated _add_to_history Method ---
    def _add_to_history(self, download_info: Dict[str, Any]):
        """Adds a completed/failed/cancelled item to history (internal).
           Stores most original parameters needed for potential retry.
           NOW ALSO TRIGGERS SAVING HISTORY TO FILE."""
        # --- (Keep existing logic to prepare info_copy) ---
        info_copy = {
            k: v for k, v in download_info.items()
            if k not in ['downloader_instance']
        }
        if "end_time" not in info_copy or info_copy["end_time"] is None:
             info_copy["end_time"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
        if "status" not in info_copy:
             info_copy["status"] = "unknown"
        if info_copy["status"] != "completed" and not info_copy.get("error"):
            info_copy["error"] = f"Finished with status '{info_copy['status']}' but no error recorded."

        # --- Update in-memory history ---
        self.history.insert(0, info_copy) # Prepend
        # Trim in-memory list (save will also respect limit)
        if len(self.history) > DOWNLOAD_HISTORY_LIMIT:
            self.history = self.history[:DOWNLOAD_HISTORY_LIMIT]

        # --- Trigger Save to File (still under lock) ---
        self._save_history_to_file() # <--- Added call

    # --- Updated clear_history Method ---
    def clear_history(self) -> Dict[str, Any]:
        """Clears the download history (in-memory and the JSON file)."""
        cleared_count = 0
        file_deleted = False
        error_msg = None

        try:
            with self.lock:
                cleared_count = len(self.history)
                if cleared_count > 0:
                    print(f"[Manager] Clearing {cleared_count} items from in-memory history.")
                    self.history = [] # Clear memory list first

                    # Attempt to delete the history file
                    if os.path.exists(HISTORY_FILE_PATH):
                        try:
                            os.remove(HISTORY_FILE_PATH)
                            file_deleted = True
                            print(f"[Manager] Deleted history file: {HISTORY_FILE_PATH}")
                        except OSError as e:
                            error_msg = f"Failed to delete history file {HISTORY_FILE_PATH}: {e}"
                            print(f"[Manager Error] {error_msg}")
                    else:
                        print(f"[Manager] History file ({HISTORY_FILE_PATH}) did not exist, nothing to delete.")
                        file_deleted = True # Consider success if file wasn't there anyway

                else:
                    print("[Manager] History clear request received, but history was already empty.")
                    # Should we still check/delete the file just in case? Yes.
                    if os.path.exists(HISTORY_FILE_PATH):
                        try:
                            os.remove(HISTORY_FILE_PATH)
                            file_deleted = True
                            print(f"[Manager] Deleted potentially orphaned history file: {HISTORY_FILE_PATH}")
                        except OSError as e:
                             error_msg = f"Failed to delete potentially orphaned history file {HISTORY_FILE_PATH}: {e}"
                             print(f"[Manager Error] {error_msg}")
                    else:
                        file_deleted = True # Success if clear requested and neither memory/file had anything

            if error_msg:
                 return {"success": False, "error": f"History cleared from memory, but could not delete file: {error_msg}"}
            elif cleared_count > 0:
                 return {"success": True, "message": f"Cleared {cleared_count} history items (memory and file)."}
            else:
                 # If count was 0 but file deletion was attempted/succeeded
                 return {"success": True, "message": "History was already empty."}

        except Exception as e:
            print(f"[Manager] Critical error during clear_history: {e}")
            import traceback
            traceback.print_exc()
            return {"success": False, "error": f"Failed to clear history due to unexpected error: {e}"}
        
    # --- _process_queue remains the same ---
    def _process_queue(self):
        """Internal thread function to manage downloads."""
        # ... (no changes needed here) ...
        print("[Manager] Process queue thread started.")
        while self.running:
            processed_something = False
            with self.lock:
                # 1. Check for finished/failed/cancelled active downloads to move to history
                finished_ids = [
                    dl_id for dl_id, info in self.active_downloads.items()
                    if info.get("status") in ["completed", "failed", "cancelled"] # Use .get() for safety
                ]
                self._requeue_paused()
                for dl_id in finished_ids:
                    # Check if still in active_downloads before popping (might have been removed by another thread edge case?)
                    if dl_id in self.active_downloads:
                        finished_info = self.active_downloads.pop(dl_id)
                        self._add_to_history(finished_info) # Will now store more data
                        print(f"[Manager] Moved '{finished_info.get('filename', dl_id)}' to history (Status: {finished_info['status']})")
                        processed_something = True
                    else:
                         print(f"[Manager] Warning: Item {dl_id} intended for history was already removed from active list.")

                # 2. Start new downloads if slots available and queue has items
                while len(self.active_downloads) < self.max_concurrent:
                    download_info = next((i for i in self.queue if i["status"] != "paused"), None)
                    if not download_info:
                        break
                    self.queue.remove(download_info)
                    download_id = download_info["id"]

                     # Double check if cancelled just before starting
                    if download_info["status"] == "cancelled":
                        # Ensure it has an end time before adding to history
                        if not download_info.get("end_time"):
                             download_info["end_time"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
                        self._add_to_history(download_info)
                        print(f"[Manager] Skipping cancelled item from queue: {download_id}")
                        processed_something = True
                        continue

                    # Update status to 'starting'
                    download_info["status"] = "starting"
                    download_info["start_time"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
                    download_info["downloader_instance"] = None # Placeholder

                    # Add to active downloads BEFORE starting thread
                    self.active_downloads[download_id] = download_info

                    # Start download in a separate thread
                    thread = threading.Thread(
                        target=self._download_file_wrapper,
                        args=(download_info,),
                        daemon=True # Ensure thread exits if main program exits
                    )
                    try:
                        thread.start()
                    except RuntimeError as e:  # can't start threads: fail the item instead of leaking its slot
                        download_info["status"] = "failed"
                        download_info["error"] = f"Could not start download thread: {e}"
                        continue
                    print(f"[Manager] Starting download thread for: {download_info.get('filename', 'N/A')} ({download_id})")
                    processed_something = True

            # Sleep only if nothing was processed to avoid busy-waiting
            if not processed_something:
                time.sleep(0.5) # Small delay before checking again

        print("[Manager] Process queue thread stopped.")

   # --- _update_download_status remains the same ---
    def _update_download_status(self, download_id: str, status: Optional[str] = None,
                                progress: Optional[float] = None, speed: Optional[float] = None,
                                error: Optional[str] = None, connection_type: Optional[str] = None):
        """Safely updates the status fields of an active download (thread-safe)."""
        # ... (no changes needed here) ...
        with self.lock:
            if download_id in self.active_downloads:
                item = self.active_downloads[download_id]
                updated = False # Track if any field was actually updated
                # Only update if value is provided
                if item.get("status") in ("completed", "failed", "cancelled", "paused"):
                    status = None  # a late progress update must not revive a finished download
                elif item.get("status") in ("cancelling", "pausing") and status not in ("completed", "failed", "cancelled", "paused"):
                    status = None  # nor turn a cancel back into "downloading"
                if status is not None and item.get("status") != status:
                    item["status"] = status
                    updated = True
                    # If status becomes terminal, record end time
                    if status in ["completed", "failed", "cancelled"] and not item.get("end_time"):
                        item["end_time"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
                if progress is not None:
                    # Clamp progress between 0 and 100
                    clamped_progress = max(0.0, min(100.0, progress))
                    # Only update if different enough to avoid excessive updates
                    if abs(item.get("progress", 0) - clamped_progress) > 0.01:
                         item["progress"] = clamped_progress
                         updated = True
                if speed is not None:
                    clamped_speed = max(0.0, speed) # Speed cannot be negative
                    if item.get("speed") != clamped_speed: # Update if different
                         item["speed"] = clamped_speed
                         updated = True
                if error is not None and item.get("error") != error:
                    # Update error only if it's new or different
                    item["error"] = str(error)[:500] # Limit length
                    updated = True
                if connection_type is not None and connection_type != "N/A" and item.get("connection_type") != connection_type: # Only update if not N/A and different
                    item["connection_type"] = connection_type
                    updated = True

    # --- _save_civitai_metadata remains the same ---
    def _save_civitai_metadata(self, download_info: Dict[str, Any]):
        """Saves the .cminfo.json file."""
        # ... (no changes needed here) ...
        output_path = download_info.get('output_path')
        model_info = download_info.get('civitai_model_info') or {}
        version_info = download_info.get('civitai_version_info') or {}
        primary_file = download_info.get('civitai_primary_file') or {}
        download_id = download_info.get('id', 'unknown')

        try:
            file_meta = primary_file.get('metadata', {}) or {} # Ensure dict
            creator_info = model_info.get('creator', {}) or {}
            model_stats = model_info.get('stats', {}) or {}
            version_stats = version_info.get('stats', {}) or {}

            metadata = {
                "ModelId": model_info.get('id', version_info.get('modelId')) , # Use .get() on version info too
                "ModelName": model_info.get('name', (version_info.get('model') or {}).get('name')), # Nested .get()
                "ModelDescription": model_info.get('description'),
                "CreatorUsername": creator_info.get('username'),
                "Nsfw": model_info.get('nsfw', (version_info.get('model') or {}).get('nsfw')),
                "Poi": model_info.get('poi', (version_info.get('model') or {}).get('poi')),
                "AllowNoCredit": model_info.get('allowNoCredit', True),
                "AllowCommercialUse": str(model_info.get('allowCommercialUse', 'Unknown')), # Ensure string
                "AllowDerivatives": model_info.get('allowDerivatives', True),
                "AllowDifferentLicense": model_info.get('allowDifferentLicense', True),
                "Tags": model_info.get('tags', []),
                "ModelType": model_info.get('type'),
                "VersionId": version_info.get('id'),
                "VersionName": version_info.get('name'),
                "VersionDescription": version_info.get('description'),
                "BaseModel": version_info.get('baseModel'),
                "BaseModelType": version_info.get('baseModelType'),
                "EarlyAccessDeadline": version_info.get('earlyAccessDeadline'),
                "VersionPublishedAt": version_info.get('publishedAt'),
                "VersionUpdatedAt": version_info.get('updatedAt'),
                "VersionStatus": version_info.get('status'),
                "IsPrimaryFile": primary_file.get('primary', False),
                "PrimaryFileId": primary_file.get('id'),
                "PrimaryFileName": primary_file.get('name'),
                "FileMetadata": {
                    "fp": file_meta.get('fp'),
                    "size": file_meta.get('size'),
                    "format": file_meta.get('format', 'Unknown')
                },
                "ImportedAt": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                "Hashes": primary_file.get('hashes', {}),
                "TrainedWords": version_info.get('trainedWords', []),
                "ExamplePrompts": [
                    img["meta"]["prompt"]
                    for img in (version_info.get('images') or [])
                    if isinstance(img, dict)
                    and isinstance(img.get("meta"), dict)
                    and img["meta"].get("prompt")
                ][:5],
                "Stats": {
                    "downloadCount": version_stats.get('downloadCount', model_stats.get('downloadCount', 0)),
                    "rating": version_stats.get('rating', model_stats.get('rating', 0)),
                    "ratingCount": version_stats.get('ratingCount', model_stats.get('ratingCount', 0)),
                    "favoriteCount": version_stats.get('favoriteCount', model_stats.get('favoriteCount', 0)), # Correct source needed? Check API docs
                    "commentCount": version_stats.get('commentCount', model_stats.get('commentCount', 0)), # Correct source needed? Check API docs
                    "thumbsUpCount": version_stats.get('thumbsUpCount', 0),
                 },
                 "DownloadUrlUsed": download_info.get('url'),
            }

            base, _ = os.path.splitext(output_path)
            meta_filename = base + METADATA_SUFFIX
            meta_path = os.path.join(os.path.dirname(output_path), meta_filename)

            print(f"[Manager Meta {download_id}] Saving metadata to: {meta_path}")
            with open(meta_path, 'w', encoding='utf-8') as f:
                json.dump(metadata, f, indent=2, ensure_ascii=False)
            print(f"[Manager Meta {download_id}] Metadata saved successfully.")

        except Exception as e:
            import traceback
            print(f"[Manager Meta {download_id}] Error saving metadata file {locals().get('meta_path', '<unknown>')}: {e}")
            # traceback.print_exc() # Uncomment for full trace

    # --- _download_and_save_preview remains the same ---
    def _download_and_save_preview(self, download_info: Dict[str, Any]):
        """Downloads and saves the .preview.jpeg file."""
        # ... (no changes needed here) ...
        output_path = download_info.get('output_path')
        thumbnail_url = download_info.get('thumbnail')
        api_key = download_info.get('api_key')
        download_id = download_info.get('id', 'unknown')

        if not output_path:
             print(f"[Manager Preview {download_id}] Skipping preview download: Missing output path.")
             return
        if not thumbnail_url:
             print(f"[Manager Preview {download_id}] Skipping preview download: No thumbnail URL provided.")
            # Optionally try to find one in version_info images again? Might be redundant.
             version_info = download_info.get('civitai_version_info', {})
             if version_info and isinstance(version_info.get('images'), list) and version_info['images']:
                  sorted_images = sorted([img for img in version_info['images'] if img and img.get("url")], key=lambda x: x.get('index', 0))
                  img_data = next((img for img in sorted_images if img.get("type") == "image" and "/width=" in img.get("url","")), None) # Prefer image type with width param
                  if not img_data: img_data = next((img for img in sorted_images if img.get("type") == "image"), None) # Fallback to any image type
                  if not img_data: img_data = next((img for img in sorted_images), None) # Fallback to any image at all
                  if img_data and img_data.get('url'):
                       thumbnail_url = img_data['url']
                       # Attempt to get a reasonable size (e.g. ~450px width)
                       if "/width=" in thumbnail_url:
                            thumbnail_url = thumbnail_url.split("/width=")[0] + "/width=450"
                       elif "/blob/" not in thumbnail_url: # Avoid adding params to blob URLs
                           separator = "&" if "?" in thumbnail_url else "?"
                           thumbnail_url += f"{separator}width=450"
                       print(f"[Manager Preview {download_id}] Found alternative thumbnail URL: {thumbnail_url}")
                  else:
                      print(f"[Manager Preview {download_id}] Still no thumbnail URL found in version info.")
                      return # Exit if still no URL
             else:
                 return # Exit if no URL and no version info to search

        # The CDN serves the original=true rendition as application/octet-stream; a sized one comes back as an image.
        thumbnail_url = thumbnail_url.replace('/original=true', '/width=450')

        base, _ = os.path.splitext(output_path)
        preview_filename = base + PREVIEW_SUFFIX
        preview_path = os.path.join(os.path.dirname(output_path), preview_filename)

        print(f"[Manager Preview {download_id}] Downloading thumbnail from {thumbnail_url} to {preview_path}")
        response = None
        try:
            # No API key: the URL comes from API data and the image is public, so a key must not follow it anywhere.
            response = requests.get(thumbnail_url, stream=True, timeout=METADATA_DOWNLOAD_TIMEOUT, allow_redirects=True)
            response.raise_for_status()
            content_type = response.headers.get('Content-Type', '').lower()
            if not content_type.startswith('image/'):
                 print(f"[Manager Preview {download_id}] Warning: Thumbnail URL returned non-image content type '{content_type}'. Skipping save.")
                 return
            tmp_preview = preview_path + ".part"
            try:
                with open(tmp_preview, 'wb') as f:
                     for chunk in response.iter_content(chunk_size=8192): f.write(chunk)
                os.replace(tmp_preview, preview_path)
            finally:
                if os.path.exists(tmp_preview): os.remove(tmp_preview)
            print(f"[Manager Preview {download_id}] Thumbnail downloaded successfully.")
        except requests.exceptions.RequestException as e:
             error_msg = f"Error downloading thumbnail {thumbnail_url}: {e}"
             if hasattr(e, 'response') and e.response is not None: error_msg += f" (Status: {e.response.status_code})"
             print(f"[Manager Preview {download_id}] {error_msg}")
        except Exception as e: print(f"[Manager Preview {download_id}] Error saving thumbnail {preview_path}: {e}")
        finally:
            if response: response.close()

    # --- _download_file_wrapper remains the same ---
    def _download_file_wrapper(self, download_info: Dict[str, Any]):
        """Wraps the download execution, handles status updates, exceptions, and metadata saving."""
        # ... (no changes needed here) ...
        download_id = download_info["id"]
        filename = download_info.get('filename', download_id)
        from .chunk_downloader import ChunkDownloader
        downloader = None
        success = False
        final_status = "failed"
        error_msg = None

        try:
            print(f"[Downloader Wrapper {download_id}] Preparing download for '{filename}'.")
            downloader = ChunkDownloader(
                url=download_info["url"],
                output_path=download_info["output_path"],
                num_connections=download_info.get("num_connections", DEFAULT_CONNECTIONS),
                manager=self,
                download_id=download_id,
                api_key=download_info.get("api_key"),
                known_size=download_info.get("known_size")
            )

            # NOTE: never call _update_download_status() while holding self.lock;
            # it acquires the same non-reentrant lock and would deadlock the manager.
            cancelled_before_start = False
            with self.lock:
                  if download_id not in self.active_downloads or self.active_downloads[download_id]["status"] == "cancelled":
                       cancelled_before_start = True
                  else:
                       self.active_downloads[download_id]["downloader_instance"] = downloader

            if cancelled_before_start:
                 print(f"[Downloader Wrapper {download_id}] Download was cancelled before instance could be fully linked/started.")
                 # Let the finally block publish the terminal status (outside the lock).
                 final_status = "cancelled"
                 error_msg = "Cancelled before start"
                 return

            self._update_download_status(download_id, status="downloading")
            print(f"[Downloader Wrapper {download_id}] Starting download process for '{filename}'.")
            success = downloader.download() # Blocking call

            error_msg = downloader.error

            if success:
                final_status = "completed"
                print(f"[Downloader Wrapper {download_id}] Download completed successfully for '{filename}'.")
                try:
                    # Hugging Face downloads carry no Civitai info to save.
                    if download_info.get('civitai_version_info'):
                        self._save_civitai_metadata(download_info)
                    self._download_and_save_preview(download_info)
                except Exception as meta_err:
                     print(f"[Downloader Wrapper {download_id}] Error during post-download metadata/preview saving: {meta_err}")

            elif downloader.paused:
                final_status = "paused"
                error_msg = None

            elif downloader.cancelled_by_user:
                final_status = "cancelled"
                error_msg = downloader.error or "Download cancelled"
                print(f"[Downloader Wrapper {download_id}] Download cancelled for '{filename}'. Reason: {error_msg}")
            else:
                final_status = "failed"
                error_msg = downloader.error or "Download failed with unknown error"
                print(f"[Downloader Wrapper {download_id}] Download failed for '{filename}'. Error: {error_msg}")

        except Exception as e:
            import traceback
            print(f"--- Critical Error in Download Wrapper {download_id} ('{filename}') ---")
            traceback.print_exc()
            print("--- End Error ---")
            final_status = "failed"
            error_msg = f"Unexpected wrapper error: {str(e)}"
            if downloader and not downloader.is_cancelled:
                # abort(), not cancel(): this is a failure, not a user cancellation.
                try: downloader.abort(error_msg)
                except: pass

        finally:
            final_progress_percent = 0
            conn_type = download_info.get("connection_type", "N/A")

            if downloader:
                 conn_type = downloader.connection_type
                 if downloader.total_size and downloader.total_size > 0:
                      final_progress_percent = (downloader.downloaded / downloader.total_size * 100)
                 if final_status == "completed": final_progress_percent = 100.0
                 final_progress_percent = min(100.0, max(0.0, final_progress_percent))

            print(f"[Downloader Wrapper {download_id}] Finalizing status: {final_status}, Error: {error_msg}")
            self._update_download_status(
                download_id, status=final_status, progress=final_progress_percent,
                speed=0, error=error_msg, connection_type=conn_type
            )
            if final_status == "completed":
                 print(f"[Manager] Download {download_id} completed ('{filename}'). Manual ComfyUI refresh may be needed for model list.")

    # --- NEW: Retry Download Method ---
    def retry_download(self, original_download_id: str, api_key: Optional[str] = None, hf_token: Optional[str] = None) -> Dict[str, Any]:
        """Finds a failed/cancelled download in history and re-queues it with the current Civitai key or
        Hugging Face token, whichever its source needs (history on disk keeps neither)."""
        with self.lock:
            if original_download_id in self._retrying:
                return {"success": False, "error": "This download is already being retried."}
            self._retrying.add(original_download_id)
        try:
            return self._retry_download(original_download_id, api_key, hf_token)
        finally:
            with self.lock:
                self._retrying.discard(original_download_id)

    def _retry_download(self, original_download_id: str, api_key: Optional[str], hf_token: Optional[str]) -> Dict[str, Any]:
        with self.lock:
            # Find the original download info in history
            original_info = next((item for item in self.history if item.get("id") == original_download_id), None)

            if not original_info:
                return {"success": False, "error": f"Original download ID '{original_download_id}' not found in history."}

            original_status = original_info.get("status")
            if original_status not in ["failed", "cancelled"]:
                return {"success": False, "error": f"Cannot retry download with status '{original_status}'. Only 'failed' or 'cancelled' are retryable."}

            # --- Prepare the new download info dictionary ---
            # Make a deep copy to avoid modifying the history item directly
            try:
                retry_info = json.loads(json.dumps(original_info))
            except Exception as e:
                 return {"success": False, "error": f"Failed to copy original download data: {e}"}

            # Remove fields specific to the *previous* attempt
            retry_info.pop("id", None) # Will get a new ID
            retry_info.pop("status", None)
            retry_info.pop("progress", None)
            retry_info.pop("speed", None)
            retry_info.pop("error", None)
            retry_info.pop("start_time", None)
            retry_info.pop("end_time", None)
            retry_info.pop("added_time", None)
            retry_info.pop("connection_type", None)
            retry_info.pop("downloader_instance", None) 
            # --- Crucially: Set force_redownload to True for retry ---
            # This ensures it overwrites the potentially corrupted/partial file from the previous attempt.
            retry_info["force_redownload"] = True
            key = hf_token if retry_info.get("source") == "huggingface" else api_key
            if key:
                retry_info["api_key"] = key

        if self.is_pending(retry_info["output_path"]):
            return {"success": False, "error": f"'{retry_info.get('filename')}' is already being downloaded."}

        # --- Add the prepared info to the queue (outside the lock for add_to_queue's own lock) ---
        # Note: add_to_queue acquires its own lock internally
        try:
            new_download_id = self.add_to_queue(retry_info)
            if new_download_id: # Check if add_to_queue returned a valid ID (indicating success)
                with self.lock:
                    original_len = len(self.history)
                    # Filter out the item matching the original ID
                    self.history = [item for item in self.history if item.get("id") != original_download_id]
                    items_removed = original_len - len(self.history)
                    if items_removed:
                        self._save_history_to_file()

                    if items_removed == 1:
                        print(f"[Manager] Successfully removed original download '{original_download_id}' from history.")
                    else:
                        # The original entry was already gone (e.g. concurrently removed);
                        # the retry was still queued successfully, so report success.
                        print(f"[Manager] Retry queued for '{original_download_id}', but original was not found in history (removed {items_removed}).")

                return {
                    "success": True,
                    "message": "Retry initiated. New download queued.",
                    "new_download_id": new_download_id
                }

            else:
                # Should have been caught by the except block, but as a failsafe
                print(f"[Manager] Retry queueing failed for '{original_download_id}' for an unknown reason (no ID returned).")
                return {"success": False, "error": "Failed to queue retry (unknown internal error)."}
        
        except Exception as e:
             print(f"[Manager] Error requeuing download for retry (Original ID: {original_download_id}): {e}")
             return {"success": False, "error": f"Failed to queue retry: {e}"}

    # --- NEW: Open Containing Folder Method ---
    def open_containing_folder(self, download_id: str) -> Dict[str, Any]:
        """Opens the directory containing the specified completed download file."""
        file_path = None
        with self.lock:
            # Check history first (most likely location for completed items)
            item_info = next((item for item in self.history if item.get("id") == download_id), None)
            # Fallback to active (less likely, but possible if called very quickly after completion)
            if not item_info and download_id in self.active_downloads:
                 item_info = self.active_downloads.get(download_id)

            if not item_info:
                 return {"success": False, "error": "Download ID not found."}

            if item_info.get("status") != "completed":
                 return {"success": False, "error": f"Cannot open path for download with status '{item_info.get('status')}'. Must be 'completed'."}

            file_path = item_info.get("output_path") # Get the full path to the file

        # --- Perform file operations outside the lock ---
        if not file_path:
            return {"success": False, "error": "Output path not found for this download."}

        # --- Security Check: Ensure the path is within expected ComfyUI directories ---
        # (This is a basic check, might need refinement based on your setup)
        is_safe_path = False
        try:
            # Get the absolute path
            abs_file_path = os.path.realpath(os.path.abspath(file_path))
            folder_path = os.path.dirname(abs_file_path)

            # Every folder ComfyUI has registered for a model type, including
            # extra_model_paths.yaml entries outside the ComfyUI tree.
            known_dirs = [p for name, (paths, _exts) in folder_paths.folder_names_and_paths.items()
                          if name not in ("custom_nodes", "configs") for p in paths]
            known_dirs.append(folder_paths.get_output_directory())
            known_dirs.append(folder_paths.get_input_directory())
            # Save folders the user set on the Directories page.
            known_dirs.extend(load_dir_overrides().values())
            known_dirs.append(os.path.join(PLUGIN_ROOT, "other_models"))
            # Plugin-managed custom roots
            _roots_file = os.path.join(PLUGIN_ROOT, "custom_roots.json")
            if os.path.exists(_roots_file):
                try:
                    with open(_roots_file, 'r', encoding='utf-8') as _f:
                        _data = json.load(_f)
                    if isinstance(_data, dict):
                        known_dirs.extend(_p for _lst in _data.values() if isinstance(_lst, list)
                                          for _p in _lst if isinstance(_p, str))
                except (OSError, ValueError) as _e:
                    print(f"[Manager OpenPath] Warning: Failed to load custom roots: {_e}")
            # Every first-level folder under models/, registered or not
            if os.path.isdir(folder_paths.models_dir):
                known_dirs.extend(os.path.join(folder_paths.models_dir, _n) for _n in os.listdir(folder_paths.models_dir))

            for known_dir in known_dirs:
                known_dir = os.path.realpath(known_dir)  # same resolution as the file, so linked model folders still match
                try:
                    if os.path.commonpath([known_dir, folder_path]) == known_dir:
                        is_safe_path = True
                        break
                except ValueError:
                    # Different drives on Windows: cannot contain each other.
                    continue

            if not is_safe_path:
                  print(f"[Manager OpenPath Denied] Path '{folder_path}' is outside known safe ComfyUI directories.")
                  return {"success": False, "error": "Cannot open path: Directory is outside allowed locations."}

            # --- Show the file (selected in Explorer / Finder); nothing is opened or run ---
            if not os.path.isfile(abs_file_path):
                 return {"success": False, "error": "The file does not exist anymore."}

            try:
                 system = platform.system()
                 print(f"[Manager OpenPath] Showing '{abs_file_path}' on {system}...")
                 if system == "Windows":
                      subprocess.Popen(["explorer", f"/select,{abs_file_path}"])
                 elif system == "Darwin": # macOS: -R reveals; plain `open <dir>` would launch an app bundle
                      subprocess.check_call(["open", "-R", abs_file_path])
                 elif system == "Linux":
                      # Use xdg-open, handle potential errors if command not found
                      try:
                            subprocess.check_call(["xdg-open", folder_path])
                      except FileNotFoundError:
                            # Fallback for headless systems or if xdg-open isn't installed
                           print(f"[Manager OpenPath] 'xdg-open' not found. Cannot automatically open folder on this Linux system.")
                           return {"success": False, "error": "'xdg-open' command not found. Cannot open folder."}
                 else:
                      print(f"[Manager OpenPath] Unsupported operating system: {system}. Cannot open folder.")
                      return {"success": False, "error": f"Unsupported OS ({system}) for opening folder."}

                 print(f"[Manager OpenPath] Successfully requested folder opening for '{folder_path}'.")
                 return {"success": True, "message": f"Opened directory: {folder_path}"}

            except Exception as e:
                 print(f"[Manager OpenPath] Failed to open directory '{folder_path}': {e}")
                 return {"success": False, "error": f"Failed to open directory: {e}"}

        except Exception as path_err:
            # Catch errors during path validation itself
            print(f"[Manager OpenPath] Error during path validation/retrieval for {download_id}: {path_err}")
            return {"success": False, "error": f"Error processing path: {path_err}"}

# --- Global Instance ---
manager = DownloadManager(max_concurrent=MAX_CONCURRENT_DOWNLOADS)

# --- Graceful Shutdown ---
# (shutdown_manager remains the same)
def shutdown_manager():
    # ... (no changes) ...
    print("[Manager] Shutdown requested.")
    if manager:
        manager.running = False
        acquired_lock = False
        try: acquired_lock = manager.lock.acquire(timeout=1.0)
        except RuntimeError: pass # Lock might not be initialised if init failed

        if acquired_lock:
             try:
                 active_ids = list(manager.active_downloads.keys())
                 queue_ids = [item['id'] for item in manager.queue]
                 print(f"[Manager] Requesting cancellation for {len(active_ids)} active and {len(queue_ids)} queued downloads on shutdown...")
                 all_ids_to_cancel = active_ids + queue_ids
                 manager.lock.release() # Release lock BEFORE calling cancel_download

                 for dl_id in all_ids_to_cancel:
                      try:
                          # Reuse cancel_download which handles both active and queued safely
                          manager.cancel_download(dl_id)
                      except Exception as e:
                           print(f"Error cancelling {dl_id} during shutdown: {e}")
             except Exception as e:
                 print(f"[Manager] Error accessing lists during shutdown (after lock acquired): {e}")
                 try: manager.lock.release() # Ensure release on error
                 except RuntimeError: pass
             # Give threads/tasks a brief moment to react
             time.sleep(0.5)
        else:
            print("[Manager] Warning: Could not acquire lock to cancel downloads during shutdown.")

        # Attempt to join the manager's process thread (best effort)
        try:
            if manager._process_thread and manager._process_thread.is_alive():
                 manager._process_thread.join(timeout=2.0)
                 if manager._process_thread.is_alive():
                      print("[Manager] Warning: Process thread did not exit cleanly within timeout.")
        except Exception as e:
            print(f"[Manager] Error joining manager thread during shutdown: {e}")

        # The queue thread is gone, so what it had not moved to history yet is recorded here.
        with manager.lock:
            for dl_id in list(manager.active_downloads):
                info = manager.active_downloads.pop(dl_id)
                if info.get("status") not in ("completed", "failed", "cancelled"):
                    info["status"] = "cancelled"
                    info["error"] = "ComfyUI was closed before the download finished."
                manager._add_to_history(info)
    print("[Manager] Shutdown complete.")

import atexit
atexit.register(shutdown_manager)
