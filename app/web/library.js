/* The Library view: one card per creation (the start picture, the picture the model was made from, the
current model, and a History drawer for the drafts behind it), plus the old newest-first grid on demand.

Drafts are the in-between files — a wizard's redraws, the mesh a rig replaced. They are hidden by default
(the server hides them, like a module panel's dismissed variants); "Show drafts" lists them as tiles, and a
draft older than [library] draft_days days is moved to the box's trash by the server on its own. */
(function () {
'use strict';

const PAGE = 60;
const KINDS = ['image', 'video', 'audio', 'mesh', 'character', 'text'];
const DAY = 86400;

function renderLibrary(host) {
  const state = Object.assign({ kind: '', q: '', fav: false, ing: false, drafts: false },
    Shell.store.get('library.filter', {}));

  const chips = [];
  let loadToken = 0;   // guards scroll/async work after the view was replaced
  const grid = Shell.el('div', { class: 'lib-grid' });
  const more = Shell.el('div', { id: 'lib-more', class: 'muted' });
  const search = Shell.el('input', { type: 'text', placeholder: 'Search prompts, tags, names…',
    value: state.q || '' });

  const bar = Shell.el('div', { class: 'lib-bar' }, search);
  const ingPanel = Shell.el('div', { class: 'ing-panel', hidden: 'true' });
  const TYPES = ['character', 'setting', 'prop', 'style', 'voice'];
  let hasIngs = false;
  const filterActive = () => !!(state.kind || state.fav || state.ing || state.q);
  const syncPanel = () => { ingPanel.hidden = !(hasIngs && !filterActive()); };  // the grid alone once any filter is on
  const ingThumb = (item) => {
    if (item.kind === 'image' || (item.kind === 'video' && item.poster)) {
      return Shell.el('img', { class: 'ing-thumb', alt: '', loading: 'lazy',
        src: item.kind === 'video' ? `${item.thumb}?poster=1` : item.thumb });
    }
    if (item.kind === 'mesh') return Shell.cube();
    return Shell.el('span', { class: 'ing-ico', text: Shell.kindIcon(item.kind) });
  };
  async function loadPanel() {
    const token = loadToken;
    try {
      const list = (await Shell.json('/api/ingredients')).ingredients || [];
      if (token !== loadToken) return;
      const groups = new Map(TYPES.map((t) => [t, []]));
      for (const item of list) {
        if (!groups.has(item.type || '')) groups.set(item.type, []);
        groups.get(item.type || 'character').push(item);
      }
      const kids = list.length ? [Shell.el('span', { class: 'label', text: 'Ingredients' })] : [];
      for (const type of [...groups.keys()]) {
        const items = groups.get(type);
        if (!items.length) continue;
        kids.push(Shell.el('div', { class: 'ing-row' },
          Shell.el('span', { class: 'ing-type', text: type }),
          ...items.map((item) => Shell.el('button', {
            class: 'ing-card', type: 'button', title: `#${item.id}`,
            onclick: () => Shell.openAsset(item.id) },
            ingThumb(item), Shell.el('span', { class: 'ing-name', text: `@${item.name}` })))));
      }
      hasIngs = list.length > 0;
      ingPanel.replaceChildren(...kids);
      syncPanel();
    } catch (_) { hasIngs = false; ingPanel.hidden = true; }
  }
  const chipRow = Shell.el('div', { class: 'lib-bar' });
  const setChip = (chip, pressed) => {
    if (chip.dataset.fav === '1') {
      state.fav = pressed;
      if (pressed) { state.kind = ''; state.ing = false; }
    } else if (chip.dataset.ing === '1') {
      state.ing = pressed;
      if (pressed) { state.kind = ''; state.fav = false; }
    } else {
      state.kind = pressed ? chip.dataset.kind : '';
      if (pressed) { state.ing = false; state.fav = false; }
    }
    Shell.store.set('library.filter', state);
    for (const c of chips) c.setAttribute('aria-pressed', String(c === chip && pressed));
    syncPanel();
    load(true);
  };
  const mkChip = (label, kind, fav, ing) => {
    const pressed = ing ? state.ing : (fav ? state.fav : (!state.fav && !state.ing && state.kind === kind));
    const chip = Shell.el('button', { class: 'chip', type: 'button', text: label,
      dataset: { kind, fav: fav ? '1' : '', ing: ing ? '1' : '' }, 'aria-pressed': String(pressed),
      onclick: () => setChip(chip, !(chip.getAttribute('aria-pressed') === 'true')) });
    chips.push(chip);
    chipRow.append(chip);
  };
  mkChip('all', '', false, false);
  for (const kind of KINDS) mkChip(kind, kind, false, false);
  mkChip('★ favorites', '', true, false);
  mkChip('✳ ingredients', '', false, true);

  /* "Show drafts" is the view switch, not a filter: off is one card per creation, on is every file as a tile. */
  const draftChip = Shell.el('button', { class: 'chip', type: 'button', text: '⌥ drafts',
    'aria-pressed': String(!!state.drafts), title: 'Show the in-between files (redraws, superseded models)',
    onclick: () => {
      state.drafts = !(chipIsPressed(draftChip));
      draftChip.setAttribute('aria-pressed', String(state.drafts));
      Shell.store.set('library.filter', state);
      load(true);
    } });
  chipRow.append(draftChip);
  function chipIsPressed(chip) { return chip.getAttribute('aria-pressed') === 'true'; }

  bar.append(chipRow);

  /* ---- the pieces of a creation card ---- */
  const miniThumb = (asset, role) => Shell.el('figure', { class: 'mini' },
    Shell.thumb(asset, (item) => Shell.openAsset(item.id)),
    Shell.el('figcaption', { text: role }));

  let openGroup = null;   // the card whose History drawer is open survives the grid's reloads

  function creationCard(card) {
    const box = Shell.el('div', { class: 'creation' });
    const seen = new Set();
    const thumbs = [];
    const push = (asset, role) => {
      if (!asset || seen.has(asset.id)) return;
      seen.add(asset.id);
      thumbs.push(miniThumb(asset, role));
    };
    push(card.start_asset, 'start');
    push(card.final_asset, 'final');
    push(card.asset, card.kind);
    const badge = card.drafts
      ? Shell.el('button', { class: 'chip draft-badge', type: 'button', text: `+${card.drafts} drafts`,
          title: 'The in-between files of this creation', 'aria-expanded': 'false',
          onclick: (event) => {
            event.stopPropagation();
            openGroup = openGroup === card.group ? null : card.group;
            Shell.creationHistory(card, box);
          } })
      : null;
    box.replaceChildren(
      Shell.el('div', { class: 'creation-head' },
        Shell.el('span', { class: 'creation-kind', text: Shell.kindIcon(card.kind) }),
        Shell.el('span', { class: 'creation-name', text: Shell.assetName(card.asset), title: card.asset.id }),
        badge),
      Shell.el('div', { class: 'creation-thumbs' }, ...thumbs));
    if (card.group === openGroup) Shell.creationHistory(card, box);   // keep the drawer open across reloads
    return box;
  }

  let cursor = null, loading = false, done = false, count = 0;
  async function load(reset) {
    const token = ++loadToken;
    if (loading) return;
    grid.className = state.drafts ? 'lib-grid' : 'creations';   // tiles, or one card per creation
    if (reset) { grid.replaceChildren(); cursor = null; done = false; count = 0; }
    loading = true;
    more.textContent = 'Loading…';
    const params = new URLSearchParams({ limit: String(PAGE) });
    if (state.kind) params.set('kind', state.kind);
    if (state.fav) params.set('favorite', '1');
    if (state.ing) params.set('ingredients', '1');
    if (state.q) params.set('q', state.q);
    if (!reset && cursor) params.set('before', String(cursor));
    try {
      if (!state.drafts) {
        const page = (await Shell.json(`/api/assets?${params}&grouped=1`)).groups || [];
        if (token !== loadToken) { loading = false; return; }
        count += page.length;
        cursor = page.length ? Number(page[page.length - 1].created) : cursor;
        done = page.length < PAGE;
        for (const card of page) grid.append(creationCard(card));
        more.textContent = count
          ? (done ? `${count} creation${count === 1 ? '' : 's'}.` : '')
          : 'Nothing here yet. Drag files in anywhere, or Ctrl+V to paste one.';
      } else {
        const page = (await Shell.json(`/api/assets?${params}&drafts=1`)).assets || [];
        if (token !== loadToken) { loading = false; return; }
        count += page.length;
        cursor = page.length ? page[page.length - 1].created : cursor;
        done = page.length < PAGE;
        for (const asset of page) {
          const tile = Shell.namedThumb(asset, (a) => Shell.openAsset(a.id), { onDelete: () => tile.remove() });
          if (asset.meta && asset.meta.draft) {
            tile.classList.add('draft');
            tile.append(Shell.el('span', { class: 'draft-tag', text: 'draft' }));
          }
          grid.append(tile);
        }
        more.textContent = count
          ? (done ? `${count} file${count === 1 ? '' : 's'}, drafts included.` : '')
          : 'No drafts: the in-between files are hidden, and this box trashes them when they grow old.';
      }
    } catch (error) {
      if (token === loadToken) more.textContent = error.message;
    }
    loading = false;
  }

  let debounce = null;
  const onSearch = () => {
    clearTimeout(debounce);
    debounce = setTimeout(() => {
      state.q = search.value.trim();
      Shell.store.set('library.filter', state);
      syncPanel();
      load(true);
    }, 350);
  };
  search.addEventListener('input', onSearch);

  const workspace = document.getElementById('workspace');
  const onScroll = () => {
    if (done || loading) return;
    if (workspace.scrollTop + workspace.clientHeight > workspace.scrollHeight - 700) load(false);
  };
  workspace.addEventListener('scroll', onScroll);
  const offChanged = Shell.on('assets:changed', () => { load(true); loadPanel(); });

  host.replaceChildren(Shell.el('div', { class: 'view' }, ingPanel, bar, grid, more));
  Shell.viewCleanup = () => {
    loadToken++;
    workspace.removeEventListener('scroll', onScroll);
    offChanged();
  };
  load(true);
  loadPanel();
}

Shell.views.library = renderLibrary;

})();
