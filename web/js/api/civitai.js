// API client for Civicomfy UI
// Wraps ComfyUI's fetchApi with consistent error handling

import { api } from "../../../../scripts/api.js";

export class CivitaiDownloaderAPI {
  static async _request(endpoint, options = {}) {
    try {
      const url = endpoint.startsWith("/") ? endpoint : `/${endpoint}`;
      const response = await api.fetchApi(url, options);

      if (!response.ok) {
        let errorData;
        const status = response.status;
        const statusText = response.statusText;
        // The body can be read only once, so take the text and parse that.
        const bodyText = await response.text().catch(() => "");
        try {
          errorData = JSON.parse(bodyText);
          if (typeof errorData !== "object" || errorData === null) {
            errorData = { detail: String(errorData) };
          }
        } catch (_) {
          errorData = { error: statusText || `HTTP error ${status}` };
          if (bodyText && !bodyText.trimStart().startsWith("<")) errorData.details = bodyText.substring(0, 500);
        }
        const err = new Error(errorData.error || errorData.reason || errorData.message || `HTTP Error: ${status} ${statusText}`);
        // 'message' is last in the chain but must be there: several endpoints
        // describe a non-OK outcome with only that field, and dropping it left
        // the user with a bare "No details provided.".
        err.details = errorData.details || errorData.detail || errorData.error || errorData.message
          || `HTTP ${status} ${statusText || ""}`.trim();
        err.status = status;
        throw err;
      }

      if (response.status === 204 || response.headers.get("Content-Length") === "0") {
        return null;
      }
      return await response.json();
    } catch (error) {
      if (!error.details) error.details = error.message;
      else if (typeof error.details === "object") error.details = JSON.stringify(error.details);
      throw error;
    }
  }

  static async post(route, params) {
    return await this._request(`/civitai/${route}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(params),
    });
  }

  static async downloadModel(params) {
    return await this._request("/civitai/download", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(params),
    });
  }

  static async getModelDetails(params) {
    return await this._request("/civitai/get_model_details", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(params),
    });
  }

  static async getStatus() {
    return await this._request("/civitai/status");
  }

  static async cancelDownload(downloadId) {
    return await this._request("/civitai/cancel", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ download_id: downloadId }),
    });
  }

  static async searchModels(params) {
    return await this._request("/civitai/search", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(params),
    });
  }

  static async getModelFileSizes(modelIds, apiKey = '') {
    return await this._request("/civitai/model_file_sizes", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ model_ids: modelIds, api_key: apiKey }),
    });
  }

  static async getBaseModels() {
    return await this._request("/civitai/base_models");
  }

  static async getModelTypes() {
    return await this._request("/civitai/model_types");
  }

  static async getDirectorySettings() {
    return await this._request("/civitai/dir_settings");
  }

  static async saveDirectorySettings(overrides) {
    return await this._request("/civitai/dir_settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ overrides }),
    });
  }

  static async getModelDirs(modelType) {
    const q = encodeURIComponent(modelType || 'checkpoint');
    return await this._request(`/civitai/model_dirs?type=${q}`);
  }

  static async createModelDir(modelType, newDir) {
    return await this._request("/civitai/create_dir", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ model_type: modelType, new_dir: newDir }),
    });
  }

  static async createModelType(name) {
    return await this._request("/civitai/create_model_type", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name }),
    });
  }

  static async getModelRoots(modelType) {
    const q = encodeURIComponent(modelType || 'checkpoint');
    return await this._request(`/civitai/model_roots?type=${q}`);
  }

  static async retryDownload(downloadId, apiKey = '', hfToken = '') {
    return await this._request("/civitai/retry", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ download_id: downloadId, api_key: apiKey, hf_token: hfToken }),
    });
  }

  static async openPath(downloadId) {
    return await this._request("/civitai/open_path", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ download_id: downloadId }),
    });
  }

  static async clearHistory() {
    return await this._request("/civitai/clear_history", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
    });
  }

  static async getLocalModels(modelType = '') {
    const q = modelType ? `?type=${encodeURIComponent(modelType)}` : '';
    return await this._request(`/civitai/local_models${q}`);
  }

  static async deleteModel(relPath) {
    return await this._request("/civitai/delete_model", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ rel_path: relPath }),
    });
  }

  static async refreshModelInfo(params) {
    return await this._request("/civitai/refresh_model_info", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(params),
    });
  }

  static async updateThumbnails(params) {
    return await this._request("/civitai/update_thumbnails", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(params),
    });
  }

  static async getMaintenanceProgress() {
    return await this._request("/civitai/maintenance_progress");
  }

  static async maintenanceStop() {
    return await this._request("/civitai/maintenance_stop", { method: "POST" });
  }

  static async maintenanceSkip() {
    return await this._request("/civitai/maintenance_skip", { method: "POST" });
  }

  static async openModelFolder(relPath) {
    return await this._request("/civitai/open_model_folder", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ rel_path: relPath }),
    });
  }

  // ---- Gallery / Output Images ----

  static async deleteOutputImages(images) {
    return await this._request("/civitai/delete_output_image", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ images }),
    });
  }

  static async previewCivitaiUpload(images) {
    return await this._request("/civitai/upload_preview", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ images }),
    });
  }

  static async getPostImages(apiKey, postId) {
    return await this._request("/civitai/post_images", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ api_key: apiKey, post_id: postId }),
    });
  }

  static async getMyCivitaiPosts(apiKey, cursor = null) {
    return await this._request("/civitai/my_posts", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ api_key: apiKey, cursor }),
    });
  }

  static async getModelRequirements(params) {
    return await this._request("/civitai/model_requirements", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(params),
    });
  }

  static async uploadToCivitai(params) {
    return await this._request("/civitai/upload_to_civitai", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(params),
    });
  }

  static async getOutputImages(params = {}) {
    const query = new URLSearchParams();
    if (params.page)     query.set('page',     params.page);
    if (params.limit)    query.set('limit',    params.limit);
    if (params.subfolder !== undefined && params.subfolder !== null)
                         query.set('subfolder', params.subfolder);
    if (params.sort)     query.set('sort',     params.sort);
    // Skips the server-side directory-scan cache — used by the Refresh button so
    // images added since the last scan show up immediately.
    if (params.refresh)  query.set('refresh',  '1');
    const qs = query.toString();
    return await this._request(`/civitai/output_images${qs ? '?' + qs : ''}`);
  }

  // ---- HuggingFace ----

  static async getModelDetailsHF(params) {
    return await this._request("/civitai/get_model_details_hf", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(params),
    });
  }

  static async downloadModelHF(params) {
    return await this._request("/civitai/download_hf", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(params),
    });
  }
}
