import { api } from "../../../../../scripts/api.js";
import { CivitaiDownloaderAPI } from "../../api/civitai.js";
import { el, infoPanels } from "../infoPanels.js";

const PAGE_SIZE = 40;

const _key = (img) => `${img.subfolder}|||${img.filename}`;

function _thumbUrl(img, size = 256) {
    const params = new URLSearchParams({ filename: img.filename, size: String(size) });
    if (img.subfolder) params.set('subfolder', img.subfolder);
    if (img.mtime) params.set('t', String(Math.floor(img.mtime)));
    return api.apiURL(`/civitai/output_thumb?${params.toString()}`);
}

function _q(ui, id) {
    return ui.modal.querySelector(`#cfy-post-${id}`);
}

export function initUploadTab(ui) {
    ui._post = { selected: [], models: new Map(), active: null, page: 1, totalPages: 1, images: [] };

    _q(ui, 'subfolder').addEventListener('change', () => { ui._post.page = 1; loadPostPicker(ui); });
    _q(ui, 'refresh').addEventListener('click', () => loadPostPicker(ui, true));
    _q(ui, 'prev').addEventListener('click', () => { ui._post.page--; loadPostPicker(ui); });
    _q(ui, 'next').addEventListener('click', () => { ui._post.page++; loadPostPicker(ui); });
    _q(ui, 'submit').addEventListener('click', () => submitPost(ui));
    _renderSelected(ui);
    loadPostPicker(ui);
}

export async function addToPost(ui, images) {
    const state = ui._post;
    images.filter(img => !state.selected.some(s => _key(s) === _key(img))).forEach(img => state.selected.push({ filename: img.filename, subfolder: img.subfolder }));
    state.active = state.selected[state.selected.length - 1];
    _renderPicker(ui);
    _renderSelected(ui);
    await _detectModels(ui);
}

async function loadPostPicker(ui, refresh = false) {
    const state = ui._post;
    const seq = state.pickerSeq = (state.pickerSeq || 0) + 1;
    const grid = _q(ui, 'grid');
    _q(ui, 'prev').disabled = true;
    _q(ui, 'next').disabled = true;
    grid.innerHTML = '<p class="civitai-empty-state"><i class="fas fa-spinner fa-spin"></i> Loading…</p>';
    try {
        const select = _q(ui, 'subfolder');
        const data = await CivitaiDownloaderAPI.getOutputImages({ page: state.page, limit: PAGE_SIZE, subfolder: select.value, sort: 'time_desc', refresh });
        if (seq !== state.pickerSeq) return;
        if (select.options.length <= 1) {
            data.subfolders.forEach(sf => select.append(new Option(sf, sf)));
        }
        state.images = data.images.filter(img => img.media_type === 'image');
        state.totalPages = data.total_pages;
        _q(ui, 'page').textContent = `${data.page} / ${data.total_pages}`;
        _q(ui, 'prev').disabled = data.page <= 1;
        _q(ui, 'next').disabled = data.page >= data.total_pages;
        _renderPicker(ui);
    } catch (err) {
        if (seq !== state.pickerSeq) return;
        _q(ui, 'prev').disabled = state.page <= 1;
        _q(ui, 'next').disabled = state.page >= state.totalPages;
        grid.innerHTML = '';
        const p = document.createElement('p');
        p.className = 'civitai-empty-state civitai-empty-state--error';
        p.textContent = `Failed to load images: ${err.message}`;
        grid.append(p);
    }
}

function _renderPicker(ui) {
    const state = ui._post;
    const grid = _q(ui, 'grid');
    grid.innerHTML = '';
    const picked = new Set(state.selected.map(_key));
    state.images.forEach(img => {
        const card = document.createElement('button');
        card.type = 'button';
        card.className = 'cfy-post-thumb' + (picked.has(_key(img)) ? ' selected' : '');
        card.title = img.filename;
        const el = document.createElement('img');
        el.loading = 'lazy';
        el.src = _thumbUrl(img);
        el.alt = img.filename;
        card.append(el);
        card.addEventListener('click', () => _toggle(ui, img));
        grid.append(card);
    });
    if (state.images.length === 0) grid.innerHTML = '<p class="civitai-empty-state">No images in this folder.</p>';
}

async function _toggle(ui, img) {
    const state = ui._post;
    const idx = state.selected.findIndex(s => _key(s) === _key(img));
    if (idx >= 0) state.selected.splice(idx, 1);
    else {
        state.selected.push({ filename: img.filename, subfolder: img.subfolder });
        state.active = img;
    }
    _renderPicker(ui);
    _renderSelected(ui);
    await _detectModels(ui);
}

function _removeSelected(ui, img) {
    const state = ui._post;
    state.selected = state.selected.filter(s => _key(s) !== _key(img));
    if (state.active && _key(state.active) === _key(img)) state.active = state.selected[state.selected.length - 1] ?? null;
    _renderPicker(ui);
    _renderSelected(ui);
}

async function _detectModels(ui) {
    const state = ui._post;
    const missing = state.selected.filter(s => !state.models.has(_key(s)));
    if (missing.length > 0) {
        try {
            const result = await CivitaiDownloaderAPI.previewCivitaiUpload(missing);
            missing.forEach((s, i) => state.models.set(_key(s), result.images[i]));
        } catch (err) {
            ui.feedback?.show(`Model detection failed: ${err.message}`, 'error');
        }
    }
    _renderSelected(ui);
}

function _renderSelected(ui) {
    const state = ui._post;
    const tray = _q(ui, 'selected');
    tray.innerHTML = '';
    state.selected.forEach((img, index) => {
        const info = state.models.get(_key(img));
        const item = document.createElement('div');
        item.className = 'cfy-post-item' + (info?.skipped ? ' skipped' : '');
        item.draggable = true;
        item.addEventListener('dragstart', (event) => {
            event.dataTransfer.setData('text/plain', String(index));
            event.dataTransfer.effectAllowed = 'move';
        });
        item.addEventListener('dragover', (event) => {
            event.preventDefault();
            item.classList.add('drop-target');
        });
        item.addEventListener('dragleave', () => item.classList.remove('drop-target'));
        item.addEventListener('drop', (event) => {
            event.preventDefault();
            const from = Number(event.dataTransfer.getData('text/plain'));
            if (!Number.isInteger(from) || from === index) { item.classList.remove('drop-target'); return; }
            state.selected.splice(index, 0, ...state.selected.splice(from, 1));
            _renderSelected(ui);
        });
        const thumb = document.createElement('img');
        thumb.src = _thumbUrl(img);
        thumb.alt = img.filename;
        const remove = document.createElement('button');
        remove.type = 'button';
        remove.className = 'cfy-post-remove';
        remove.title = 'Remove';
        remove.innerHTML = '<i class="fas fa-times"></i>';
        remove.addEventListener('click', () => _removeSelected(ui, img));
        const label = document.createElement('span');
        label.className = 'cfy-post-item-model';
        label.textContent = !info ? '…' : info.skipped ? `Skipped: ${info.skipped}` : info.model ? info.model.name : 'No model found';
        item.append(thumb, remove, label);
        if (index === 0 && state.selected.length > 1) {
            const cover = document.createElement('span');
            cover.className = 'cfy-post-cover';
            cover.textContent = 'Cover';
            item.append(cover);
        }
        thumb.addEventListener('click', () => {
            state.active = img;
            _renderSelected(ui);
            _q(ui, 'detail-view').scrollIntoView({ behavior: 'smooth', block: 'nearest' });
        });
        if (state.active && _key(state.active) === _key(img)) item.classList.add('active');
        tray.append(item);
    });
    _renderDetail(ui);
    _q(ui, 'count').textContent = state.selected.length ? `${state.selected.length} selected` : 'Pick images below';
    _q(ui, 'submit').disabled = state.selected.length === 0;
}

function _renderDetail(ui) {
    const state = ui._post;
    const view = _q(ui, 'detail-view');
    const img = state.active;
    const info = img && state.models.get(_key(img));
    view.hidden = !info || !!info.skipped;
    if (view.hidden) return;

    const { details, stats } = infoPanels(info);
    const index = state.selected.findIndex(s => _key(s) === _key(img));
    const go = (i) => {
        state.active = state.selected[(i + state.selected.length) % state.selected.length];
        _renderSelected(ui);
    };

    const stage = el('div', 'cfy-viewer-stage');
    const big = el('img', 'cfy-viewer-media');
    big.src = _thumbUrl(img, 768);
    big.alt = img.filename;
    stage.append(big);
    if (state.selected.length > 1) {
        [['prev', 'fa-chevron-left', index - 1], ['next', 'fa-chevron-right', index + 1]].forEach(([side, icon, target]) => {
            const nav = el('button', `cfy-viewer-nav ${side}`);
            nav.type = 'button';
            nav.innerHTML = `<i class="fas ${icon}"></i>`;
            nav.addEventListener('click', () => go(target));
            stage.append(nav);
        });
    }

    const strip = el('div', 'cfy-viewer-strip');
    state.selected.forEach((sel, i) => {
        const thumb = el('button', 'cfy-viewer-thumb' + (i === index ? ' active' : ''));
        thumb.type = 'button';
        const pic = el('img');
        pic.src = _thumbUrl(sel);
        thumb.append(pic);
        thumb.addEventListener('click', () => go(i));
        strip.append(thumb);
    });

    const side = el('div', 'cfy-post-detail-side');
    side.append(el('h4', '', `Image ${index + 1} / ${state.selected.length}`), stage, strip, stats);
    view.replaceChildren(details, side);
}

async function submitPost(ui) {
    const state = ui._post;
    const apiKey = ui.settings.apiKey;
    if (!apiKey) {
        ui.showAlert({ title: 'API key needed', message: 'Posting needs a Civitai API key with the MediaWrite scope. Add one in Settings.', tone: 'warning' });
        return;
    }
    const publish = _q(ui, 'publish').checked;
    const ok = await ui.showConfirm({
        title: publish ? 'Publish to Civitai?' : 'Create draft on Civitai?',
        message: `${state.selected.length} image${state.selected.length !== 1 ? 's' : ''} will be uploaded to your Civitai account${publish ? ' and published right away' : ' as a draft you publish on civitai.com'}.`,
        confirmLabel: publish ? 'Publish' : 'Create draft',
    });
    if (!ok) return;

    const submit = _q(ui, 'submit');
    submit.disabled = true;
    ui.feedback?.show('Uploading to Civitai…', 'info');
    try {
        const result = await CivitaiDownloaderAPI.uploadToCivitai({
            images: state.selected,
            api_key: apiKey,
            title: _q(ui, 'title').value,
            detail: _q(ui, 'detail').value,
            publish,
        });
        if (result.posts.length > 0) {
            ui.feedback?.show(`Created ${result.posts.length} ${publish ? 'post' : 'draft'}${result.posts.length !== 1 ? 's' : ''} on Civitai.`, 'success');
            state.selected = [];
            _renderPicker(ui);
            _renderSelected(ui);
        }
        if (result.errors.length > 0) {
            ui.showAlert({ title: 'Upload failed', message: result.errors.join('\n'), tone: 'error' });
        }
    } catch (err) {
        ui.feedback?.show(`Upload failed: ${err.message}`, 'error');
    } finally {
        submit.disabled = state.selected.length === 0;
    }
}
