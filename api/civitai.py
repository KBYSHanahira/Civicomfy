# ================================================
# File: api/civitai.py
# ================================================
import requests
import json
from typing import List, Optional, Dict, Any, Union

MEILI_URL = "https://civitai.com/api/search/multi-search"  # Civitai's own search proxy; needs no token

def _meili_quote(value) -> str:
    """A value as a double-quoted Meilisearch filter string."""
    return '"' + str(value).replace("\\", "\\\\").replace('"', '\\"') + '"'


class CivitaiAPI:
    """Simple wrapper for interacting with the Civitai API v1."""
    BASE_URL = "https://civitai.com/api/v1"

    def __init__(self, api_key: Optional[str] = None):
        self.api_key = api_key
        self.base_headers = {'Content-Type': 'application/json'}
        if api_key:
            self.base_headers["Authorization"] = f"Bearer {api_key}"

    def _get_request_headers(self, method: str, has_json_data: bool) -> Dict[str, str]:
        """Returns headers for a specific request."""
        headers = self.base_headers.copy()
        # Don't send content-type for GET/HEAD if no json_data
        if method.upper() in ["GET", "HEAD"] and not has_json_data:
            headers.pop('Content-Type', None)
        return headers

    def _request(self, method: str, endpoint: str, params: Optional[Dict] = None,
                 json_data: Optional[Dict] = None, stream: bool = False,
                 allow_redirects: bool = True, timeout: int = 30) -> Union[Dict[str, Any], requests.Response, None]:
        """Makes a request to the Civitai API and handles basic errors."""
        url = f"{self.BASE_URL}/{endpoint.lstrip('/')}"
        request_headers = self._get_request_headers(method, json_data is not None)

        try:
            response = requests.request(
                method,
                url,
                headers=request_headers,
                params=params,
                json=json_data,
                stream=stream,
                allow_redirects=allow_redirects,
                timeout=timeout
            )
            response.raise_for_status()  # Raise HTTPError for bad responses (4xx or 5xx)

            if stream:
                return response  # Return the response object for streaming

            # Handle No Content response (e.g., 204)
            if response.status_code == 204 or not response.content:
                return None

            return response.json()

        except requests.exceptions.HTTPError as http_err:
            error_detail = None
            status_code = http_err.response.status_code
            try:
                error_detail = http_err.response.json()
            except json.JSONDecodeError:
                error_detail = http_err.response.text[:200] # First 200 chars
            print(f"Civitai API HTTP Error ({method} {url}): Status {status_code}, Response: {error_detail}")
            # Return a structured error dictionary
            return {"error": f"HTTP Error: {status_code}", "details": error_detail, "status_code": status_code}

        except requests.exceptions.RequestException as req_err:
            print(f"Civitai API Request Error ({method} {url}): {req_err}")
            return {"error": str(req_err), "details": None, "status_code": None}

        except json.JSONDecodeError as json_err:
            print(f"Civitai API Error: Failed to decode JSON response from {url}: {json_err}")
            # Include response text if possible and not streaming
            response_text = response.text[:200] if not stream and hasattr(response, 'text') else "N/A"
            return {"error": "Invalid JSON response", "details": response_text, "status_code": response.status_code if hasattr(response, 'status_code') else None}

    def get_model_info(self, model_id: int) -> Optional[Dict[str, Any]]:
        """Gets information about a model by its ID. (GET /models/{id})"""
        endpoint = f"/models/{model_id}"
        result = self._request("GET", endpoint)
        # Check if the result is an error dictionary
        if isinstance(result, dict) and "error" in result:
            return result # Propagate error dict
        return result # Return model info dict or None

    def get_model_version_info(self, version_id: int) -> Optional[Dict[str, Any]]:
        """Gets information about a specific model version by its ID. (GET /model-versions/{id})"""
        endpoint = f"/model-versions/{version_id}"
        result = self._request("GET", endpoint)
        if isinstance(result, dict) and "error" in result:
            return result
        # For some models the REST API returns `images: []` while the site and
        # the search index still show them; fill them in so previews and
        # thumbnails work everywhere this is used.
        if isinstance(result, dict) and not result.get("images") and result.get("modelId"):
            images = self.get_version_images_from_search(result["modelId"], version_id)
            for img in images:
                if not img["url"].startswith("http"):
                    img["url"] = f"https://image.civitai.com/xG1nkqKTMzGDvpLrqFT7WA/{img['url']}/width=450"
            result["images"] = images
        return result

    def get_models_bulk(self, model_ids: List[str]) -> Optional[Dict[str, Any]]:
        """Gets several models in one call. (GET /models?ids=...)

        `nsfw=true` is required: without it mature models are silently dropped
        from the response instead of being returned.
        """
        endpoint = "/models"
        params = {
            "ids": [str(mid) for mid in model_ids],
            "limit": 100,   # Endpoint ceiling; must be >= len(model_ids).
            "nsfw": "true",
        }
        result = self._request("GET", endpoint, params=params, timeout=45)
        if isinstance(result, dict) and "error" in result:
            return result
        return result

    def get_version_images_from_search(self, model_id: int, version_id: int) -> List[Dict[str, Any]]:
        """Images of one model version as the search index lists them.

        For some models the REST API returns `images: []` on every version while
        the search index (and civitai.com) still shows them. Index image `url`s
        are bare CDN ids, not full URLs.
        """
        payload = {"queries": [{"indexUid": "models_v9", "q": "", "filter": [f"id = {int(model_id)}"], "limit": 1}]}
        try:
            response = requests.post(MEILI_URL, headers={'Content-Type': 'application/json'},
                                     json=payload, timeout=15)
            response.raise_for_status()
            hits = response.json()["results"][0]["hits"]
        except (requests.exceptions.RequestException, ValueError, KeyError, IndexError, TypeError) as e:
            print(f"[Civicomfy] Search index image lookup failed for model {model_id}: {e}")
            return []
        images = (hits[0].get("images") or []) if hits else []
        return [img for img in images
                if isinstance(img, dict) and img.get("url") and img.get("modelVersionId") == int(version_id)]

    def get_base_models_from_search(self) -> List[str]:
        """Every base model name the search index knows, spelled exactly as its filters expect."""
        payload = {"queries": [{"indexUid": "models_v9", "q": "", "limit": 0, "facets": ["versions.baseModel"]}]}
        response = requests.post(MEILI_URL, headers={'Content-Type': 'application/json'},
                                 json=payload, timeout=15)
        response.raise_for_status()
        return sorted(response.json()["results"][0]["facetDistribution"]["versions.baseModel"])

    def search_models_all_ratings(self, query: str = "", types: Optional[List[str]] = None,
                                  base_models: Optional[List[str]] = None, sort: str = "Most Downloaded",
                                  limit: int = 20, cursor: str = "", search_mode: str = "all") -> Dict[str, Any]:
        """Searches models of every rating, shaped like the search index's hits.

        The index only holds models that have a PG image, and only their PG images; the REST API lists all.
        """
        def fetch(nsfw, cur):
            params = {"limit": limit, "nsfw": nsfw}
            if sort != "Relevancy":  # not a REST sort: results come by relevance when none is given
                params["sort"] = sort
            if types:
                params["types"] = types
            if base_models:
                params["baseModels"] = base_models
            if cur:
                params["cursor"] = cur
            if query:
                params["username" if search_mode == "username" else "query"] = query
            result = self._request("GET", "models", params=params, timeout=45)
            if "username" in params and result and result.get("status_code") == 404:
                # REST wants the exact username; the index finds it from a part of it.
                found = (self.search_models_meili(query, limit=1, nsfw=True, search_mode="username") or {}).get("hits")
                if not found:
                    return {"items": []}
                params["username"] = found[0]["user"]["username"]
                result = self._request("GET", "models", params=params, timeout=45)
            return result or {}

        # Civitai keeps models of characters it flags as minors out of the mature stream; they are
        # SFW-only. The second cursor pages that SFW stream alongside to fold them back in, so every
        # model is findable. Both cursors ride in one opaque string the caller round-trips unchanged.
        cur_main, _, cur_minor = cursor.partition("|")
        main = fetch("true", cur_main)
        if "error" in main:
            return main
        # "-" marks the SFW stream exhausted, so later pages don't restart it and repeat its models.
        minor = {} if cur_minor == "-" else fetch("false", cur_minor)
        items = (main.get("items") or []) + [m for m in minor.get("items") or [] if m.get("minor")]

        hits = []
        for model in items:
            versions = model.get("modelVersions") or []
            pg_only = model.get("minor") or model.get("sfwOnly")
            images = [
                {**img, "url": img["url"].replace("/original=true/", "/width=450/")}
                for v in versions for img in v.get("images") or []
                if img.get("url") and ((img.get("nsfwLevel") or 0) <= 1 or not (pg_only or img.get("minor")))
            ]
            hits.append({
                "id": model.get("id"),
                "name": model.get("name"),
                "type": model.get("type"),
                "nsfwLevel": [level for level in (1, 2, 4, 8, 16, 32) if (model.get("nsfwLevel") or 0) & level],
                "user": model.get("creator"),
                "metrics": model.get("stats"),
                "tags": [{"name": tag} for tag in model.get("tags") or []],
                "publishedAt": versions[0].get("publishedAt") if versions else None,
                "version": {k: versions[0].get(k) for k in ("id", "name", "baseModel", "trainedWords")} if versions else {},
                "versions": [{k: v.get(k) for k in ("id", "name", "baseModel", "trainedWords")} for v in versions],
                "images": images[:20],
            })
        next_main = (main.get("metadata") or {}).get("nextCursor")
        next_minor = (minor.get("metadata") or {}).get("nextCursor")
        next_cursor = f"{next_main or ''}|{next_minor or '-'}" if (next_main or next_minor) else None
        return {"hits": hits, "nextCursor": next_cursor}

    def search_models_meili(self, query: str, types: Optional[List[str]] = None,
                            base_models: Optional[List[str]] = None,
                            sort: str = 'metrics.downloadCount:desc', # Default to Most Downloaded
                            limit: int = 20, page: int = 1,
                            nsfw: Optional[bool] = None,
                            search_mode: str = 'all') -> Optional[Dict[str, Any]]:
        """Searches models using the Civitai Meilisearch endpoint."""
        meili_url = MEILI_URL
        headers = {'Content-Type': 'application/json'}

        limit = max(1, min(100, int(limit)))
        page = max(1, int(page))
        offset = (page - 1) * limit

        # Map simple sort terms to Meilisearch syntax
        sort_mapping = {
            "Relevancy": "id:desc",
            "Most Downloaded": "metrics.downloadCount:desc",
            "Highest Rated": "metrics.thumbsUpCount:desc", 
            "Most Liked": "metrics.favoriteCount:desc", 
            "Most Discussed": "metrics.commentCount:desc", 
            "Most Collected": "metrics.collectedCount:desc", 
            "Most Buzz": "metrics.tippedAmountCount:desc", 
            "Newest": "createdAt:desc", 
        }
        meili_sort = [sort_mapping.get(sort, "metrics.downloadCount:desc")]
        
        
        # --- Build Filters ---
        # Meilisearch uses an array of filter groups. Filters within a group are OR'd, groups are AND'd.
        filter_groups = []

        # Type Filter Group (OR logic)
        if types and isinstance(types, list) and len(types) > 0:
             # Map internal type keys/display names to API type names if needed,
             # but the provided example uses direct type names like "LORA". Let's assume frontend sends correct names.
             # Ensure proper quoting for string values in the filter.
             type_filters = [f'"type"={_meili_quote(t)}' for t in types]
             filter_groups.append(type_filters)

        # Base Model Filter Group (OR logic)
        # Use "versions.baseModel" (array field) so that models with multiple versions
        # across different base models are still matched when any version matches.
        if base_models and isinstance(base_models, list) and len(base_models) > 0:
            base_model_filters = [f'"versions.baseModel"={_meili_quote(bm)}' for bm in base_models]
            filter_groups.append(base_model_filters)

        # NSFW Filter (applied as AND) - Meili typically uses boolean facets or numeric levels
        # Let's filter by 'nsfwLevel' being acceptable (1=None, 2=Mild, 4=Mature) if NSFW is false or None.
        # If NSFW is true, we don't add this filter (allow all levels).
        # This might need adjustment based on exact Meili setup and desired behavior.
        # An alternative is filtering on the 'nsfw' boolean field if it exists directly.
        if nsfw is None or nsfw is False:
             # Example: Allow levels 1, 2, 4 (adjust as needed)
             # Meili syntax for multiple values: nsfwLevel IN [1, 2, 4]
             filter_groups.append("nsfwLevel IN [1, 2, 4]") # Filter applied directly as AND
             # Or maybe filter on the boolean `nsfw` field if it's indexed:
             # filter_groups.append("nsfw = false")

        # Availability Filter (Public)
        filter_groups.append("availability = Public") # Filter applied directly as AND

        # --- Construct Request Body ---
        payload = {
            "queries": [
                {
                    "q": query if query else "", # Send empty string "" if no query
                    "indexUid": "models_v9",
                    "facets": [ # Keep facets requested by frontend if needed for analytics/refinement UI
                        "category.name",
                        "checkpointType",
                        "fileFormats",
                        "lastVersionAtUnix",
                        "tags.name",
                        "type",
                        "user.username",
                        "version.baseModel",
                        "nsfwLevel"
                    ],
                    "attributesToHighlight": [], # Keep empty if not using highlighting
                    "highlightPreTag": "__ais-highlight__",
                    "highlightPostTag": "__/ais-highlight__",
                    "limit": max(1, min(100, limit)), # Ensure reasonable limit
                    "offset": offset,
                    "filter": filter_groups
                }
            ]
        }
        # Restrict which fields are searched based on search_mode
        if search_mode == 'name':
            payload["queries"][0]["attributesToSearchOn"] = ["name"]
        elif search_mode == 'username':
            payload["queries"][0]["attributesToSearchOn"] = ["user.username"]
        if(sort != "Relevancy"):
            payload["queries"][0]["sort"] = meili_sort
        

        try:
            # print(f"DEBUG: Meili Search Payload: {json.dumps(payload, indent=2)}") # Debugging payload
            response = requests.post(meili_url, headers=headers, json=payload, timeout=25) # Use reasonable timeout
            response.raise_for_status()

            results_data = response.json()
            # print(f"DEBUG: Meili Search Response: {json.dumps(results_data, indent=2)}") # Debugging response

            # Basic validation of response structure
            if not results_data or not isinstance(results_data.get('results'), list) or not results_data['results']:
                 print(f"Warning: Meili search returned unexpected structure or empty results list: {results_data}")
                 # Return empty structure consistent with expected format downstream
                 return {"hits": [], "limit": limit, "offset": offset, "estimatedTotalHits": 0}

            # Return the content of the first result (assuming single query)
            first_result = results_data['results'][0]
            if isinstance(first_result, dict) and "hits" in first_result:
                 # Return the relevant part of the response
                 return first_result # Includes hits, processingTimeMs, limit, offset, estimatedTotalHits etc.
            else:
                  print(f"Warning: Meili search first result structure invalid: {first_result}")
                  return {"hits": [], "limit": limit, "offset": offset, "estimatedTotalHits": 0}

        except requests.exceptions.HTTPError as http_err:
            error_detail = None
            status_code = http_err.response.status_code
            try:
                error_detail = http_err.response.json()
            except json.JSONDecodeError:
                error_detail = http_err.response.text[:200]
            print(f"Civitai Meili Search HTTP Error ({meili_url}): Status {status_code}, Response: {error_detail}")
            return {"error": f"Meili HTTP Error: {status_code}", "details": error_detail, "status_code": status_code}

        except requests.exceptions.RequestException as req_err:
            print(f"Civitai Meili Search Request Error ({meili_url}): {req_err}")
            return {"error": str(req_err), "details": None, "status_code": None}

        except json.JSONDecodeError as json_err:
            print(f"Civitai Meili Search Error: Failed to decode JSON response from {meili_url}: {json_err}")
            response_text = response.text[:200] if hasattr(response, 'text') else "N/A"
            return {"error": "Invalid JSON response from Meili", "details": response_text, "status_code": response.status_code if hasattr(response, 'status_code') else None}