# ================================================
# File: server/routes/ModelRequirements.py
# ================================================
import asyncio
import json
import os
from aiohttp import web
import server
import folder_paths

from ...api.huggingface import HuggingFaceAPI
from ...config import PLUGIN_ROOT
from ..utils import get_request_json

prompt_server = server.PromptServer.instance

with open(os.path.join(PLUGIN_ROOT, "model_requirements.json"), encoding="utf-8") as f:
    REQUIREMENTS = json.load(f)


def _installed(item):
    return any(folder_paths.get_full_path(item["directory"], name) for name in [item["file"], *item["also"]])


@prompt_server.routes.post("/civitai/model_requirements")
async def route_model_requirements(request):
    """Companion files (text encoder, VAE, ...) a checkpoint needs, whether each is installed, and the size of those that are not."""
    try:
        data = await get_request_json(request)
    except web.HTTPBadRequest as e:
        return web.json_response({"error": e.reason}, status=e.status)
    if data.get("model_type") != "Checkpoint":
        return web.json_response({"items": []})
    api = HuggingFaceAPI(str(data.get("hf_token") or "").strip() or None)

    items = [{**item, "installed": _installed(item), "size": None} for item in REQUIREMENTS.get(data.get("base_model"), [])]
    missing = [item for item in items if not item["installed"]]
    infos = await asyncio.gather(*(asyncio.to_thread(api.get_file_info, item["url"]) for item in missing))
    for item, info in zip(missing, infos):
        item["size"] = info.get("size") if info.get("success") else None
    return web.json_response({"items": items})
