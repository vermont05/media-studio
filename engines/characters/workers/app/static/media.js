/* media.js — the Video, Swap and Objects tabs (LTX Studio's controls as jobs of this app).
 *
 * Loaded from index.html before its inline script; uses the page's globals
 * ($, el, api, THREE, Pane) and its existing CSS classes.
 *
 *   window.mediaTabShown(tab)       — route() calls it after switching tabs
 *   window.mediaListChanged(list)   — the page's /api/media poll hands jobs here
 */
(function () {
  "use strict";

  const TABS = { video: "tabVideo", swap: "tabSwap", objects: "tabObjects" };
  const HASHES = ["#video", "#swap", "#objects"];
  const KINDS = { video: "video", swap: "swap", objects: "object" };  // job kind names: the objects tab lists "object" jobs
  const LISTS = { video: "videoJobs", swap: "swapJobs", objects: "objectJobs" };  // the <ul> each tab fills
  let jobs = [], known = "", tab = "", built = {}, viewer = null, shownGlb = "";

  function mediaMsg(id, text, isError) {
    const box = $(id);
    box.hidden = !text;
    box.textContent = text || "";
    box.classList.toggle("error", Boolean(isError));
  }

  function mediaActiveTab() {  // a media tab is visible and has a job that hasn't finished
    return Boolean(HASHES.includes(location.hash) && tab && jobs.some(job => job.kind === KINDS[tab] && (job.status === "queued" || job.status === "running")));
  }

  function mediaStart() {  // poll like refreshRuns: only while a media tab is visible and a job is alive
    setInterval(() => { if (!document.hidden && mediaActiveTab()) mediaFetch(); }, 3000);
  }

  async function mediaFetch() {
    let data;
    try { data = await api("api/media"); } catch { return; }
    const signature = JSON.stringify(data.jobs);
    if (signature === known) return;
    known = signature;
    jobs = data.jobs;
    renderMediaTab(tab);
  }

  function mediaTabShown(name) {
    tab = name in TABS ? name : "";
    if (!tab) return;
    if (!built[tab]) { built[tab] = true; builders[tab](); }
    renderMediaTab(tab);   // draw what is known now: the fetch below returns early when nothing changed since another tab's fetch
    mediaFetch();
  }

  function renderMediaTab(name) {
    if (!name) return;
    const list = jobs.filter(job => job.kind === KINDS[name]);
    const box = $(LISTS[name]);
    box.replaceChildren(...(list.length ? list.map(jobRow) : [el("li", { className: "muted", textContent: "Nothing started yet. Fill the form above and press the button." })]));
    if (name === "objects") objectsListChanged();
  }

  function mediaListChanged(list) {  // the page's run poll shares its /api/media answer
    const signature = JSON.stringify(list);
    if (signature === known) return;
    known = signature;
    jobs = list;
    renderMediaTab(tab);
  }

  /* ─── job rows, uploads, forms ─── */

  const SHAPES = ["Landscape 16:9", "Portrait 9:16", "Square 1:1"];
  const LENGTHS = ["Auto", "3 s", "5 s", "8 s"];
  const QUALITIES = ["Fast (half res)", "Standard"];
  const SWAP_LENGTHS = ["2 s", "4 s", "6 s"];
  const ENGINES = [["hunyuan", "Hunyuan3D 2.1"], ["trellis", "TRELLIS.2"]];
  const TEXTURES = [["supratex", "Faithful to photo (SUPRA-Tex)"], ["default", "Model's own painter"], ["none", "None (grey shape, faster)"]];
  const builders = { video: buildVideo, swap: buildSwap, objects: buildObjects };
  const forms = {};

  function field(labelText, control, hint) {  // like the page's .go labels: text above the control
    const parts = [el("span", { className: "k", textContent: labelText })];
    if (hint) parts.push(el("span", { className: "muted", textContent: hint }));
    parts.push(control);
    return el("label", { className: "media-field" }, ...parts);
  }

  function selectBox(id, values) {  // values: strings, or [value, label] pairs
    const select = el("select", { id });
    for (const item of values) {
      const [value, label] = Array.isArray(item) ? item : [item, item];
      select.append(el("option", { value, textContent: label }));
    }
    return select;
  }

  function buildVideo() {
    const form = $("videoForm");
    form.append(
      el("label", { className: "media-field media-wide" }, el("span", { className: "k", textContent: "Prompt" }),
        el("textarea", { id: "videoPrompt", rows: 4, maxLength: 2000, placeholder: "A golden retriever bounding through a sunlit meadow, slow-motion, cinematic…" })),
      el("div", { className: "media-controls" },
        field("Shape", selectBox("videoShape", SHAPES), "ignored when an image is given"),
        field("Length", selectBox("videoLength", LENGTHS)),
        field("Quality", selectBox("videoQuality", QUALITIES)),
        field("Seed", el("input", { type: "text", id: "videoSeed", inputMode: "numeric", placeholder: "blank = random", autocomplete: "off" })),
        el("label", { className: "check" }, el("input", { type: "checkbox", id: "videoEnhance", checked: true }), el("span", { textContent: "Improve my prompt" }))),
      el("div", { className: "go" }, el("button", { type: "button", className: "primary", id: "videoGo", textContent: "Generate" })));
    forms.video = { image: dropControl("videoForm", { label: "First frame (optional)", hint: "Drop, paste (Ctrl+V) or click. The video starts from this picture.", paste: true }) };
    $("videoGo").addEventListener("click", async () => {
      const seedRaw = $("videoSeed").value.trim();
      if (seedRaw !== "" && !/^\d+$/.test(seedRaw)) {
        mediaMsg("videoMessage", "The seed must be a whole number, or blank for random.", true);
        return;
      }
      if (!$("videoPrompt").value.trim()) {
        mediaMsg("videoMessage", "Type a prompt first.", true);
        $("videoPrompt").focus();
        return;
      }
      await postJob("api/media/video", () => ({
        prompt: $("videoPrompt").value.trim(),
        image: forms.video.image.id,
        shape: $("videoShape").value,
        length: $("videoLength").value,
        quality: $("videoQuality").value,
        enhance: $("videoEnhance").checked,
        seed: seedRaw === "" ? -1 : Number(seedRaw),
      }), $("videoGo"), [forms.video.image], "video");
    });
  }

  function buildSwap() {
    forms.swap = {
      video: dropControl("swapForm", { label: "1. Source video", hint: "Drop, click to choose. Your character takes the place inside it.", video: true }),
      image: dropControl("swapForm", { label: "2. New character", hint: "Drop, click to choose. A clear, full-body photo works best." }),
    };  // appends in this order: video, then character, like LTX Studio
    $("swapForm").append(
      el("div", { className: "media-controls" },
        field("Who to replace", el("input", { type: "text", id: "swapTarget", maxLength: 100, value: "person", autocomplete: "off" }), "e.g. \"person\", \"man on the left\", \"woman in red\""),
        field("Length", selectBox("swapLength", SWAP_LENGTHS), "from the start of your video"),
        el("label", { className: "media-field media-wide" }, el("span", { className: "k", textContent: "Optional description of the result" }),
          el("textarea", { id: "swapPrompt", rows: 2, maxLength: 1000, placeholder: "Leave blank to let the app describe the swap itself" }))),
      el("div", { className: "go" }, el("button", { type: "button", className: "primary", id: "swapGo", textContent: "Swap" })));
    $("swapLength").value = "4 s";
    $("swapGo").addEventListener("click", async () => {
      if (!forms.swap.video.file || !forms.swap.image.file) {
        mediaMsg("swapMessage", "Add the source video and the character picture first.", true);
        return;
      }
      await postJob("api/media/swap", () => ({
        video: forms.swap.video.id,
        image: forms.swap.image.id,
        target: $("swapTarget").value.trim() || "person",
        length: $("swapLength").value,
        prompt: $("swapPrompt").value.trim(),
      }), $("swapGo"), [forms.swap.video, forms.swap.image], "swap");
    });
  }

  function buildObjects() {
    const form = $("objectsForm");
    const onePanel = el("div", { className: "media-panel", id: "objectsPanelOne" });
    const viewsPanel = el("div", { className: "media-views", id: "objectsPanelViews", hidden: true },
      el("p", { className: "note muted", textContent: "Front is required, plus at least one of Left / Back / Right. Each is one picture of the same object." }));
    form.append(
      el("div", { className: "group", role: "group", ariaLabel: "Mode" },
        el("span", { className: "label", textContent: "Mode" }),
        el("button", { type: "button", id: "objectsModeOne", ariaPressed: "true", textContent: "One photo" }),
        el("button", { type: "button", id: "objectsModeViews", ariaPressed: "false", textContent: "Several views" })),
      onePanel, viewsPanel,
      el("div", { className: "media-controls", id: "objectPhotoControls" },
        field("Shape model", selectBox("objectEngine", ENGINES)),
        field("Texture", selectBox("objectTexture", TEXTURES))),
      el("div", { className: "media-controls" },
        field("Name (optional)", el("input", { type: "text", id: "objectName", maxLength: 60, autocomplete: "off" }))),
      el("div", { className: "go" }, el("button", { type: "button", className: "primary", id: "objectGo", textContent: "Make 3D" })));
    const photo = dropControl("objectsPanelOne", { label: "Photo of an object", hint: "Whole object, plain background, 3/4 view works best. Drop, click to choose.", msgId: "objectsMessage" });
    const boxes = {
      front: dropControl("objectsPanelViews", { label: "Front (required)", hint: "Drop, click to choose.", msgId: "objectsMessage" }),
      left: dropControl("objectsPanelViews", { label: "Left side", hint: "The object faces screen-left.", msgId: "objectsMessage" }),
      back: dropControl("objectsPanelViews", { label: "Back", hint: "Drop, click to choose.", msgId: "objectsMessage" }),
      right: dropControl("objectsPanelViews", { label: "Right side", hint: "The object faces screen-right.", msgId: "objectsMessage" }),
    };
    viewsPanel.append(
      el("label", { className: "check" }, el("input", { type: "checkbox", id: "objectViewsTexture", checked: true }),
        el("span", { textContent: "Paint textures from all views (SUPRA-Tex). Off = grey shape only" })),
      el("label", { className: "check" }, el("input", { type: "checkbox", id: "objectViewsFast" }),
        el("span", { textContent: "Fast shape (turbo, 5 steps instead of 50 — rougher)" })));
    const states = { photo, boxes };
    forms.objects = { mode: "one", states };
    const setMode = (mode) => {
      forms.objects.mode = mode;
      const isViews = mode === "views";
      $("objectsPanelOne").hidden = isViews;
      $("objectsPanelViews").hidden = !isViews;
      $("objectPhotoControls").hidden = isViews;
      $("objectsModeOne").setAttribute("aria-pressed", String(!isViews));
      $("objectsModeViews").setAttribute("aria-pressed", String(isViews));
    };
    $("objectsModeOne").addEventListener("click", () => setMode("one"));
    $("objectsModeViews").addEventListener("click", () => setMode("views"));
    $("objectGo").addEventListener("click", async () => {
      const isViews = forms.objects.mode === "views";
      const states2 = isViews ? Object.values(boxes) : [photo];
      if (isViews) {
        if (!boxes.front.file) { mediaMsg("objectsMessage", "Add at least the Front view (plus one or more of Left / Back / Right).", true); return; }
        if (!["left", "back", "right"].some(side => boxes[side].file)) { mediaMsg("objectsMessage", "Add at least one more view (Left, Back or Right). With one picture, use One photo mode.", true); return; }
      } else if (!photo.file) { mediaMsg("objectsMessage", "Add a photo of the object first.", true); return; }
      await postJob("api/media/object", () => ({
        ...(isViews ? Object.fromEntries(Object.entries(boxes).map(([side, box]) => [side, box.id]))
                    : { image: photo.id, engine: $("objectEngine").value, texture: $("objectTexture").value }),
        ...(isViews ? { texture: $("objectViewsTexture").checked, fast: $("objectViewsFast").checked } : {}),
        name: $("objectName").value.trim(),
      }), $("objectGo"), states2, "objects");
    });
    buildObjectsViewer();
  }

  function buildObjectsViewer() {
    $("objectPick").addEventListener("change", () => showObjectModel($("objectPick").value, $("objectPick").selectedOptions[0]?.textContent || "Model", true));
    objectsListChanged();
  }

  function objectsListChanged() {
    const done = jobs.filter(job => job.kind === "object" && job.status === "done" && job.files.some(f => f.name.endsWith(".glb")));
    const select = $("objectPick");
    const options = done.map(job => { const file = job.files.find(f => f.name.endsWith(".glb")); return [file.url, job.id]; });
    select.replaceChildren(...options.map(([url, id]) => el("option", { value: url, textContent: id })));
    $("objectViewer").hidden = !options.length;
    if (!options.length) { viewer?.destroy(); viewer = null; shownGlb = ""; return; }
    if (!options.some(([url]) => url === select.value)) select.value = options[0][0];
    if (select.value !== shownGlb) showObjectModel(select.value, select.selectedOptions[0]?.textContent || "Model");
  }

  function showObjectModel(url, label, setSelect) {
    if (!url) return;
    shownGlb = url;
    if (setSelect) $("objectPick").value = url;
    if (viewer) { viewer.show({ url, label }); return; }
    try {
      viewer = new Pane($("objectHost"), $("objectStatus"), $("objectCap"));
      viewer.onFirstFrame = () => viewer.place(...viewer.home());
    } catch {  // no WebGL on this machine: keep the download links, drop the pane
      $("objectViewer").hidden = true;
      viewer = null;
      return;
    }
    viewer.show({ url, label });
  }

  async function postJob(url, payload, button, states, name) {  // payload is built after the uploads, so it can use their ids
    button.disabled = true;
    try {
      for (const state of states) await addUpload(state);
      const answer = await api(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload()) });
      mediaMsg(`${name}Message`, `Started ${answer.job}. Its progress is listed below.`);
      uploadsClear(states);
      mediaFetch();
    } catch (error) {
      if (!error.upload) mediaMsg(`${name}Message`, error.message, true);
    }
    button.disabled = false;
  }

  function bar(progress) {  // a thin progress bar when the job reports 0..1
    const barEl = el("span");
    barEl.style.width = `${Math.max(2, Math.round(progress * 100))}%`;
    return el("div", { className: "bar", role: "progressbar", ariaLabel: "Stage progress" }, barEl);
  }

  function jobRow(job) {
    const row = el("li", {}, el("span", { className: "name", textContent: job.id }), el("span", { className: `chip ${job.status}`, textContent: job.status }));
    const detail = job.status === "running" ? (job.stage || "Working…")
      : job.status === "queued" ? "Waiting for the GPU."
      : job.status === "failed" ? job.error
      : [job.seconds ? `Done in ${Math.round(job.seconds)} s` : "", ...(job.notes || [])].join(" · ");
    if (detail) row.append(el("span", { className: "detail muted", textContent: detail }));
    if (job.status === "running" && job.progress != null) row.append(bar(job.progress));
    const out = [];
    if (job.prompt_used) {
      out.push(el("blockquote", { className: "prompt" }, el("b", { textContent: "Prompt used" }), document.createTextNode(job.prompt_used)));
    }
    for (const file of job.files) {
      if (file.name.endsWith(".mp4")) {
        out.push(el("span", { className: "k", textContent: file.name === "compare.mp4" ? "Original vs swapped" : file.name }));
        out.push(el("video", { src: file.url, controls: true, preload: "metadata", playsInline: true }));
      } else if (file.name.endsWith(".glb")) {
        out.push(glbLink(job, file));
      } else if (file.name.endsWith(".log")) {
        out.push(el("a", { href: file.url, target: "_blank", rel: "noopener", textContent: "job log" }));
      }
    }
    if (out.length) row.append(el("div", { className: "media-out" }, ...out));
    return row;
  }

  async function uploadMedia(file) {  // raw body upload; returns the id the job asks for
    const data = await api("api/media/upload", { method: "POST", headers: { "X-Filename": file.name }, body: file });
    return data.upload;
  }

  function dropControl(into, { label, hint, video = false, paste = false, msgId }) {
    const state = { file: null, id: null, url: "", msgId: msgId || into.replace("Form", "Message") };
    const picker = el("input", { type: "file", hidden: true, accept: video ? "video/*" : "image/*" });
    const preview = video ? el("video", { controls: true, className: "preview-video", hidden: true })
      : el("img", { alt: "The picture you added", hidden: true });
    const remove = el("button", { type: "button", textContent: "Remove", hidden: true });
    const box = el("div", { className: "drop", tabIndex: 0, role: "button", ariaLabel: label },
      el("strong", { textContent: label }), el("span", { className: "muted", textContent: hint }), preview, remove);
    const setFile = async (file) => {
      if (!file) return;
      const ok = (video ? file.type.startsWith("video/") : file.type.startsWith("image/"))
        || (video ? /\.(mp4|mov|webm)$/i : /\.(png|jpe?g|webp)$/i).test(file.name);
      if (!ok) return mediaMsg(state.msgId, video ? "That isn't a video. Choose an .mp4, .mov or .webm." : "That isn't a picture. Choose a .png, .jpg or .webp.", true);
      state.file = file;
      state.id = null;
      if (state.url) URL.revokeObjectURL(state.url);
      state.url = URL.createObjectURL(file);
      preview.src = state.url;
      preview.hidden = false;
      remove.hidden = false;
      mediaMsg(state.msgId, "");
    };
    box.addEventListener("click", e => { if (e.target !== remove) picker.click(); });
    box.addEventListener("keydown", e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); picker.click(); } });
    box.addEventListener("dragover", e => { e.preventDefault(); box.classList.add("over"); });
    box.addEventListener("dragleave", () => box.classList.remove("over"));
    box.addEventListener("drop", e => { e.preventDefault(); box.classList.remove("over"); setFile(e.dataTransfer.files[0]); });
    picker.addEventListener("change", e => { setFile(e.target.files[0]); e.target.value = ""; });
    remove.addEventListener("click", e => {
      e.stopPropagation();
      state.file = null; state.id = null;
      if (state.url) URL.revokeObjectURL(state.url);
      state.url = ""; preview.hidden = true; preview.removeAttribute("src"); preview.load?.();
      remove.hidden = true;
    });
    if (paste) document.addEventListener("paste", e => {
      if (location.hash !== `#${into.slice(0, into.indexOf("Form"))}`) return;
      const item = [...e.clipboardData.items].find(entry => entry.type.startsWith("image/"));
      if (item) { e.preventDefault(); setFile(item.getAsFile()); }
    });
    state.box = box;
    $(into).append(picker, box);
    return state;
  }

  async function addUpload(state) {  // upload the chosen file once, remember its id; "" when nothing was chosen
    if (!state.file) return "";
    mediaMsg(state.msgId, "Uploading…");
    try {
      state.id = await uploadMedia(state.file);
      mediaMsg(state.msgId, "");
      return state.id;
    } catch (error) {
      mediaMsg(state.msgId, `The upload failed: ${error.message}`, true);
      error.upload = true;
      throw error;
    }
  }

  function uploadsClear(states) { for (const state of states) { state.file = null; state.id = null; } }

  function glbLink(job, file) {
    const parts = [el("a", { href: file.url, download: `${job.id}.glb`, textContent: `Download ${file.name}` })];
    if (job.kind === "object" && job.status === "done") {
      const open = el("button", { type: "button", textContent: "View in 3D" });
      open.addEventListener("click", () => { $("objectPick").value = file.url; showObjectModel(file.url, job.id); });
      parts.push(open);
    }
    return el("span", { className: "group" }, ...parts);
  }

  window.mediaTabShown = mediaTabShown;
  window.mediaListChanged = mediaListChanged;
  mediaStart();
})();
