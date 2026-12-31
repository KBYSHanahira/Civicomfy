# Routes behind the Explore tab (Civitai images, Hugging Face search, workflows)
# and the library check in My Models.
import asyncio
import io
import json
import os
import re
import urllib.parse
import zipfile

import requests
from aiohttp import web

import folder_paths
import server
from .GetLocalModels import _get_models_dir, _scan_models
from .ModelRequirements import REQUIREMENTS, _installed
from ..utils import get_civitai_model_and_version_details, get_request_json, one_line, upstream_error
from ...api.civitai import CivitaiAPI
from ...api.huggingface import HuggingFaceAPI

prompt_server = server.PromptServer.instance

MAX_DOWNLOAD_BYTES = 50 * 1024 * 1024
MAX_WORKFLOW_BYTES = 10 * 1024 * 1024
MAX_WORKFLOWS = 20
IMAGE_SORTS = {"Most Reactions", "Most Comments", "Newest"}
IMAGE_PERIODS = {"Day", "Week", "Month", "Year", "AllTime"}
HF_REPO = re.compile(r"[\w.-]+/[\w.-]+")


def _text(data, key):
    return str(data.get(key) or "").strip()


def _get_json(url, params=None, token=None):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        response = requests.get(url, params=params, headers=headers, timeout=30)
        response.raise_for_status()
        return response.json()
    except (requests.RequestException, ValueError) as e:
        raise web.HTTPBadGateway(reason=one_line(e))


@prompt_server.routes.post("/civitai/images")
async def route_images(request):
    data = await get_request_json(request)
    params = {
        "limit": 40,
        "withMeta": "true",
        "sort": data.get("sort") if data.get("sort") in IMAGE_SORTS else "Most Reactions",
        "period": data.get("period") if data.get("period") in IMAGE_PERIODS else "Week",
        "nsfw": "X" if data.get("nsfw") is True else "false",  # "true" leaves out the safe ones
    }
    if _text(data, "cursor"):
        params["cursor"] = _text(data, "cursor")
    result = await asyncio.to_thread(_get_json, f"{CivitaiAPI.BASE_URL}/images", params, _text(data, "api_key"))
    return web.json_response({"items": result.get("items") or [],
                              "cursor": (result.get("metadata") or {}).get("nextCursor")})


@prompt_server.routes.post("/civitai/hf_search")
async def route_hf_search(request):
    data = await get_request_json(request)
    token = _text(data, "hf_token")
    repo = _text(data, "repo")
    if not repo:
        params = {"search": _text(data, "query"), "sort": "downloads", "limit": 30}
        found = await asyncio.to_thread(_get_json, f"{HuggingFaceAPI.BASE_URL}/api/models", params, token)
        return web.json_response({"repos": [{"id": m.get("id"), "downloads": m.get("downloads"),
                                             "likes": m.get("likes"), "task": m.get("pipeline_tag")} for m in found]})
    if not HF_REPO.fullmatch(repo) or ".." in repo:
        raise web.HTTPBadRequest(reason="Invalid repository name")
    tree = await asyncio.to_thread(_get_json, f"{HuggingFaceAPI.BASE_URL}/api/models/{repo}/tree/main",
                                   {"recursive": "true"}, token)
    wanted = (".safetensors", ".ckpt", ".pt", ".pth", ".bin", ".gguf", ".sft", ".json")
    return web.json_response({"files": [
        {"path": f["path"], "size": f.get("size"),
         "url": f"{HuggingFaceAPI.BASE_URL}/{repo}/resolve/main/{urllib.parse.quote(f['path'])}"}
        for f in tree if f.get("type") == "file" and f["path"].lower().endswith(wanted)]})


def _download(url, token):
    """The file's bytes, refused once it passes the size cap."""
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        with requests.get(url, headers=headers, stream=True, timeout=60) as response:
            response.raise_for_status()
            body = bytearray()
            for chunk in response.iter_content(1 << 20):
                body += chunk
                if len(body) > MAX_DOWNLOAD_BYTES:
                    raise web.HTTPBadRequest(reason="The workflow file is larger than 50 MB")
    except requests.RequestException as e:
        raise web.HTTPBadGateway(reason=one_line(e))
    return bytes(body)


def _read_workflows(name, body):
    """Every ComfyUI graph in a .json file or a .zip of them, read in memory."""
    if zipfile.is_zipfile(io.BytesIO(body)):
        with zipfile.ZipFile(io.BytesIO(body)) as archive:
            entries = [(i.filename, archive.read(i)) for i in archive.infolist()
                       if i.filename.lower().endswith(".json") and i.file_size <= MAX_WORKFLOW_BYTES][:MAX_WORKFLOWS]
    else:
        entries = [(name, body)] if len(body) <= MAX_WORKFLOW_BYTES else []
    workflows = []
    for entry_name, raw in entries:
        try:
            graph = json.loads(raw.decode("utf-8-sig"))
        except (UnicodeDecodeError, ValueError):
            continue
        if isinstance(graph, dict) and (isinstance(graph.get("nodes"), list) or
                                        any(isinstance(n, dict) and "class_type" in n for n in graph.values())):
            workflows.append({"name": os.path.basename(entry_name), "workflow": graph})
    return workflows


@prompt_server.routes.post("/civitai/workflow_fetch")
async def route_workflow_fetch(request):
    data = await get_request_json(request)
    url = _text(data, "url")
    parsed = HuggingFaceAPI().parse_hf_url(url)
    if parsed["valid"]:
        name, download_url, token = parsed["filename"], parsed["download_url"], _text(data, "hf_token")
    else:
        token = _text(data, "api_key")
        details = await get_civitai_model_and_version_details(CivitaiAPI(token or None), url, None)
        name, download_url = details["primary_file"].get("name", "workflow"), details["primary_file"]["downloadUrl"]
    body = await asyncio.to_thread(_download, download_url, token)
    workflows = await asyncio.to_thread(_read_workflows, name, body)
    if not workflows:
        raise web.HTTPBadRequest(reason="No ComfyUI workflow found in that file")
    return web.json_response({"workflows": workflows})


def _installed_names(names):
    """Which of these file names some ComfyUI model folder already holds."""
    have = set()
    for folder in list(folder_paths.folder_names_and_paths):
        for path in folder_paths.get_filename_list(folder):
            path = path.replace("\\", "/").lower()
            have.update((path, path.rsplit("/", 1)[-1]))
    return [n for n in names if n.replace("\\", "/").lower() in have]


@prompt_server.routes.post("/civitai/check_files")
async def route_check_files(request):
    data = await get_request_json(request)
    raw = data.get("names")
    names = [n for n in raw if isinstance(n, str)][:500] if isinstance(raw, list) else []
    return web.json_response({"installed": await asyncio.to_thread(_installed_names, names)})


def _library_report(api):
    models_dir = _get_models_dir()
    models = _scan_models(models_dir, models_dir)
    linked = [m for m in models if m.get("civitai_model_id")]
    ids = sorted({m["civitai_model_id"] for m in linked})
    remote = {}
    for start in range(0, len(ids), 100):
        result = api.get_models_bulk(ids[start:start + 100])
        if not result or "error" in result:
            raise upstream_error(result)(reason="Civitai did not answer the update check")
        remote.update({m["id"]: m for m in result.get("items") or []})

    installed = {m.get("civitai_version_id") for m in linked}
    updates, seen = [], set()
    for m in linked:
        model = remote.get(m["civitai_model_id"]) or {}
        # Newest first. Only the same base model counts: a Flux release is not an update to an SDXL file.
        latest = next((v for v in model.get("modelVersions") or []
                       if v.get("usageControl") in (None, "Download")
                       and (not m.get("base_model") or v.get("baseModel") == m["base_model"])), None)
        if latest and latest["id"] not in installed and latest["id"] not in seen:
            seen.add(latest["id"])
            updates.append({"name": m["name"], "current": m.get("version_name"), "latest": latest.get("name"),
                            "url": f"https://civitai.com/models/{model['id']}?modelVersionId={latest['id']}"})

    needs = {}
    for m in models:
        if m["model_type"] in ("checkpoints", "diffusion_models", "unet"):
            for item in REQUIREMENTS.get(m.get("base_model"), []):
                if not _installed(item):
                    needs.setdefault(item["file"], {**item, "for": m["name"]})
    return {"updates": updates, "needs": list(needs.values()), "checked": len(linked),
            "unlinked": len(models) - len(linked)}


@prompt_server.routes.post("/civitai/library_check")
async def route_library_check(request):
    data = await get_request_json(request)
    api = CivitaiAPI(_text(data, "api_key") or None)
    return web.json_response(await asyncio.to_thread(_library_report, api))
