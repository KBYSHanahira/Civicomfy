# ================================================
# File: server/routes/DeleteOutputImage.py
# ================================================
import os
from aiohttp import web
import server
import folder_paths

from .GetOutputImages import invalidate_scan_cache

prompt_server = server.PromptServer.instance

IMAGE_EXTENSIONS = {'.png', '.jpg', '.jpeg', '.webp', '.gif'}
VIDEO_EXTENSIONS = {'.mp4', '.webm', '.mov', '.m4v'}
# The gallery lists images and videos, so both must be deletable. Kept as an
# allow-list (rather than deleting whatever is named) so a crafted request still
# cannot remove arbitrary non-media files from the output tree.
DELETABLE_EXTENSIONS = IMAGE_EXTENSIONS | VIDEO_EXTENSIONS


def _get_output_dir():
    try:
        return folder_paths.get_output_directory()
    except Exception:
        base = getattr(folder_paths, 'base_path', os.getcwd())
        return os.path.join(base, 'output')


@prompt_server.routes.post("/civitai/delete_output_image")
async def route_delete_output_image(request):
    """Delete one or more output images by filename + subfolder."""
    try:
        data = await request.json()
        if not isinstance(data, dict):
            return web.json_response({"error": "Request body must be a JSON object"}, status=400)
        images = data.get("images", [])
        if not images or not isinstance(images, list):
            return web.json_response({"error": "Missing 'images' list"}, status=400)
        if not all(isinstance(item, dict) for item in images):
            return web.json_response({"error": "Each image must be an object"}, status=400)

        output_dir = os.path.realpath(_get_output_dir())

        deleted = 0
        errors = []

        for item in images:
            filename = str(item.get("filename") or "").strip()
            subfolder = str(item.get("subfolder") or "").strip()

            if not filename:
                continue

            rel = os.path.join(subfolder, filename) if subfolder else filename
            target = os.path.realpath(os.path.join(output_dir, rel))

            # Security: path must stay inside output_dir
            if not target.startswith(output_dir + os.sep) and target != output_dir:
                errors.append(f"Invalid path: {filename}")
                continue

            ext = os.path.splitext(target)[1].lower()
            if ext not in DELETABLE_EXTENSIONS:
                errors.append(f"Refused to delete unsupported file type: {filename}")
                continue

            if not os.path.isfile(target):
                errors.append(f"File not found: {filename}")
                continue

            try:
                os.remove(target)
                deleted += 1
            except OSError as e:
                errors.append(f"Failed to delete {filename}: {e}")

        # The listing cache would otherwise keep serving the deleted entries for
        # up to its TTL, so the grid would reload showing images that are gone.
        if deleted:
            invalidate_scan_cache()

        return web.json_response({
            "success": True,
            "deleted": deleted,
            "errors": errors,
        })

    except ValueError:
        return web.json_response({"error": "Invalid JSON format"}, status=400)
    except Exception as e:
        print(f"[Civicomfy] Error deleting output image(s): {e}")
        return web.json_response({"error": str(e)}, status=500)
