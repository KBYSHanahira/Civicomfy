import { CivitaiDownloaderAPI } from "../api/civitai.js";

function _el(tag, className, text) {
    const el = document.createElement(tag);
    if (className) el.className = className;
    if (text !== undefined && text !== null) el.textContent = text;
    return el;
}

// Fills `box` with the companion files of a model. Selectable boxes (Download tab) feed ui._needed;
// read-only ones (Browse info) only list them. `cache` lets several versions share one lookup per base model.
export async function loadRequirements(ui, box, baseModel, modelType, { selectable = true, cache = new Map() } = {}) {
    if (selectable) ui._needed = [];
    if (!box) return;
    try {
        if (!cache.has(baseModel)) {
            cache.set(baseModel, CivitaiDownloaderAPI.getModelRequirements({ base_model: baseModel, model_type: modelType, hf_token: ui.settings.hfToken || '' }));
        }
        const { items } = await cache.get(baseModel);
        if (!box.isConnected || items.length === 0) return;
        _render(ui, box, baseModel, items, selectable);
    } catch (err) {
        console.warn('[Civicomfy] Could not load required files:', err);
    }
}

function _render(ui, box, baseModel, items, selectable) {
    const summary = _el('p', 'civitai-field-hint');
    const rows = items.map(item => {
        const check = _el('input');
        check.type = 'checkbox';
        check.className = 'civitai-checkbox';
        check.checked = !item.installed && !item.optional;
        check.disabled = item.installed;
        check.hidden = !selectable;
        check.addEventListener('change', refresh);

        const title = _el('div', 'cfy-needed-title');
        title.append(_el('strong', '', item.name), _el('span', 'cfy-post-badge', item.kind));
        if (item.optional) title.append(_el('span', 'cfy-needed-optional', 'Optional'));
        const text = _el('div', 'cfy-needed-text');
        text.append(title, _el('code', '', item.file));

        const status = item.installed ? _el('span', 'cfy-needed-installed', 'Installed') : _el('span', 'cfy-needed-size', item.size ? ui.formatBytes(item.size) : '');
        const row = _el('label', 'cfy-needed-row');
        row.append(check, text, status);
        return { item, check, row };
    });

    function refresh() {
        if (!selectable) {
            summary.textContent = 'Missing files are ticked for you on the Download tab.';
            return;
        }
        const chosen = rows.filter(r => r.check.checked && !r.item.installed);
        ui._needed = chosen.map(r => r.item);
        const bytes = chosen.reduce((sum, r) => sum + (r.item.size || 0), 0);
        summary.textContent = chosen.length
            ? `${chosen.length} more file${chosen.length !== 1 ? 's' : ''} will download with the model${bytes ? ` · ${ui.formatBytes(bytes)}` : ''}.`
            : 'Nothing more to download.';
    }

    const heading = _el('div', 'cfy-prev-section-label');
    heading.append(_el('span', '', 'Needed to run'), _el('small', 'cfy-needed-family', `${baseModel} family`));
    box.replaceChildren(heading, ...rows.map(r => r.row), summary);
    box.hidden = false;
    refresh();
}

export async function queueRequirements(ui) {
    const items = ui._needed || [];
    let queued = 0;
    for (const item of items) {
        try {
            const result = await CivitaiDownloaderAPI.downloadModelHF({
                hf_url: item.url,
                model_type: item.model_type,
                num_connections: Math.max(1, Math.min(16, parseInt(ui.downloadConnectionsInput.value, 10) || 1)),
                deep_subfolder_check: ui.settings.deepSubfolderCheck === true,
                hf_token: ui.settings.hfToken || '',
            });
            if (result?.status === 'queued') queued++;
        } catch (error) {
            ui.showToast(`${item.name}: ${error.details || error.message}`, 'error', 6000);
        }
    }
    if (queued > 0) ui.showToast(`Queued ${queued} required file${queued !== 1 ? 's' : ''}.`, 'success');
}
