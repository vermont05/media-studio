/* AnimatePanel — loads a run's rigged GLB and plays its animation clips.
 *
 * Matches the globals index.html loads: three.js r147 plus the GLTFLoader,
 * OrbitControls and RoomEnvironment addons as classic scripts (window.THREE.*).
 *
 *   window.AnimatePanel.mount(containerElement, { run, file }) → { destroy() }
 *
 * The panel fetches /api/rigged/<run>/<file> (absolute, so it works from any
 * page the server serves), renders the character with lights and a floor grid,
 * and offers a filterable clip list, play/pause, a scrub slider and a speed
 * select. All CSS is injected with animate- prefixed classes and adapts to
 * light and dark color schemes.
 */
(function () {
  "use strict";

  const FOV = 30;          // same field of view as the main viewer
  const CROSSFADE = 0.2;   // seconds, when switching clips
  const rad = THREE.MathUtils.degToRad;

  const CSS = `
.animate-panel {
  --ap-fg: #1c2733; --ap-mut: #566473; --ap-line: #bcc6d0; --ap-bg: #e2e7ec;
  --ap-stage: #d6dce3; --ap-accent: #2f5597; --ap-on: #ffffff; --ap-warn: #9a5b12;
  display: grid; gap: 10px; min-width: 0;
  grid-template-columns: minmax(0, 1fr) minmax(340px, 420px);
  /* The panel (and therefore both columns) is ~640px tall, or shorter when the
     viewport is short. Both columns stretch to exactly this height.
     scroll-margin-top gives a small gap when the panel scrolls itself into view. */
  height: min(640px, calc(100vh - 120px));
  min-height: 420px;
  scroll-margin-top: 16px;
  color: var(--ap-fg); font: 400 15px/1.45 system-ui, "Segoe UI", sans-serif;
}
@media (prefers-color-scheme: dark) {
  .animate-panel {
    --ap-fg: #e6ebf0; --ap-mut: #9dabb9; --ap-line: #36434f; --ap-bg: #1d252e;
    --ap-stage: #27313c; --ap-accent: #8fb0e6; --ap-on: #10161c; --ap-warn: #e0a95e;
  }
}
/* LEFT column: the 3D canvas with the transport bar directly under it. */
.animate-left {
  display: grid; grid-template-rows: minmax(0, 1fr) auto; gap: 10px; min-width: 0; min-height: 0;
}
.animate-viewport {
  position: relative; min-height: 0; min-width: 0;
  background: var(--ap-stage); border: 1px solid var(--ap-line); border-radius: 8px; overflow: hidden;
}
.animate-viewport canvas { display: block; }
.animate-status {
  position: absolute; inset: 0; display: grid; place-items: center; text-align: center;
  padding: 24px; background: var(--ap-stage); color: var(--ap-mut); font-weight: 500;
}
.animate-status[hidden] { display: none; }
.animate-status.animate-status-error { color: var(--ap-warn); }
.animate-transport {
  display: flex; flex-wrap: wrap; gap: 8px 14px; align-items: center;
  background: var(--ap-bg); border: 1px solid var(--ap-line); border-radius: 8px; padding: 10px 12px;
}
.animate-transport button, .animate-transport select {
  font: 600 .9rem/1.2 system-ui, sans-serif; color: var(--ap-fg); background: var(--ap-bg);
  border: 1px solid var(--ap-line); border-radius: 5px; padding: 6px 11px; cursor: pointer;
}
.animate-transport button:hover, .animate-transport select:hover { border-color: var(--ap-accent); }
.animate-play { min-width: 80px; }
.animate-play[aria-pressed="true"] { background: var(--ap-accent); border-color: var(--ap-accent); color: var(--ap-on); }
.animate-scrub { flex: 1 1 140px; min-width: 120px; accent-color: var(--ap-accent); cursor: pointer; }
.animate-time {
  font: 500 .85rem/1.2 ui-monospace, monospace; color: var(--ap-mut);
  font-variant-numeric: tabular-nums; white-space: nowrap;
}
/* View row: the Light slider (tone-mapping exposure) and the background swatches. */
.animate-viewrow { display: flex; flex-wrap: wrap; gap: 8px 12px; align-items: center; }
.animate-light { width: 140px; }
.animate-swatches { display: flex; flex-wrap: wrap; gap: 6px; }
.animate-swatch { width: 22px; height: 22px; padding: 0; border-radius: 50%; border: 1px solid var(--ap-line); cursor: pointer; }
.animate-swatch[aria-checked="true"] { outline: 2px solid var(--ap-accent); outline-offset: 2px; }
.animate-view-label { font: 500 .72rem/1.3 ui-monospace, monospace; color: var(--ap-mut); }
/* RIGHT column: one side panel. Tabs on top, then a body whose active list scrolls
   internally so the page never scrolls to reach a clip. */
.animate-side {
  display: grid; grid-template-rows: auto minmax(0, 1fr); gap: 10px; min-width: 0; min-height: 0;
}
.animate-tabs { display: flex; gap: 6px; }
.animate-tab {
  flex: 1 1 0; min-width: 0; padding: 8px 10px;
  font: 600 .9rem/1.2 system-ui, sans-serif; color: var(--ap-fg); background: var(--ap-bg);
  border: 1px solid var(--ap-line); border-radius: 6px; cursor: pointer;
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
}
.animate-tab:hover { border-color: var(--ap-accent); }
.animate-tab[aria-selected="true"] { background: var(--ap-accent); border-color: var(--ap-accent); color: var(--ap-on); }
.animate-side-body { display: grid; min-width: 0; min-height: 0; }
.animate-side-body > * { grid-area: 1 / 1; min-height: 0; }
.animate-clips {
  display: grid; grid-template-rows: auto minmax(0, 1fr); gap: 8px; min-height: 0;
  background: var(--ap-bg); border: 1px solid var(--ap-line); border-radius: 8px; padding: 12px;
}
.animate-clips[hidden] { display: none; }
.animate-clip-head { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; }
.animate-clip-head > span {
  font: 500 .72rem/1.3 ui-monospace, monospace; color: var(--ap-mut);
  letter-spacing: .06em; text-transform: uppercase;
}
.animate-filter {
  flex: 1 1 160px; min-width: 140px; padding: 6px 10px;
  font: 400 .9rem/1.3 system-ui, sans-serif; color: var(--ap-fg);
  background: transparent; border: 1px solid var(--ap-line); border-radius: 5px;
}
.animate-clip-list { display: grid; gap: 6px; min-height: 0; overflow-y: auto; }
.animate-clip {
  display: flex; justify-content: space-between; align-items: baseline; gap: 12px; text-align: left;
  font: 400 .95rem/1.3 system-ui, sans-serif; color: var(--ap-fg); background: transparent;
  border: 1px solid var(--ap-line); border-radius: 5px; padding: 7px 11px; cursor: pointer;
}
.animate-clip:hover { border-color: var(--ap-accent); }
.animate-clip[hidden] { display: none; }
.animate-clip[aria-pressed="true"] { background: var(--ap-accent); border-color: var(--ap-accent); color: var(--ap-on); }
.animate-clip-name { overflow-wrap: anywhere; min-width: 0; }
.animate-clip-dur {
  font: 500 .8rem/1.3 ui-monospace, monospace; color: var(--ap-mut);
  white-space: nowrap; font-variant-numeric: tabular-nums;
}
.animate-clip[aria-pressed="true"] .animate-clip-dur { color: inherit; opacity: .75; }
.animate-empty { color: var(--ap-mut); padding: 2px; }
.animate-lib {
  display: grid; grid-template-rows: auto minmax(0, 1fr) auto; gap: 8px; min-height: 0;
  background: var(--ap-bg); border: 1px solid var(--ap-line); border-radius: 8px; padding: 12px;
}
.animate-lib[hidden] { display: none; }
.animate-lib-head { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; }
.animate-lib-head > span {
  font: 500 .72rem/1.3 ui-monospace, monospace; color: var(--ap-mut);
  letter-spacing: .06em; text-transform: uppercase;
}
.animate-lib-count { font: 500 .72rem/1.3 ui-monospace, monospace; color: var(--ap-mut); }
.animate-lib-list { position: relative; min-height: 0; min-width: 0; overflow-y: auto; border: 1px solid var(--ap-line); border-radius: 5px; }
.animate-lib-spacer { position: relative; width: 100%; }
.animate-lib-rows { position: absolute; top: 0; left: 0; right: 0; will-change: transform; }
.animate-lib-row {
  display: flex; align-items: center; gap: 10px; text-align: left;
  height: 56px; box-sizing: border-box; padding: 0 10px;
  font: 400 .9rem/1.2 system-ui, sans-serif; color: var(--ap-fg); background: transparent;
  border: 0; border-bottom: 1px solid var(--ap-line); cursor: pointer; width: 100%;
}
.animate-lib-row:last-child { border-bottom: 0; }
.animate-lib-row:hover { background: color-mix(in srgb, var(--ap-accent) 12%, transparent); }
.animate-lib-row[aria-pressed="true"] { background: var(--ap-accent); color: var(--ap-on); }
.animate-lib-check { flex: 0 0 auto; width: 17px; height: 17px; margin: 0; accent-color: var(--ap-accent); cursor: pointer; }
.animate-lib-thumb {
  flex: 0 0 auto; height: 44px; width: 110px; object-fit: contain;
  background: rgba(127, 127, 127, .10); border: 1px solid var(--ap-line); border-radius: 4px;
}
.animate-lib-row[aria-pressed="true"] .animate-lib-thumb { border-color: transparent; }
.animate-lib-row-main { display: flex; flex-direction: column; gap: 2px; flex: 1 1 auto; min-width: 0; }
.animate-lib-row-name { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; }
.animate-lib-row-meta {
  font: 500 .74rem/1.2 ui-monospace, monospace; color: var(--ap-mut);
  white-space: nowrap; font-variant-numeric: tabular-nums;
}
.animate-lib-row[aria-pressed="true"] .animate-lib-row-meta { color: inherit; opacity: .75; }
.animate-lib-foot { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; }
.animate-group-chips { display: flex; flex-wrap: wrap; gap: 6px; flex: 1 1 100%; }
.animate-chip {
  font: 600 .78rem/1.2 system-ui, sans-serif; color: var(--ap-fg); background: transparent;
  border: 1px solid var(--ap-line); border-radius: 14px; padding: 4px 11px; cursor: pointer;
}
.animate-chip:hover { border-color: var(--ap-accent); }
.animate-chip[aria-pressed="true"] { background: var(--ap-accent); border-color: var(--ap-accent); color: var(--ap-on); }
.animate-download {
  font: 600 .9rem/1.2 system-ui, sans-serif; color: var(--ap-on); background: var(--ap-accent);
  border: 1px solid var(--ap-accent); border-radius: 6px; padding: 8px 14px; cursor: pointer; white-space: nowrap;
}
.animate-download:hover:not([disabled]) { filter: brightness(1.08); }
.animate-download[disabled] { opacity: .5; cursor: not-allowed; }
.animate-download.animate-download-busy { background: var(--ap-mut); border-color: var(--ap-mut); }
.animate-lib-status { font: 500 .82rem/1.3 system-ui, sans-serif; color: var(--ap-mut); min-width: 0; }
.animate-lib-status.animate-lib-status-error { color: var(--ap-warn); }
.animate-panel :is(button, select, input):focus-visible { outline: 2px solid var(--ap-accent); outline-offset: 2px; }
/* Narrow screens: stack the columns (canvas first) and cap the lists at a fixed
   scrolling height so the page can scroll normally. */
@media (max-width: 800px) {
  .animate-panel { grid-template-columns: minmax(0, 1fr); height: auto; min-height: 0; }
  .animate-left { grid-template-rows: none; }
  .animate-viewport { height: min(62vh, 640px); min-height: 300px; }
  .animate-side { grid-template-rows: none; }
  .animate-clip-list { min-height: 0; max-height: 260px; }
  .animate-lib-list { min-height: 0; height: 360px; }
}
`;

  function el(tag, props = {}, ...children) {
    const node = document.createElement(tag);
    const attrKeys = {}, propKeys = {};
    for (const [key, value] of Object.entries(props)) {
      // role and any hyphenated key (aria-*, data-*) are attributes, not reflected DOM properties,
      // so they must go through setAttribute; everything else (className, disabled, value, …) is a property.
      if (key === "role" || key.includes("-")) attrKeys[key] = value;
      else propKeys[key] = value;
    }
    for (const [key, value] of Object.entries(attrKeys)) node.setAttribute(key, value);
    Object.assign(node, propKeys);
    node.append(...children);
    return node;
  }

  function mount(container, { run, file }) {
    const root = el("div", { className: "animate-panel" });
    const style = el("style", { textContent: CSS });
    root.append(style);
    container.append(root);

    /* ---------- left column: status + viewport ---------- */

    const leftCol = el("div", { className: "animate-left" });
    const viewport = el("div", { className: "animate-viewport" });
    const status = el("div", { className: "animate-status", role: "status" });
    status.textContent = "Loading the rig… The first time can take about a minute.";
    viewport.append(status);
    leftCol.append(viewport);

    /* ---------- transport ---------- */

    const playButton = el("button", { type: "button", className: "animate-play", textContent: "Play", disabled: true });
    playButton.setAttribute("aria-pressed", "false");
    const scrub = el("input", { type: "range", className: "animate-scrub", min: "0", max: "1", step: "0.01", value: "0", disabled: true });
    scrub.setAttribute("aria-label", "Scrub the current clip");
    const timeReadout = el("span", { className: "animate-time", textContent: "– / – s" });
    const speedSelect = el("select", { className: "animate-speed" },
      ...["0.25", "0.5", "1", "2"].map(value => el("option", { value, textContent: `${value}x` })));
    speedSelect.value = "1";
    speedSelect.setAttribute("aria-label", "Playback speed");
    const transport = el("div", { className: "animate-transport" }, playButton, scrub, timeReadout, speedSelect);
    leftCol.append(transport);

    /* ---------- view: light strength and background colour (the grid takes the opposite
       brightness so it stays visible); choices remembered under this panel's own key ---------- */

    const VIEW_KEY = "turnaround.animate.view";
    const BACKGROUNDS = ["", "#ffffff", "#d9dde2", "#8a929b", "#3a4048", "#111111", "#1f3354", "#2e5e3a", "#00b140"];
    let view = { light: 0.7, background: "" };
    try { Object.assign(view, JSON.parse(localStorage.getItem(VIEW_KEY) || "{}")); } catch { /* private window */ }
    const lightSlider = el("input", { type: "range", className: "animate-light", min: "0.1", max: "1.6", step: "0.05",
      value: String(view.light), title: "Light strength" });
    lightSlider.setAttribute("aria-label", "Light strength");
    const swatches = el("div", { className: "animate-swatches", role: "radiogroup", "aria-label": "Background colour" },
      ...BACKGROUNDS.map(colour => el("button", { type: "button", className: "animate-swatch", role: "radio",
        title: colour || "Default", "data-colour": colour,
        style: colour ? `background:${colour}` : "background:var(--ap-stage)" })));
    const viewRow = el("div", { className: "animate-viewrow" },
      el("span", { className: "animate-view-label", textContent: "Light" }), lightSlider,
      el("span", { className: "animate-view-label", textContent: "Background" }), swatches);
    leftCol.append(viewRow);

    /* ---------- clip list (starter clips; lives in the side panel) ---------- */

    const filter = el("input", { type: "text", className: "animate-filter", placeholder: "Filter clips…" });
    filter.setAttribute("aria-label", "Filter clips by name");
    const clipList = el("div", { className: "animate-clip-list", role: "listbox", "aria-label": "Animation clips" });
    const clipsSection = el("div", { className: "animate-clips" }, el("div", { className: "animate-clip-head" }, el("span", { textContent: "Clips" }), filter), clipList);

    /* ---------- Mixamo library (loaded from /mixamo-clips/index.json) ---------- */

    const libSection = el("div", { className: "animate-lib", hidden: true });
    const libFilter = el("input", { type: "text", className: "animate-filter", placeholder: "Filter the Mixamo library by name or group…" });
    libFilter.setAttribute("aria-label", "Filter the Mixamo library by name or group");
    const libCount = el("span", { className: "animate-lib-count", textContent: "" });
    const libList = el("div", { className: "animate-lib-list", role: "listbox", "aria-label": "Mixamo library" });
    const libSpacer = el("div", { className: "animate-lib-spacer" });
    const libRows = el("div", { className: "animate-lib-rows" });
    libSpacer.append(libRows);
    libList.append(libSpacer);
    const downloadBtn = el("button", { type: "button", className: "animate-download", disabled: true, textContent: "Download GLB" });
    const libStatus = el("span", { className: "animate-lib-status", role: "status" });
    const libGroupChips = el("div", { className: "animate-group-chips", "aria-label": "Filter the Mixamo library by group" });
    const libFoot = el("div", { className: "animate-lib-foot" }, downloadBtn, libStatus, libGroupChips);
    libSection.append(el("div", { className: "animate-lib-head" }, el("span", { textContent: "Mixamo library" }), libFilter, libCount), libList, libFoot);

    /* ---------- right column: one side panel with Clips / Library tabs ----------
     *
     * The side panel is the same height as the left column. Its active tab's list
     * scrolls inside the panel (filter, group chips and download button stay pinned),
     * so the page never has to scroll to reach a clip and the character stays visible.
     * The Library tab appears only once the Mixamo index has loaded; a failed/empty
     * library leaves a working Clips-only panel.
     */
    let libLoaded = false;
    const clipsTab = el("button", { type: "button", className: "animate-tab", role: "tab", textContent: "Clips" });
    clipsTab.setAttribute("aria-selected", "true");
    const libTab = el("button", { type: "button", className: "animate-tab", role: "tab", textContent: "Mixamo library", hidden: true });
    libTab.setAttribute("aria-selected", "false");
    const tabs = el("div", { className: "animate-tabs", role: "tablist" }, clipsTab, libTab);
    const sideBody = el("div", { className: "animate-side-body" }, clipsSection, libSection);
    const sidePanel = el("div", { className: "animate-side" }, tabs, sideBody);

    function activateTab (tab) {
      clipsTab.setAttribute("aria-selected", String(tab === clipsTab));
      libTab.setAttribute("aria-selected", String(tab === libTab));
      clipsSection.hidden = tab !== clipsTab;
      libSection.hidden = tab !== libTab || !libLoaded;
      // The just-shown list has a fresh height; recompute its virtualised rows once
      // the browser has laid it out.
      if (tab === libTab && libLoaded) requestAnimationFrame(() => { if (!destroyed) renderLibRows(); });
    }
    clipsTab.addEventListener("click", () => activateTab(clipsTab));
    libTab.addEventListener("click", () => activateTab(libTab));

    root.append(leftCol, sidePanel);

    // Bring the panel into view when it opens. On a page where it is mounted well below
    // the fold (e.g. the Results page, under the 3D viewer) this places the character and
    // the clip list together at the top of the viewport, so picking a clip never needs a
    // page scroll. A no-op when the panel is already fully visible.
    requestAnimationFrame(() => {
      if (destroyed) return;
      const rect = root.getBoundingClientRect();
      if (rect.top < 0 || rect.bottom > window.innerHeight) root.scrollIntoView({ block: "start" });
    });

    /* ---------- 3D ---------- */

    let renderer = null, scene = null, camera = null, controls = null, pmrem = null, mixer = null;
    let currentAction = null, currentClip = null, paused = false, destroyed = false, scrubbing = false;
    const clipButtons = [];
    let resizeObserver = null;
    let libResizeObserver = null;

    // Mixamo library state.
    const LIB_ROW_H = 56, LIB_BUFFER = 4, MAX_EXPORT = 50;
    let libEntries = [], libVisible = [], currentLibId = null, activeGroup = null;
    let pelvisInfo = null;      // { restLocal, parentQuatInv, H } — set once the rigged GLB is loaded
    let sceneNodeNames = new Set();
    const libClipCache = new Map();
    const selectedLibIds = new Set();   // export selection, keyed by id so it survives scroll + filter
    let exporting = false;

    try {
      renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
      renderer.outputEncoding = THREE.sRGBEncoding;
      renderer.toneMapping = THREE.LinearToneMapping;   // so the Light slider (exposure) scales every light at once
      renderer.toneMappingExposure = view.light;
      renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
      renderer.shadowMap.enabled = true;
      renderer.shadowMap.type = THREE.PCFSoftShadowMap;
      viewport.append(renderer.domElement);
      scene = new THREE.Scene();
      pmrem = new THREE.PMREMGenerator(renderer);
      scene.environment = pmrem.fromScene(new THREE.RoomEnvironment(), .04).texture;
      camera = new THREE.PerspectiveCamera(FOV, 1, .01, 100);
      controls = new THREE.OrbitControls(camera, renderer.domElement);
      controls.enableDamping = true;
      controls.update();
    } catch {
      status.classList.add("animate-status-error");
      status.textContent = "This browser could not start WebGL, which the animation viewer needs.";
      return { destroy };
    }

    // A key light from above front-right that casts the character's shadow on the floor, and a soft fill from behind-left.
    // The key follows the character (clips with root motion walk away), so its shadow area stays small and sharp.
    const KEY_OFFSET = new THREE.Vector3(.9, 2.2, 1.3);   // in character heights, from the hips
    const key = new THREE.DirectionalLight(0xffffff, 1.5);
    key.castShadow = true;
    key.shadow.mapSize.set(2048, 2048);
    key.shadow.bias = -.0004;
    key.shadow.normalBias = .02;
    key.shadow.radius = 3;
    const fill = new THREE.DirectionalLight(0xffffff, .35);
    fill.position.set(-3, 2, -2.5);
    scene.add(key, key.target, fill);
    let follow = null, characterHeight = 1;   // the node the key light tracks (the hips), set once the model loads
    const followAt = new THREE.Vector3();
    let grid = null;   // the floor grid, framed with the character; applyView() recolours it

    function resize() {
      if (!renderer) return;
      const { clientWidth: width, clientHeight: height } = viewport;
      if (!width || !height) return;
      renderer.setSize(width, height);
      camera.aspect = width / height;
      camera.updateProjectionMatrix();
    }
    resizeObserver = new ResizeObserver(resize);
    resizeObserver.observe(viewport);
    resize();
    // The Mixamo list's visible height is the panel's height, which changes on window
    // resize and on tab switches; recompute its virtualised rows whenever it changes.
    libResizeObserver = new ResizeObserver(() => { if (libLoaded) renderLibRows(); });
    libResizeObserver.observe(libList);

    /* ---------- transport wiring ---------- */

    function updatePlayButton() {
      playButton.textContent = paused ? "Play" : "Pause";
      playButton.setAttribute("aria-pressed", String(!paused));
    }
    playButton.addEventListener("click", () => {
      if (!currentAction) return;
      paused = !paused;
      updatePlayButton();
    });
    speedSelect.addEventListener("change", () => { if (mixer) mixer.timeScale = parseFloat(speedSelect.value); });
    filter.addEventListener("input", () => {
      const query = filter.value.trim().toLowerCase();
      for (const button of clipButtons) button.hidden = query !== "" && !button.dataset.name.toLowerCase().includes(query);
    });
    scrub.addEventListener("pointerdown", () => { scrubbing = true; });
    scrub.addEventListener("pointerup", () => { scrubbing = false; });
    scrub.addEventListener("input", () => {
      if (!currentAction) return;
      currentAction.time = parseFloat(scrub.value);
      currentAction.paused = false;
      mixer.update(0);  // apply the pose at the scrubbed time even while paused
    });

    function playClip(clip, button) {
      const next = mixer.clipAction(clip);
      next.setLoop(THREE.LoopRepeat, Infinity);
      if (currentAction && currentAction !== next) {
        next.reset();
        next.play();
        currentAction.crossFadeTo(next, CROSSFADE, false);
      } else {
        next.reset().play();
      }
      currentAction = next;
      currentClip = clip;
      for (const item of clipButtons) item.setAttribute("aria-pressed", String(item === button));
      scrub.max = String(clip.duration);
      scrub.value = "0";
      scrub.disabled = false;
      paused = false;
      updatePlayButton();
    }

    function addClipButtons(clips) {
      if (!clips.length) {
        clipList.append(el("div", { className: "animate-empty", textContent: "This file has no animations." }));
        return;
      }
      for (const clip of clips) {
        const name = clip.name || "Untitled";
        const button = el("button", { type: "button", className: "animate-clip", role: "option" },
          el("span", { className: "animate-clip-name", textContent: name }),
          el("span", { className: "animate-clip-dur", textContent: `${clip.duration.toFixed(1)} s` }));
        button.dataset.name = name;
        button.setAttribute("aria-pressed", "false");
        button.addEventListener("click", () => playClip(clip, button));
        clipButtons.push(button);
        clipList.append(button);
      }
    }

    /* ---------- Mixamo library behaviour ---------- */

    function escapeHtml (s) {
      return String(s).replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
    }

    function applyLibFilter () {
      const q = libFilter.value.trim().toLowerCase();
      libVisible = libEntries.filter(e =>
        (activeGroup === null || e.group === activeGroup) &&
        (q === "" || (e.name && e.name.toLowerCase().includes(q)) || (e.group && e.group.toLowerCase().includes(q))));
      libList.scrollTop = 0;
      renderLibRows();
    }

    // Virtualised list: only the rows near the viewport are in the DOM; the rest is a spacer.
    function renderLibRows () {
      const total = libVisible.length;
      libSpacer.style.height = (total * LIB_ROW_H) + "px";
      libCount.textContent = total === libEntries.length ? `${total} clips` : `${total} of ${libEntries.length} clips`;
      const scrollTop = libList.scrollTop;
      const viewH = libList.clientHeight || 288;
      const start = Math.max(0, Math.floor(scrollTop / LIB_ROW_H) - LIB_BUFFER);
      const end = Math.min(total, Math.ceil((scrollTop + viewH) / LIB_ROW_H) + LIB_BUFFER);
      libRows.style.transform = `translateY(${start * LIB_ROW_H}px)`;
      let html = "";
      for (let i = start; i < end; i++) {
        const e = libVisible[i];
        const pressed = e.id === currentLibId ? "true" : "false";
        const checked = selectedLibIds.has(e.id) ? "checked" : "";
        const label = escapeHtml(e.name || e.id);
        html += `<div class="animate-lib-row" role="button" tabindex="0" data-libid="${escapeHtml(e.id)}" aria-pressed="${pressed}">` +
          `<input type="checkbox" class="animate-lib-check" data-libid="${escapeHtml(e.id)}" aria-label="Select ${label} for export" ${checked}>` +
          `<img class="animate-lib-thumb" src="${location.origin}/mixamo-clips/${encodeURIComponent(e.id)}.png" loading="lazy" alt="">` +
          `<span class="animate-lib-row-main">` +
            `<span class="animate-lib-row-name">${label}</span>` +
            `<span class="animate-lib-row-meta">${(Number(e.duration) || 0).toFixed(1)}s · ${escapeHtml(e.group || "")}</span>` +
          `</span></div>`;
      }
      libRows.innerHTML = html;
    }

    function setLibStatus (msg, isError) {
      libStatus.textContent = msg;
      libStatus.classList.toggle("animate-lib-status-error", !!isError);
    }

    function updateDownloadButton () {
      const n = selectedLibIds.size;
      downloadBtn.disabled = n === 0 || exporting;
      downloadBtn.textContent = n === 0 ? "Download GLB" : `Download GLB with ${n} clip${n === 1 ? "" : "s"}`;
    }

    // Selection is keyed by id, so it survives both scrolling (rows re-render) and filtering.
    function handleCheck (box) {
      const id = box.dataset.libid;
      if (box.checked) {
        if (selectedLibIds.has(id)) return;
        if (selectedLibIds.size >= MAX_EXPORT) { box.checked = false; setLibStatus(`You can export up to ${MAX_EXPORT} clips.`, true); return; }
        selectedLibIds.add(id);
        setLibStatus("");
      } else {
        selectedLibIds.delete(id);
        setLibStatus("");
      }
      updateDownloadButton();
    }

    function buildGroupChips () {
      const order = ["in-place", "travelling", "airborne"];
      const rank = g => { const i = order.findIndex(o => g && g.startsWith(o)); return i === -1 ? order.length : i; };
      const groups = [...new Set(libEntries.map(e => e.group).filter(Boolean))].sort((a, b) => rank(a) - rank(b) || a.localeCompare(b));
      const chips = [el("button", { type: "button", className: "animate-chip", "aria-pressed": String(activeGroup === null), textContent: "All" })];
      chips[0].addEventListener("click", () => setActiveGroup(null));
      for (const g of groups) {
        const chip = el("button", { type: "button", className: "animate-chip", "aria-pressed": String(activeGroup === g), textContent: g });
        chip.addEventListener("click", () => setActiveGroup(g));
        chips.push(chip);
      }
      libGroupChips.replaceChildren(...chips);
    }

    function setActiveGroup (group) {
      activeGroup = group;
      buildGroupChips();
      applyLibFilter();
    }

    async function exportClips () {
      const ids = [...selectedLibIds];
      if (!ids.length || exporting) return;
      exporting = true;
      downloadBtn.classList.add("animate-download-busy");
      updateDownloadButton();
      setLibStatus(`Exporting ${ids.length} clip${ids.length === 1 ? "" : "s"}…`);
      try {
        const res = await fetch("/api/export-clips", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ run, file, clips: ids }),
        });
        let data = {};
        try { data = await res.json(); } catch { /* non-JSON error body */ }
        if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
        if (!data.url) throw new Error("the server returned no download url");
        const stem = file.replace(/\.[^.]+$/, "");
        const a = document.createElement("a");
        a.href = location.origin + "/" + data.url;
        a.download = `${run}-${stem}-${ids.length}clips.glb`;
        a.rel = "noopener";
        document.body.appendChild(a);
        a.click();
        a.remove();
        setLibStatus(`Exported ${ids.length} clip${ids.length === 1 ? "" : "s"}.`);
      } catch (err) {
        setLibStatus(`Export failed: ${err.message || err}`, true);
      } finally {
        exporting = false;
        downloadBtn.classList.remove("animate-download-busy");
        updateDownloadButton();
      }
    }

    // Turn a fetched clip document into a THREE.AnimationClip that binds onto the loaded character.
    // Feet on the floor (see the studio's animate.js groundClip): shift the pelvis track so the feet's lowest point
    // over the clip is where they sit at rest; the reference human's straight legs put bent legs below the floor.
    let groundInfo = null;
    function groundClip (clip) {
      if (!groundInfo || !clip) return clip;
      const track = clip.tracks.find(t => t.name === "pelvis.position");
      if (!track) return clip;
      const probe = new THREE.AnimationMixer(groundInfo.model);
      const action = probe.clipAction(clip);
      action.play();
      const point = new THREE.Vector3();
      let lowest = Infinity;
      const steps = Math.max(2, Math.min(150, Math.round(clip.duration * 30)));
      for (let i = 0; i <= steps; i++) {
        probe.setTime(clip.duration * i / steps);
        groundInfo.model.updateMatrixWorld(true);
        for (const foot of groundInfo.feet) lowest = Math.min(lowest, foot.getWorldPosition(point).y);
      }
      action.stop();
      probe.uncacheRoot(groundInfo.model);
      const lift = groundInfo.restLow - lowest;
      if (!Number.isFinite(lift) || Math.abs(lift) < 0.002) return clip;
      const delta = new THREE.Vector3(0, lift, 0).applyQuaternion(groundInfo.parentQuatInv).divide(groundInfo.parentScale);
      for (let i = 0; i < track.values.length; i += 3) { track.values[i] += delta.x; track.values[i + 1] += delta.y; track.values[i + 2] += delta.z; }
      return clip;
    }

    function buildLibClip (data) {
      const { restLocal, parentQuatInv, H } = pelvisInfo;
      const nFrames = Math.floor(data.hips.length / 3);
      if (!nFrames) return null;
      const fps = data.fps || 30;
      const times = new Float32Array(nFrames);
      for (let i = 0; i < nFrames; i++) times[i] = i / fps;
      const tracks = [];
      for (const [boneName, values] of Object.entries(data.bones || {})) {
        if (!sceneNodeNames.has(boneName)) continue; // this character has no such bone: skip the track
        tracks.push(new THREE.QuaternionKeyframeTrack(`${boneName}.quaternion`, times, new Float32Array(values)));
      }
      if (sceneNodeNames.has("pelvis")) {
        const pos = new Float32Array(nFrames * 3);
        const d = new THREE.Vector3();
        for (let i = 0; i < nFrames; i++) {
          d.set(data.hips[i * 3], data.hips[i * 3 + 1], data.hips[i * 3 + 2]).multiplyScalar(H).applyQuaternion(parentQuatInv);
          pos[i * 3] = restLocal.x + d.x; pos[i * 3 + 1] = restLocal.y + d.y; pos[i * 3 + 2] = restLocal.z + d.z;
        }
        tracks.push(new THREE.VectorKeyframeTrack("pelvis.position", times, pos));
      }
      if (!tracks.length) return null;
      return new THREE.AnimationClip(data.name || data.id, data.duration, tracks);
    }

    async function playLibClip (id) {
      if (destroyed || !mixer || !pelvisInfo) return; // the rigged model is not ready yet
      let clip = libClipCache.get(id);
      if (!clip) {
        try {
          const res = await fetch(`${location.origin}/mixamo-clips/${encodeURIComponent(id)}.json`);
          if (!res.ok) return;
          clip = groundClip(buildLibClip(await res.json()));
          if (!clip) return;
          libClipCache.set(id, clip);
        } catch { return; }
      }
      if (destroyed) return;
      currentLibId = id;
      renderLibRows();
      playClip(clip, null);
    }

    function loadLibrary () {
      fetch(`${location.origin}/mixamo-clips/index.json`)
        .then(r => { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
        .then(entries => {
          if (destroyed) return;
          if (!Array.isArray(entries) || !entries.length) throw new Error("empty index");
          libEntries = entries;
          libLoaded = true;
          libTab.hidden = false;
          buildGroupChips();
          applyLibFilter();
          activateTab(libTab);
        })
        .catch(() => { if (!destroyed) libSection.hidden = true; }); // leave the rest of the panel working
    }

    libFilter.addEventListener("input", applyLibFilter);
    libList.addEventListener("scroll", renderLibRows, { passive: true });
    // Clicking a row plays its clip; clicking its checkbox only toggles the export selection.
    libRows.addEventListener("click", ev => {
      const target = ev.target;
      if (!target || !target.closest) return;
      if (target.closest(".animate-lib-check")) return;   // the change event below handles selection
      const row = target.closest("[data-libid]");
      if (row) playLibClip(row.dataset.libid);
    });
    libRows.addEventListener("change", ev => {
      if (ev.target && ev.target.classList && ev.target.classList.contains("animate-lib-check")) handleCheck(ev.target);
    });
    libRows.addEventListener("keydown", ev => {
      if (ev.target.classList && ev.target.classList.contains("animate-lib-check")) return;
      if ((ev.key === "Enter" || ev.key === " ") && ev.target.dataset && ev.target.dataset.libid) {
        ev.preventDefault();
        playLibClip(ev.target.dataset.libid);
      }
    });
    downloadBtn.addEventListener("click", exportClips);
    loadLibrary();

    function frameCharacter(box) {
      const center = box.getCenter(new THREE.Vector3());
      const size = box.getSize(new THREE.Vector3());
      const distance = Math.max(size.y * 1.16, .5) / (2 * Math.tan(rad(FOV) / 2));
      controls.target.copy(center);
      camera.position.setFromSpherical(new THREE.Spherical(distance, rad(82), 0)).add(center);
      controls.minDistance = distance * .1;
      controls.maxDistance = distance * 3;
      camera.near = Math.max(distance / 100, .01);
      camera.far = distance * 10;
      camera.updateProjectionMatrix();
      characterHeight = size.y;
      const reach = size.y * 1.3;   // the shadow camera's half-size: covers a character with arms and legs flung out
      Object.assign(key.shadow.camera, { left: -reach, right: reach, top: reach, bottom: -reach, near: .01, far: size.y * 8 });
      key.shadow.camera.updateProjectionMatrix();
      key.target.position.copy(center);
      key.position.copy(center).addScaledVector(KEY_OFFSET, size.y);
      const floor = new THREE.Mesh(new THREE.PlaneGeometry(size.y * 40, size.y * 40), new THREE.ShadowMaterial({ opacity: .32 }));
      floor.rotation.x = -Math.PI / 2;
      floor.position.set(center.x, box.min.y + size.y * .001, center.z);
      floor.receiveShadow = true;
      scene.add(floor);
      grid = new THREE.GridHelper(Math.max(size.x, size.z) * 2 + size.y * .5, 20, 0x9aa5b1, 0x6e7a87);
      grid.material.transparent = true;
      grid.material.opacity = .8;
      grid.position.set(center.x, box.min.y, center.z);
      scene.add(grid);
      applyView();
    }

    /* ---------- the stage colour, the Light slider and the swatches ---------- */

    // The colour the stage shows: the chosen background, else the panel's own stage colour.
    function stageColour() {
      return view.background || getComputedStyle(viewport).getPropertyValue("--ap-stage").trim() || "#d6dce3";
    }
    function luminance(colour) {
      const probe = document.createElement("canvas").getContext("2d");
      probe.fillStyle = colour;
      const hex = probe.fillStyle;                     // the browser normalises any CSS colour to #rrggbb
      const [r, g, b] = [1, 3, 5].map(i => parseInt(hex.slice(i, i + 2), 16) / 255);
      return 0.2126 * r + 0.7152 * g + 0.0722 * b;
    }
    function applyView() {
      viewport.style.background = view.background || "";
      if (renderer) renderer.toneMappingExposure = view.light;
      if (grid) {
        // the grid takes the opposite brightness of the background: dark lines on a light stage, light on a dark one
        const dark = luminance(stageColour()) < 0.45;
        const lines = Array.isArray(grid.material) ? grid.material : [grid.material];
        const colour = new THREE.Color(dark ? 0xd8dde3 : 0x4a525c);
        for (const material of lines) { material.vertexColors = false; material.color = colour; material.needsUpdate = true; }
      }
      for (const button of swatches.children) button.setAttribute("aria-checked", String(button.dataset.colour === (view.background || "")));
      lightSlider.value = String(view.light);
    }
    function saveView() {
      try { localStorage.setItem(VIEW_KEY, JSON.stringify(view)); } catch { /* private window */ }
    }
    lightSlider.addEventListener("input", () => { view.light = parseFloat(lightSlider.value); applyView(); saveView(); });
    swatches.addEventListener("click", (event) => {
      const button = event.target.closest(".animate-swatch");
      if (!button) return;
      view.background = button.dataset.colour || "";
      applyView(); saveView();
    });

    /* ---------- render loop ---------- */

    const clock = new THREE.Clock();
    renderer.setAnimationLoop(() => {
      const delta = Math.min(clock.getDelta(), .1);
      if (mixer && !paused) mixer.update(delta);
      if (follow) {   // keep the key light (and its shadow area) on the character
        follow.getWorldPosition(followAt);
        followAt.y = key.target.position.y;
        key.target.position.copy(followAt);
        key.position.copy(followAt).addScaledVector(KEY_OFFSET, characterHeight);
      }
      if (currentAction && !scrubbing) {
        scrub.value = String(currentAction.time);
        timeReadout.textContent = `${currentAction.time.toFixed(2)} / ${currentClip.duration.toFixed(2)} s`;
      }
      controls.update();
      renderer.render(scene, camera);
    });

    /* ---------- load the rigged GLB ---------- */

    const url = `/api/rigged/${encodeURIComponent(run)}/${encodeURIComponent(file)}`;
    new THREE.GLTFLoader().loadAsync(url).then(gltf => {
      if (destroyed) return;
      // the character casts its shadow on the floor but takes none itself: self-shadowing on a skinned mesh left black patches
      gltf.scene.traverse(o => { if (o.isMesh) { o.castShadow = true; o.receiveShadow = false; } });
      scene.add(gltf.scene);
      frameCharacter(new THREE.Box3().setFromObject(gltf.scene));
      mixer = new THREE.AnimationMixer(gltf.scene);
      mixer.timeScale = parseFloat(speedSelect.value);
      // Capture the pelvis rest transform + scene node names so Mixamo clips can drive root motion at this character's scale.
      gltf.scene.updateMatrixWorld(true);
      sceneNodeNames = new Set();
      let pelvisNode = null;
      gltf.scene.traverse(o => { if (o.name) { sceneNodeNames.add(o.name); if (o.name === "pelvis" && !pelvisNode) pelvisNode = o; } });
      follow = pelvisNode || gltf.scene;
      if (pelvisNode) {
        const box = new THREE.Box3().setFromObject(gltf.scene);
        const pelvisWorldY = pelvisNode.getWorldPosition(new THREE.Vector3()).y;
        const parentQuat = pelvisNode.parent ? pelvisNode.parent.getWorldQuaternion(new THREE.Quaternion()) : new THREE.Quaternion(0, 0, 0, 1);
        pelvisInfo = { restLocal: pelvisNode.position.clone(), parentQuatInv: parentQuat.clone().invert(), H: Math.max(0.05, pelvisWorldY - box.min.y) };
        const feet = ["foot_l", "foot_r", "ball_l", "ball_r", "ball_leaf_l", "ball_leaf_r"].map(n => gltf.scene.getObjectByName(n)).filter(Boolean);
        if (feet.length) {
          const p = new THREE.Vector3();
          groundInfo = { model: gltf.scene, feet, restLow: Math.min(...feet.map(f => f.getWorldPosition(p).y)), parentQuatInv: parentQuat.clone().invert(),
                         parentScale: pelvisNode.parent ? pelvisNode.parent.getWorldScale(new THREE.Vector3()) : new THREE.Vector3(1, 1, 1) };
        }
      }
      addClipButtons(gltf.animations);
      if (gltf.animations.length) {
        playClip(gltf.animations[0], clipButtons[0]);
        playButton.disabled = false;
        status.hidden = true;
      } else {
        status.textContent = "The model loaded, but this file has no animations to play.";
      }
    }).catch(error => {
      if (destroyed) return;
      status.classList.add("animate-status-error");
      status.textContent = `The rigged model could not be loaded: ${error.message || error}`;
    });

    /* ---------- teardown ---------- */

    function destroy() {
      if (destroyed) return;
      destroyed = true;
      if (renderer) renderer.setAnimationLoop(null);
      if (resizeObserver) resizeObserver.disconnect();
      if (libResizeObserver) libResizeObserver.disconnect();
      if (controls) controls.dispose();
      if (mixer) mixer.stopAllAction();
      if (scene) {
        scene.traverse(object => {
          if (object.geometry) object.geometry.dispose();
          const materials = object.material ? (Array.isArray(object.material) ? object.material : [object.material]) : [];
          for (const material of materials) {
            for (const value of Object.values(material)) if (value && value.isTexture) value.dispose();
            material.dispose();
          }
        });
        scene.clear();
      }
      if (pmrem) pmrem.dispose();
      if (renderer) {
        renderer.dispose();
        renderer.domElement.remove();
      }
      root.remove();
    }

    // What the view controls are doing right now — the click-through tests read the renderer through this.
    window.__animateView = () => ({
      exposure: renderer ? renderer.toneMappingExposure : null,
      grid: grid && grid.material && grid.material.color ? grid.material.color.getHex() : null,
      light: view.light, background: view.background,
    });
    return { destroy };
  }

  window.AnimatePanel = { mount };
})();
