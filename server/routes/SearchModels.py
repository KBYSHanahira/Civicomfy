# ================================================
# File: server/routes/SearchModels.py
# ================================================
import asyncio
import json
import math
import traceback
from aiohttp import web

import server # ComfyUI server instance
from ..utils import get_request_json, int_field, one_line
from ...api.civitai import CivitaiAPI
from ...config import CIVITAI_API_TYPE_MAP, FOLDER_TO_CIVITAI_TYPE_MAP

prompt_server = server.PromptServer.instance

@prompt_server.routes.post("/civitai/search")
async def route_search_models(request):
    """API Endpoint for searching models using Civitai's Meilisearch."""
    api_key = None # Meili might not use the standard key
    try:
        data = await get_request_json(request)

        query = str(data.get("query") or "").strip()
        search_mode = data.get("search_mode", "all")  # "all", "name", or "username"
        model_type_keys = data.get("model_types", []) # e.g., ["lora", "checkpoint"] (frontend internal keys)
        base_model_filters = data.get("base_models", []) # e.g., ["SD 1.5", "Pony"]
        sort = data.get("sort", "Most Downloaded") # Frontend display value
        # Make period optional or remove if not supported by Meili sort directly
        # period = data.get("period", "AllTime")
        limit = int_field(data, "limit", 20, 1, 100)
        page = int_field(data, "page", 1, 1, 1000)
        api_key = data.get("api_key", "") # Keep for potential future use or different endpoints
        nsfw = data.get("nsfw", None) # Expect Boolean or None

        # Instantiate API - API key might not be needed for Meili public search
        api = CivitaiAPI(api_key or None)

        # --- Prepare Filters for Meili API call ---

        # 1. Map internal type keys to Civitai API 'type' names (used in Meili filter)
        # This assumes Meili filters on the uppercase names like "LORA", "Checkpoint"
        api_types_filter = []
        if isinstance(model_type_keys, list) and model_type_keys and "any" not in model_type_keys:
            for key in (k for k in model_type_keys if isinstance(k, str)):
                # Map key.lower() for robustness - use the existing map from config
                # CIVITAI_API_TYPE_MAP maps internal key -> Civitai API type name (e.g. 'lora' -> 'LORA')
                # FOLDER_TO_CIVITAI_TYPE_MAP maps folder names -> Civitai API type name (e.g. 'loras' -> 'LORA')
                api_type = CIVITAI_API_TYPE_MAP.get(key.lower()) or FOLDER_TO_CIVITAI_TYPE_MAP.get(key.lower())
                # Ensure we handle cases where the map might return None or duplicate types
                if api_type and api_type not in api_types_filter:
                    api_types_filter.append(api_type)
            # All three kinds live in the loras folder.
            if "loras" in model_type_keys:
                api_types_filter += [t for t in ("LoCon", "DoRA") if t not in api_types_filter]

        # 2. Base Model Filters (assume frontend sends exact names like "SD 1.5")
        valid_base_models = []
        if isinstance(base_model_filters, list) and base_model_filters:
             valid_base_models = [bm for bm in base_model_filters if isinstance(bm, str) and bm]

        # --- Call the New API Method ---
        print(f"[Server Search] Meili: query='{query if query else '<none>'}', mode='{search_mode}', types={api_types_filter or 'Any'}, baseModels={valid_base_models or 'Any'}, sort={sort}, nsfw={nsfw}, limit={limit}, page={page}")

        if nsfw is True:
             # No key: an expired one would fail a search that needs none.
             meili_results = await asyncio.to_thread(
                  CivitaiAPI().search_models_all_ratings,
                  query=query,
                  types=api_types_filter,
                  base_models=valid_base_models,
                  sort=sort,
                  limit=limit,
                  cursor=str(data.get("cursor") or ""),
                  search_mode=search_mode
             )
        else:
             # Call the new search method
             meili_results = await asyncio.to_thread(
                  api.search_models_meili,
                  query=query or None, # Meili handles empty query if filters exist
                  types=api_types_filter or None,
                  base_models=valid_base_models or None,
                  sort=sort, # Pass the frontend value, mapping happens inside search_models_meili
                  limit=limit,
                  page=page,
                  nsfw=nsfw,
                  search_mode=search_mode
             )

        # Handle API error response from CivitaiAPI helper
        if meili_results and isinstance(meili_results, dict) and "error" in meili_results:
             status_code = meili_results.get("status_code", 500) or 500
             reason = f"Civitai API Meili Search Error: {meili_results.get('details', meili_results.get('error', 'Unknown error'))}"
             body = json.dumps(meili_results)
             # Map to the right aiohttp exception subclass; web.HTTPException has no `status` kwarg.
             exc_cls = {
                 400: web.HTTPBadRequest,
                 401: web.HTTPUnauthorized,
                 403: web.HTTPForbidden,
                 404: web.HTTPNotFound,
                 408: web.HTTPRequestTimeout,
                 429: web.HTTPTooManyRequests,
                 500: web.HTTPInternalServerError,
                 502: web.HTTPBadGateway,
                 503: web.HTTPServiceUnavailable,
                 504: web.HTTPGatewayTimeout,
             }.get(int(status_code), web.HTTPInternalServerError)
             raise exc_cls(reason=one_line(reason), body=body, content_type="application/json")

        # --- Process Meili Response for Frontend ---
        if meili_results and isinstance(meili_results, dict) and "hits" in meili_results:
              processed_items = []
              image_base_url = "https://image.civitai.com/xG1nkqKTMzGDvpLrqFT7QA" # Base URL for images

              for hit in meili_results.get("hits", []):
                   if not isinstance(hit, dict): continue # Skip invalid hits

                   images = hit.get("images")
                   # Rewrite all image URLs to full CDN URLs so the frontend can use them directly
                   if images and isinstance(images, list):
                       for img in images:
                           if isinstance(img, dict) and img.get("url"):
                               raw = img["url"]
                               # Only rewrite if not already a full URL
                               if not raw.startswith("http"):
                                   img["url"] = f"{image_base_url}/{raw}/width=450"

                   # Cover: the first still image, or a still frame when there are only videos
                   covers = [i for i in images or [] if isinstance(i, dict) and i.get("url")]
                   cover = next((i for i in covers if i.get("type") != "video"), covers[0] if covers else {})
                   size = "anim=false,transcode=true,width=450" if cover.get("type") == "video" else "width=256"
                   hit['thumbnailUrl'] = cover["url"].replace("width=450", size) if cover else None
                   hit['thumbnailNsfwLevel'] = cover.get("nsfwLevel")

                   processed_items.append(hit)

              # --- Calculate Pagination Info ---
              total_hits = meili_results.get("estimatedTotalHits", 0)
              current_page = page # Use the requested page number
              total_pages = math.ceil(total_hits / limit) if limit > 0 else 0

              # --- Return Structure for Frontend ---
              response_data = {
                  "items": processed_items, # The array of processed hits
                  "metadata": {
                      "totalItems": total_hits,
                      "currentPage": current_page,
                      "nextCursor": meili_results.get("nextCursor"),
                      "pageSize": limit, # The limit used for the request
                      "totalPages": total_pages,
                      # Meili provides offset, limit, processingTimeMs which could also be passed if useful
                      "meiliProcessingTimeMs": meili_results.get("processingTimeMs"),
                      "meiliOffset": meili_results.get("offset"),
                  }
              }
              return web.json_response(response_data)
        else:
             # Handle unexpected format from API or empty results
             print(f"[Server Search] Warning: Unexpected Meili search result format or empty hits: {meili_results}")
             return web.json_response({"items": [], "metadata": {"totalItems": 0, "currentPage": page, "pageSize": limit, "totalPages": 0}})

    # --- Keep existing error handlers ---
    except web.HTTPError as http_err:
         # ... (keep existing HTTP error handling) ...
         body_detail = ""
         try:
              body_detail = http_err.text or ""
              if body_detail.startswith('{') and body_detail.endswith('}'):
                  parsed = json.loads(body_detail)
                  body_detail = parsed.get("details") or parsed.get("error") or http_err.reason
         except Exception: pass
         return web.json_response({"error": http_err.reason, "details": body_detail if isinstance(body_detail, str) else json.dumps(body_detail), "status_code": http_err.status}, status=http_err.status)

    except Exception as e:
        # ... (keep existing generic error handling) ...
        print("--- Unhandled Error in /civitai/search ---")
        traceback.print_exc()
        print("--- End Error ---")
        return web.json_response({"error": "Internal Server Error", "details": f"An unexpected search error occurred: {str(e)}", "status_code": 500}, status=500)