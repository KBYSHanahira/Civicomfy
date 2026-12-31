import { CivitaiDownloaderAPI } from "../../api/civitai.js";
import { isContentUnlocked } from "./settingsHandler.js";

/**
 * Refresh the set of locally-installed Civitai model IDs stored on `ui._installedModelIds`.
 * Silently ignores errors so browse still works without local model data.
 */
export async function refreshInstalledModelIds(ui) {
    try {
        const data = await CivitaiDownloaderAPI.getLocalModels('');
        const ids = new Set();
        if (data && Array.isArray(data.models)) {
            data.models.forEach(m => {
                if (m.civitai_model_id != null) ids.add(String(m.civitai_model_id));
            });
        }
        ui._installedModelIds = ids;
        ui._installedIdsStale = false;
    } catch (_) {
        ui._installedModelIds = ui._installedModelIds || new Set();
    }
}

/**
 * Load browse results based on current browse state (type tab, sort, base model, page).
 * Reuses the same search API with an empty query.
 */
export async function handleBrowseLoad(ui) {
    if (!ui.browseResultsContainer || !ui.browsePaginationContainer) return;

    ui.browseResultsContainer.className = 'civitai-browse-cards';
    ui.browseResultsContainer.innerHTML =
        '<p class="civitai-empty-state"><i class="fas fa-spinner fa-spin"></i> Loading models…</p>';
    ui.browsePaginationContainer.innerHTML = '';

    if (ui.browseRefreshButton) {
        ui.browseRefreshButton.disabled = true;
    }

    const unlocked = isContentUnlocked(ui.settings);
    // Unlocked results are paged by cursor: page N needs the one page N-1 returned.
    const cursors = ui._browseCursors || [];
    if (unlocked && !cursors[ui.browsePagination.currentPage]) ui.browsePagination.currentPage = 1;
    const page = ui.browsePagination.currentPage;

    const selectedType = ui.browseActiveType || 'all';
    const params = {
        query: ui.browseSearchInput?.value?.trim() || '',
        search_mode: ui.browseSearchModeSelect?.value || 'all',
        model_types: selectedType === 'all' ? [] : [selectedType],
        base_models: ui.getBrowseSelectedBaseModels(),
        sort: ui.browseSortSelect?.value || 'Most Downloaded',
        limit: ui.browsePagination.limit,
        page,
        cursor: unlocked && page > 1 ? cursors[page] : '',
        api_key: ui.settings?.apiKey || '',
        // Only ask Civitai for every rating level once the user has unlocked
        // content; otherwise its default filtering stays in place.
        nsfw: unlocked,
    };

    // Typing, paging and filter changes can overlap; only the newest request may render.
    const seq = ui._browseLoadSeq = (ui._browseLoadSeq || 0) + 1;
    try {
        // The library scan walks every model folder: redo it only after a download or delete changed it.
        const [response] = await Promise.all([
            CivitaiDownloaderAPI.searchModels(params),
            (!ui._installedModelIds || ui._installedIdsStale) && refreshInstalledModelIds(ui),
        ]);
        if (seq !== ui._browseLoadSeq) return;
        if (!response || !response.metadata || !Array.isArray(response.items)) {
            throw new Error("Received invalid data from browse API.");
        }

        if (unlocked) {
            const next = response.metadata.nextCursor;
            ui._browseCursors = page === 1 ? [] : cursors;
            if (next) ui._browseCursors[page + 1] = next;
            response.metadata.totalPages = Math.max(page, ui._browseCursors.length - 1);
            response.metadata.totalItems = undefined; // Civitai gives no total here
        } else {
            ui._browseCursors = [];
        }

        if (response.items.length === 0) {
            ui.browseResultsContainer.innerHTML =
                '<p class="civitai-empty-state"><i class="fas fa-compass"></i> No models found for this category.</p>';
        } else {
            ui.renderBrowseResults(response.items);
        }
        ui.renderBrowsePagination(response.metadata);

    } catch (error) {
        if (seq !== ui._browseLoadSeq) return;
        const message = `Browse failed: ${error.details || error.message || 'Unknown error'}`;
        console.error("[Civicomfy] Browse Load Error:", error);
        ui.browseResultsContainer.innerHTML = `<p class="civitai-empty-state civitai-empty-state--error"><i class="fas fa-exclamation-triangle"></i> </p>`;
        ui.browseResultsContainer.firstElementChild.append(message);
        ui.showToast(message, 'error');
    } finally {
        if (ui.browseRefreshButton && seq === ui._browseLoadSeq) {
            ui.browseRefreshButton.disabled = false;
        }
    }
}
