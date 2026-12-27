// Explore tab (Civitai images, Hugging Face search, workflows) and the library check.
// Everything from Civitai, Hugging Face or a workflow file is untrusted: escape it.
import { app } from "../../../../../scripts/app.js";
import { CivitaiDownloaderAPI } from "../../api/civitai.js";
import { isContentUnlocked } from "./settingsHandler.js";
import { esc } from "../../utils/dom.js";

const MODEL_FILE = /\.(safetensors|ckpt|pt|pth|bin|gguf|sft)$/i;

const spinner = (text) => `<p class="civitai-empty-state"><i class="fas fa-spinner fa-spin"></i> ${text}</p>`;
const failure = (error) => `<p class="civitai-empty-state civitai-empty-state--error"><i class="fas fa-exclamation-triangle"></i> ${esc(error.details || error.message)}</p>`;
const button = (action, data, label) => `<button type="button" class="civitai-button small" data-action="${action}" ${
    Object.entries(data).map(([k, v]) => `data-${k}="${esc(v)}"`).join(' ')}>${label}</button>`;
const row = (title, detail, actions) => `<li><div><strong>${esc(title)}</strong><small>${esc(detail)}</small></div><div>${actions}</div></li>`;

/** Put a link into the Download tab, where the user picks the folder and starts it. */
function openInDownload(ui, url, folder) {
    ui.switchTab('download');
    ui.modelVersionIdInput.value = '';
    ui.modelUrlInput.value = url;
    if (folder && [...ui.downloadModelTypeSelect.options].some(o => o.value === folder)) {
        ui.downloadModelTypeSelect.value = folder;
        ui.downloadModelTypeSelect.dispatchEvent(new Event('change', { bubbles: true }));
    }
    ui.modelUrlInput.dispatchEvent(new Event('input', { bubbles: true }));
}

// ---- Civitai images ----

async function loadImages(ui, more = false) {
    const state = ui._explore;
    const grid = ui.modal.querySelector('#civitai-explore-images');
    const moreButton = ui.modal.querySelector('#civitai-explore-more');
    if (!more) { state.images = []; state.cursor = null; grid.innerHTML = spinner('Loading images…'); }
    moreButton.hidden = true;
    const seq = state.seq = (state.seq || 0) + 1;
    try {
        const data = await CivitaiDownloaderAPI.post('images', {
            sort: ui.modal.querySelector('#civitai-explore-sort').value,
            period: ui.modal.querySelector('#civitai-explore-period').value,
            cursor: state.cursor,
            nsfw: isContentUnlocked(ui.settings),
            api_key: ui.settings.apiKey,
        });
        if (seq !== state.seq) return;
        const start = state.images.length;
        state.images.push(...data.items);
        state.cursor = data.cursor;
        const cards = data.items.map((image, i) => {
            const video = image.type === 'video';
            return `<button type="button" class="cfy-image-card" data-action="image" data-index="${start + i}" title="Show prompt and models">
                ${video ? `<video src="${esc(image.url)}" muted preload="metadata"></video>` : `<img src="${esc(image.url)}" loading="lazy" alt="Civitai image by ${esc(image.username)}">`}
            </button>`;
        }).join('');
        if (more) grid.insertAdjacentHTML('beforeend', cards);
        else grid.innerHTML = cards || '<p class="civitai-empty-state">No images found.</p>';
        moreButton.hidden = !state.cursor;
    } catch (error) {
        if (seq !== state.seq) return;
        if (more) { ui.showToast(error.details, 'error'); moreButton.hidden = false; }
        else grid.innerHTML = failure(error);
    }
}

/** meta.comfy is a JSON string holding {prompt, workflow}. */
function imageWorkflow(meta) {
    try {
        const comfy = JSON.parse(meta.comfy);
        return comfy.workflow || comfy.prompt || null;
    } catch (_) {
        return null;
    }
}

function showImage(ui, image) {
    const meta = image.meta?.meta || image.meta || {};
    const panel = ui.modal.querySelector('#civitai-explore-detail');
    // The panel sits above the grid: remember the place in the grid to come back to.
    if (!panel.firstElementChild) ui._explore.scrollTop = ui.tabContents.explore.scrollTop;
    const settings = [['Model', meta.Model], ['Size', meta.Size], ['Steps', meta.steps], ['CFG', meta.cfgScale], ['Sampler', meta.sampler], ['Seed', meta.seed]]
        .filter(([, v]) => v != null).map(([k, v]) => `${k}: ${v}`).join(' · ');
    const resources = (meta.civitaiResources || []).filter(r => r.modelVersionId);
    const workflow = imageWorkflow(meta);
    ui._explore.workflows = workflow ? [{ name: `civitai-${image.id}`, workflow }] : [];
    panel.innerHTML = `
        <div class="civitai-card">
          <div class="civitai-card-head"><h4>Image ${esc(image.id)}</h4>${button('close', {}, 'Close')}</div>
          <p class="cfy-explore-prompt">${esc(meta.prompt || 'No prompt was published.')}</p>
          ${meta.negativePrompt ? `<p class="cfy-explore-prompt"><b>Negative:</b> ${esc(meta.negativePrompt)}</p>` : ''}
          <p class="civitai-field-hint">${esc(settings)}</p>
          <ul class="cfy-explore-list">${resources.map(r => row(r.modelVersionName || r.type || 'Model', `Version ${r.modelVersionId}`,
              button('get', { url: `https://civitai.com/model-versions/${r.modelVersionId}` }, 'Download'))).join('')}</ul>
          ${button('copy', { text: meta.prompt || '' }, 'Copy prompt')}
          <a class="civitai-button small" href="https://civitai.com/images/${encodeURIComponent(image.id)}" target="_blank" rel="noopener noreferrer">Open on Civitai</a>
          ${workflow ? button('open', { index: 0 }, 'Open workflow') + button('check', { index: 0 }, 'Check models') : ''}
          <div id="civitai-explore-image-check"></div>
        </div>`;
    panel.scrollIntoView({ block: 'nearest' });
}

// ---- Hugging Face ----

async function searchHF(ui) {
    const results = ui.modal.querySelector('#civitai-explore-hf-results');
    const query = ui.modal.querySelector('#civitai-explore-hf-query').value.trim();
    if (!query) return;
    results.innerHTML = spinner('Searching Hugging Face…');
    try {
        const { repos } = await CivitaiDownloaderAPI.post('hf_search', { query, hf_token: ui.settings.hfToken });
        results.innerHTML = repos.length
            ? `<ul class="cfy-explore-list">${repos.map(r => 
                row(r.id, `${r.downloads ?? 0} downloads · ${r.likes ?? 0} likes${r.task ? ` · ${r.task}` : ''}`,
                    button('files', { repo: r.id }, 'Files') +
                    `<a class="civitai-button small" href="https://huggingface.co/${esc(r.id)}" target="_blank" rel="noopener noreferrer">Model card</a>`)).join('')}</ul>`
            : '<p class="civitai-empty-state">No repositories found.</p>';
    } catch (error) {
        results.innerHTML = failure(error);
    }
}

async function showFiles(ui, btn) {
    const item = btn.closest('li');
    const open = item.querySelector('ul');
    if (open) { open.remove(); return; }
    btn.disabled = true;
    try {
        const { files } = await CivitaiDownloaderAPI.post('hf_search', { repo: btn.dataset.repo, hf_token: ui.settings.hfToken });
        item.insertAdjacentHTML('beforeend', `<ul class="cfy-explore-list">${files.map(f =>
            row(f.path, ui.formatBytes(f.size), f.path.endsWith('.json')
                ? button('fetch', { url: f.url }, 'Load workflow')
                : button('get', { url: f.url }, 'Download'))).join('') || '<li>No model or workflow files.</li>'}</ul>`);
    } catch (error) {
        ui.showToast(error.details, 'error');
    } finally {
        btn.disabled = false;
    }
}

// ---- Workflows ----

/** Model files a graph loads, in either the UI or the API format, with any download links it carries. */
function workflowFiles(graph) {
    const files = new Map();
    const add = (name, extra) => {
        if (typeof name === 'string' && MODEL_FILE.test(name)) files.set(name, { ...files.get(name), ...extra, name });
    };
    const nodes = [...(graph.nodes || []), ...(graph.definitions?.subgraphs || []).flatMap(s => s.nodes || [])];
    for (const node of nodes) {
        [].concat(Object.values(node.widgets_values || {})).forEach(v => add(v));
        (node.properties?.models || []).forEach(m => add(m.name, m));
    }
    (graph.models || []).forEach(m => add(m.name, m));
    if (!graph.nodes) Object.values(graph).forEach(n => Object.values(n?.inputs || {}).forEach(v => add(v)));
    return [...files.values()];
}

async function checkWorkflow(ui, graph, target) {
    target.innerHTML = spinner('Checking models…');
    try {
        const files = workflowFiles(graph);
        const { installed } = await CivitaiDownloaderAPI.post('check_files', { names: files.map(f => f.name) });
        const missing = files.filter(f => !installed.includes(f.name));
        if (!missing.length) {
            target.innerHTML = `<p class="civitai-field-hint">All ${files.length} model files are installed.</p>`;
            return;
        }
        target.innerHTML = `<p class="civitai-field-hint">${missing.length} of ${files.length} model files are missing.</p>
            <ul class="cfy-explore-list">${missing.map(f => row(f.name, f.directory || '', f.url?.startsWith('https://huggingface.co/')
                ? button('get', { url: f.url, folder: f.directory || '' }, 'Download')
                : button('find', { query: f.name.split(/[\\/]/).pop().replace(MODEL_FILE, '') }, 'Search Hugging Face'))).join('')}</ul>`;
    } catch (error) {
        target.innerHTML = failure(error);
    }
}

function listWorkflows(ui, workflows) {
    ui._explore.workflows = workflows;
    ui.modal.querySelector('#civitai-explore-wf-results').innerHTML = `<ul class="cfy-explore-list">${workflows.map((w, i) =>
        row(w.name, '', button('open', { index: i }, 'Open') + button('check', { index: i }, 'Check models'))).join('')}</ul>
        <div id="civitai-explore-wf-check"></div>`;
}

async function fetchWorkflow(ui, url) {
    const results = ui.modal.querySelector('#civitai-explore-wf-results');
    results.innerHTML = spinner('Fetching workflow…');
    try {
        const { workflows } = await CivitaiDownloaderAPI.post('workflow_fetch', { url, api_key: ui.settings.apiKey, hf_token: ui.settings.hfToken });
        listWorkflows(ui, workflows);
    } catch (error) {
        results.innerHTML = failure(error);
    }
}

// The name makes ComfyUI open a new workflow tab, so the canvas in use is not overwritten.
async function openWorkflow(ui, { name, workflow }) {
    const title = name.replace(/\.json$/i, '');
    try {
        if (workflow.nodes) await app.loadGraphData(structuredClone(workflow), true, true, title);
        else await app.loadApiJson(structuredClone(workflow), title);
        ui.closeModal();
    } catch (error) {
        ui.showToast(`ComfyUI could not open the workflow: ${error.message}`, 'error');
    }
}

function setView(ui, view) {
    ui.modal.querySelectorAll('[data-explore-view]').forEach(el => { el.hidden = el.dataset.exploreView !== view; });
    ui.modal.querySelectorAll('[data-action="view"]').forEach(el => {
        el.classList.toggle('primary', el.dataset.view === view);
        el.setAttribute('aria-pressed', el.dataset.view === view);
    });
}

export function initExploreTab(ui) {
    const tab = ui.tabContents.explore;
    ui._explore = { images: [], workflows: [] };

    tab.addEventListener('click', (event) => {
        const btn = event.target.closest('[data-action]');
        if (!btn) return;
        const { action, view, index, url, folder, query, text } = btn.dataset;
        const state = ui._explore;
        if (action === 'view') setView(ui, view);
        else if (action === 'image') showImage(ui, state.images[index]);
        else if (action === 'close') {
            tab.querySelector('#civitai-explore-detail').innerHTML = '';
            tab.scrollTop = state.scrollTop;
        }
        else if (action === 'more') loadImages(ui, true);
        else if (action === 'refresh') loadImages(ui);
        else if (action === 'copy') navigator.clipboard.writeText(text).then(() => ui.showToast('Prompt copied', 'success'), () => ui.showToast('Could not copy', 'error'));
        else if (action === 'get') openInDownload(ui, url, folder);
        else if (action === 'files') showFiles(ui, btn);
        else if (action === 'find') {
            setView(ui, 'hf');
            tab.querySelector('#civitai-explore-hf-query').value = query;
            searchHF(ui);
        }
        else if (action === 'fetch') { setView(ui, 'workflows'); fetchWorkflow(ui, url); }
        else if (action === 'open') openWorkflow(ui, state.workflows[index]);
        else if (action === 'check') {
            const target = btn.closest('[data-explore-view]').querySelector('#civitai-explore-image-check, #civitai-explore-wf-check');
            checkWorkflow(ui, state.workflows[index].workflow, target);
        }
        else if (action === 'canvas') {
            listWorkflows(ui, [{ name: 'Current canvas', workflow: app.graph.serialize() }]);
            checkWorkflow(ui, ui._explore.workflows[0].workflow, tab.querySelector('#civitai-explore-wf-check'));
        }
    });
    tab.addEventListener('submit', (event) => {
        event.preventDefault();
        if (event.target.id === 'civitai-explore-hf-form') searchHF(ui);
        else fetchWorkflow(ui, tab.querySelector('#civitai-explore-wf-url').value.trim());
    });
    tab.addEventListener('change', async (event) => {
        if (event.target.matches('#civitai-explore-sort, #civitai-explore-period')) loadImages(ui);
        if (event.target.id === 'civitai-explore-wf-file' && event.target.files[0]) {
            const file = event.target.files[0];
            try {
                listWorkflows(ui, [{ name: file.name, workflow: JSON.parse(await file.text()) }]);
            } catch (_) {
                ui.showToast('That file is not valid JSON', 'error');
            }
            event.target.value = '';
        }
    });
    loadImages(ui);
}

// ---- Library check (My Models) ----

export async function checkLibrary(ui, btn) {
    const panel = ui.modal.querySelector('#civitai-library-report');
    if (!panel.dataset.wired) {
        panel.dataset.wired = '1';
        panel.addEventListener('click', (event) => {
            const target = event.target.closest('[data-action]');
            if (target?.dataset.action === 'close') panel.innerHTML = '';
            else if (target) openInDownload(ui, target.dataset.url, target.dataset.folder);
        });
    }
    btn.disabled = true;
    panel.innerHTML = spinner('Checking your library…');
    try {
        const report = await CivitaiDownloaderAPI.post('library_check', { api_key: ui.settings.apiKey });
        panel.innerHTML = `<div class="civitai-card">
            <div class="civitai-card-head"><h4>${report.updates.length} updates · ${report.needs.length} missing files</h4>${button('close', {}, 'Close')}</div>
            <p class="civitai-field-hint">Checked ${report.checked} models. ${report.unlinked} have no Civitai info and were skipped.</p>
            <ul class="cfy-explore-list">${report.updates.map(u => row(u.name, `${u.current || '?'} → ${u.latest}`, button('get', { url: u.url }, 'Get update'))).join('')}${
                report.needs.map(n => row(n.file, `Needed by ${n.for}`, button('get', { url: n.url, folder: n.directory }, 'Download'))).join('')}</ul>
        </div>`;
    } catch (error) {
        panel.innerHTML = failure(error);
    } finally {
        btn.disabled = false;
    }
}
