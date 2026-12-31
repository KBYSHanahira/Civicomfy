import { CivitaiDownloaderAPI } from "../../api/civitai.js";
import { el, infoPanels } from "../infoPanels.js";
import { getCivitaiDomain } from "./settingsHandler.js";

// The CDN serves a 450px rendition when the original=true path segment is swapped for width=450.
const _thumb = (url) => url.replace('/original=true/', '/width=450/');
const _large = (url) => url.replace('/original=true/', '/width=1200/');

export function initMyPostsTab(ui) {
    ui._myPosts = { profile: null, posts: new Map(), cursor: null };
    ui.modal.querySelector('#cfy-myposts-refresh').addEventListener('click', () => loadMyPosts(ui, true));
    ui.modal.querySelector('#cfy-myposts-more').addEventListener('click', () => loadMyPosts(ui, false));
    loadMyPosts(ui, true);
}

export async function loadMyPosts(ui, reset) {
    const state = ui._myPosts;
    const seq = state.seq = (state.seq || 0) + 1;
    const grid = ui.modal.querySelector('#cfy-myposts-grid');
    const more = ui.modal.querySelector('#cfy-myposts-more');
    const apiKey = state.apiKey = ui.settings.apiKey;
    if (!apiKey) {
        grid.replaceChildren(el('p', 'civitai-empty-state', 'Add your Civitai API key in Settings to see your posts.'));
        return;
    }
    if (reset) {
        state.posts.clear();
        state.cursor = null;
        grid.replaceChildren(el('p', 'civitai-empty-state', 'Loading…'));
    }
    more.disabled = true;
    try {
        const data = await CivitaiDownloaderAPI.getMyCivitaiPosts(apiKey, state.cursor);
        if (seq !== state.seq) return;
        if (data.profile) state.profile = data.profile;
        data.images.filter(i => i.post_id).forEach(img => {
            const post = state.posts.get(img.post_id) ?? { id: img.post_id, created: img.created, images: [] };
            post.images.push(img);
            state.posts.set(img.post_id, post);
        });
        state.cursor = data.next_cursor;
        _render(ui);
    } catch (err) {
        if (seq !== state.seq) return;
        if (reset) grid.replaceChildren(el('p', 'civitai-empty-state civitai-empty-state--error', `Failed to load: ${err.message}`));
        else ui.showToast(`Failed to load more posts: ${err.message}`, 'error');
    } finally {
        if (seq === state.seq) more.disabled = false;
    }
}

function _sum(posts, field) {
    let total = 0;
    posts.forEach(p => p.images.forEach(i => { total += i.stats[field] || 0; }));
    return total;
}

function _render(ui) {
    const state = ui._myPosts;
    const posts = [...state.posts.values()];
    posts.forEach(post => post.images.sort((a, b) => a.id - b.id));  // the API lists newest first; the cover is the first upload

    const profile = ui.modal.querySelector('#cfy-myposts-profile');
    const p = state.profile;
    const avatar = p.avatar ? el('img', 'cfy-profile-avatar') : el('div', 'cfy-profile-avatar', (p.username || '?')[0].toUpperCase());
    if (p.avatar) { avatar.src = p.avatar; avatar.alt = p.username; avatar.referrerPolicy = 'no-referrer'; }
    const name = el('div', 'cfy-profile-name');
    const link = el('a', '', p.username);
    link.href = `https://${getCivitaiDomain()}/user/${encodeURIComponent(p.username)}`;
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    const tier = Object.entries(p).find(([k, v]) => /tier/i.test(k) && typeof v === 'string' && v);
    name.append(el('h3', '', ''), el('small', '', `ID ${p.id}`));
    name.firstChild.append(link);
    if (tier) name.append(el('span', 'cfy-post-badge', tier[1]));
    const stats = el('div', 'cfy-profile-stats');
    const more = state.cursor ? '+' : '';
    [['Posts', posts.length + more], ['Images', posts.reduce((n, x) => n + x.images.length, 0) + more],
     ['Reactions', _sum(posts, 'likeCount') + _sum(posts, 'heartCount') + _sum(posts, 'laughCount') + _sum(posts, 'cryCount')],
     ['Comments', _sum(posts, 'commentCount')], ['Models', p.model_count]].forEach(([label, value]) => {
        const stat = el('div', 'cfy-profile-stat');
        stat.append(el('strong', '', String(value)), el('span', '', label));
        stats.append(stat);
    });
    profile.replaceChildren(avatar, name, stats);

    const grid = ui.modal.querySelector('#cfy-myposts-grid');
    grid.replaceChildren(...posts.map(post => {
        const card = el('button', 'cfy-mypost');
        card.type = 'button';
        card.addEventListener('click', () => openPost(ui, post));
        const cover = post.images.find(i => i.type === 'image') ?? post.images[0];
        const img = el(cover.type === 'video' ? 'video' : 'img');
        img.referrerPolicy = 'no-referrer';
        if (cover.type === 'video') {
            img.src = cover.url;
            img.muted = true;
            img.preload = 'metadata';
        } else {
            img.src = _thumb(cover.url);
            img.loading = 'lazy';
            img.alt = `Post ${post.id}`;
        }
        const meta = el('div', 'cfy-mypost-meta');
        const reactions = post.images.reduce((n, i) => n + (i.stats.likeCount || 0) + (i.stats.heartCount || 0) + (i.stats.laughCount || 0) + (i.stats.cryCount || 0), 0);
        const comments = post.images.reduce((n, i) => n + (i.stats.commentCount || 0), 0);
        meta.append(el('span', '', `${post.images.length} image${post.images.length !== 1 ? 's' : ''}`), el('span', '', `♥ ${reactions} · 💬 ${comments}`), el('small', '', new Date(post.created).toLocaleDateString()));
        card.append(img, meta);
        return card;
    }));
    if (posts.length === 0) grid.replaceChildren(el('p', 'civitai-empty-state', 'No published posts yet.'));
    ui.modal.querySelector('#cfy-myposts-more').hidden = !state.cursor;
}

async function openPost(ui, post) {
    const list = ui.modal.querySelector('#cfy-myposts-list');
    const viewer = ui.modal.querySelector('#cfy-myposts-viewer');
    list.hidden = true;
    viewer.hidden = false;
    viewer.replaceChildren(el('p', 'civitai-empty-state', 'Loading…'));
    try {
        const { images } = await CivitaiDownloaderAPI.getPostImages(ui.settings.apiKey, post.id);
        _renderViewer(ui, post, images, 0);
    } catch (err) {
        _renderViewer(ui, post, [], 0, err.message);
    }
}

function _closePost(ui) {
    ui.modal.querySelector('#cfy-myposts-viewer').hidden = true;
    ui.modal.querySelector('#cfy-myposts-list').hidden = false;
}

function _renderViewer(ui, post, images, index, error) {
    const viewer = ui.modal.querySelector('#cfy-myposts-viewer');
    const back = el('button', 'civitai-button small secondary');
    back.type = 'button';
    back.innerHTML = '<i class="fas fa-arrow-left"></i> Posts';
    back.addEventListener('click', () => _closePost(ui));
    const open = ['civitai.com', 'civitai.red'].map(domain => {
        const link = el('a', 'civitai-button small secondary');
        link.innerHTML = `<i class="fas fa-external-link-alt"></i> ${domain}`;
        link.href = `https://${domain}/posts/${post.id}`;
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
        return link;
    });
    const bar = el('div', 'cfy-viewer-bar');
    bar.append(back, el('h4', '', `Post ${post.id}${images.length ? ` · ${index + 1} / ${images.length}` : ''}`), el('div', 'civitai-toolbar-spacer'), ...open);

    if (images.length === 0) {
        viewer.replaceChildren(bar, el('p', 'civitai-empty-state civitai-empty-state--error', error ? `Failed to load: ${error}` : 'No images found.'));
        return;
    }

    const image = images[index];
    const show = (i) => _renderViewer(ui, post, images, (i + images.length) % images.length);
    const stage = el('div', 'cfy-viewer-stage');
    let media;
    if (image.type === 'video') {
        media = el('video', 'cfy-viewer-media');
        media.controls = true;
        media.loop = true;
        media.src = image.url;
    } else {
        media = el('img', 'cfy-viewer-media');
        media.src = _large(image.url);
        media.onerror = () => { media.onerror = null; media.src = image.url; };
    }
    media.referrerPolicy = 'no-referrer';
    stage.append(media);
    if (images.length > 1) {
        const prev = el('button', 'cfy-viewer-nav prev');
        prev.type = 'button';
        prev.innerHTML = '<i class="fas fa-chevron-left"></i>';
        prev.addEventListener('click', () => show(index - 1));
        const next = el('button', 'cfy-viewer-nav next');
        next.type = 'button';
        next.innerHTML = '<i class="fas fa-chevron-right"></i>';
        next.addEventListener('click', () => show(index + 1));
        stage.append(prev, next);
    }

    const strip = el('div', 'cfy-viewer-strip');
    images.forEach((img, i) => {
        const thumb = el('button', 'cfy-viewer-thumb' + (i === index ? ' active' : ''));
        thumb.type = 'button';
        const pic = img.type === 'video' ? el('video') : el('img');
        pic.referrerPolicy = 'no-referrer';
        if (img.type === 'video') { pic.src = img.url; pic.muted = true; pic.preload = 'metadata'; } else { pic.src = _thumb(img.url); pic.loading = 'lazy'; }
        thumb.append(pic);
        thumb.addEventListener('click', () => show(i));
        strip.append(thumb);
    });

    const { details, stats } = infoPanels(image);
    const left = el('div', 'cfy-viewer-main');
    left.append(stage, strip, stats);
    const body = el('div', 'cfy-viewer-body');
    body.append(left, details);
    viewer.replaceChildren(bar, body);
}

/** The signed-in Civitai account at the foot of the rail. Asks again only when the API key changes. */
export async function showRailProfile(ui) {
    const button = ui.modal.querySelector('#civitai-rail-profile');
    const apiKey = ui.settings?.apiKey || '';
    if (!button || ui._railProfileKey === apiKey) return;
    ui._railProfileKey = apiKey;

    const show = (avatar, text, title, tab) => {
        const label = document.createElement('span');
        label.textContent = text;
        button.replaceChildren(avatar, label);
        button.title = title;
        button.setAttribute('aria-label', `${text}. ${title}`);
        button.onclick = () => ui.switchTab(tab);
    };
    const icon = (name) => {
        const i = document.createElement('i');
        i.className = `fas ${name}`;
        return i;
    };

    if (!apiKey) {
        show(icon('fa-user-slash'), 'No API key', 'Not signed in to Civitai. Add your API key in Settings.', 'settings');
        return;
    }
    show(icon('fa-spinner fa-spin'), 'Signing in…', 'Loading your Civitai profile', 'settings');
    try {
        const { profile } = await CivitaiDownloaderAPI.getMyCivitaiPosts(apiKey);
        if (ui._railProfileKey !== apiKey) return;
        let avatar = icon('fa-user-circle');
        if (profile.avatar) {
            avatar = document.createElement('img');
            avatar.className = 'cfy-rail-avatar';
            avatar.alt = '';
            avatar.referrerPolicy = 'no-referrer';
            avatar.src = profile.avatar;
        }
        show(avatar, profile.username, 'Signed in to Civitai. Open My Posts.', 'myposts');
    } catch (error) {
        if (ui._railProfileKey !== apiKey) return;
        show(icon('fa-user-slash'), 'Not signed in', `Civitai did not accept the request: ${error.details || error.message}`, 'settings');
        ui._railProfileKey = undefined; // try again the next time the window opens
    }
}
