# ================================================
# File: downloader/chunk_downloader.py
# ================================================

import requests
import threading
import time
import shutil
from pathlib import Path
from urllib.parse import urlparse
import os
from typing import Optional, Dict, Tuple, Union, TYPE_CHECKING

# Import manager type hint without circular dependency during type checking
if TYPE_CHECKING:
    from .manager import DownloadManager

# Import config values
from ..config import DEFAULT_CHUNK_SIZE, DOWNLOAD_TIMEOUT, HEAD_REQUEST_TIMEOUT


def _http_error_detail(e: Exception) -> str:
    """Error text for a failed request, with the server's own reason when it gives one.

    Civitai explains refusals in a JSON body, e.g. {"error": "Unauthorized",
    "message": "The creator of this asset requires you to be logged in ..."}.
    """
    response = getattr(e, 'response', None)
    if response is None:
        return str(e)
    try:
        server_msg = response.json().get("message")
    except (ValueError, AttributeError):
        server_msg = None
    if server_msg:
        return f"HTTP {response.status_code}: {server_msg}"
    hint = {401: " (Unauthorized - Check API Key?)", 403: " (Forbidden - Permissions Issue?)",
            416: " (Range Not Satisfiable)"}.get(response.status_code, "")
    return f"{e}{hint}"

class ChunkDownloader:
    """Handles downloading files in chunks using multiple connections or fallback."""
    # Constants
    STATUS_UPDATE_INTERVAL = 0.5
    HEAD_REQUEST_TIMEOUT = HEAD_REQUEST_TIMEOUT
    DOWNLOAD_TIMEOUT = DOWNLOAD_TIMEOUT
    MIN_SIZE_FOR_MULTI_MB = 100  # Minimum file size for multi-connection download
    # How long to wait for segment threads to notice a cancel/abort before giving
    # up on them. Bounded because a worker blocked in a socket read cannot react
    # until its own request times out, and the UI must not hang that long.
    THREAD_JOIN_TIMEOUT = 10.0

    def __init__(self, url: str, output_path: str, num_connections: int = 4,
                 chunk_size: int = DEFAULT_CHUNK_SIZE, manager: 'DownloadManager' = None,
                 download_id: str = None, api_key: Optional[str] = None,
                 known_size: Optional[int] = None):
        # URLs
        self.initial_url = url
        self.url = url
        
        # Paths
        self.output_path = Path(output_path)
        run_id = download_id or int(time.time())
        self.temp_dir = self.output_path.parent / f".{self.output_path.name}.parts_{run_id}"
        # Bytes land here and replace output_path only once the download is
        # complete, so a failed or cancelled re-download never touches an
        # existing good file. Named per download so a cancelled download still winding down, or a duplicate of the
        # same file, can't delete or overwrite another download's bytes.
        self.write_path = self.output_path.with_name(f"{self.output_path.name}.{run_id}.part")
        
        # Download configuration
        self.num_connections = max(1, num_connections)
        self.chunk_size = chunk_size
        self.manager = manager
        self.download_id = download_id
        self.api_key = api_key
        self.known_size = known_size if known_size and known_size > 0 else None
        
        # Download state
        self.total_size = self.known_size or 0
        # known_size comes from Civitai's rounded sizeKB; only a Content-Length makes the size exact.
        self._size_exact = False
        self.downloaded = 0
        self.connection_type = "N/A"
        self.error = None
        
        # Thread management
        self.threads = []
        self.lock = threading.Lock()
        self._url_refresh_lock = threading.Lock()
        self.cancel_event = threading.Event()
        # True only when the *user* asked to stop; internal aborts (network
        # failures, bad ranges) also set cancel_event but must stay 'failed'.
        self.cancelled_by_user = False
        self.paused = False
        self.part_files = []
        
        # Performance tracking
        self._start_time = 0
        self._last_update_time = 0
        self._last_downloaded_bytes = 0
        self._speed = 0

    def _get_request_headers(self, url: str, add_range: Optional[str] = None) -> Dict[str, str]:
        """Constructs request headers with optional auth and range."""
        headers = {}
        # After a redirect self.url points at a third-party CDN; don't leak the key there.
        if self.api_key and urlparse(url).netloc == urlparse(self.initial_url).netloc:
            headers["Authorization"] = f"Bearer {self.api_key}"
        if add_range:
            headers['Range'] = add_range
        return headers

    @property
    def is_cancelled(self) -> bool:
        """Check if download has been cancelled."""
        return self.cancel_event.is_set()

    def cancel(self):
        """Signal the download to cancel (user-initiated)."""
        if not self.is_cancelled or self.paused:
            self.paused = False
            print(f"[Downloader {self.download_id or 'N/A'}] Cancellation requested by user.")
            self.cancelled_by_user = True
            self.cancel_event.set()
            self.error = "Download cancelled by user"
            # Not terminal yet: the slot is freed only when download() has stopped its threads and cleaned up.
            if self.manager and self.download_id:
                self.manager._update_download_status(self.download_id, status="cancelling", error=self.error)

    def pause(self):
        """Stop the threads but keep the incomplete file, so the same download can continue it."""
        if not self.is_cancelled:
            self.paused = True
            self.cancel_event.set()
            if self.manager and self.download_id:
                self.manager._update_download_status(self.download_id, status="pausing")

    def abort(self, reason: str):
        """Stop all worker threads because of a failure, preserving the cause.

        Unlike cancel() this never claims the user stopped the download, so the
        original error message survives all the way to the UI.
        """
        if not self.error:
            self.error = reason
        if not self.is_cancelled:
            print(f"[Downloader {self.download_id or 'N/A'}] Aborting download: {self.error}")
            self.cancel_event.set()

    def _cleanup_temp(self, keep_part: bool = False):
        """Remove the temporary directory and, unless keep_part, the incomplete download."""
        # Clean up temp directory. A straggler thread that outlived the join
        # bound may still hold a part file open, which on Windows makes rmtree
        # raise rather than skip, so retry briefly before giving up — otherwise
        # the .parts_ directory is stranded in the user's model folder.
        if self.temp_dir.exists():
            for attempt in range(3):
                try:
                    shutil.rmtree(self.temp_dir)
                    break
                except Exception as e:
                    if attempt == 2:
                        print(f"[Downloader {self.download_id}] Warning: Could not remove temp directory {self.temp_dir}: {e}")
                    else:
                        time.sleep(0.5)

        # Remove the incomplete download; output_path itself is never touched here.
        if not keep_part and self.write_path.exists():
            try:
                self.write_path.unlink()
                print(f"[Downloader {self.download_id}] Removed incomplete download: {self.write_path}")
            except Exception as e:
                print(f"[Downloader {self.download_id}] Warning: Could not remove incomplete download {self.write_path}: {e}")

    def _get_range_support_and_url(self) -> Tuple[str, bool]:
        """Check for range support and get final URL after redirects."""
        final_url = self.initial_url
        supports_ranges = False
        
        try:
            request_headers = self._get_request_headers(self.initial_url)

            print(f"[Downloader {self.download_id}] Checking range support/redirects for: {self.initial_url} (Timeout: {self.HEAD_REQUEST_TIMEOUT}s)")
            response = requests.head(
                self.initial_url,
                allow_redirects=True,
                timeout=self.HEAD_REQUEST_TIMEOUT,
                headers=request_headers
            )
            response.raise_for_status()

            # Update URL after redirects
            final_url = response.url
            self.url = final_url

            # Check range support
            accept_ranges = response.headers.get('accept-ranges', 'none').lower()
            supports_ranges = accept_ranges == 'bytes'

            # The server's byte count beats the size hint from Civitai's metadata (sizeKB is a rounded float)
            head_size = int(response.headers.get('Content-Length') or 0)
            if head_size > 0 and not response.headers.get('Content-Encoding'):
                self._size_exact = True
                if head_size != self.total_size:
                    self.total_size = head_size
                    print(f"[Downloader {self.download_id}] Got file size from HEAD: {self.total_size} bytes")
            
            print(f"[Downloader {self.download_id}] HEAD Check OK - Final URL: {final_url}, Range Support: {supports_ranges}")
            return final_url, supports_ranges
            
        except requests.exceptions.Timeout:
            print(f"[Downloader {self.download_id}] Warning: HEAD request timed out. Proceeding with Single connection.")
            return self.initial_url, False
            
        except requests.exceptions.RequestException as e:
            http_error_details = ""
            if hasattr(e, 'response') and e.response is not None:
                status_code = e.response.status_code
                http_error_details = f" (Status Code: {status_code})"
            print(f"[Downloader {self.download_id}] Warning: HEAD request failed{http_error_details}. Probing with a one-byte GET.")
            return self._probe_with_get()
            
        except Exception as e:
            print(f"[Downloader {self.download_id}] Warning: Unexpected error during HEAD request: {e}. Proceeding with Single connection.")
            return self.initial_url, False

    def _probe_with_get(self) -> Tuple[str, bool]:
        """Range support, size and final URL from a one-byte GET, for servers whose signed links refuse HEAD."""
        response = None
        try:
            response = requests.get(self.initial_url, stream=True, allow_redirects=True, timeout=self.HEAD_REQUEST_TIMEOUT,
                                    headers=self._get_request_headers(self.initial_url, add_range='bytes=0-0'))
            response.raise_for_status()
            self.url = response.url
            # "bytes 0-0/12345": only a 206 with a total proves ranges work and gives the exact size.
            total = (response.headers.get('Content-Range') or '').rpartition('/')[2]
            if response.status_code == 206 and total.isdigit():
                self.total_size = int(total)
                self._size_exact = True
                print(f"[Downloader {self.download_id}] GET probe OK - Final URL: {self.url}, Range Support: True, Size: {self.total_size}")
                return self.url, True
            print(f"[Downloader {self.download_id}] GET probe: no range support. Proceeding with Single connection.")
            return self.url, False
        except requests.exceptions.RequestException as e:
            print(f"[Downloader {self.download_id}] Warning: GET probe failed ({_http_error_detail(e)}). Proceeding with Single connection.")
            return self.initial_url, False
        finally:
            if response is not None:
                response.close()

    def _update_progress(self, chunk_len: int):
        """Thread-safe update of download progress and speed calculation."""
        with self.lock:
            self.downloaded += chunk_len
            current_time = time.monotonic()
            time_diff = current_time - self._last_update_time

            # Update speed and notify manager periodically
            if time_diff >= self.STATUS_UPDATE_INTERVAL or self.downloaded == self.total_size:
                progress = min((self.downloaded / self.total_size) * 100, 100.0) if self.total_size > 0 else 0

                # Calculate speed
                if time_diff > 0:
                    bytes_diff = self.downloaded - self._last_downloaded_bytes
                    self._speed = bytes_diff / time_diff

                self._last_update_time = current_time
                self._last_downloaded_bytes = self.downloaded

                if self.manager and self.download_id:
                    self.manager._update_download_status(
                        self.download_id,
                        progress=progress,
                        speed=self._speed,
                        status="downloading"
                    )

    def _rewind_progress(self, byte_count: int):
        """Un-count bytes from an attempt that is about to be retried.

        A retried segment rewrites its part file from scratch, so leaving the
        failed attempt's bytes in self.downloaded would inflate the total and
        make the final size check reject an otherwise perfect download.
        """
        if byte_count <= 0:
            return
        with self.lock:
            self.downloaded = max(0, self.downloaded - byte_count)
            if self._last_downloaded_bytes > self.downloaded:
                self._last_downloaded_bytes = self.downloaded

    def _refresh_url(self, rejected_url: str) -> bool:
        """The redirect target (a signed CDN link) may expire during a long download: get a fresh one from the original
        URL. False when the rejected URL was already the original, i.e. there is nothing new to try."""
        with self._url_refresh_lock:
            if self.url != rejected_url:
                return True  # another segment already refreshed it
            if rejected_url == self.initial_url:
                return False
            self._get_range_support_and_url()
            return self.url != rejected_url

    def download_segment(self, segment_index: int, start_byte: int, end_byte: int):
        """Downloads a specific segment of the file."""
        part_file_path = self.temp_dir / f"part_{segment_index}"
        retries = 3
        
        for current_try in range(retries):
            segment_url = self.url
            request_headers = self._get_request_headers(segment_url, add_range=f'bytes={start_byte}-{end_byte}')
            if self.is_cancelled:
                print(f"[Downloader {self.download_id}] Segment {segment_index} cancelled before request (Try {current_try+1}).")
                # Ensure error is set if not already
                if not self.error: self.error = "Cancelled during segment download"
                return 
                
            response = None
            bytes_written_this_segment = 0
            try:
                response = requests.get(segment_url, headers=request_headers, stream=True, timeout=self.DOWNLOAD_TIMEOUT)
                response.raise_for_status()
                if response.status_code != 206:
                    # The server ignored Range and is sending the whole file: every segment would download all of it.
                    self.abort(f"Segment {segment_index} failed: the server ignored the Range request (HTTP {response.status_code}). Try 1 connection.")
                    return

                with open(part_file_path, 'wb') as f:
                    for chunk in response.iter_content(self.chunk_size):
                        if self.is_cancelled:
                            print(f"[Downloader {self.download_id}] Segment {segment_index} cancelled mid-stream.")
                            # Ensure error is set if not already
                            if not self.error: self.error = "Cancelled during segment download"
                            if response:
                                response.close()
                            return

                        if chunk:
                            bytes_written = f.write(chunk)
                            bytes_written_this_segment += bytes_written
                            self._update_progress(bytes_written)

                # Verify segment size
                expected_size = (end_byte - start_byte) + 1
                if bytes_written_this_segment != expected_size:
                    if response:
                        response.close()
                    raise ValueError(f"Size mismatch. Expected {expected_size}, got {bytes_written_this_segment}")

                return  # Success

            
            except (requests.exceptions.RequestException, ValueError) as e:
                # This attempt's bytes are discarded when the part file is rewritten.
                self._rewind_progress(bytes_written_this_segment)

                # Handle HTTP status codes
                error_msg_detail = _http_error_detail(e)
                status_code = getattr(getattr(e, 'response', None), 'status_code', None)
                # Retrying cannot change these: the account is refused or the range is wrong.
                if status_code in (401, 403) and self._refresh_url(segment_url):
                    print(f"[Downloader {self.download_id}] Segment {segment_index}: download link was refused, using a fresh one.")
                    continue
                if status_code in (401, 403, 416):
                    self.abort(f"Segment {segment_index} failed: {error_msg_detail}")
                    return

                print(f"[Downloader {self.download_id}] Warning: Segment {segment_index} failed (Try {current_try+1}/{retries}): {error_msg_detail}")

                if current_try >= retries - 1:  # Last attempt failed
                    self.abort(f"Segment {segment_index} failed after {retries} attempts: {error_msg_detail}")
                    return

                # Exponential backoff before retry
                time.sleep(min(2 ** current_try, 10))

            except Exception as e:
                self._rewind_progress(bytes_written_this_segment)
                self.abort(f"Segment {segment_index} critical error: {e}")
                print(f"[Downloader {self.download_id}] Error: {self.error}")
                return
                
            finally:
                if response:
                    response.close()

    def merge_parts(self) -> bool:
        """Merges all downloaded part files into the final output file."""
        print(f"[Downloader {self.download_id}] Merging {len(self.part_files)} parts for {self.output_path.name}...")
        
        # Check if we have parts to merge
        if not self.part_files:
            if self.is_cancelled:
                self.error = self.error or "Cancelled before any parts downloaded."
            elif not self.error:
                self.error = "No part files were created to merge."
            print(f"[Downloader {self.download_id}] Error during merge: {self.error}")
            return False
            
        try:
            # Sort part files numerically
            sorted_part_files = sorted(self.part_files, key=lambda p: int(p.name.split('_')[-1]))

            with open(self.write_path, 'wb') as outfile:
                for part_file in sorted_part_files:
                    # Check if part exists
                    if not part_file.exists():
                        if self.is_cancelled:
                            self.error = self.error or "Cancelled during download, a part file is missing."
                        elif not self.error:
                            self.error = f"Merge failed, required part file is missing: {part_file}."
                        print(f"[Downloader {self.download_id}] Warning: Aborting merge. Missing part: {part_file.name}.")
                        return False

                    # Copy part data to output file
                    try:
                        with open(part_file, 'rb') as infile:
                            shutil.copyfileobj(infile, outfile, length=1024*1024*2)  # 2MB buffer
                    except Exception as copy_e:
                        self.error = f"Error copying data from part {part_file.name} during merge: {copy_e}"
                        print(f"[Downloader {self.download_id}] Error: {self.error}")
                        return False

            print(f"[Downloader {self.download_id}] Merging complete.")
            
            # Verify final file size
            final_size = self.write_path.stat().st_size
            if self.total_size > 0 and abs(final_size - self.total_size) > 1:
                self.error = f"Merged size ({final_size}) differs significantly from expected ({self.total_size}). File may be corrupt."
                print(f"[Downloader {self.download_id}] Error: {self.error}")
                return False
            elif self.total_size > 0 and final_size != self.total_size:
                print(f"[Downloader {self.download_id}] Warning: Final merged size ({final_size}) differs slightly from expected ({self.total_size}).")

            return True

        except Exception as e:
            self.error = f"Failed to merge parts: {e}"
            print(f"[Downloader {self.download_id}] Error: {self.error}")
            return False

    def fallback_download(self) -> bool:
        """Fallback to standard single-connection download."""
        self.connection_type = "Single"
        if self.manager and self.download_id:
            self.manager._update_download_status(self.download_id, connection_type=self.connection_type, status="downloading")

        print(f"[Downloader {self.download_id}] Using standard single-connection download for {self.output_path.name}...")

        self._start_time = self._start_time or time.monotonic()
        self._last_update_time = self._start_time
        self._last_downloaded_bytes = 0
        self.output_path.parent.mkdir(parents=True, exist_ok=True)

        retries = 3
        for current_try in range(retries):
            if self.is_cancelled:
                return False
            # write_path is named after this download, so bytes already in it are ours to continue from.
            offset = self.write_path.stat().st_size if self.write_path.exists() else 0
            with self.lock:
                self.downloaded = self._last_downloaded_bytes = offset
            if offset and self._size_exact and offset == self.total_size:
                return True
            request_url = self.url
            response = None
            try:
                request_headers = self._get_request_headers(request_url, add_range=f'bytes={offset}-' if offset else None)
                response = requests.get(request_url, stream=True, timeout=self.DOWNLOAD_TIMEOUT,
                                        allow_redirects=True, headers=request_headers)
                response.raise_for_status()

                if response.url != self.url:
                    print(f"[Downloader {self.download_id}] URL redirected during GET to: {response.url}")
                    self.url = response.url

                # A 200 (or a range starting elsewhere) is the whole file again: start over.
                resumed = response.status_code == 206 and response.headers.get('Content-Range', '').startswith(f'bytes {offset}-')
                if offset and not resumed:
                    if response.status_code == 206:
                        raise ValueError("The server answered with the wrong byte range.")
                    with self.lock:
                        self.downloaded = self._last_downloaded_bytes = offset = 0

                get_size = int(response.headers.get('Content-Length') or 0)
                if get_size > 0:
                    get_size += offset
                if get_size > 0 and not response.headers.get('Content-Encoding'):
                    self._size_exact = True
                    if get_size != self.total_size:
                        self.total_size = get_size
                        print(f"[Downloader {self.download_id}] Obtained file size via fallback GET: {self.total_size}")
                elif self.total_size <= 0:
                    print(f"[Downloader {self.download_id}] Warning: File size unknown. Progress may be inaccurate.")

                with open(self.write_path, 'ab' if offset else 'wb') as f:
                    for chunk in response.iter_content(self.chunk_size):
                        if self.is_cancelled:
                            print(f"[Downloader {self.download_id}] Fallback download cancelled.")
                            return False
                        if chunk:
                            self._update_progress(f.write(chunk))

                # The connection closed early; keeping this file would leave a corrupt model.
                if self._size_exact and self.downloaded != self.total_size:
                    raise ValueError(f"Size mismatch. Expected {self.total_size} bytes, got {self.downloaded}.")

                print(f"[Downloader {self.download_id}] Fallback download completed.")
                return not self.error

            except (requests.exceptions.RequestException, ValueError) as e:
                if self.is_cancelled:
                    return False
                error_msg_detail = _http_error_detail(e)
                status_code = getattr(getattr(e, 'response', None), 'status_code', None)
                if status_code in (401, 403) and self._refresh_url(request_url):
                    print(f"[Downloader {self.download_id}] Download link was refused, using a fresh one.")
                    continue
                # Other 4xx answers will not change on a retry.
                permanent = status_code is not None and status_code < 500 and status_code != 429
                if permanent or current_try == retries - 1:
                    if not self.error:
                        self.error = f"Fallback download failed: {error_msg_detail}"
                    print(f"[Downloader {self.download_id}] Error during fallback download: {self.error}")
                    return False
                print(f"[Downloader {self.download_id}] Warning: Fallback download failed (Try {current_try+1}/{retries}): {error_msg_detail}. Retrying.")
                time.sleep(2 * (current_try + 1))

            except Exception as e:
                if not self.error:
                    self.error = f"Fallback download failed: {e}"
                print(f"[Downloader {self.download_id}] Error during fallback download: {self.error}")
                return False

            finally:
                if response:
                    response.close()
        return False

    def download(self) -> bool:
        """Main download method that chooses between multi-connection or fallback approach."""
        self._start_time = time.monotonic()
        self._last_update_time = self._start_time
        self.downloaded = 0
        self.error = None
        self.threads = []
        self.part_files = []
        success = False
        keep_part = False

        # Clean up any existing temp directory
        if self.temp_dir.exists():
            print(f"[Downloader {self.download_id}] Warning: Removing leftover temp directory: {self.temp_dir}")
            self._cleanup_temp(keep_part=True)

        # Check range support and get final URL
        final_url, supports_ranges = self._get_range_support_and_url()
        
        # Decide on download strategy
        use_multi_connection = False
        # Ranges are cut from total_size, so it must be the server's exact byte count.
        if supports_ranges and self.num_connections > 1 and self._size_exact:
            if self.total_size > self.MIN_SIZE_FOR_MULTI_MB * 1024 * 1024:
                use_multi_connection = True
            else:
                print(f"[Downloader {self.download_id}] File size ({self.total_size / (1024*1024):.2f} MB) below threshold for multi-connection.")
        
        expected_final_size = self.total_size

        try:
            if use_multi_connection:
                # Multi-connection download approach
                success = self._do_multi_connection_download()
            else:
                # Single connection fallback
                reason = "Range requests not supported" if not supports_ranges else \
                         "Single connection requested" if self.num_connections <= 1 else \
                         "File size unknown or too small"
                print(f"[Downloader {self.download_id}] ({reason}). Using fallback single-connection download.")
                success = self.fallback_download()
                expected_final_size = self.total_size
                
                if not success and not self.error:
                    self.error = "Single connection download failed."

            # Cancelled, paused or failed after the last byte: the file was never put in place.
            success = success and not self.is_cancelled and not self.error
            if success:
                for attempt in range(5):
                    try:
                        os.replace(self.write_path, self.output_path)
                        break
                    except PermissionError:
                        # Windows refuses while the old file is open, e.g. a model ComfyUI has loaded.
                        if attempt == 4:
                            success = False
                            # Out of the .part name, so the startup cleanup of unfinished downloads never takes it.
                            kept = self.output_path.with_name(self.output_path.name + ".new")
                            try:
                                os.replace(self.write_path, kept)
                            except OSError:
                                kept = self.write_path
                                keep_part = True
                            self.error = (f"{self.output_path.name} is in use, so it was not replaced. "
                                          f"The finished download was kept as {kept.name}; put it in place once the model is unloaded.")
                        else:
                            time.sleep(1)

        except KeyboardInterrupt:
            print(f"[Downloader {self.download_id}] Interrupted! Signalling cancellation.")
            self.cancel()
            if not self.error: 
                self.error = "Download interrupted by user."
            success = False
            
        except Exception as e:
            import traceback
            print(f"--- Critical Error in Download {self.download_id} ('{self.output_path.name}') ---")
            traceback.print_exc()
            print("--- End Error ---")
            
            success = False
            self.abort(f"Unexpected download error: {str(e)}")

        finally:
            # Cleanup and final status update
            self._cleanup_temp(keep_part=keep_part or (self.paused and not success))
            if self.paused:
                self.error = None

            if self.manager and self.download_id:
                final_status = "completed" if success else "paused" if self.paused else ("cancelled" if self.cancelled_by_user else "failed")
                final_progress = 100.0 if success else ((self.downloaded / self.total_size * 100) if self.total_size > 0 else 0)
                
                self.manager._update_download_status(
                    self.download_id,
                    status=final_status,
                    progress=min(100.0, final_progress),
                    speed=0,
                    error=self.error,
                    connection_type=self.connection_type
                )

        return success

    def _do_multi_connection_download(self) -> bool:
        """Handle multi-connection download process."""
        self.connection_type = f"Multi ({self.num_connections})"
        if self.manager and self.download_id:
            self.manager._update_download_status(self.download_id, connection_type=self.connection_type, status="downloading")

        print(f"[Downloader {self.download_id}] Starting multi-connection download for {self.output_path.name} "
              f"({self.total_size / (1024 * 1024):.2f} MB) using {self.num_connections} connections.")

        # Create temp directory
        try:
            if self.temp_dir.exists(): 
                shutil.rmtree(self.temp_dir)
            self.temp_dir.mkdir(parents=True)
        except Exception as e:
            self.error = f"Failed to create temp directory: {e}"
            print(f"[Downloader {self.download_id}] Error: {self.error}")
            return False

        # Calculate segments
        segment_size = self.total_size // self.num_connections
        
        # Handle small files with many connections
        if segment_size == 0 and self.total_size > 0:
            segment_size = self.total_size // min(self.num_connections, self.total_size) if self.total_size >= self.num_connections else self.total_size
            if segment_size == 0:
                segment_size = self.total_size
                self.num_connections = 1
                print(f"[Downloader {self.download_id}] Warning: Forcing single connection for very small file.")
                return self.fallback_download()

        # Create segments
        segments = []
        current_byte = 0
        for i in range(self.num_connections):
            if current_byte >= self.total_size: 
                break
                
            start_byte = current_byte
            end_byte = min(current_byte + segment_size - 1, self.total_size - 1)
            
            # Ensure last segment goes to the end
            if i == self.num_connections - 1:
                end_byte = self.total_size - 1

            # Ensure segment is valid
            if start_byte <= end_byte < self.total_size:
                segments.append((i, start_byte, end_byte))
                self.part_files.append(self.temp_dir / f"part_{i}")
            else:
                print(f"[Downloader {self.download_id}] Warning: Skipping invalid segment {i}, start={start_byte}, end={end_byte}")
            
            current_byte = end_byte + 1

        if not segments:
            self.error = f"No valid download segments calculated (Total Size: {self.total_size})."
            print(f"[Downloader {self.download_id}] Error: {self.error}")
            return False

        # Start download threads
        for index, start, end in segments:
            if self.is_cancelled: 
                break
            thread = threading.Thread(target=self.download_segment, args=(index, start, end), daemon=True)
            self.threads.append(thread)
            thread.start()

        # Wait for threads to complete.
        #
        # This used to bail out of the wait the instant is_cancelled went true,
        # leaving the remaining workers running. download() then deleted temp_dir
        # in its finally block while those threads were still writing part files
        # into it — on Windows rmtree fails outright against a file another
        # thread holds open, stranding a ".<name>.parts_<id>" directory in the
        # user's model folder. So we always join, just with a bound: workers
        # check is_cancelled between chunks and exit promptly, but one blocked in
        # a socket read cannot react until its own request times out. The bound
        # only starts once cancelled; a healthy download is waited on until done.
        deadline = None
        for t in self.threads:
            while t.is_alive():
                if deadline is None and self.is_cancelled:
                    deadline = time.monotonic() + self.THREAD_JOIN_TIMEOUT
                if deadline is not None:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    t.join(timeout=min(0.5, remaining))
                else:
                    t.join(timeout=0.5)

        stragglers = [t for t in self.threads if t.is_alive()]
        if stragglers:
            print(f"[Downloader {self.download_id}] Warning: {len(stragglers)} segment thread(s) still running after "
                  f"{self.THREAD_JOIN_TIMEOUT}s; temporary files may be left behind.")

        # Handle download completion
        if self.is_cancelled:
            reason = "cancelled" if self.cancelled_by_user else f"aborted: {self.error}"
            print(f"[Downloader {self.download_id}] Download stopped ({reason}).")
            self.error = self.error or "Download cancelled."
            return False
        elif self.error:
            print(f"[Downloader {self.download_id}] Download stopped (error): {self.error}")
            return False
        elif self.total_size > 0 and self.downloaded != self.total_size:
            self.error = f"Multi-download size mismatch. Expected {self.total_size}, got {self.downloaded}."
            print(f"[Downloader {self.download_id}] Error: {self.error}")
            return False

        # Merge parts
        return self.merge_parts()