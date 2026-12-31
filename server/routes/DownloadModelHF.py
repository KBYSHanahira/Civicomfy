# ================================================
# File: server/routes/DownloadModelHF.py
# ================================================
import asyncio
import os
import re
import json
import traceback
from aiohttp import web

import server  # ComfyUI server instance
from ..utils import get_request_json, int_field, one_line
from ...downloader.manager import manager as download_manager
from ...api.huggingface import HuggingFaceAPI
from ...utils.helpers import EXECUTABLE_EXTENSIONS, custom_model_filename, get_model_dir, sanitize_filename
from ...config import METADATA_SUFFIX, PREVIEW_SUFFIX

prompt_server = server.PromptServer.instance


@prompt_server.routes.post("/civitai/download_hf")
async def route_download_model_hf(request):
    """API Endpoint to initiate a HuggingFace model download."""
    try:
        data = await get_request_json(request)

        hf_url = str(data.get("hf_url") or "").strip()
        model_type_value = str(data.get("model_type") or "checkpoint")
        explicit_save_root = str(data.get("save_root") or "").strip()
        custom_filename_input = str(data.get("custom_filename") or "").strip()
        selected_subdir = str(data.get("subdir") or "").strip()
        num_connections = int_field(data, "num_connections", 1, 1, 16)
        force_redownload = bool(data.get("force_redownload", False))
        deep_subfolder_check = bool(data.get("deep_subfolder_check", False))
        hf_token = str(data.get("hf_token") or "").strip()

        if not hf_url:
            raise web.HTTPBadRequest(reason="Missing 'hf_url'")

        # --- Parse the HuggingFace URL ---
        api = HuggingFaceAPI(hf_token or None)
        parsed = api.parse_hf_url(hf_url)
        if not parsed.get("valid"):
            raise web.HTTPBadRequest(reason=one_line(parsed.get("error", "Invalid HuggingFace URL")))

        repo_id: str = parsed["repo_id"]
        filename: str = parsed["filename"]
        download_url: str = parsed["download_url"]
        filepath: str = parsed["filepath"]
        revision: str = parsed["revision"]

        print(f"[Server Download HF] repo={repo_id}, revision={revision}, file={filepath}")

        # --- Verify the file is accessible and get its size ---
        file_info = await asyncio.to_thread(api.get_file_info, download_url)
        if not file_info.get("success"):
            raise web.HTTPBadRequest(reason=one_line(file_info.get("error", "Could not access HuggingFace file")))

        known_size: int | None = file_info.get("size")

        # --- Determine final filename ---
        if custom_filename_input:
            final_filename = custom_model_filename(custom_filename_input, filename)
        else:
            final_filename = sanitize_filename(filename)
        if os.path.splitext(final_filename)[1].lower() in EXECUTABLE_EXTENSIONS:
            raise web.HTTPBadRequest(reason="Filename can't use an executable file extension.")

        # --- Resolve subdirectory ---
        sub_path = ""
        if selected_subdir:
            parts = [p for p in re.split(r"[\\/]+", selected_subdir) if p and p not in (".", "..")]
            if parts:
                sub_path = os.path.join(*[sanitize_filename(p) for p in parts])

        # --- Resolve base output directory ---
        if explicit_save_root:
            try:
                from ..routes.GetModelDirs import _get_all_roots_for_type
                known_roots = _get_all_roots_for_type(model_type_value)
                if os.path.abspath(explicit_save_root) in [os.path.abspath(p) for p in known_roots]:
                    base_output_dir = explicit_save_root
                else:
                    print(f"[Server Download HF] Warning: save_root not in known roots – using default.")
                    base_output_dir = get_model_dir(model_type_value)
            except Exception as exc:
                print(f"[Server Download HF] Warning: Could not validate save_root: {exc}")
                base_output_dir = get_model_dir(model_type_value)
        else:
            base_output_dir = get_model_dir(model_type_value)

        output_dir = os.path.join(base_output_dir, sub_path) if sub_path else base_output_dir
        try:
            os.makedirs(output_dir, exist_ok=True)
        except OSError as exc:
            raise web.HTTPInternalServerError(reason=one_line(f"Could not create output directory: {exc}"))

        output_path = os.path.join(output_dir, final_filename)

        # --- Check for an existing file ---
        if not force_redownload and os.path.exists(output_path):
            existing_size = os.path.getsize(output_path)
            if known_size and existing_size == known_size:
                return web.json_response({
                    "status": "exists",
                    "message": f"File already exists: {final_filename}",
                    "details": {"filename": final_filename, "output_path": output_path},
                })
            elif known_size:
                return web.json_response({
                    "status": "exists_size_mismatch",
                    "message": (
                        f"File exists but size differs "
                        f"({existing_size} vs {known_size} bytes). "
                        "Use Force Re-download to replace it."
                    ),
                    "details": {"filename": final_filename, "output_path": output_path},
                })
            else:  # remote size unknown: don't overwrite a file we can't compare
                return web.json_response({
                    "status": "exists",
                    "message": f"File already exists: {final_filename}",
                    "details": {"filename": final_filename, "output_path": output_path},
                })

        # --- Scan other subfolders of base_output_dir for the same filename ---
        # Only runs when the user has enabled the "deep subfolder check" setting.
        if deep_subfolder_check and not force_redownload and not os.path.exists(output_path):
            existing_in_subfolder = None
            def _scan_subfolders():
                visited_real = set()
                for root, dirs, fnames in os.walk(base_output_dir, followlinks=True):
                    real = os.path.realpath(root)
                    if real in visited_real:
                        dirs[:] = []
                        continue
                    visited_real.add(real)
                    if os.path.abspath(root) == os.path.abspath(output_dir):
                        continue
                    if final_filename in fnames:
                        return os.path.join(root, final_filename)
                return None
            try:
                existing_in_subfolder = await asyncio.to_thread(_scan_subfolders)
            except Exception as scan_e:
                print(f"[Server Download HF] Warning: Failed scanning subfolders: {scan_e}")

            if existing_in_subfolder:
                try:
                    existing_size = os.path.getsize(existing_in_subfolder)
                except OSError:
                    existing_size = 0
                rel_path = os.path.relpath(existing_in_subfolder, base_output_dir)
                size_matches = known_size and existing_size == known_size
                if size_matches or not known_size:
                    return web.json_response({
                        "status": "exists_in_subfolder",
                        "message": f"File already exists in another subfolder: '{rel_path}'. Use 'Force Re-download' to download anyway.",
                        "details": {"filename": final_filename, "output_path": existing_in_subfolder, "existing_subdir": os.path.dirname(rel_path)},
                    })
                else:
                    return web.json_response({
                        "status": "exists_in_subfolder_size_mismatch",
                        "message": (
                            f"File with same name found in subfolder '{rel_path}' but size differs "
                            f"({existing_size} vs {known_size} bytes). Use 'Force Re-download' to download anyway."
                        ),
                        "details": {"filename": final_filename, "output_path": existing_in_subfolder, "existing_subdir": os.path.dirname(rel_path)},
                    })

        # --- Build the download info dict ---
        # Keep the same shape as Civitai downloads for manager compatibility.
        download_info = {
            "url": download_url,
            "output_path": output_path,
            "filename": final_filename,
            "num_connections": num_connections,
            # ChunkDownloader uses api_key as the Bearer token header value.
            # For HuggingFace we pass the HF token via the same field.
            "api_key": hf_token or None,
            "known_size": known_size,
            "model_type": model_type_value,
            "model_url_or_id": hf_url,
            "model_version_id": None,
            "custom_filename": custom_filename_input,
            "force_redownload": force_redownload,
            # HuggingFace-specific metadata
            "source": "huggingface",
            "hf_repo_id": repo_id,
            "hf_revision": revision,
            "hf_filepath": filepath,
            # Civitai-specific fields – empty but required by manager for retry compatibility
            "civitai_model_info": {},
            "civitai_version_info": {},
            "civitai_primary_file": {},
            "thumbnail": None,
        }

        if download_manager.is_pending(output_path):
            return web.json_response({
                "status": "exists",
                "message": f"'{final_filename}' is already in the download queue.",
                "filename": final_filename,
            })

        download_id = download_manager.add_to_queue(download_info)

        print(f"[Server Download HF] Queued: {final_filename} (ID: {download_id}, Size: {known_size})")

        return web.json_response({
            "status": "queued",
            "download_id": download_id,
            "message": f"Download queued: {final_filename}",
            "details": {
                "filename": final_filename,
                "repo_id": repo_id,
                "output_path": output_path,
                "known_size": known_size,
            },
        })

    except web.HTTPException as e:
        return web.json_response({"error": e.reason}, status=e.status)
    except Exception as exc:
        print(f"[Server Download HF] Unexpected error: {exc}\n{traceback.format_exc()}")
        return web.json_response({"error": one_line(exc)}, status=500)


@prompt_server.routes.post("/civitai/get_model_details_hf")
async def route_get_model_details_hf(request):
    """API Endpoint to fetch HuggingFace file metadata for the download preview."""
    try:
        data = await get_request_json(request)

        hf_url = str(data.get("hf_url") or "").strip()
        hf_token = str(data.get("hf_token") or "").strip()

        if not hf_url:
            raise web.HTTPBadRequest(reason="Missing 'hf_url'")

        api = HuggingFaceAPI(hf_token or None)
        parsed = api.parse_hf_url(hf_url)
        if not parsed.get("valid"):
            return web.json_response({"success": False, "error": parsed.get("error", "Invalid HuggingFace URL")})

        file_info = await asyncio.to_thread(api.get_file_info, parsed["download_url"])
        if not file_info.get("success"):
            return web.json_response({"success": False, "error": file_info.get("error", "Could not access file")})

        return web.json_response({
            "success": True,
            "repo_id": parsed["repo_id"],
            "revision": parsed["revision"],
            "filepath": parsed["filepath"],
            "filename": parsed["filename"],
            "download_url": parsed["download_url"],
            "size": file_info.get("size"),
        })

    except web.HTTPException as e:
        return web.json_response({"error": e.reason}, status=e.status)
    except Exception as exc:
        print(f"[Server GetDetails HF] Unexpected error: {exc}\n{traceback.format_exc()}")
        return web.json_response({"error": one_line(exc)}, status=500)
