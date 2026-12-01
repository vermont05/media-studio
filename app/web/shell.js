/* Media Studio shell: routing, nav, module panel loading, the asset detail panel, and the Studio API
   module panels use. Plain JS, no libraries, no build step. All user text goes through textContent. */
(function () {
'use strict';

const Shell = window.Studio = (window.Shell = {});

/* ---------- tiny DOM + fetch helpers ---------- */

Shell.el = function (tag, props, ...kids) {
  const node = document.createElement(tag);
  for (const key in props || {}) {
    const value = props[key];
    if (value === null || value === undefined || value === false) continue;
    if (key === 'text') node.textContent = String(value);
    else if (key === 'html') throw new Error('html is not allowed: use text');
    else if (key.startsWith('on') && typeof value === 'function') node.addEventListener(key.slice(2).toLowerCase(), value);
    else if (key === 'dataset') Object.assign(node.dataset, value);
    else if (value === true) node.setAttribute(key, '');
    else node.setAttribute(key, String(value));
  }
  for (const kid of kids.flat(3)) {
    if (kid === null || kid === undefined || kid === false) continue;
    node.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }
  return node;
};

Shell.json = async function (path) {
  const response = await fetch(path);
  let data = null;
  try { data = await response.json(); } catch (_) { /* non-json answer: fall through to the status line */ }
  if (!response.ok) throw new Error((data && data.error) || `Request failed (${response.status})`);
  return data;
};

Shell.post = function (path, body) {
  return fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
    .then(async (response) => {
      let data = null;
      try { data = await response.json(); } catch (_) { /* non-json answer */ }
      if (!response.ok) throw new Error((data && data.error) || `Request failed (${response.status})`);
      return data;
    });
};

Shell.store = {
  get(key, fallback) {
    try { const raw = localStorage.getItem(key); return raw === null ? fallback : JSON.parse(raw); }
    catch (_) { return fallback; }
  },
  set(key, value) {
    try { localStorage.setItem(key, JSON.stringify(value)); } catch (_) { /* private mode / quota: fine */ }
  },
};

Shell.mib = function (value) {
  const n = Math.max(0, Number(value) || 0);
  return n >= 1024 ? `${(n / 1024).toFixed(1)} GB` : `${Math.round(n)} MiB`;
};

Shell.timeAgo = function (seconds) {
  const n = Math.max(0, Number(seconds) || 0);
  if (n < 60) return `${Math.round(n)}s`;
  if (n < 3600) return `${Math.round(n / 60)}m`;
  if (n < 86400) return `${(n / 3600).toFixed(1)}h`;
  return `${(n / 86400).toFixed(1)}d`;
};

/* ---------- shared little UI pieces ---------- */

Shell.toast = function (message, kind, action) {
  let host = document.getElementById('toast');
  if (!host) { host = Shell.el('div', { id: 'toast' }); document.body.append(host); }
  const note = Shell.el('p', { class: `message ${kind === 'error' ? 'error' : 'good'}`, text: message });
  if (action) {   // {label, onclick}: a button inside the toast; it stays up longer so there's time to click
    note.append(' ', Shell.el('button', { type: 'button', text: action.label,
      onclick: () => { note.remove(); action.onclick(); } }));
  }
  host.append(note);
  setTimeout(() => note.remove(), action ? 9000 : 4200);
};

/* Every job submit goes through here. The server hands back the job already in the queue when the same
   request is still queued/running (duplicate: true); the toast offers to queue it again anyway. */
Shell.submitJob = function (payload) {
  return Shell.post('/api/jobs', payload).then((data) => {
    const job = data.job;
    if (job && job.duplicate) {
      Shell.toast(job.status === 'done' ? 'Already done (nothing changed since), showing that result.'
        : `Already in the queue (${job.status}), showing that job.`, 'good', {
        label: job.status === 'done' ? 'Run it again anyway' : 'Queue again anyway',
        onclick: () => Shell.submitJob(Object.assign({}, payload, { allow_duplicate: true }))
          .catch((error) => Shell.toast(error.message, 'error')),
      });
    }
    if (Shell.kickJobs) Shell.kickJobs();
    return job;
  });
};

Shell.modal = function (node, onClose) {
  const close = () => { back.remove(); if (onClose) onClose(); };
  const back = Shell.el('div', { class: 'modal-back', onclick: (e) => { if (e.target === back) close(); } },
    Shell.el('div', { class: 'modal', role: 'dialog', 'aria-modal': 'true' }, node));
  document.body.append(back);
  return close;
};

Shell.progress = function (fraction) {
  const bar = Shell.el('div', { class: 'progress' }, Shell.el('i'));
  bar.firstChild.style.width = `${Math.round(Math.max(0, Math.min(1, fraction || 0)) * 100)}%`;
  return bar;
};

Shell.kindIcon = function (kind) {
  return { image: '▦', video: '▶', audio: '♪', mesh: '⬡', text: 'T', character: '☺', file: '▪' }[kind] || '▪';
};

Shell.cube = function () {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('fill', 'none');
  svg.setAttribute('stroke', 'currentColor');
  svg.setAttribute('stroke-width', '1.4');
  for (const d of ['M12 2l8 4.5v9L12 20l-8-4.5v-9L12 2z', 'M12 2v18', 'M4 6.5l8 4.5 8-4.5']) {
    const path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
    path.setAttribute('d', d);
    svg.append(path);
  }
  return Shell.el('span', { class: 'cube', 'aria-hidden': 'true' }, svg);
};

/* ---------- @ingredient text input (Studio.mentionInput) ---------- */

const MENTION_TOKEN = /@([A-Za-z0-9-]*)$/;
const MENTION_FIND = /@([A-Za-z0-9][A-Za-z0-9-]{0,40})/g;

Shell.mentionInput = function (textarea) {
  // Wrap the field: the picker lands under the caret, the chips under the field. One fetch of
  // /api/ingredients feeds the picker; arrows + Enter pick, Esc closes; typed text filters.
  const host = Shell.el('div', { class: 'mention-host' });
  const picker = Shell.el('div', { class: 'mention-picker', role: 'listbox', hidden: true });
  const chips = Shell.el('div', { class: 'mention-chips' });
  host.append(picker, chips);
  // Module panels build their form detached and insert it at the end of mount, so the field has no
  // parent here: wrapping once at mount left the picker outside the page (it never opened). Attach the
  // wrapper at the field's own spot whenever the field gains a parent — on creation and on every input.
  const ensureHost = () => {
    if (textarea.parentNode === host) return;
    const parent = textarea.parentNode;
    if (!parent) return;
    // Reparenting cuts the field out of the page for a moment, which blurs it: without this, typing the
    // first "@" dropped the caret to <body> and the picker closed itself 150 ms later. Carry the focus over.
    const wasFocused = document.activeElement === textarea;
    const from = textarea.selectionStart, to = textarea.selectionEnd;
    parent.insertBefore(host, textarea);
    host.append(textarea);
    if (wasFocused) { textarea.focus(); textarea.setSelectionRange(from, to); }
  };
  let all = null, items = [], hi = 0, lineHeight = 18;

  const caretPoint = () => {   // a hidden mirror of the field measures where the caret sits
    const style = window.getComputedStyle(textarea);
    lineHeight = parseFloat(style.lineHeight) || 18;
    const mirror = Shell.el('div', { style: `position:absolute;left:-9999px;top:0;visibility:hidden;white-space:pre-wrap;word-wrap:break-word;overflow:hidden;width:${textarea.clientWidth}px;font:${style.font};padding:${style.paddingTop} ${style.paddingRight} ${style.paddingBottom} ${style.paddingLeft};line-height:${style.lineHeight}` });
    mirror.append(document.createTextNode(textarea.value.slice(0, textarea.selectionStart)));
    const mark = Shell.el('span', { text: '​' });
    mirror.append(mark);
    document.body.append(mirror);
    const point = { top: mark.offsetTop, left: mark.offsetLeft };
    mirror.remove();
    return point;
  };

  const tokenAtCaret = () => {
    const match = MENTION_TOKEN.exec(textarea.value.slice(0, textarea.selectionStart));
    return match ? { start: textarea.selectionStart - match[0].length, query: match[1].toLowerCase() } : null;
  };

  const renderChips = () => {
    ensureHost();
    const seen = new Set(), row = [];
    for (const match of textarea.value.matchAll(MENTION_FIND)) {
      const name = match[1].toLowerCase();
      if (seen.has(name)) continue;
      seen.add(name);
      row.push(Shell.el('span', { class: 'chip done', text: `@${name}` }));
    }
    chips.replaceChildren(...row);
  };

  const fill = () => {
    picker.replaceChildren(...items.map((item, index) => Shell.el('button', {
      type: 'button', class: `mention-item${index === hi ? ' hi' : ''}`, role: 'option',
      'aria-selected': String(index === hi), onclick: () => pick(item),
    }, Shell.el('span', { class: 'kind', text: Shell.kindIcon(item.kind) }),
      Shell.el('span', { style: 'flex:1', text: `@${item.name}` }),
      Shell.el('span', { class: 'muted mono-sm', text: item.type }))));
  };

  const close = () => { picker.hidden = true; };

  const open = async () => {
    const token = tokenAtCaret();
    if (!token) { close(); return; }
    if (!all) {
      try { all = (await Shell.json('/api/ingredients')).ingredients; }
      catch (_) { all = []; }
    }
    items = all.filter((item) => !token.query || String(item.name).includes(token.query));
    hi = 0;
    if (!items.length) { close(); return; }
    const point = caretPoint();
    picker.style.top = `${textarea.offsetTop + point.top + lineHeight + 6}px`;
    picker.style.left = `${Math.min(textarea.offsetLeft + point.left, Math.max(8, host.clientWidth - 240))}px`;
    fill();
    picker.hidden = false;
  };

  const pick = (item) => {
    const token = tokenAtCaret();
    const pos = textarea.selectionStart;
    const before = token ? textarea.value.slice(0, token.start) : textarea.value.slice(0, pos);
    const after = token ? textarea.value.slice(pos) : textarea.value.slice(pos);
    textarea.value = `${before}@${item.name} ${after}`;
    const caretTo = before.length + item.name.length + 2;
    textarea.selectionStart = textarea.selectionEnd = caretTo;
    textarea.focus();
    close();
    renderChips();
    textarea.dispatchEvent(new Event('input', { bubbles: true }));  // watchIntent and panels react
  };

  const onInput = () => { renderChips(); open(); };
  const onKeydown = (event) => {
    if (picker.hidden) return;
    if (event.key === 'ArrowDown') { event.preventDefault(); hi = (hi + 1) % items.length; fill(); }
    else if (event.key === 'ArrowUp') { event.preventDefault(); hi = (hi - 1 + items.length) % items.length; fill(); }
    else if (event.key === 'Enter' && items.length) { event.preventDefault(); pick(items[hi]); }
    else if (event.key === 'Escape') { event.preventDefault(); close(); }
  };
  const onBlur = () => setTimeout(close, 150);   // give a picker click time to land before closing
  const onScroll = close;

  textarea.addEventListener('input', onInput);
  textarea.addEventListener('keydown', onKeydown);
  textarea.addEventListener('blur', onBlur);
  textarea.addEventListener('scroll', onScroll);
  renderChips();
  return () => {
    textarea.removeEventListener('input', onInput);
    textarea.removeEventListener('keydown', onKeydown);
    textarea.removeEventListener('blur', onBlur);
    textarea.removeEventListener('scroll', onScroll);
  };
};

/* ---------- state ---------- */

Shell.box = { name: 'Media Studio', probe: {}, modules: [] };
Shell.views = {};                       // route name -> render(host, arg) (library.js adds 'library')
Shell.tabPages = {};                    // shared tab id -> factory(view, group) (mesh.js registers 'mesh')
Shell.pendingPreview = null;            // a #m/<tab>/preview/<root> deep link: the root the tab page opens on mount (T22)
Shell.registerTab = function (id, factory) { Shell.tabPages[id] = factory; };
Shell.onBootQueue = [];
Shell.onBoot = function (fn) {
  if (Shell.booted) fn(Shell);
  else Shell.onBootQueue.push(fn);
};

Shell.moduleById = function (id) {
  return Shell.box.modules.find((m) => m.id === id) || null;
};

/* ---------- routing ---------- */

/* A module's shared tab, straight from its manifest nav ("tab"): #m/characters and #m/objects open #m/mesh. */
Shell.tabFor = function (id) {
  const mod = Shell.moduleById(id);
  return (mod && mod.nav && typeof mod.nav === 'object' && mod.nav.tab) || null;
};

/* The modules one shared tab hosts, in order: Mesh = Characters + Objects. */
Shell.tabGroup = function (id) {
  const parts = Shell.box.modules.filter((m) => !m.core && m.nav && typeof m.nav === 'object' && m.nav.tab === id);
  if (!parts.length) return null;
  const lead = parts[0];
  return { id, title: lead.nav.tabTitle || lead.title, parts };
};

Shell.parseHash = function () {
  let hash = location.hash.slice(1);
  try { hash = decodeURIComponent(hash); } catch (_) { /* a stray % in a hand-typed hash: take it as-is */ }
  if (hash.startsWith('m/')) {
    const bits = hash.slice(2).split('/');
    /* A tab's preview deep link (T22): #m/mesh/preview/<root> is the Mesh tab with that creation's
       Preview open. The tab page picks Shell.pendingPreview up on mount; Back and reload ride the hash. */
    // A preview handoff is per-route: a plain module route clears one left over from a preview hash
    // (the #m/mesh a Close or a Back lands on must mount the collection, not reopen the Preview).
    Shell.pendingPreview = (bits[1] === 'preview' && bits[2]) ? bits[2] : null;
    Shell.pendingRig = (bits[1] === 'rig' && bits[2]) ? bits[2] : null;   // #m/mesh/rig/<root>: Place rig markers
    return ['module', Shell.tabFor(bits[0]) || bits[0]];
  }
  Shell.pendingPreview = null;   // any other route drops a queued preview handoff
  Shell.pendingRig = null;
  if (hash.startsWith('asset/')) return ['asset', hash.slice(6)];
  if (hash.startsWith('job/')) return ['job', hash.slice(4)];       // deep link: the job panel for one job
  if (hash.startsWith('zoom/')) return ['zoom', hash.slice(5)];     // deep link: the lightbox on one image
  if (hash === 'scenes') return ['scenes', ''];
  if (hash.startsWith('scenes/')) return ['scenes', hash.slice(7)];
  return ['library', ''];
};

Shell.route = function () {
  let [name, arg] = Shell.parseHash();
  if (name === 'job' || name === 'zoom') {
    // The job panel / lightbox open on top of whatever is showing: keep that view (opening a job from the
    // tray used to throw the user out of the module they were in). A cold deep link falls back to the library.
    if (Shell.shownView) return;
    name = 'library';
  }
  Shell.shownView = name;
  const workspace = document.getElementById('workspace');
  Shell.unmountPanel();
  if (Shell.destroyViewers) Shell.destroyViewers();   // a 3D viewer owns a WebGL renderer: hand it back
  if (Shell.viewCleanup) {
    try { Shell.viewCleanup(); } catch (_) {}
    Shell.viewCleanup = null;
  }
  Shell.showDetail(name === 'asset' ? arg : null);
  for (const link of document.querySelectorAll('.nav-link')) {
    const href = link.getAttribute('href') || '';
    const match = (name === 'library' && href === '#library')
      || (name === 'scenes' && href === '#scenes')
      || (name === 'module' && href === `#m/${arg}`);
    if (match) link.setAttribute('aria-current', 'page');
    else link.removeAttribute('aria-current');
  }
  workspace.replaceChildren();
  if (Shell.views[name]) { Shell.views[name](workspace, arg); return; }
  if (name === 'module') Shell.renderModule(workspace, arg);
  else if (name === 'asset') Shell.renderAssetView(workspace, arg);
  else workspace.append(Shell.el('p', { class: 'empty', text: 'Nothing here.' }));
};

Shell.openAsset = function (id) { location.hash = `#asset/${encodeURIComponent(id)}`; };
Shell.openModule = function (id, params) {
  if (params) Shell.pendingFill = { module: id, params };
  location.hash = `#m/${id}`;
};

/* ---------- boot ---------- */

Shell.buildNav = function () {
  document.getElementById('box-name').textContent = Shell.box.name;
  const host = document.getElementById('nav-modules');
  host.replaceChildren();
  // Tabs are data, not tab HTML: the core views carry data-order on their index.html link,
  // each module's tab comes from its manifest (order, nav:false, nav:{tab, tabTitle, tabIcon}).
  // A box with fewer modules simply shows fewer tabs.
  const links = [];
  for (const link of document.querySelectorAll('#nav-tabs .nav-link')) {
    if (link.dataset.nav === 'false') continue;   // Scenes keeps its #scenes route, gets no tab
    link.removeAttribute('hidden');
    links.push({ order: Number(link.dataset.order || 900), node: link });
  }
  const tabbed = new Set();
  for (const mod of Shell.box.modules) {
    if (mod.core || mod.nav === false) continue;   // core views are the links above; nav:false gets no tab
    const nav = (typeof mod.nav === 'object' && mod.nav) || {};
    const key = nav.tab || mod.id;
    if (tabbed.has(key)) continue;                 // a shared tab (Mesh) is made once, by its first module
    tabbed.add(key);
    const group = nav.tab ? Shell.tabGroup(key) : null;
    const title = nav.tabTitle || mod.title;
    const link = Shell.el('a', {
      class: `nav-link${mod.runnable ? '' : ' off'}`, href: `#m/${key}`,
      title: mod.runnable
        ? (group && group.parts.length > 1 ? `${title}: ${group.parts.map((p) => p.title).join(' + ')}` : mod.title)
        : mod.reason,
    }, Shell.el('span', { class: 'ico', text: nav.tabIcon || mod.icon || Shell.kindIcon('file') }), title);
    if (!mod.runnable) link.addEventListener('click', (e) => e.preventDefault());
    links.push({ order: Number(mod.order != null ? mod.order : 900), node: link });
  }
  links.sort((a, b) => a.order - b.order);
  host.append(...links.map((item) => item.node));
};

/* ---------- module panels + the Studio API ---------- */

const panels = {};        // module id -> {mount, unmount, fill}
const scriptCache = {};   // module id -> Promise the ui file is loaded
let currentPanel = null;  // {id, panel} of the mounted panel

Shell.unmountPanel = function () {
  if (currentPanel && typeof currentPanel.panel.unmount === 'function') {
    try { currentPanel.panel.unmount(); } catch (_) { /* a panel that can't clean up is the panel's loss */ }
  }
  currentPanel = null;
};

Shell.register = function (id, panel) { panels[id] = panel; };

Shell.ensureModuleScript = function (id) {
  if (scriptCache[id]) return scriptCache[id];
  const mod = Shell.moduleById(id);
  const ui = (mod && mod.ui) || 'ui.js';
  scriptCache[id] = new Promise((resolve) => {
    const script = Shell.el('script', { src: `/modules/${encodeURIComponent(id)}/${encodeURIComponent(ui)}` });
    script.onload = () => resolve(true);
    script.onerror = () => { delete scriptCache[id]; resolve(false); };
    document.head.append(script);
  });
  return scriptCache[id];
};

Shell.renderModule = async function (host, id) {
  const mod = Shell.moduleById(id);
  const group = mod ? null : Shell.tabGroup(id);
  const view = Shell.el('div', { class: 'view' });
  host.append(Shell.el('h2', { text: mod ? mod.title : (group ? group.title : id) }), view);
  if (!mod && !group) { view.append(Shell.el('p', { class: 'empty', text: 'No such module on this box.' })); return; }
  if (!mod) { await Shell.renderTabPanel(view, group); return; }
  if (!mod.runnable) { view.append(Shell.el('p', { class: 'empty', text: `Unavailable here: ${mod.reason}` })); return; }
  const panelHost = Shell.el('div');
  view.append(Shell.el('p', { class: 'muted', text: 'Loading panel…' }), panelHost);
  const loaded = await Shell.ensureModuleScript(id);
  const panel = panels[id];
  const [name, arg] = Shell.parseHash();          // the user may have left while the script was fetching
  if (name !== 'module' || arg !== id) return;
  if (!loaded || !panel || typeof panel.mount !== 'function') {
    view.replaceChildren(Shell.el('p', { class: 'message error',
      text: `Module '${id}' has no panel${mod.ui ? ` (${mod.ui})` : ''}.` }));
    return;
  }
  view.replaceChildren(panelHost);
  currentPanel = { id, panel };
  panel.mount(panelHost, Shell.makeApi(id, mod));
  if (Shell.pendingFill && Shell.pendingFill.module === id) {
    const params = Shell.pendingFill.params;
    Shell.pendingFill = null;
    if (typeof panel.fill === 'function') { try { panel.fill(params); } catch (_) {} }
  }
};

/* One tab hosting several modules (Mesh = Characters + Objects). A tab page (web/MODULE_API.md:
   Shell.registerTab) composes the tab's own page — for Mesh that's the T19 stepper and the Collection
   of Outputs — and the modules' panels are mounted with the `advanced` slot only: their whole option
   forms stay in the shared "All options (advanced)" box at the bottom, so nothing a panel offers today
   is lost. Handoffs (Reuse, Rig it, …) go to the page first — they name creations, not forms — and
   land in the advanced forms when the page declines them. */
Shell.renderTabPanel = async function (view, group) {
  const advancedBody = Shell.el('div', { class: 'view' });
  const advanced = Shell.el('details', { class: 'card host-advanced' },
    Shell.el('summary', { text: 'All options (advanced)' }), advancedBody);
  const pageHost = Shell.el('div', { class: 'view host-page' });
  view.append(pageHost, advanced);
  const mounts = [];
  for (const part of group.parts) {
    const loaded = await Shell.ensureModuleScript(part.id);
    const panel = panels[part.id];
    if (loaded && panel && typeof panel.mount === 'function') mounts.push({ part, panel });
  }
  const [name, arg] = Shell.parseHash();          // the user may have left while the scripts were fetching
  if (name !== 'module' || arg !== group.id) return;
  const factory = Shell.tabPages[group.id] || null;
  if (!factory && !mounts.length) {
    view.replaceChildren(Shell.el('p', { class: 'message error', text: `Tab '${group.id}' has no page on this box.` }));
    return;
  }
  for (const { part, panel } of mounts) {
    panel.mount(Shell.el('div'), Shell.makeApi(part.id, Shell.moduleById(part.id)), { advanced: advancedBody });
  }
  const page = factory ? factory(view, group) : null;
  if (page && page.node) pageHost.append(page.node);   // the page builds its own DOM; the shell lays it in the host
  currentPanel = {
    id: group.id,
    panel: {
      unmount() {
        if (page && typeof page.unmount === 'function') { try { page.unmount(); } catch (_) {} }
        for (const { panel } of mounts) {
          if (typeof panel.unmount === 'function') { try { panel.unmount(); } catch (_) {} }
        }
      },
    },
  };
  if (page && typeof page.mount === 'function') { try { page.mount(); } catch (_) {} }
  if (Shell.pendingFill && (Shell.pendingFill.module === group.id || Shell.tabFor(Shell.pendingFill.module) === group.id)) {
    const params = Shell.pendingFill.params, from = Shell.pendingFill.module;
    Shell.pendingFill = null;
    const accepted = page && typeof page.fill === 'function' ? (await page.fill(params)) !== false : false;
    if (!accepted) {
      let target = mounts.find(({ part }) => part.id === from);
      if (!target && params && params.action) {   // a handoff names an action: the panel of the module that owns it
        target = mounts.find(({ part }) => (((Shell.moduleById(part.id) || {}).actions) || []).some((a) => a.id === params.action));
      }
      target = target || mounts[0];
      if (typeof target.panel.fill === 'function') { try { target.panel.fill(params); } catch (_) {} }
    }
  }
};

Shell.makeApi = function (moduleId, manifest) {
  return {
    submit(action, body, inputs) {
      const payload = Object.assign({ module: moduleId, action }, body || {});
      payload.inputs = inputs || (body && body.inputs) || [];
      return Shell.submitJob(payload);
    },
    assets(query) {
      const params = new URLSearchParams();
      for (const key of ['kind', 'q', 'project', 'parent', 'favorite']) {
        if (query && query[key]) params.set(key, query[key]);
      }
      params.set('limit', (query && query.limit) || 60);
      if (query && query.before) params.set('before', query.before);
      return Shell.json(`/api/assets?${params}`).then((data) => data.assets);
    },
    upload(file, tag) { return Shell.upload(file, tag); },
    onJob(jobId, cb) { return Shell.watchJob(jobId, cb); },
    select(assetId) { Shell.openAsset(assetId); },
    intent(model) { Shell.sendIntent(moduleId, model); },
    pick(kind) { return Shell.pick(kind); },
    actions() { return (manifest && manifest.actions) || []; },
    models() { return (manifest && manifest.models) || []; },
  };
};

/* ---------- intent signals ---------- */

const lastIntent = {};   // "module model" -> last time we told the server (client-side 10 s window)

Shell.sendIntent = function (module, model) {
  const body = { module };
  if (model) body.model = model;
  Shell.post('/api/intent', body).catch(() => { /* the server debounces too; a lost intent is not an error */ });
};

// Models load only when a job runs (its own Load step): focusing or typing in a prompt box loads nothing.
// Preloading on focus/typing held the GPU and showed long loading panels for models nobody had asked for yet,
// and the server replayed the last intent after every job. watchIntent stays so module panels keep working.
Shell.PRELOAD_ON_INTENT = false;

Shell.watchIntent = function (el, module, model) {
  if (!Shell.PRELOAD_ON_INTENT) return () => {};
  const key = `${module} ${model || ''}`;
  const fire = () => {
    const now = Date.now();
    if (lastIntent[key] && now - lastIntent[key] < 10000) return;   // at most one intent per 10 s
    lastIntent[key] = now;
    Shell.sendIntent(module, model);
  };
  el.addEventListener('focus', fire);     // only focus/typing ever fire: opening a tab never sends intent
  el.addEventListener('input', fire);
  return () => { el.removeEventListener('focus', fire); el.removeEventListener('input', fire); };
};

/* ---------- job watchers (the jobs tray's poll drives them) ---------- */

const jobWatchers = new Map();   // job id -> Set of callbacks

Shell.watchJob = function (jobId, cb) {
  if (!jobWatchers.has(jobId)) jobWatchers.set(jobId, new Set());
  jobWatchers.get(jobId).add(cb);
  return () => { const set = jobWatchers.get(jobId); if (set) set.delete(cb); };
};

Shell.fireJobWatchers = function (jobs) {
  for (const job of jobs) {
    const set = jobWatchers.get(job.id);
    if (!set) continue;
    for (const cb of set) { try { cb(job); } catch (_) {} }
    if (job.status === 'done' || job.status === 'failed' || job.status === 'cancelled') jobWatchers.delete(job.id);
  }
};

/* ---------- job steps (shared component) ---------- */

Shell.fmtDuration = function (seconds) {
  const n = Math.max(0, Math.round(Number(seconds) || 0));
  return `${Math.floor(n / 60)}:${String(n % 60).padStart(2, '0')}`;
};

const STEP_MARK = { done: '✓', failed: '✗', skipped: '—', todo: '·', running: '' };

Shell.jobSteps = function (job) {
  // The shared step list: ✓/✗/—/· marks, a spinner on the running step, each step's own duration
  // (live, ticking, while running) and its typical time from this module's past jobs.
  const now = Date.now() / 1000;
  const rows = ((job && job.steps) || []).map((item) => {
    const state = item.state || 'todo';
    const mark = state === 'running'
      ? Shell.el('span', { class: 'spin', 'aria-hidden': 'true' })
      : Shell.el('span', { class: 'st', text: STEP_MARK[state] === undefined ? '·' : STEP_MARK[state] });
    const right = [];
    if (item.started && item.finished) right.push(Shell.fmtDuration(item.finished - item.started));
    else if (item.started && state === 'running') right.push(`${Shell.fmtDuration(now - item.started)}…`);
    if (item.typical_seconds) right.push(`~${Shell.timeAgo(item.typical_seconds)}`);
    return Shell.el('div', { class: `jstep ${state}` },
      mark,
      Shell.el('span', { class: 'jstep-name', text: item.name }),
      state === 'running' && item.detail ? Shell.el('span', { class: 'jstep-detail', text: item.detail }) : null,
      Shell.el('span', { class: 'jstep-time mono-sm', text: right.join(' · ') }));
  });
  return Shell.el('div', { class: 'jobsteps' }, ...rows);
};

Shell.renderJobCard = function (host, job) {
  // A module page's running-job card: one status line + the compact shared step list.
  const current = (job.steps || []).find((s) => s.state === 'running') || {};
  host.replaceChildren(
    Shell.el('div', { class: 'row' },
      Shell.el('span', { class: `chip ${job.status}`, text: job.status }),
      Shell.el('span', { class: 'mono-sm', text: current.name || job.stage || job.status }),
      job.eta_seconds ? Shell.el('span', { class: 'mono-sm muted', text: `about ${Shell.timeAgo(job.eta_seconds)} left` }) : null),
    Shell.jobSteps(job));
  host.hidden = false;
};

/* ---------- the stepper (Shell.stepper) — T19 ---------- */

/* The reusable accordion a tab lays its flow out with (web/MODULE_API.md): one step open at a time.
   Finished steps collapse to one line (✓, a summary, Edit); the open step shows what it needs and one
   primary button at its bottom right; future steps are greyed one-liners; a step whose job is running
   shows the job inside it (status, the shared step list, elapsed, Cancel); "out" marks a step whose
   result is kept but outranked by a newer earlier result. The page owns the state and recomputes the
   step definitions; the component owns the row layout and the rules.
   defs[i] = { title, one: greyed-step line, state: 'done'|'out'|'todo'|'na'|'working',
               summary: collapsed line, job: running job row (state 'working'),
               build(host) -> optional cleanup fn (content + actions of the open step),
               primary: {label, title, disabled, onclick} (one button, bottom right),
               secondaries: [{label, title, disabled, onclick}] (plain text buttons),
               error: a job of this step that failed, as its own message; shown with a Retry link so a
                      failed job never leaves the step spinning or silent (T21),
               onRetry() (what pressing Retry does: the page re-presses its own job), retryLabel, retryTitle,
               onEdit() }
   render(defs, open) repaints; the open step's build() runs, its cleanup runs on the next repaint. */
Shell.stepper = function (host) {
  let cleanup = null;
  const root = Shell.el('div', { class: 'stepper' });

  const head = (def, index, open) => {
    /* Every step's row starts with its number in a circle: done = ✓, open = the number on the accent,
       future = the number greyed. A lone spinner belongs in a header only while that step's job runs. */
    const num = (text) => Shell.el('span', { class: 'step-num', text });
    const mark = def.state === 'done' ? num('✓')
      : def.state === 'out' ? num('⟳')
        : def.state === 'na' ? num('—')
          : def.state === 'working'
            ? Shell.el('span', { class: 'step-num' }, Shell.el('span', { class: 'spin', 'aria-hidden': 'true' }))
            : num(String(index + 1));
    const bits = [mark, Shell.el('b', { class: 'step-title', text: def.title })];
    if (index !== open) {
      const line = def.state === 'todo' || def.state === 'na' ? def.one : def.summary;
      if (line) bits.push(Shell.el('span', { class: 'step-summary', text: line }));
    }
    if (def.state === 'out') bits.push(Shell.el('span', { class: 'chip failed', text: 'out of date' }));
    if ((def.state === 'done' || def.state === 'out') && def.onEdit) {
      bits.push(Shell.el('span', { style: 'flex:1' }));
      bits.push(Shell.el('button', { type: 'button', class: 'link step-edit', text: 'Edit',
                                     title: `Change the ${def.title.toLowerCase()} step`, onclick: () => def.onEdit() }));
    }
    return Shell.el('div', { class: 'step-head' }, ...bits);
  };

  const workingBody = (def) => {
    const job = def.job || {};
    const current = (job.steps || []).find((s) => s.state === 'running') || {};
    return Shell.el('div', { class: 'step-body' },
      Shell.el('div', { class: 'row' },
        Shell.el('span', { class: `chip ${job.status}`, text: job.status }),
        Shell.el('span', { class: 'mono-sm', text: current.name || job.stage || job.status || '' }),
        job.eta_seconds ? Shell.el('span', { class: 'mono-sm muted', text: `about ${Shell.timeAgo(job.eta_seconds)} left` }) : null,
        Shell.el('span', { style: 'flex:1' }),
        Shell.el('button', { type: 'button', class: 'link', text: 'Cancel', title: 'Cancel this job',
          onclick: () => {
            Shell.post(`/api/jobs/${encodeURIComponent(job.id)}/cancel`, {})
              .then(() => { Shell.toast('Cancelled.'); Shell.emit('jobs:changed'); if (Shell.kickJobs) Shell.kickJobs(); })
              .catch((error) => Shell.toast(error.message, 'error'));
          } })),
      Shell.jobSteps(job),
      current.detail ? Shell.el('p', { class: 'mono-sm muted step-logline', text: current.detail }) : null);
  };

  const row = (def, index, open) => {
    const classes = ['step', def.state];
    if (index === open) classes.push('open');
    const node = Shell.el('div', { class: classes.join(' ') }, head(def, index, open));
    if (def.state === 'working') { node.append(workingBody(def)); return node; }
    if (index !== open) return node;
    const body = Shell.el('div', { class: 'step-body' });
    const made = def.build ? def.build(body) : null;
    if (typeof made === 'function') cleanup = made;
    /* A job of this step that failed says so here, with Retry: a failed job never leaves the step
       spinning, and the step's own answers stay usable (T21). */
    if (def.error) {
      body.append(Shell.el('div', { class: 'row step-failed' },
        Shell.el('span', { class: 'chip failed', text: 'failed' }),
        Shell.el('span', { class: 'mono-sm step-failed-text', text: def.error }),
        Shell.el('span', { style: 'flex:1' }),
        def.onRetry ? Shell.el('button', { type: 'button', class: 'link', text: def.retryLabel || 'Retry',
                                           title: def.retryTitle || 'Run this step\'s job again from the start',
                                           onclick: () => def.onRetry() }) : null));
    }
    const actions = [];
    for (const item of def.secondaries || []) {
      actions.push(Shell.el('button', { type: 'button', class: 'link', text: item.label,
                                        title: item.title || '', disabled: item.disabled ? 'disabled' : null,
                                        onclick: () => item.onclick() }));
    }
    if (def.primary) {
      actions.push(Shell.el('span', { style: 'flex:1' }));
      actions.push(Shell.el('button', { class: 'primary', type: 'button', text: def.primary.label,
                                        title: def.primary.title || '', disabled: def.primary.disabled ? 'disabled' : null,
                                        onclick: () => def.primary.onclick() }));
    }
    if (actions.length) body.append(Shell.el('div', { class: 'row step-actions' }, ...actions));
    node.append(body);
    return node;
  };

  function render(defs, open) {
    if (cleanup) {
      const fn = cleanup;
      cleanup = null;
      try { fn(); } catch (_) { /* the content's own cleanup is its own loss */ }
    }
    root.replaceChildren(...(defs || []).map((def, index) => row(def, index, open)));
  }

  host.append(root);
  return { node: root, render };
};

/* ---------- reviews + the image pager (lightbox, review dialog) ---------- */

Shell.answerReview = function (job, action) {
  return Shell.post(`/api/jobs/${encodeURIComponent(job.id)}/review`, { action })
    .then((data) => { Shell.toast(`Review answered: ${action}`); if (Shell.kickJobs) Shell.kickJobs(); return data; });
};

Shell.toastAction = function (message, label, onclick) {
  // A toast with a button in it (the new-review toast's "Review"); stays 12 s, not 4.
  let host = document.getElementById('toast');
  if (!host) { host = Shell.el('div', { id: 'toast' }); document.body.append(host); }
  const note = Shell.el('div', { class: 'message good row' },
    Shell.el('span', { style: 'flex:1', text: message }),
    Shell.el('button', { type: 'button', text: label, onclick: () => { onclick(); note.remove(); } }));
  host.append(note);
  setTimeout(() => note.remove(), 12000);
};

function imagePager(assets) {
  // The shared picture pager: each picture fits the frame; a click zooms to 1:1, then dragging pans;
  // ←/→, swipes and the ‹ › buttons move between pictures; a label line under each.
  const list = (assets || []).filter((a) => a && a.kind === 'image');
  let index = 0, zoomed = false, x = 0, y = 0, drag = null;
  const img = Shell.el('img', { alt: '', draggable: 'false' });
  const label = Shell.el('p', { class: 'lb-label', text: '' });
  const counter = Shell.el('span', { class: 'mono-sm muted', text: '' });
  const pane = Shell.el('div', { class: 'lb-pane' }, img);

  const setZoom = (on) => {
    zoomed = !!on;
    pane.classList.toggle('zoomed', zoomed);
    if (!zoomed) { x = 0; y = 0; }
    img.style.transform = zoomed ? `translate(${x}px, ${y}px)` : '';
  };
  const show = () => {
    const asset = list[index];
    img.src = `/files/${encodeURIComponent(asset.id)}`;
    label.textContent = [(asset.meta || {}).label, asset.prompt].filter(Boolean)[0] || asset.id;
    counter.textContent = list.length > 1 ? `${index + 1} / ${list.length}` : '';
    setZoom(false);
  };
  const move = (delta) => {
    if (list.length < 2) return;
    index = (index + delta + list.length) % list.length;
    show();
  };

  pane.addEventListener('pointerdown', (e) => { drag = { x0: e.clientX, y0: e.clientY, ox: x, oy: y, moved: 0 }; });
  pane.addEventListener('pointermove', (e) => {
    if (!drag) return;
    drag.moved = Math.max(drag.moved, Math.abs(e.clientX - drag.x0) + Math.abs(e.clientY - drag.y0));
    if (zoomed) {
      x = drag.ox + (e.clientX - drag.x0);
      y = drag.oy + (e.clientY - drag.y0);
      img.style.transform = `translate(${x}px, ${y}px)`;
    }
  });
  const endDrag = (e) => {
    if (!drag) return;
    const quick = drag.moved < 10;
    const swipe = zoomed ? 0 : drag.x0 - e.clientX;
    drag = null;
    if (quick) setZoom(!zoomed);
    else if (Math.abs(swipe) > 60) move(swipe > 0 ? 1 : -1);
  };
  pane.addEventListener('pointerup', endDrag);
  pane.addEventListener('pointercancel', () => { drag = null; });

  const keys = (e) => {
    if (e.key === 'ArrowLeft') { e.preventDefault(); move(-1); }
    else if (e.key === 'ArrowRight') { e.preventDefault(); move(1); }
  };
  const node = Shell.el('div', { class: 'lb' },
    pane,
    Shell.el('div', { class: 'row', style: 'justify-content:center' },
      list.length > 1 ? Shell.el('button', { type: 'button', class: 'lb-arrow', text: '‹', title: 'Previous (←)', onclick: () => move(-1) }) : null,
      counter,
      list.length > 1 ? Shell.el('button', { type: 'button', class: 'lb-arrow', text: '›', title: 'Next (→)', onclick: () => move(1) }) : null),
    label);
  show();
  return { node, keys, length: list.length };
}

Shell.lightbox = function (assets, index) {
  // The general picture viewer: any list of image assets, starting at index; Esc closes.
  const list = (assets || []).filter((a) => a && a.kind === 'image');
  if (!list.length) return () => {};
  const pager = imagePager(list.slice(index || 0).concat(list.slice(0, index || 0)));
  const close = () => {
    back.remove();
    document.removeEventListener('keydown', onKey);
  };
  const back = Shell.el('div', { class: 'lightbox-back', role: 'dialog', 'aria-modal': 'true' },
    Shell.el('button', { type: 'button', class: 'lb-close', text: '×', title: 'Close (Esc)', onclick: close }),
    pager.node);
  const onKey = (e) => {
    if (e.key === 'Escape') close();
    else pager.keys(e);
  };
  back.addEventListener('click', (e) => { if (e.target === back) close(); });
  document.addEventListener('keydown', onKey);
  document.body.append(back);
  return close;
};

Shell.reviewDialog = async function (job) {
  // The review popup: the review's pictures big, pageable and zoomable, Approve/Redo right inside,
  // Esc closes. Answering asks nothing else — the dialog closes and the job panel shows the resumed steps.
  const review = ((job.meta || {}).review) || {};
  const ids = review.images || [];
  const assets = [];
  for (const id of ids) {
    try { assets.push((await Shell.json(`/api/assets/${encodeURIComponent(id)}`)).asset); }
    catch (_) { /* a deleted review image: the dialog simply shows one less picture */ }
  }
  const pager = imagePager(assets);
  const actions = Shell.el('div', { class: 'row review-actions' });
  // Cancel the whole job (the module stops whatever it started, e.g. the turnaround run waiting on this review)
  actions.append(Shell.el('button', {
    type: 'button', class: 'danger', text: '✕ Cancel', title: 'Cancel this job',
    onclick: () => {
      Shell.post(`/api/jobs/${encodeURIComponent(job.id)}/cancel`, {})
        .then(() => { Shell.toast('Cancelled.'); dlg.close(); Shell.emit('jobs:changed'); if (Shell.kickJobs) Shell.kickJobs(); })
        .catch((error) => Shell.toast(error.message, 'error'));
    } }));
  actions.append(Shell.el('span', { style: 'flex:1' }));
  for (const action of review.actions || ['approve']) {
    actions.append(Shell.el('button', {
      type: 'button', class: action === 'approve' ? 'primary' : '',
      text: action === 'approve' ? '✓ Approve' : `↻ ${action.charAt(0).toUpperCase()}${action.slice(1)}`,
      onclick: () => {
        Shell.answerReview(job, action)
          .then(() => { dlg.close(); Shell.emit('jobs:changed'); })
          .catch((error) => Shell.toast(error.message, 'error'));
      } }));
  }
  const closeBtn = Shell.el('button', { type: 'button', class: 'lb-close', text: '×', title: 'Close (Esc)',
    onclick: () => dlg.close() });
  const dlg = Shell.el('dialog', { class: 'review-dialog' },
    Shell.el('div', { class: 'row' },
      Shell.el('h3', { style: 'flex:1', text: review.title || 'Review' }), closeBtn),
    pager.node,
    actions);
  const onKey = (e) => pager.keys(e);
  // Take the dialog out of the page when it closes: a closed one left in the DOM made the NEXT review's
  // selectors match two dialogs, with the stale (hidden) first, so its pictures never showed.
  dlg.addEventListener('close', () => { document.removeEventListener('keydown', onKey); dlg.remove(); });
  document.addEventListener('keydown', onKey);
  document.body.append(dlg);
  dlg.showModal();
  dlg.addEventListener('click', (e) => { if (e.target === dlg) dlg.close(); });
  return () => dlg.close();
};

/* ---------- uploads, tiny event bus, library picker ---------- */

Shell.bus = new Map();
Shell.on = function (event, fn) {
  if (!Shell.bus.has(event)) Shell.bus.set(event, new Set());
  Shell.bus.get(event).add(fn);
  return () => Shell.bus.get(event).delete(fn);
};
Shell.emit = function (event) {
  for (const fn of Shell.bus.get(event) || []) { try { fn(); } catch (_) {} }
};

/* One file becomes a library asset. tag (optional) asks the server to file it under that library tag,
   which is how a module panel claims an upload for its own Results list. */
Shell.upload = function (file, tag, parent) {
  const headers = { 'X-Filename': encodeURIComponent(file.name), 'Content-Type': 'application/octet-stream' };
  if (tag) headers['X-Tag'] = encodeURIComponent(tag);
  if (parent) headers['X-Parent'] = encodeURIComponent(parent);   // T23: a snapshot files under the model it was taken from
  return fetch('/api/upload', {
    method: 'POST',
    headers,
    body: file,
  }).then(async (response) => {
    let data = null;
    try { data = await response.json(); } catch (_) { /* non-json answer */ }
    if (!response.ok) throw new Error((data && data.error) || `Upload failed (${response.status})`);
    Shell.emit('assets:changed');
    return data.asset;
  });
};

/* A module panel's "Upload a GLB" pair: the button it shows and the hidden file picker it opens. The file
   is uploaded as a mesh asset tagged tag() — the tag is what the panel's own Results filter lists on — the
   running state is written into status, and onDone() repaints the panel's results when the asset lands. */
Shell.meshUpload = function ({ tag, title, status, onDone }) {
  // type=file is what makes the picker a picker (a bare <input> is a text box). It carries no placeholder,
  // so it can't collide with the panels' [placeholder=…] selectors.
  const input = Shell.el('input', { type: 'file', class: 'mesh-upload', accept: '.glb', hidden: true,
    onchange: () => { const file = (input.files || [])[0]; if (file) upload(file); } });
  async function upload(file) {
    try {
      status.textContent = `uploading ${file.name}…`;
      const asset = await Shell.upload(file, tag());
      status.textContent = asset.id;
      Shell.toast(`Uploaded ${file.name} as a mesh asset.`, 'good');
      if (onDone) await onDone(asset);   // the panel may keep working on the asset (Characters turns it to face front)
    } catch (error) {
      status.textContent = '';
      Shell.toast(`Upload of ${file.name} failed: ${error.message}`, 'error');
    }
  }
  return [Shell.el('button', { type: 'button', text: 'Upload a GLB', title, onclick: () => { input.value = ''; input.click(); } }), input];
};

/* The turnaround app's orthographic front render of a model, with the marker geometry the app's own
   marker page uses (bounds, the pixel↔model mapping x = x0 + px·scale / y = y1 − py·scale, and the
   suggested points), through the studio's route — the PNG travels as a data URL, so the page that
   draws pins on it never needs the app's address. A model with no run behind it is imported there
   first, the same import an auto-rig does. */
Shell.frontView = function (assetId, turn) {
  return Shell.post(`/api/assets/${encodeURIComponent(assetId)}/front-view`,
                    turn === null || turn === undefined ? {} : { turn: Number(turn) || 0 });
};

Shell.handleFiles = async function (files) {  for (const file of files) {
    try {
      const asset = await Shell.upload(file);
      const kind = String(asset.kind || 'file');
      const article = /^[aeiou]/i.test(kind) ? 'an' : 'a';   // "as an audio asset", not "as a audio asset"
      Shell.toast(`Uploaded ${file.name} as ${article} ${kind} asset.`);
    } catch (error) {
      Shell.toast(`Upload of ${file.name} failed: ${error.message}`, 'error');
    }
  }
};

Shell.installUploadHooks = function () {
  window.addEventListener('dragover', (e) => {
    if (e.dataTransfer && e.dataTransfer.types.includes('Files')) e.preventDefault();
  });
  window.addEventListener('drop', (e) => {
    if (!e.dataTransfer || !e.dataTransfer.files.length) return;
    e.preventDefault();
    Shell.handleFiles([...e.dataTransfer.files]);
  });
  window.addEventListener('paste', (e) => {
    const files = e.clipboardData ? [...e.clipboardData.files] : [];
    if (files.length) Shell.handleFiles(files);
  });
};

Shell.pick = function (kind) {
  return new Promise((resolve) => {
    let done = false;
    const grid = Shell.el('div', { class: 'grid' });
    const search = Shell.el('input', { type: 'text', placeholder: 'Search the library…', flex: '1' });
    const finish = (value) => { if (!done) { done = true; resolve(value); close(); } };
    const load = async () => {
      const params = new URLSearchParams({ limit: '60' });
      if (kind) params.set('kind', kind);
      if (search.value.trim()) params.set('q', search.value.trim());
      grid.replaceChildren(Shell.el('p', { class: 'empty', text: 'Loading…' }));
      try {
        const assets = await Shell.json(`/api/assets?${params}`).then((data) => data.assets);
        grid.replaceChildren();
        if (!assets.length) grid.append(Shell.el('p', { class: 'empty', text: 'Nothing found.' }));
        for (const asset of assets) grid.append(Shell.namedThumb(asset, (picked) => finish(picked.id)));
      } catch (error) {
        grid.replaceChildren(Shell.el('p', { class: 'message error', text: error.message }));
      }
    };
    search.addEventListener('input', load);
    const close = Shell.modal(
      Shell.el('div', { class: 'view' },
        Shell.el('div', { class: 'row' },
          Shell.el('h3', { text: kind ? `Pick a ${kind}` : 'Pick an asset' }),
          search,
          Shell.el('button', { type: 'button', text: 'Cancel', onclick: () => finish(null) })),
        grid),
      () => finish(null));
    load();
  });
};

/* ---------- thumbnails and previews ---------- */

/* The one name every view shows for an asset: @ingredient, song title, given name, the start of the
   prompt, the uploaded file name, and only then the id. */
Shell.assetName = function (asset) {
  const meta = asset.meta || {}, params = asset.params || {};
  if (asset.ingredient_name) return `@${asset.ingredient_name}`;
  // one turnaround run makes several models (shape, textures, rigged): the run's name alone can't tell them apart
  if (meta.turnaround_run && meta.label) return `${params.name || meta.turnaround_run} · ${meta.label}`;
  if (meta.song && meta.song.title) return String(meta.song.title);
  if (meta.title) return String(meta.title);
  if (params.name) return String(params.name);
  const prompt = String(asset.prompt || params.prompt || params.text || params.idea || '').trim();
  if (prompt) return prompt.length > 48 ? `${prompt.slice(0, 46)}…` : prompt;
  if (params.source) return String(params.source);
  if (meta.label) return String(meta.label);
  return asset.id;
};

/* "Place rig markers" for a model that came from a turnaround run. It never leaves the studio: it opens the model's
   creation at the Mesh tab's Rig step with the point editor up (#m/mesh/rig/<root>). From there "Next: Rig & animate"
   rigs it and opens the player (clips + Mixamo library), and Done lands back on the creation's Preview. */
Shell.markersLink = function (asset) {
  const meta = asset.meta || {};
  if (!meta.turnaround_run || !meta.version) return Shell.el('span');
  return Shell.el('a', { href: `#m/mesh/rig/${encodeURIComponent(meta.group || asset.id)}`, class: 'place-markers',
    title: 'Place chin, groin, elbows, wrists and knees yourself, like Mixamo, in the Rig step; Done brings you back here' },
    'Place rig markers');
};

/* Ask the turnaround app for a model's rig and its starter animations (the characters job does it; its
   import lands under that model). Shared by the 3D stage bar and by a turned rigged model's toast — the
   toast names the model the rigged file came from, since a rigged asset itself is never rigged twice. */
Shell.rigModel = function (assetId, prompt) {
  return Shell.submitJob({ module: 'characters', action: 'autorig', inputs: [assetId],
                           prompt: prompt || assetId })
    .then((job) => {
      if (!job.duplicate) Shell.toast(`Rigging ${assetId} in the turnaround app — the job panel follows it.`);
      location.hash = `#job/${encodeURIComponent(job.id)}`;
      return job;
    });
};

/* The "Turn" group the 3D views show next to their download links: the box rotates the model's file about
   its vertical axis (⟲/⟳ as seen from above) and re-renders its thumbnails, so the tiles, the previews and
   the viewer all show it facing the way it now does. onTurned() reloads whatever is showing the file.
   A rigged model's rig and animations were built facing the old way: the toast says so and offers Rig it
   again (the turnaround app's copy of the model turns with it, and its stale rig is set aside there). */
Shell.turnButtons = function (asset, opts = {}) {
  // A left quarter turn is a 270° right one: the box turns by 90, 180, or 270 degrees about +Y.
  const turns = [[270, '⟲ 90°', '90° left', 'Turn the model a quarter turn left (seen from above)'],
                 [180, '180°', '180°', 'Turn the model around: it faces the other way'],
                 [90, '⟳ 90°', '90° right', 'Turn the model a quarter turn right (seen from above)']];
  const buttons = [];
  const go = (degrees, note) => {
    for (const each of buttons) each.disabled = true;   // one turn at a time (the file is rewritten in place)
    Shell.post(`/api/assets/${encodeURIComponent(asset.id)}/turn`, { degrees })
      .then((data) => {
        for (const each of buttons) each.disabled = false;
        Shell.emit('assets:changed');   // the library's tiles redraw with the model's new picture
        if (opts.onTurned) opts.onTurned(data);
        if (opts.rigged) {
          Shell.toast(`Turned ${note}. Its rig and animations were built facing the old way — rig it again.`,
                      'good', {
                        label: 'Rig it',
                        onclick: () => {
                          const model = (asset.parents || [])[0] || asset.id;   // the rig is redone on the model it came from
                          Shell.rigModel(model, (asset.meta || {}).label || model)
                            .catch((error) => Shell.toast(error.message, 'error'));
                        },
                      });
        } else {
          Shell.toast(data.note ? `Turned ${note}. ${data.note}` : `Turned ${note}.`, data.note ? 'error' : 'good');
        }
      })
      .catch((error) => {
        for (const each of buttons) each.disabled = false;
        Shell.toast(error.message, 'error');
      });
  };
  return Shell.el('span', { class: 'row turn-group' },
    Shell.el('span', { class: 'label', text: 'Turn' }),
    ...turns.map(([degrees, label, note, title]) => {
      const button = Shell.el('button', { type: 'button', text: label, title, onclick: () => go(degrees, note) });
      buttons.push(button);
      return button;
    }));
};

/* Delete an asset after a confirm: it leaves the library (its files go to data/trash/<id>/ on the box). */
Shell.deleteAsset = function (asset, onDone) {
  const name = Shell.assetName(asset);
  if (!window.confirm(`Delete “${name}”?\n\nIt disappears from the studio. Its files are kept in the box's trash folder.`)) return;
  Shell.post(`/api/assets/${encodeURIComponent(asset.id)}/delete`, {})
    .then(() => { Shell.toast(`Deleted ${name}`); Shell.emit('assets:changed'); if (onDone) onDone(asset); })
    .catch((error) => Shell.toast(error.message, 'error'));
};

/* The History drawer of a creation: its other files, newest first, each with its age, the day the box will
trash it, and the three things you can do to it (Keep / Make current / Delete). The creations grid and the
characters panel both open one inside their own card: box gets a .history child, and clicking again closes it. */
Shell.creationHistory = function (card, box) {
  const existing = box.querySelector('.history');
  if (existing) { existing.remove(); box.classList.remove('open'); return; }
  const drawer = Shell.el('div', { class: 'history' });
  const rows = Shell.el('div', { class: 'history-rows' });

  async function fill() {
    rows.replaceChildren();
    let data;
    try {
      data = await Shell.json(`/api/groups/${encodeURIComponent(card.group)}`);
    } catch (error) {
      rows.append(Shell.el('p', { class: 'muted', text: error.message }));
      return;
    }
    const draftDays = Number(data.draft_days || 0);
    for (const item of data.assets) {
      const asset = item.asset;
      if (item.roles.includes('current') && !item.roles.includes('draft')) continue;   // the card shows that one
      const meta = asset.meta || {};
      const roles = item.roles.filter((role) => role !== 'plain');
      const at = Number(meta.drafted_at || 0);
      const left = meta.draft && draftDays && at ? Math.ceil(draftDays - (Date.now() / 1000 - at) / 86400) : null;
      const note = [item.reason, `${Shell.timeAgo(Math.max(0, Date.now() / 1000 - Number(asset.created || 0)))} old`]
        .concat(left !== null ? [left > 0 ? `trashed in ${left} day${left === 1 ? '' : 's'}` : 'due for the trash'] : [])
        .join(' · ');
      rows.append(Shell.el('div', { class: 'history-row' },
        Shell.el('figure', { class: 'mini' }, Shell.thumb(asset, (each) => Shell.openAsset(each.id)),
          Shell.el('figcaption', { text: roles.length ? roles.join(' + ') : asset.kind })),
        Shell.el('div', { class: 'history-info' },
          Shell.el('span', { class: 'history-name', text: Shell.assetName(asset), title: asset.id }),
          Shell.el('span', { class: 'muted mono-sm', text: note })),
        Shell.el('div', { class: 'history-actions' },
          Shell.el('button', { type: 'button', class: 'chip', text: meta.keep ? 'Unkeep' : 'Keep',
            onclick: (event) => {
              event.stopPropagation();
              Shell.post(`/api/assets/${encodeURIComponent(asset.id)}/keep`, { keep: !meta.keep })
                .then(() => { Shell.emit('assets:changed'); fill(); })
                .catch((error) => Shell.toast(error.message, 'error'));
            } }),
          meta.draft && asset.kind === card.kind
            ? Shell.el('button', { type: 'button', class: 'chip', text: 'Make current',
                onclick: (event) => {
                  event.stopPropagation();
                  Shell.post(`/api/assets/${encodeURIComponent(asset.id)}/restore`, {})
                    .then(() => {
                      Shell.toast(`${Shell.assetName(asset)} is the current one.`, 'good');
                      Shell.emit('assets:changed');
                      fill();
                    })
                    .catch((error) => Shell.toast(error.message, 'error'));
                } })
            : null,
          Shell.el('button', { type: 'button', class: 'chip', text: 'Delete',
            onclick: (event) => { event.stopPropagation(); Shell.deleteAsset(asset, () => fill()); } }))));
    }
    if (!rows.children.length) rows.append(Shell.el('p', { class: 'muted', text: 'Nothing else in this creation.' }));
  }

  drawer.append(Shell.el('div', { class: 'history-head' },
    Shell.el('span', { class: 'label', text: 'History' }),
    Shell.el('button', { type: 'button', class: 'chip', text: 'close',
      onclick: () => { drawer.remove(); box.classList.remove('open'); } })));
  drawer.append(rows);
  box.append(drawer);
  box.classList.add('open');
  fill();
};

/* The ✕ in a tile's top-right corner (not a button inside the tile's button: a separate, overlaid one). */
Shell.deleteX = function (asset, onDone) {
  return Shell.el('button', { type: 'button', class: 'tile-x', title: 'Delete', 'aria-label': `Delete ${Shell.assetName(asset)}`,
    text: '✕', onclick: (e) => { e.stopPropagation(); e.preventDefault(); Shell.deleteAsset(asset, onDone); } });
};

/* A tile with its name under it (library grid, picker). opts.onDelete adds the ✕ (called after a delete). */
Shell.namedThumb = function (asset, onclick, opts = {}) {
  const name = Shell.assetName(asset);
  const figure = Shell.el('figure', { class: 'named-thumb' }, Shell.thumb(asset, onclick),
    Shell.el('figcaption', { text: name, title: name }));
  if (opts.onDelete) figure.append(Shell.deleteX(asset, opts.onDelete));
  return figure;
};

Shell.thumb = function (asset, onclick) {
  const src = `/files/${encodeURIComponent(asset.id)}`;
  const tag = Shell.el('span', { class: 'tag', text: asset.kind });
  const tile = Shell.el('button', { class: 'thumb', type: 'button', title: asset.prompt || asset.id,
    onclick: () => onclick(asset) });
  if (asset.kind === 'image') {
    tile.append(Shell.el('img', { src, alt: '', loading: 'lazy' }));
  } else if (asset.kind === 'video') {
    if (asset.meta && asset.meta.poster) {
      tile.append(Shell.el('img', { src: `${src}?poster=1`, alt: '', loading: 'lazy' }));
    } else {   // a clip with no poster yet (no ffmpeg on this box): the old hover-preview tile
      const video = Shell.el('video', { src, playsinline: true, preload: 'metadata', loop: true });
      video.muted = true;
      tile.addEventListener('mouseenter', () => { video.currentTime = 0; video.play().catch(() => {}); });
      tile.addEventListener('mouseleave', () => video.pause());
      tile.append(video);
    }
  } else if (asset.kind === 'audio') {
    const audio = Shell.el('audio', { src, preload: 'metadata', hidden: true });
    audio.addEventListener('loadedmetadata', () => {
      const seconds = Math.round(Number(audio.duration) || 0);
      tag.textContent = seconds ? `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}` : asset.kind;
    });
    tile.append(Shell.el('span', { class: 'ph', text: '♪' }), audio);
  } else if (asset.kind === 'mesh') {
    // The server renders every mesh to a picture (studio/thumbs.py); the cube only shows until it's ready.
    if (asset.meta && asset.meta.thumb) {
      tile.append(Shell.el('img', { class: 'mesh-thumb', src: `${src}?thumb=1`, alt: '', loading: 'lazy' }));
    } else {
      tile.append(Shell.cube());
    }
    if (asset.meta && asset.meta.rigged) tile.append(Shell.el('span', { class: 'rig', text: 'rigged' }));
  } else {
    tile.append(Shell.el('span', { class: 'ph', text: Shell.kindIcon(asset.kind) }));
  }
  tile.append(tag);
  if (asset.favorite) tile.append(Shell.el('span', { class: 'fav', text: '★' }));
  return tile;
};

Shell.preview = function (asset) {
  const box = Shell.el('div', { class: 'preview' });
  const src = `/files/${encodeURIComponent(asset.id)}`;
  if (asset.kind === 'image') {
    const img = Shell.el('img', { src, alt: '', title: 'Click to zoom 1:1, ←/→ to page' });
    img.addEventListener('click', () => Shell.lightbox([asset], 0));
    box.append(img);
  } else if (asset.kind === 'video') {
    box.append(Shell.el('video', { src, controls: true, playsinline: true, preload: 'metadata',
      poster: asset.meta && asset.meta.poster ? `${src}?poster=1` : null }));
  } else if (asset.kind === 'audio') {
    box.append(Shell.el('audio', { src, controls: true, preload: 'metadata' }));
  } else if (asset.kind === 'mesh') {
    box.append(Shell.viewer3d ? Shell.viewer3d(asset) : Shell.el('div', { class: 'row' }, Shell.cube(),
      Shell.el('a', { href: src, download: asset.id }, 'Download the 3D model'),
      Shell.el('a', { href: `/files/${encodeURIComponent(asset.id)}?format=obj`, download: `${asset.id}.obj.zip`, title: 'OBJ + MTL + textures in a ZIP (Mixamo, Blender, most 3D tools). The first download of a big model takes a little while.' }, 'Download as OBJ (.zip)')));
  } else if (asset.kind === 'text') {
    const pre = Shell.el('pre', { class: 'text-preview', text: 'Loading…' });
    box.append(pre);
    fetch(src).then((r) => r.text()).then((text) => {
      pre.textContent = text.length > 8000 ? `${text.slice(0, 8000)}\n… (truncated)` : text;
    }).catch(() => { pre.textContent = "Can't read this file."; });
  } else {
    box.append(Shell.el('div', { class: 'row' }, Shell.el('span', { class: 'ph', text: Shell.kindIcon(asset.kind) }),
      Shell.el('a', { href: src, download: asset.id }, 'Download the file')));
  }
  return box;
};

/* The detail panel's preview: a fixed 4:3 snapshot box — image for an image, the poster for a video,
   the cached mesh snapshot for a mesh, the player for audio. No live WebGL here: the live viewer lives
   in the center asset view only, so a mesh never grows a canvas that overlaps the params below it. */
Shell.snapshot = function (asset) {
  const src = `/files/${encodeURIComponent(asset.id)}`;
  if (asset.kind === "image") {
    const img = Shell.el("img", { src, alt: "", title: "Click to zoom 1:1" });
    img.addEventListener("click", () => Shell.lightbox([asset], 0));
    return Shell.el("div", { class: "preview preview-fixed43" }, img);
  }
  if (asset.kind === "video") {
    if (asset.meta && asset.meta.poster) {
      return Shell.el("div", { class: "preview preview-fixed43" },
        Shell.el("img", { src: `${src}?poster=1`, alt: "", title: "poster frame" }));
    }
    return Shell.el("div", { class: "preview preview-fixed43" },
      Shell.el("video", { src, controls: true, playsinline: true, preload: "metadata" }));
  }
  if (asset.kind === "audio") {
    return Shell.el("div", { class: "preview preview-fixed43" },
      Shell.el("audio", { src, controls: true, preload: "metadata" }));
  }
  if (asset.kind === "mesh") {
    const rendered = asset.meta && (asset.meta.views || asset.meta.thumb);
    if (rendered) {   // the server's render: the front/left/back/right strip, else the 3/4 view
      return Shell.el("div", { class: "preview preview-fixed43 mesh-render" },
        Shell.el("img", { src: `${src}?${asset.meta.views ? "views" : "thumb"}=1`, alt: "", title: "rendered views" }));
    }
    const box = Shell.el("div", { class: "preview preview-fixed43" }, Shell.cube());
    if (Shell.meshSnapshot) {
      Shell.meshSnapshot(asset).then((data) => {
        if (data && box.isConnected) box.replaceChildren(Shell.el("img", { src: data, alt: "" }));
      }).catch(() => { /* the cube stays: no snapshot for this mesh */ });
    }
    return box;
  }
  return Shell.preview(asset);   // text and files keep their own (non-4:3) preview
};

/* ---------- the 3D stage bar (Tripo / Meshy): Shape → Texture → Rig → Animate ---------- */

function stageSlot(title, state, note, actions) {
  // state: 'done' | 'out' (out of date) | 'todo' (not run) | 'off' (greyed, with the reason)
  const marks = { done: '✓', out: '⟳', todo: '·', off: '—' };
  const chipClass = { done: 'done', out: 'failed', todo: 'kind', off: 'kind' };
  return Shell.el('div', { class: 'stage' },
    Shell.el('span', { class: `chip ${chipClass[state]}`, text: `${marks[state]} ${title}` }),
    note ? Shell.el('span', { class: 'mono-sm muted', text: note }) : null,
    actions && actions.length ? Shell.el('div', { class: 'row' }, ...actions) : null);
}

Shell.stageBar = function (asset, parents, children) {
  // From lineage, not flags: a mesh whose child is a mesh painted later is "out of date" for Texture.
  const meta = asset.meta || {}, params = asset.params || {};
  const meshKids = (children || []).filter((child) => child.kind === 'mesh');
  const shapeDone = meta.model === 'hunyuan3d' || meta.turnaround_run || params.action;
  // turnaround models say it in the file name: textured_pbr.glb, rigged/textured_hybrid.glb, ...
  const textureDone = meta.painter || meta.textured || meta.label === 'textured' || /(^|\/)textured/.test(meta.version || '');
  const textureNewer = meshKids.some((child) => (child.meta && (child.meta.painter || child.meta.textured))
    && (child.created || 0) >= (asset.created || 0));
  const shapeActions = [Shell.el('button', { type: 'button', text: 'Open in Objects',
    onclick: () => Shell.openModule('objects') })];
  const retexture = Shell.el('button', { type: 'button', text: 'Retexture', onclick: async () => {
    const imageId = await Shell.pick('image');
    if (!imageId) return;
    try {
      const job = await Shell.submitJob({ module: 'objects', action: 'retexture',
                                          inputs: [asset.id, imageId], name: asset.ingredient_name || '' });
      if (!job.duplicate) Shell.toast(`Retexture job ${job.id} queued — a new mesh will join this asset's children.`);
    } catch (error) { Shell.toast(error.message, 'error'); }
  } });
  const inCharacters = Shell.el('button', { type: 'button', text: 'Open in Characters',
    onclick: () => Shell.openModule('characters') });
  // The rig lives in the turnaround app: this box asks for it with a characters job and follows it in the panel.
  const rigIt = Shell.el('button', { type: 'button', text: 'Rig it',
    title: 'The turnaround app rigs this model and adds its starter animations (about a minute)',
    onclick: () => {
      rigIt.disabled = true;   // one click, one job (the server also hands back an already-queued twin)
      Shell.rigModel(asset.id, asset.ingredient_name || meta.label || asset.id)
        .catch((error) => { rigIt.disabled = false; Shell.toast(error.message, 'error'); });
    } });
  const animate = Shell.el('button', { type: 'button', text: '▶ Animate',
    title: 'The Animate view: play the model\'s clips, retarget the Mixamo library, export clips as a new model',
    onclick: () => Shell.openAsset(asset.id) });
  const canRig = !!(meta.turnaround_run && meta.version);
  const slots = [
    shapeDone
      ? stageSlot('Shape', 'done', 'made here', [])
      : stageSlot('Shape', 'off', 'this mesh was imported, not shaped on this box', shapeActions),
    textureDone
      ? stageSlot('Texture', 'done', meta.painter || (meta.engine ? `${meta.engine} texture` : 'textured'), [retexture])
      : textureNewer
        ? stageSlot('Texture', 'out', 'a newer textured mesh was made from this one', [retexture])
        : stageSlot('Texture', 'todo', 'no texture step ran on this mesh', [retexture]),
    meta.rigged
      ? stageSlot('Rig', 'done', 'rigged', [animate])
      : canRig
        ? stageSlot('Rig', 'todo', 'this model has no rigged version yet', [rigIt])
        : stageSlot('Rig', 'off', 'rigging lives in the Characters module', [inCharacters]),
    meta.animated
      ? stageSlot('Animate', 'done', 'animated', [animate])
      : meta.rigged
        ? stageSlot('Animate', 'todo', 'open the Animate view', [animate])
        : stageSlot('Animate', 'off', 'needs a rig: rig and animate in Characters',
                    [canRig ? rigIt : inCharacters]),
  ];
  return Shell.el('div', { class: 'stagebar' }, ...slots);
};

Shell.mountStageBar = function (card, asset) {
  // The bar needs the lineage graph, so it fills in after the two list calls answer.
  (async () => {
    try {
      const parents = await Promise.all((asset.parents || []).map((pid) =>
        Shell.json(`/api/assets/${encodeURIComponent(pid)}`).then((d) => d.asset).catch(() => null)));
      const children = await Shell.json(`/api/assets?parent=${encodeURIComponent(asset.id)}&limit=60`)
        .then((d) => d.assets);
      card.replaceChildren(Shell.el('span', { class: 'label', text: '3D stages' }),
        Shell.stageBar(asset, parents.filter(Boolean), children));
    } catch (error) {
      card.replaceChildren(Shell.el('span', { class: 'label', text: '3D stages' }),
        Shell.el('p', { class: 'muted', text: error.message }));
    }
  })();
  return card;
};

/* ---------- the shared Look controls (T23) ---------- */

/* The Look a preview shows with: lighting preset, one light-direction slider, a background swatch,
   floor grid and shadow, a material filter, and a Snapshot that keeps the look as an image asset.
   The chosen look lives in localStorage per viewer (the browser, not the model): the same browser
   opens every preview with the look it last played with. The row is built here once (Shell.lookRow)
   and both preview bodies apply it through their own setLook — the player and the plain viewer. */

const LOOK_KEY = 'studio.preview.look';

/* Presets in today's light units: the plain viewer's RoomEnvironment (env) and the player's key/fill.
   Flat kills the environment and lights from every side at once; Rim adds a strong back light. */
Shell.LOOK_LIGHTS = {
  studio: { label: 'Studio', key: 1.5, keyColour: 0xffffff, fill: 0.35, fillColour: 0xffffff, rim: 0, ambient: 0, env: true, shadow: true },
  soft:   { label: 'Soft', key: 0.9, keyColour: 0xffffff, fill: 0.7, fillColour: 0xffffff, rim: 0, ambient: 0.2, env: true, shadow: false },
  sunset: { label: 'Sunset', key: 1.4, keyColour: 0xffb066, fill: 0.5, fillColour: 0x5f80b4, rim: 0.15, ambient: 0.08, env: true, shadow: true },
  rim:    { label: 'Rim', key: 0.3, keyColour: 0xffffff, fill: 0.1, fillColour: 0xffffff, rim: 2.4, ambient: 0.12, env: true, shadow: true },
  flat:   { label: 'Flat', key: 0, keyColour: 0xffffff, fill: 0, fillColour: 0xffffff, rim: 0, ambient: 1.15, env: false, shadow: false },
};

/* Backgrounds are CSS behind the canvas (both renderers draw with alpha), so the panel's --stage
   colour stays the default and the checker reads as transparency. */
Shell.LOOK_BACKGROUNDS = {
  grey:     { label: 'Studio grey', css: '' },
  white:    { label: 'White', css: '#ffffff' },
  black:    { label: 'Black', css: '#111111' },
  gradient: { label: 'Gradient', css: 'linear-gradient(180deg, #29486f 0%, #dfeaf2 100%)' },
  checker:  { label: 'Transparent', css: 'repeating-conic-gradient(#c2c8cf 0% 25%, #e9edf1 0% 50%) 0 0 / 22px 22px' },
};

Shell.defaultLook = function () {
  return { preset: 'studio', angle: 0, background: 'grey', grid: true, shadow: true, filter: 'normal' };
};

Shell.loadLook = function () {
  const look = Shell.defaultLook();
  try { Object.assign(look, JSON.parse(localStorage.getItem(LOOK_KEY) || '{}')); } catch (_) { /* private window */ }
  if (!Shell.LOOK_LIGHTS[look.preset]) look.preset = 'studio';
  if (!Shell.LOOK_BACKGROUNDS[look.background]) look.background = 'grey';
  if (!['normal', 'toon', 'clay', 'wireframe', 'normals'].includes(look.filter)) look.filter = 'normal';
  look.angle = Number(look.angle) || 0;
  return look;
};
Shell.saveLook = function (look) {
  try { localStorage.setItem(LOOK_KEY, JSON.stringify(look)); } catch (_) { /* private window */ }
};

/* ---------- material filters (shared by the viewer and the player) ---------- */

let toonGradient = null;
Shell.lookGradientMap = function () {   // the 4-step toon ramp, made once
  if (!toonGradient) {
    const THREE = window.THREE;
    const steps = new Uint8Array([60, 120, 185, 245]);
    toonGradient = new THREE.DataTexture(steps, steps.length, 1, THREE.RedFormat);
    toonGradient.minFilter = THREE.NearestFilter;
    toonGradient.magFilter = THREE.NearestFilter;
    toonGradient.generateMipmaps = false;
    toonGradient.needsUpdate = true;
  }
  return toonGradient;
};

/* Swap the model's materials, keeping the originals so Normal restores them exactly. Toon keeps the
   base colour texture and adds an inverted-hull outline (a BackSide copy, bound to the same skeleton
   so it follows a rigged, animating mesh). Wireframe toggles the originals' own flag. */
Shell.lookApplyFilter = function (group, filter) {
  const THREE = window.THREE;
  if (!group) return;
  let store = group.userData.lookMaterials;
  if (!store) {
    store = { original: [], outlines: [], made: [] };
    group.traverse((node) => {
      /* A model saved without normals draws only with the loader's flat-shaded material; every look material (and
         the toon outline, pushed out along them) needs them, or the model comes out black. Work them out once. */
      if (node.isMesh && node.geometry && !node.geometry.attributes.normal) node.geometry.computeVertexNormals();
      if (node.isMesh && node.material && !node.userData.lookHull) {
        store.original.push([node, Array.isArray(node.material) ? node.material.slice() : [node.material]]);
      }
    });
    group.userData.lookMaterials = store;
  }
  store.filter = filter;
  for (const hull of store.outlines) hull.removeFromParent();
  store.outlines = [];
  for (const material of store.made) material.dispose();
  store.made = [];
  for (const [node, materials] of store.original) {
    for (const material of materials) material.wireframe = false;
    node.material = materials.length === 1 ? materials[0] : materials.slice();
  }
  if (filter === 'wireframe') {
    for (const [, materials] of store.original) for (const material of materials) material.wireframe = true;
    return;
  }
  if (filter === 'normal') return;
  let outlineMaterial = null;
  if (filter === 'toon') {
    /* The outline is an inverted hull pushed out along the vertex normals by a fixed share of the model's
       size. Scaling a copy instead grows it about the file's origin, which on a Pixal3D model is far from
       the body: the dark copy then lands in front of the model and hides it. */
    const box = new THREE.Box3().setFromObject(group);
    const width = Math.max(box.getSize(new THREE.Vector3()).length() * 0.0035, 1e-4);
    outlineMaterial = new THREE.MeshBasicMaterial({ color: 0x10161f, side: THREE.BackSide, toneMapped: false });
    outlineMaterial.onBeforeCompile = (shader) => {
      shader.uniforms.outlineWidth = { value: width };
      shader.vertexShader = 'uniform float outlineWidth;\n' + shader.vertexShader.replace('#include <begin_vertex>',
        '#include <begin_vertex>\ntransformed += normalize(normal) * outlineWidth;');
    };
  }
  if (outlineMaterial) store.made.push(outlineMaterial);
  /* A mesh with one material must get one material back, not a one-item list: three.js draws a material
     list only through geometry groups, and a single-material model (every Pixal3D one) has none — it then
     silently draws nothing, which is what Clay, Wireframe's restore and Normals did. */
  const one = (list) => (list.length === 1 ? list[0] : list);
  for (const [node, materials] of store.original) {
    if (filter === 'toon') {
      node.material = materials.map((base) => {
        const toon = new THREE.MeshToonMaterial({ gradientMap: Shell.lookGradientMap(),
          color: base.color ? base.color.clone() : new THREE.Color(0xcccccc) });
        if (base.map) toon.map = base.map;
        toon.needsUpdate = true;
        store.made.push(toon);
        return toon;
      });
      node.material = one(node.material);
    } else if (filter === 'clay') {
      const clays = materials.map(() => new THREE.MeshStandardMaterial({ color: 0x868d96, roughness: 0.85, metalness: 0, envMapIntensity: 0.35 }));
      store.made.push(...clays);
      node.material = one(clays);
    } else if (filter === 'normals') {
      const normals = materials.map(() => new THREE.MeshNormalMaterial());
      store.made.push(...normals);
      node.material = one(normals);
    }
  }
  if (!outlineMaterial) return;
  group.traverse((node) => {
    if (!node.isMesh || node.userData.lookHull) return;
    // A skinned mesh needs a SkinnedMesh hull (bind() lives there): the outline then deforms with
    // the same bones, so it follows a rigged, animating model.
    const hull = node.isSkinnedMesh
      ? new THREE.SkinnedMesh(node.geometry, outlineMaterial)
      : new THREE.Mesh(node.geometry, outlineMaterial);
    hull.userData.lookHull = true;
    hull.castShadow = false; hull.receiveShadow = false; hull.frustumCulled = false;
    // r147's bind is bind(skeleton, bindMatrix): the bind matrix, not the bind mode string.
    if (node.isSkinnedMesh && node.skeleton) hull.bind(node.skeleton, node.bindMatrix);
    node.add(hull);
    store.outlines.push(hull);
  });
};

/* A look probe the tests read: mesh and material counts, and how many carry a colour map. */
Shell.lookProbe = function (group) {
  const stats = { meshes: 0, materials: 0, maps: 0, toon: 0, filter: null };
  if (group) {
    group.traverse((node) => {
      if (!node.isMesh || node.userData.lookHull) return;
      stats.meshes += 1;
      const materials = Array.isArray(node.material) ? node.material : [node.material];
      for (const material of materials) {
        stats.materials += 1;
        if (material.map) stats.maps += 1;
        if (material.isMeshToonMaterial) stats.toon += 1;
      }
    });
    stats.filter = (group.userData.lookMaterials && group.userData.lookMaterials.filter) || 'normal';
  }
  return stats;
};

/* ---------- the Look row ---------- */

const lookChip = (name, pressed, onclick) => Shell.el('button', { type: 'button', class: 'chip look-chip',
  role: 'radio', 'aria-checked': String(pressed), 'aria-pressed': String(pressed), text: name, onclick });

/* The row: quiet controls under the 3D body. On phones it collapses to one "Look…" button that
   opens the controls in place (no sideways growth). The row hands every change to the body's
   setLook (the body queues it until its model is ready) and saves it per viewer. */
Shell.lookRow = function (body, asset) {
  const look = Shell.loadLook();
  const lightChips = [];
  const lightRow = Shell.el('div', { class: 'row look-set', role: 'radiogroup', 'aria-label': 'Lighting preset' },
    ...Object.keys(Shell.LOOK_LIGHTS).map((key) => {
      const chip = lookChip(Shell.LOOK_LIGHTS[key].label, key === look.preset, () => { look.preset = key; apply(); });
      chip.dataset.lookpreset = key;
      lightChips.push([key, chip]);
      return chip;
    }));
  const angle = Shell.el('input', { type: 'range', class: 'look-angle', min: '0', max: '360', step: '10',
    value: String(look.angle), 'aria-label': 'Light direction', title: 'Turn the light around the model' });
  const bgSwatches = [];
  const bgRow = Shell.el('div', { class: 'row look-set', role: 'radiogroup', 'aria-label': 'Background' },
    ...Object.keys(Shell.LOOK_BACKGROUNDS).map((key) => {
      const bg = Shell.LOOK_BACKGROUNDS[key];
      const swatch = Shell.el('button', { type: 'button', class: 'look-swatch', role: 'radio',
        'aria-checked': String(key === look.background), title: bg.label, 'aria-label': bg.label,
        style: bg.css ? `background:${bg.css}` : 'background:var(--stage)',
        onclick: () => { look.background = key; apply(); } });
      swatch.dataset.lookbg = key;
      bgSwatches.push([key, swatch]);
      return swatch;
    }));
  const gridBox = Shell.el('input', { type: 'checkbox', class: 'look-grid', checked: look.grid !== false,
    onchange: () => { look.grid = gridBox.checked; apply(); } });
  const shadowBox = Shell.el('input', { type: 'checkbox', class: 'look-shadow', checked: look.shadow !== false,
    onchange: () => { look.shadow = shadowBox.checked; apply(); } });
  const filterChips = [];
  const filterRow = Shell.el('div', { class: 'row look-set', role: 'radiogroup', 'aria-label': 'Look filter' },
    ...[['normal', 'Default'], ['toon', 'Toon'], ['clay', 'Clay'], ['wireframe', 'Wireframe'], ['normals', 'Normals']]
      .map(([key, name]) => {
        const chip = lookChip(name, key === look.filter, () => { look.filter = key; apply(); });
        chip.dataset.lookfilter = key;
        filterChips.push([key, chip]);
        return chip;
      }));
  const snap = Shell.el('button', { type: 'button', class: 'look-snapshot', text: 'Snapshot',
    title: 'Save this view as a picture in the library, made from this model',
    onclick: () => {
      snap.disabled = true;
      Shell.lookSnapshot(body, asset).finally(() => { snap.disabled = false; });
    } });
  const controls = Shell.el('div', { class: 'row look-controls' },
    Shell.el('span', { class: 'label', text: 'Light' }), lightRow, angle,
    Shell.el('span', { class: 'label', text: 'Backdrop' }), bgRow,
    gridBox, Shell.el('span', { class: 'label', text: 'Grid' }),
    shadowBox, Shell.el('span', { class: 'label', text: 'Shadow' }),
    Shell.el('span', { class: 'label', text: 'Look' }), filterRow, snap);
  const open = Shell.el('button', { type: 'button', class: 'look-open', text: 'Look…',
    'aria-expanded': 'false', title: 'Show the look controls' });
  const row = Shell.el('div', { class: 'row preview3d-look' }, open, controls);
  open.addEventListener('click', () => {
    open.setAttribute('aria-expanded', String(row.classList.toggle('open')));
  });
  function apply() {
    if (body.setLook) body.setLook({ ...look });
    Shell.saveLook(look);
    for (const [key, chip] of lightChips) { const on = key === look.preset; chip.setAttribute('aria-pressed', String(on)); chip.setAttribute('aria-checked', String(on)); }
    for (const [key, swatch] of bgSwatches) swatch.setAttribute('aria-checked', String(key === look.background));
    for (const [key, chip] of filterChips) { const on = key === look.filter; chip.setAttribute('aria-pressed', String(on)); chip.setAttribute('aria-checked', String(on)); }
    gridBox.checked = look.grid !== false;
    shadowBox.checked = look.shadow !== false;
  }
  angle.addEventListener('input', () => { look.angle = Number(angle.value) || 0; apply(); });
  apply();   // the saved look goes on the body at once (the body queues it until its model is ready)
  return row;
};

/* Snapshot: the canvas as it stands, kept as a library image asset made from this model. */
Shell.lookSnapshot = async function (body, asset) {
  const data = body.snapshot ? body.snapshot() : null;
  if (!data) { Shell.toast('Nothing to capture yet.', 'error'); return null; }
  try {
    const blob = await (await fetch(data)).blob();
    const file = new File([blob], `${asset.id}-look.png`, { type: 'image/png' });
    const made = await Shell.upload(file, null, asset.id);
    // A parented upload joins the model's creation as a draft (T17); a look is meant to be kept, so pin it.
    const pinned = await Shell.post(`/api/assets/${encodeURIComponent(made.id)}/keep`, { keep: true });
    Shell.toast(`Look saved as ${pinned.asset.id}.`);
    return pinned.asset;
  } catch (error) {
    Shell.toast(`Snapshot failed: ${error.message}`, 'error');
    return null;
  }
};

/* ---------- the model quality line (T24) ---------- */

/* The model quality stage (the turnaround app's model_qa.py) fixes and checks every model twice — after
   the build, after the rigging — and the app reports what it did with the run. The studio passes that
   report through (GET /api/assets/<id>/qa); these two pieces are how a page shows it: one quiet line,
   opening into the checks and the fixes. A hard failure never reaches a page (it fails the build), so
   only ✓ and ⚠ appear. Any tab with a model can use them: Shell.qaReport(asset) then Shell.qaBadge(report). */

Shell.qaReport = async function (asset) {
  /* The report for one mesh asset's model, or null: no run behind the model, no report for it, the
     turnaround app down. Never an error — the caller shows no line and carries on. */
  const id = (asset && asset.id) || '';
  if (!id) return null;
  try {
    const data = await Shell.json(`/api/assets/${encodeURIComponent(id)}/qa`);
    return (data && data.qa) || null;
  } catch (_) { return null; }
};

Shell.qaBadge = function (report) {
  /* The one line — "Checks ✓ 4/4", or "Checks ⚠ 1 warning" — that opens into every check with its
     detail and the automatic fixes. Null when there is nothing to say. */
  const sections = ['build', 'rig'].filter((key) => report && typeof report[key] === 'object');
  const checks = [], fixed = [];
  sections.forEach((key) => {
    checks.push(...((report[key].checks || []).filter((item) => item && item.name)));
    fixed.push(...(report[key].fixed || []));
  });
  if (!checks.length) return null;
  const soft = checks.filter((item) => !item.ok).length;
  const summary = soft ? `Checks ⚠ ${soft} warning${soft === 1 ? '' : 's'}`
    : `Checks ✓ ${checks.length}/${checks.length}`;
  const lines = checks.map((item) => Shell.el('div', { class: 'qa-line' },
    Shell.el('span', { class: item.ok ? 'qa-ok' : 'qa-warn', text: item.ok ? '✓' : '⚠' }),
    Shell.el('span', { text: item.name }),
    Shell.el('span', { class: 'muted', text: item.detail || '' })));
  const fixes = fixed.map((line) => Shell.el('div', { class: 'qa-fixed', text: `Fixed automatically: ${line}` }));
  return Shell.el('details', { class: 'qa-badge' },
    Shell.el('summary', { text: summary, title: 'The model quality checks: what was fixed, what passed' }),
    Shell.el('div', { class: 'qa-list' }, ...lines, ...fixes));
};

/* ---------- the shared 3D preview (T22) ---------- */

/* Shell.preview3d(host, asset): one mesh as the thing you look at — the Preview a creation opens on.
   A rigged model shows the Animate player (its clips, the Mixamo library, Show bones) with the export
   links under it; an unrigged one shows the big orbit viewer (Reset view) with its own download row.
   The caller owns the header (name, badge, Edit…); this piece owns only the 3D content, so the Mesh
   Preview and the Library's asset detail show a model exactly the same way (no-one-offs rule).
   Returns the body, with destroy(): its WebGL renderer also joins Shell.destroyViewers' set, so a
   route change hands it back. Under the 3D sits the shared Look row (T23): lighting presets, one
   light-direction slider, background swatches, grid/shadow, material filters, and a Snapshot. The row
   drives the body through body.setLook (queued until the model is ready); the player keeps its own
   Light/Background row too. */
Shell.preview3d = function (host, asset) {
  const rigged = !!(asset.meta || {}).rigged;
  const src = `/files/${encodeURIComponent(asset.id)}`;
  let body, box;
  if (rigged && Shell.animatePanel) {
    const panelHost = Shell.el('div');
    const links = Shell.el('div', { class: 'row' },
      Shell.el('span', { class: 'chip kind', text: 'rigged model' }),
      Shell.el('a', { href: src, download: `${asset.id}.glb` }, 'Download the rigged model (.glb)'),
      Shell.markersLink(asset),
      Shell.el('a', { href: `${src}?format=obj`, download: `${asset.id}.obj.zip`, title: 'OBJ + MTL + textures in a ZIP (Mixamo, Blender, most 3D tools). The first download of a big model takes a little while.' }, 'Download as OBJ (.zip)'),
      Shell.turnButtons(asset, { rigged: true, onTurned: () => Shell.route() }));   // the Rig stage offers Rig it again on the fresh view
    body = Shell.el('div', { class: 'view' }, panelHost, links);
    box = Shell.animatePanel ? Shell.animatePanel(panelHost, asset) : null;
    body.destroy = () => { if (box && box.destroy) { try { box.destroy(); } catch (_) {} } };
    for (const key of ['setLook', 'snapshot', 'lookProbe', 'animateTime']) if (box && box[key]) body[key] = box[key].bind(box);
  } else {
    const viewer = Shell.viewer3d(asset);   // its head row carries the .glb / OBJ downloads, markers and Turn
    body = Shell.el('div', { class: 'view' }, viewer);
    body.destroy = () => { try { viewer.destroy(); } catch (_) {} };
    for (const key of ['setLook', 'snapshot', 'lookProbe']) if (viewer[key]) body[key] = viewer[key].bind(viewer);
  }
  const look = Shell.lookRow(body, asset);   // T23: the Look controls, shared by both bodies
  body.lookParent = asset.id;                // the Snapshot files its PNG under this model
  Shell.lastPreview = body;                  // what the page (and the tests) read the look through
  host.replaceChildren(Shell.el('div', { class: 'preview3d' }, body, look));
  return body;
};

/* ---------- center asset view (#asset/<id>) ---------- */

/* The asset view's center piece: a mesh (rigged or not) is the shared 3D preview — the same body the
   Mesh Preview shows; every other asset keeps the plain preview. */
Shell.assetCenter = function (asset) {
  if (asset.kind !== 'mesh') return Shell.preview(asset);
  return Shell.preview3d(Shell.el('div', { class: 'view' }), asset);
};

let assetViewToken = 0;

Shell.renderAssetView = async function (host, id) {
  const token = ++assetViewToken;
  host.append(Shell.el('h2', { class: 'mono', text: id }));
  host.append(Shell.el('p', { class: 'muted', text: 'Loading…' }));
  let asset;
  try { asset = (await Shell.json(`/api/assets/${encodeURIComponent(id)}`)).asset; }
  catch (error) { if (token === assetViewToken) host.replaceChildren(Shell.el('p', { class: 'message error', text: error.message })); return; }
  if (token !== assetViewToken) return;
  host.replaceChildren(
    Shell.el('h2', { class: 'mono', text: asset.id }),
    Shell.el('div', { class: 'row' },
      Shell.el('span', { class: 'chip kind', text: asset.kind }),
      asset.ingredient_name
        ? Shell.el('span', { class: 'chip done', text: `@${asset.ingredient_name}` }) : null,
      asset.ingredient_type ? Shell.el('span', { class: 'chip kind', text: asset.ingredient_type }) : null,
      Shell.el('span', { class: 'mono-sm muted', text: `${Shell.timeAgo((Date.now() / 1000) - (asset.created || 0))} ago` }),
      Shell.el('a', { href: `/files/${encodeURIComponent(asset.id)}`, download: asset.id }, 'Download')),
    Shell.assetCenter(asset),
    ...(asset.prompt ? [Shell.el('p', { class: 'prompt', text: asset.prompt })] : []));  // replaceChildren would print a null as "null"
  if (asset.kind === 'mesh') {
    const bar = Shell.mountStageBar(Shell.el('div', { class: 'card' },
      Shell.el('span', { class: 'label', text: '3D stages' }),
      Shell.el('p', { class: 'muted', text: 'Loading…' })), asset);
    host.append(bar);
  }
};

/* ---------- asset detail panel (right) ---------- */

let detailToken = 0;

Shell.showDetail = function (assetId) {
  const panel = document.getElementById('detail');
  const app = document.getElementById('app');
  if (!assetId) { panel.hidden = true; app.classList.add('no-detail'); return; }
  panel.hidden = false;
  app.classList.remove('no-detail');
  Shell.renderDetail(panel, assetId);
};

Shell.renderDetail = async function (panel, id) {
  const token = ++detailToken;
  if (Shell.destroyViewers) Shell.destroyViewers();   // this redraw replaces the detail's preview, if it had one
  panel.replaceChildren(Shell.el('p', { class: 'muted', text: 'Loading asset…' }));
  let asset;
  try { asset = (await Shell.json(`/api/assets/${encodeURIComponent(id)}`)).asset; }
  catch (error) { if (token === detailToken) panel.replaceChildren(Shell.el('p', { class: 'message error', text: error.message })); return; }
  if (token !== detailToken) return;

  const patch = async (fields) => {
    try {
      await Shell.post(`/api/assets/${encodeURIComponent(asset.id)}`, fields);
      Shell.emit('assets:changed');
      Shell.renderDetail(panel, asset.id);   // redraw with the server's answer
    } catch (error) { Shell.toast(error.message, 'error'); }
  };

  const header = Shell.el('div', { class: 'row' },
    Shell.el('h3', { class: 'mono', style: 'flex:1', text: asset.id }),
    Shell.el('button', { type: 'button', title: 'Close', text: '×',
      onclick: () => { location.hash = '#library'; } }));

  const meta = Shell.el('div', { class: 'row' },
    Shell.el('span', { class: 'chip kind', text: asset.kind }),
    asset.ingredient_name ? Shell.el('span', { class: 'chip done', text: `@${asset.ingredient_name}` }) : null,
    asset.ingredient_type ? Shell.el('span', { class: 'chip kind', text: asset.ingredient_type }) : null,
    asset.favorite ? Shell.el('span', { class: 'chip done', text: '★ favorite' }) : null);

  const ingName = Shell.el('input', { type: 'text', value: asset.ingredient_name || '',
    maxlength: '40', placeholder: 'name for @mentions', style: 'width:150px' });
  const ingType = Shell.el('select', { title: 'Ingredient type' },
    Shell.el('option', { value: '', text: 'no type' }),
    ...['character', 'setting', 'prop', 'style', 'voice'].map((type) =>
      Shell.el('option', { value: type, text: type, selected: asset.ingredient_type === type })));
  const userActions = Shell.el('div', { class: 'row' },
    Shell.el('button', { type: 'button', 'aria-pressed': asset.favorite ? 'true' : 'false',
      text: asset.favorite ? '★ Favorited' : '☆ Favorite', onclick: () => patch({ favorite: !asset.favorite }) }));
  const ingredientRow = Shell.el('div', { class: 'row' },
    Shell.el('span', { class: 'label', text: 'Ingredient' }), ingName, ingType,
    Shell.el('button', { type: 'button', text: 'Save ingredient',
      title: 'A name makes this asset mentionable with @name (lowercase a-z, 0-9, -, up to 40; unique per box)',
      onclick: () => patch({ ingredient_name: ingName.value.trim() || null,
                             ingredient_type: ingType.value || null }) }),
    (asset.ingredient_name && asset.ingredient_name !== (ingName.value || '')) ? null : null);

  const copyReuse = Shell.el('div', { class: 'row' },
    Shell.el('button', { type: 'button', text: 'Copy prompt', disabled: !asset.prompt, onclick: async () => {
      try { await navigator.clipboard.writeText(asset.prompt); Shell.toast('Prompt copied.'); }
      catch (_) { Shell.toast('The browser blocked clipboard access.', 'error'); }
    } }),
    Shell.el('button', { type: 'button', text: 'Reuse', disabled: !asset.job,
      title: asset.job ? 'Open the module that made this with these settings' : 'Unknown source module',
      onclick: async () => {
        try {
          const job = (await Shell.json(`/api/jobs/${encodeURIComponent(asset.job)}`)).job;
          Shell.openModule(job.module, asset.params || {});
        } catch (error) { Shell.toast(error.message, 'error'); }
      } }));

  const assetLink = (id) => Shell.el('a', { class: 'mono-sm', href: `#asset/${encodeURIComponent(id)}`,
                                            title: 'Open this asset', text: id });
  const paramRow = ([key, value]) => {   // inputs are asset links; null/empty rows were filtered out
    let cell;
    if (Array.isArray(value) && value.length && value.every((item) => typeof item === 'string')
        && (key === 'inputs' || key === 'parents')) {
      cell = Shell.el('div', { class: 'row' }, ...value.map((item) => assetLink(item)));
    } else {
      cell = Shell.el('span', { text: typeof value === 'string' ? value : JSON.stringify(value) });
    }
    return Shell.el('tr', {}, Shell.el('th', { text: key }), Shell.el('td', {}, cell));
  };
  const rows = Object.entries(asset.params || {})
    .filter(([key, value]) => value !== null && value !== '' && !(Array.isArray(value) && !value.length))
    .map(paramRow);
  const params = rows.length
    ? Shell.el('table', { class: 'kv' }, Shell.el('tbody', {}, ...rows))
    : Shell.el('p', { class: 'muted', text: 'No saved params.' });

  const lineage = Shell.el('div', { class: 'card' }, Shell.el('span', { class: 'label', text: 'Lineage' }),
    Shell.el('p', { class: 'muted', text: 'Loading…' }));
  (async () => {
    try {
      const parents = await Promise.all((asset.parents || []).map((pid) =>
        Shell.json(`/api/assets/${encodeURIComponent(pid)}`).then((d) => d.asset).catch(() => null)));
      const children = await Shell.json(`/api/assets?parent=${encodeURIComponent(asset.id)}&limit=60`)
        .then((d) => d.assets);
      const rows = [];
      for (const parent of parents.filter(Boolean)) {
        rows.push(Shell.el('div', { class: 'row' }, Shell.el('span', { class: 'chip kind', text: '↑ parent' }),
          Shell.el('a', { class: 'mono-sm', href: `#asset/${encodeURIComponent(parent.id)}`, text: parent.id })));
      }
      for (const child of children) {
        rows.push(Shell.el('div', { class: 'row' }, Shell.el('span', { class: 'chip kind', text: '↓ child' }),
          Shell.el('a', { class: 'mono-sm', href: `#asset/${encodeURIComponent(child.id)}`, text: child.id })));
      }
      lineage.replaceChildren(Shell.el('span', { class: 'label', text: 'Lineage' }),
        rows.length ? Shell.el('div', { class: 'view' }, ...rows)
                    : Shell.el('p', { class: 'muted', text: 'No parents, no children yet.' }));
    } catch (error) {
      lineage.replaceChildren(Shell.el('span', { class: 'label', text: 'Lineage' }),
        Shell.el('p', { class: 'muted', text: error.message }));
    }
  })();

  const tagsInput = Shell.el('input', { type: 'text', value: (asset.tags || []).join(', '),
    placeholder: 'tag, tag, tag', style: 'flex:1' });
  const tagsRow = Shell.el('div', { class: 'row' },
    Shell.el('span', { class: 'label', text: 'Tags' }), tagsInput,
    Shell.el('button', { type: 'button', text: 'Save tags',
      onclick: () => patch({ tags: tagsInput.value.split(',').map((t) => t.trim()).filter(Boolean) }) }));

  const actionButtons = [];
  for (const mod of Shell.box.modules) {
    if (!mod.runnable) continue;
    for (const action of mod.actions || []) {
      if (!(action.input_kinds || []).includes(asset.kind)) continue;
      actionButtons.push(Shell.el('button', { type: 'button',
        title: `${mod.title}: ${action.label}`,
        text: `${action.label} → ${action.output_kind || 'out'}`,
        onclick: () => Shell.openModule(mod.id, { action: action.id, inputs: [asset.id] }) }));
    }
  }
  const useCard = Shell.el('div', { class: 'card' },
    Shell.el('span', { class: 'label', text: 'Use this asset' }),
    actionButtons.length ? Shell.el('div', { class: 'row' }, ...actionButtons)
                         : Shell.el('p', { class: 'muted', text: `No module takes a ${asset.kind} as input yet.` }));

  const preview = Shell.snapshot(asset);   // a fixed 4:3 snapshot box; the live 3D viewer is only in the center view
  panel.replaceChildren(header, meta, preview,
    asset.prompt ? Shell.el('div', { class: 'view' }, Shell.el('p', { class: 'prompt', text: asset.prompt }), copyReuse)
                 : copyReuse,
    Shell.el('div', { class: 'card' }, Shell.el('span', { class: 'label', text: 'Params' }), params),
    tagsRow, userActions, ingredientRow, useCard, lineage);   // the 3D stage bar lives in the center view, not here
};

Shell.boot = async function () {
  window.addEventListener('hashchange', () => Shell.route());
  document.getElementById('nav-library').setAttribute('href', '#library');
  try {
    const box = await Shell.json('/api/box');
    Shell.box = { name: box.name, probe: box.probe, modules: box.modules || [] };
  } catch (error) {
    Shell.toast(`Can't read /api/box: ${error.message}`, 'error');
  }
  Shell.buildNav();
  Shell.booted = true;
  Shell.route();
  const [startName, startArg] = Shell.parseHash();   // a #zoom/ deep link opens the lightbox on the first picture
  if (startName === 'zoom') {
    Shell.json(`/api/assets/${encodeURIComponent(startArg)}`)
      .then((data) => Shell.lightbox([data.asset], 0))
      .catch((error) => Shell.toast(error.message, 'error'));
  }
  for (const fn of Shell.onBootQueue) fn(Shell);
  Shell.onBootQueue = [];
  Shell.installUploadHooks();
};

})();
