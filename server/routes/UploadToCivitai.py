# ================================================
# File: server/routes/UploadToCivitai.py
# ================================================
import asyncio
import base64
import io
import json
import os
import requests
from aiohttp import web
import server
import folder_paths
from PIL import Image, PngImagePlugin

from ...config import METADATA_SUFFIX
from ..utils import get_request_json, one_line
from .GetOutputImages import _get_output_dir

prompt_server = server.PromptServer.instance

MCP_URL = "https://mcp.civitai.com/mcp"  # Civitai's platform MCP: upload_image + create_post take the user's API key (MediaWrite scope)
UPLOAD_EXTENSIONS = {'.png', '.jpg', '.jpeg', '.webp', '.gif'}
MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # Civitai's default upload_image size cap
# Workflow loader input -> folder_paths folder. Checkpoint-like loaders come first so they win over LoRAs.
LOADER_INPUTS = (("ckpt_name", "checkpoints", "CHECKPOINT"), ("unet_name", "diffusion_models", "CHECKPOINT"), ("lora_name", "loras", "LORA"))


def _resolve_image(item):
    """Absolute path of an output image, or None when it is not an uploadable file inside the output folder."""
    filename = str(item.get("filename") or "").strip()
    subfolder = str(item.get("subfolder") or "").strip()
    if not filename or os.path.splitext(filename)[1].lower() not in UPLOAD_EXTENSIONS:
        return None
    output_dir = os.path.realpath(_get_output_dir())
    target = os.path.realpath(os.path.join(output_dir, subfolder, filename))
    if not target.startswith(output_dir + os.sep) or not os.path.isfile(target):
        return None
    return target


def _sidecar(full_path):
    try:
        with open(os.path.splitext(full_path)[0] + METADATA_SUFFIX, 'r', encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _prompt_text(graph, link, depth=8):
    """The text behind a conditioning link, following it through nodes that only pass conditioning along."""
    node = graph.get(str(link[0])) if isinstance(link, list) and link else None
    inputs = node.get("inputs") if isinstance(node, dict) else None
    if not isinstance(inputs, dict) or depth == 0:
        return None
    if isinstance(inputs.get("text"), str):
        return inputs["text"]
    for key, value in inputs.items():
        if "conditioning" in key and isinstance(value, list):
            return _prompt_text(graph, value, depth - 1)
    return None


def _read_info(image_path):
    """What the image's embedded ComfyUI workflow says: prompts, sampler settings, loaded models and the Civitai model version to link."""
    info = {"model": None, "resources": [], "prompt": None, "negative": None, "params": {}}
    try:
        with Image.open(image_path) as img:
            graph = json.loads(img.info.get("prompt") or "")
    except (OSError, ValueError, TypeError):
        return info
    if not isinstance(graph, dict):
        return info
    nodes = [n["inputs"] for n in graph.values() if isinstance(n, dict) and isinstance(n.get("inputs"), dict)]

    for inputs in nodes:
        if "steps" in inputs and "sampler_name" in inputs:
            info["params"] = {
                "Guidance": inputs.get("cfg"), "Steps": inputs.get("steps"), "Sampler": inputs.get("sampler_name"),
                "Scheduler": inputs.get("scheduler"), "Seed": inputs.get("seed", inputs.get("noise_seed")),
            }
            info["prompt"] = _prompt_text(graph, inputs.get("positive"))
            info["negative"] = _prompt_text(graph, inputs.get("negative"))
            break

    for input_name, folder, kind in LOADER_INPUTS:
        for inputs in nodes:
            name = inputs.get(input_name)
            if not isinstance(name, str):
                continue
            full_path = folder_paths.get_full_path(folder, name)
            sidecar = _sidecar(full_path) if full_path else {}
            version_id = sidecar.get("VersionId")
            info["resources"].append({
                "kind": kind,
                "name": sidecar.get("ModelName") or name,
                "version": sidecar.get("VersionName"),
                "version_id": int(version_id) if str(version_id).isdigit() else None,
                "weight": inputs.get("strength_model") if kind == "LORA" else None,
            })
    linkable = next((r for r in info["resources"] if r["version_id"]), None)
    if linkable:
        info["model"] = {"version_id": linkable["version_id"], "name": f"{linkable['name']} / {linkable['version']}"}
    return info


def _mcp_call(api_key, tool, arguments):
    """One Civitai MCP tool call; returns its structuredContent or raises RuntimeError with Civitai's message."""
    response = requests.post(
        MCP_URL,
        headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json, text/event-stream"},
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}},
        timeout=120,
    )
    response.raise_for_status()
    body = response.json()
    if "error" in body:
        raise RuntimeError(one_line(body["error"].get("message", body["error"]) if isinstance(body["error"], dict) else body["error"]))
    result = body["result"]
    content = result.get("structuredContent") or {}
    if result.get("isError") or content.get("ok") is False:
        raise RuntimeError(one_line(content.get("error") or result))
    return content


def _find_uuid(content):
    uuid = content.get("uuid")
    if not uuid:
        raise RuntimeError(f"upload_image returned no uuid: {one_line(content)[:200]}")
    return uuid


def _civitai_png(path, info):
    """The PNG's bytes with an A1111-style `parameters` chunk added that lists every resource by Civitai version id.
    Civitai tags resources from that chunk; ComfyUI's own `prompt` chunk carries names but no ids, so LoRAs would go untagged."""
    with open(path, 'rb') as f:
        original = f.read()
    resources = [
        {"type": "checkpoint" if r["kind"] == "CHECKPOINT" else "lora", "modelVersionId": r["version_id"], **({"weight": r["weight"]} if r["weight"] is not None else {})}
        for r in info["resources"] if r["version_id"]
    ]
    if not resources or not path.lower().endswith('.png'):
        return original
    with Image.open(path) as img:
        params = info["params"]
        settings = {"Steps": params.get("Steps"), "Sampler": params.get("Sampler"), "CFG scale": params.get("Guidance"), "Seed": params.get("Seed"), "Size": f"{img.width}x{img.height}"}
        line = ", ".join(f"{k}: {v}" for k, v in settings.items() if v is not None)
        text = f"{info['prompt'] or ''}\nNegative prompt: {info['negative'] or ''}\n{line}, Civitai resources: {json.dumps(resources)}"
        chunks = PngImagePlugin.PngInfo()
        for key, value in img.info.items():
            if isinstance(value, str) and key != "parameters":
                chunks.add_text(key, value)
        chunks.add_text("parameters", text)
        out = io.BytesIO()
        img.save(out, format="PNG", pnginfo=chunks, icc_profile=img.info.get("icc_profile"))
    return out.getvalue() if len(out.getvalue()) <= MAX_UPLOAD_BYTES else original


def _upload_post(api_key, version_id, images, title, detail, publish):
    uuids = []
    for path, info in images:
        data = base64.b64encode(_civitai_png(path, info)).decode('ascii')
        uuids.append(_find_uuid(_mcp_call(api_key, "upload_image", {"data": data})))
    arguments = {"images": [{"uuid": u} for u in uuids], "publish": publish}
    if title:
        arguments["title"] = title
    if detail:
        arguments["detail"] = detail
    if version_id:
        arguments["modelVersionId"] = version_id
    return _mcp_call(api_key, "create_post", arguments)


def _inspect(item):
    """(absolute path, image info, reason it cannot be uploaded) for one requested image."""
    path = _resolve_image(item) if isinstance(item, dict) else None
    if not path:
        return None, None, "not an uploadable image"
    if os.path.getsize(path) > MAX_UPLOAD_BYTES:
        return None, None, "over 10 MB"
    return path, _read_info(path), None


def _inspect_all(items):
    return [_inspect(item) for item in items]


@prompt_server.routes.post("/civitai/upload_preview")
async def route_upload_preview(request):
    """The model each image would be linked to, in request order."""
    try:
        data = await get_request_json(request)
    except web.HTTPBadRequest as e:
        return web.json_response({"error": e.reason}, status=e.status)
    items = data.get("images")
    if not isinstance(items, list):
        return web.json_response({"error": "Missing 'images' list"}, status=400)
    inspected = await asyncio.to_thread(_inspect_all, items)
    return web.json_response({"images": [{**(info or {}), "skipped": reason} for _, info, reason in inspected]})


@prompt_server.routes.post("/civitai/upload_to_civitai")
async def route_upload_to_civitai(request):
    """Upload the images as one Civitai post in request order; a draft unless publish is true."""
    try:
        data = await get_request_json(request)
    except web.HTTPBadRequest as e:
        return web.json_response({"error": e.reason}, status=e.status)
    api_key = data.get("api_key")
    items = data.get("images")
    if not isinstance(api_key, str) or not api_key.strip():
        return web.json_response({"error": "A Civitai API key with the MediaWrite scope is required (Settings)."}, status=400)
    if not isinstance(items, list) or not items:
        return web.json_response({"error": "Missing 'images' list"}, status=400)

    title = str(data.get("title") or "").strip()[:255]
    detail = str(data.get("detail") or "").strip()[:2000]
    publish = data.get("publish") is True

    inspected = await asyncio.to_thread(_inspect_all, items)
    skipped = [f"{item.get('filename') if isinstance(item, dict) else item} ({reason})" for item, (_, _, reason) in zip(items, inspected) if reason]
    if skipped:
        return web.json_response({"error": f"Nothing was posted. Remove these images first: {', '.join(skipped)}"}, status=400)

    # One post keeps the user's order and cover. It is linked to a model only when every image used that model.
    images = [(path, info) for path, info, _ in inspected]
    version_ids = {info["model"]["version_id"] if info["model"] else None for _, info in images}
    model = images[0][1]["model"] if len(version_ids) == 1 else None

    posts, errors = [], []
    try:
        created = await asyncio.to_thread(_upload_post, api_key.strip(), model["version_id"] if model else None, images, title, detail, publish)
        posts.append({"model": model, "count": len(images), "result": created})
    except (RuntimeError, requests.RequestException, KeyError, ValueError, AttributeError) as e:
        errors.append(one_line(e))
    return web.json_response({"posts": posts, "errors": errors})
