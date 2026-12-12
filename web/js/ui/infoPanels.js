// Prompt / resources / sampler panels shared by the Post page and the My Posts viewer.
// `info` is { prompt, negative, resources: [{ kind, name, version, version_id }], params }.

export function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
}

// Workflow prompts are often padded with runs of blank lines; show them as single line breaks.
const compact = (text) => (text ?? '').replace(/\s*\n\s*/g, '\n').trim();

function card(title, ...children) {
    const node = el('div', 'cfy-post-card');
    node.append(el('h4', '', title), ...children);
    return node;
}

export function infoPanels(info) {
    const details = el('div', 'cfy-post-detail-info');
    details.append(
        card('Prompt', el('p', 'cfy-post-prompt', compact(info.prompt) || 'No prompt found in this image.')),
        card('Negative Prompt', el('p', 'cfy-post-prompt', compact(info.negative) || '—')),
    );

    const resources = card(`Resources (${info.resources.length})`);
    info.resources.forEach(r => {
        const row = el('div', 'cfy-post-resource');
        const names = el('div', 'cfy-post-resource-name');
        names.append(el('strong', '', r.name), el('small', '', r.version || (r.version_id ? '' : 'Not in your Civicomfy library')));
        row.append(names, el('span', 'cfy-post-badge', r.kind));
        resources.append(row);
    });
    if (info.resources.length === 0) resources.append(el('p', 'cfy-post-prompt', 'No models found in this image.'));
    details.append(resources);

    const stats = el('div', 'cfy-post-stats');
    Object.entries(info.params).filter(([, v]) => v !== null && v !== undefined).forEach(([k, v]) => {
        const row = el('div', 'cfy-post-stat');
        row.append(el('span', '', k), el('strong', '', String(v)));
        stats.append(row);
    });
    return { details, stats };
}
