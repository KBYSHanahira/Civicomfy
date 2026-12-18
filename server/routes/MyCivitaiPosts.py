# ================================================
# File: server/routes/MyCivitaiPosts.py
# ================================================
import asyncio
import requests
from aiohttp import web
import server

from ...api.civitai import CivitaiAPI
from ..utils import get_request_json, one_line
from .UploadToCivitai import _mcp_call

_version_names = {}  # model version id -> (model name, version name, model type); a few bytes each

prompt_server = server.PromptServer.instance


def _load(api_key, cursor):
    """The signed-in user's profile (first page only) and one page of their public images, newest first."""
    api = CivitaiAPI(api_key)
    profile = None
    if not cursor:
        profile = _mcp_call(api_key, "whoami", {})
        creators = api._request("GET", "creators", params={"query": profile.get("username"), "limit": 5})
        match = next((c for c in (creators or {}).get("items", []) if str(c.get("username", "")).lower() == str(profile.get("username", "")).lower()), None)
        profile = {**profile, "avatar": match.get("image") if match else None, "model_count": match.get("modelCount", 0) if match else 0}

    params = {"userId": profile["id"] if profile else None, "sort": "Newest", "limit": 100, "nsfw": "X"}
    if cursor:
        params["userId"], params["cursor"] = cursor["user_id"], cursor["cursor"]
    result = api._request("GET", "images", params=params)
    if not isinstance(result, dict) or "error" in result:
        raise RuntimeError(one_line((result or {}).get("error", "empty response")))
    next_cursor = (result.get("metadata") or {}).get("nextCursor")
    return {
        "profile": profile,
        "images": [{"id": i["id"], "post_id": i.get("postId"), "url": i["url"], "type": i.get("type"), "created": i.get("createdAt"), "stats": i.get("stats") or {}} for i in result.get("items", [])],
        "next_cursor": {"user_id": params["userId"], "cursor": next_cursor} if next_cursor else None,
    }


@prompt_server.routes.post("/civitai/my_posts")
async def route_my_posts(request):
    """Profile and public posts of the account that owns the API key. Drafts are not in Civitai's public API."""
    try:
        data = await get_request_json(request)
    except web.HTTPBadRequest as e:
        return web.json_response({"error": e.reason}, status=e.status)
    api_key = data.get("api_key")
    if not isinstance(api_key, str) or not api_key.strip():
        return web.json_response({"error": "A Civitai API key is required (Settings)."}, status=400)
    cursor = data.get("cursor")
    if cursor is not None and not (isinstance(cursor, dict) and cursor.get("user_id") and cursor.get("cursor")):
        return web.json_response({"error": "Invalid cursor"}, status=400)
    try:
        return web.json_response(await asyncio.to_thread(_load, api_key.strip(), cursor))
    except (RuntimeError, requests.RequestException, KeyError, ValueError, AttributeError) as e:
        return web.json_response({"error": one_line(e)}, status=502)


def _version_label(api, version_id):
    if version_id not in _version_names:
        result = api._request("GET", f"model-versions/{version_id}")
        if not isinstance(result, dict) or "error" in result:
            return None
        model = result.get("model") or {}
        _version_names[version_id] = (model.get("name"), result.get("name"), model.get("type"))
    return _version_names[version_id]


def _image_info(api, image):
    meta = image.get("meta") or {}
    resources = []
    for res in meta.get("civitaiResources") or []:
        label = _version_label(api, res["modelVersionId"]) if res.get("modelVersionId") else None
        version = (label[1] if label else None) or f"version {res.get('modelVersionId')}"
        weight = res.get("weight")
        resources.append({
            "kind": str((label[2] if label else None) or res.get("type") or "").upper(),
            "name": (label[0] if label else None) or f"Model version {res.get('modelVersionId')}",
            "version": f"{version} \u00b7 {weight}" if weight not in (None, 1) else version,
        })
    for res in meta.get("resources") or []:
        if res.get("name"):
            resources.append({"kind": str(res.get("type") or "").upper(), "name": res["name"], "version": str(res["weight"]) if res.get("weight") is not None else ""})
    return {
        "id": image["id"], "url": image["url"], "type": image.get("type"), "width": image.get("width"), "height": image.get("height"),
        "prompt": meta.get("prompt"), "negative": meta.get("negativePrompt"), "resources": resources,
        "params": {"Guidance": meta.get("cfgScale"), "Steps": meta.get("steps"), "Sampler": meta.get("sampler"), "Scheduler": meta.get("scheduler"), "Seed": meta.get("seed"), "Clip skip": meta.get("clipSkip")},
    }


def _load_post(api_key, post_id):
    api = CivitaiAPI(api_key)
    result = api._request("GET", "images", params={"postId": post_id, "withMeta": "true", "nsfw": "X", "sort": "Oldest", "limit": 100})
    if not isinstance(result, dict) or "error" in result:
        raise RuntimeError(one_line((result or {}).get("error", "empty response")))
    return [_image_info(api, image) for image in result.get("items", [])]


@prompt_server.routes.post("/civitai/post_images")
async def route_post_images(request):
    """Every image of one public post with its generation details, so the viewer can show them in the app."""
    try:
        data = await get_request_json(request)
    except web.HTTPBadRequest as e:
        return web.json_response({"error": e.reason}, status=e.status)
    api_key = data.get("api_key")
    try:
        post_id = int(data.get("post_id"))
    except (TypeError, ValueError):
        return web.json_response({"error": "Invalid post_id"}, status=400)
    if not isinstance(api_key, str) or not api_key.strip():
        return web.json_response({"error": "A Civitai API key is required (Settings)."}, status=400)
    try:
        return web.json_response({"images": await asyncio.to_thread(_load_post, api_key.strip(), post_id)})
    except (RuntimeError, requests.RequestException, KeyError, ValueError, AttributeError) as e:
        return web.json_response({"error": one_line(e)}, status=502)
