/* The 3D viewer: a GLB in a pane (orbit, auto-fit camera, wireframe, animations) built on the three.js
   copies in web/vendor/, plus the library's mesh snapshots. three.js is loaded lazily — the first time a
   mesh is shown — and kept for the rest of the page's life. Plain JS, all text through textContent. */
(function () {
'use strict';

const VENDOR = ['/web/vendor/three.min.js', '/web/vendor/OrbitControls.js',
                '/web/vendor/RoomEnvironment.js', '/web/vendor/GLTFLoader.js'];
const SNAP_SIZE = 128;         // a library tile is small: 128 px is plenty
const snapCache = new Map();   // asset id -> data URL (rendered once per mesh, kept in memory)
const snapWIP = new Map();     // asset id -> the render in flight
const live = new Set();        // every viewer3d box the page is showing right now
let threePromise = null;

function loadScript(src) {
  return new Promise((resolve, reject) => {
    const script = Shell.el('script', { src });
    script.onload = () => resolve(src);
    script.onerror = () => reject(new Error(`Can't load ${src}.`));
    document.head.append(script);
  });
}

Shell.loadThree = function () {
  if (!threePromise) {
    // order matters: the add-ons read THREE itself, so each waits for the one before it
    threePromise = VENDOR.reduce((chain, src) => chain.then(() => loadScript(src)), Promise.resolve())
      .then(() => {
        if (!window.THREE || !window.THREE.GLTFLoader) throw new Error('three.js did not provide its GLTF loader.');
        return window.THREE;
      })
      .catch((error) => { threePromise = null; throw error; });
  }
  return threePromise;
};

/* ---------- one GLB in one element ---------- */

function Pane(host, statusEl, bare) {
  const THREE = window.THREE;
  this.statusEl = statusEl || null;
  this.bare = !!bare;   // the bare viewer is the model itself: orbit only, no bar, no animations row
  this.renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
  this.renderer.setPixelRatio(Math.min(2, window.devicePixelRatio || 1));
  this.renderer.outputEncoding = THREE.sRGBEncoding;
  this.renderer.toneMapping = THREE.ACESFilmicToneMapping;
  this.stage = Shell.el('div', { class: 'viewer-stage' });   // the canvas's own box: its size is the render size
  this.stage.append(this.renderer.domElement);
  host.append(this.stage);
  this.scene = new THREE.Scene();
  const env = new THREE.PMREMGenerator(this.renderer).fromScene(new THREE.RoomEnvironment(), 0.04);
  this.scene.environment = env.texture;
  this.envTexture = env.texture;
  /* T23 Look rig: key / fill / rim / ambient around the model, a shadow floor, and a grid — all quiet
     until a look switches them on. The light-direction slider spins the key; fill sits 90° off it,
     rim opposite behind. */
  this.look = null;
  this.center = new THREE.Vector3(); this.radius = 1; this.floorY = 0;
  this.lightTarget = new THREE.Object3D();
  this.key = new THREE.DirectionalLight(0xffffff, 0);
  this.key.castShadow = true;
  this.key.shadow.mapSize.set(1024, 1024);
  this.key.shadow.bias = -0.0005;
  this.fill = new THREE.DirectionalLight(0xffffff, 0);
  this.rim = new THREE.DirectionalLight(0xffffff, 0);
  this.fill.target = this.lightTarget; this.rim.target = this.lightTarget;
  this.ambient = new THREE.AmbientLight(0xffffff, 0);
  this.ground = new THREE.Mesh(new THREE.PlaneGeometry(1, 1), new THREE.ShadowMaterial({ opacity: 0.28 }));
  this.ground.rotation.x = -Math.PI / 2;   // a PlaneGeometry stands upright (XY); lay it flat as the floor
  this.ground.receiveShadow = true;
  this.ground.visible = false;
  this.grid = null;
  this.scene.add(this.key, this.key.target, this.fill, this.rim, this.ambient, this.lightTarget, this.ground);
  this.camera = new THREE.PerspectiveCamera(40, 1, 0.01, 500);
  this.controls = new THREE.OrbitControls(this.camera, this.renderer.domElement);
  this.controls.enableDamping = true;
  this.controls.dampingFactor = 0.08;
  this.mixer = null; this.action = null; this.clips = [];
  this.group = null; this.wireframe = false;
  this.clock = new THREE.Clock();
  this.playing = false;
  this.frame = null; this.stopped = false;

  this.bar = Shell.el('div', { class: 'row' },
    Shell.el('button', { type: 'button', text: 'Reset view', title: 'Put the camera back on the whole model',
      onclick: () => this.fit() }),
    Shell.el('button', { type: 'button', text: 'Wireframe', 'aria-pressed': 'false',
      onclick: (event) => { this.setWireframe(!this.wireframe); event.target.setAttribute('aria-pressed', String(this.wireframe)); } }));
  this.playRow = Shell.el('div', { class: 'row', hidden: true });
  if (!this.bare) host.append(this.bar);
  if (!this.bare) host.append(this.playRow);

  this.resize = () => {
    const width = Math.max(1, this.stage.clientWidth), height = Math.max(1, this.stage.clientHeight);
    this.renderer.setSize(width, height, false);
    this.camera.aspect = width / height;
    this.camera.updateProjectionMatrix();
  };
  this.observer = new ResizeObserver(() => this.resize());
  this.observer.observe(this.stage);
  this.resize();
  this.spin();
  if (statusEl) statusEl.textContent = 'Loading the model…';
}

Pane.prototype.spin = function () {
  if (this.stopped) return;
  this.frame = requestAnimationFrame(() => this.spin());
  const step = this.clock.getDelta();
  if (this.mixer && this.playing) this.mixer.update(step);
  this.controls.update();
  this.renderer.render(this.scene, this.camera);
};

Pane.prototype.show = function (url) {
  const THREE = window.THREE;
  if (this.group) { this.scene.remove(this.group); this.group = null; }
  this.mixer = null; this.action = null; this.clips = [];
  this.playRow.hidden = true;
  const status = this.statusEl;
  if (status) status.textContent = 'Loading the model…';
  return new Promise((resolve, reject) => {
    new THREE.GLTFLoader().load(url, (gltf) => {
      if (this.stopped) { reject(new Error('the viewer was closed')); return; }
      this.group = gltf.scene;
      this.scene.add(this.group);
      this.clips = gltf.animations || [];
      this.buildPlay();
      this.fit();
      this.setWireframe(this.wireframe);
      if (this.look) this.setLook(this.look);   // a queued look rides every reload (a Turn reloads the file)
      if (status) status.textContent = '';
      resolve(this.group);
    }, undefined, (error) => {
      const note = (error && error.message) || 'the model could not be read';
      if (status) status.textContent = note;
      reject(new Error(note));
    });
  });
};

Pane.prototype.traverseMeshes = function (fn) {
  this.group.traverse((node) => {
    if (node.isMesh && node.material) fn(node);
  });
};

Pane.prototype.setWireframe = function (on) {
  this.wireframe = !!on;
  if (this.group) this.traverseMeshes((mesh) => {
    const materials = Array.isArray(mesh.material) ? mesh.material : [mesh.material];
    for (const material of materials) { material.wireframe = this.wireframe; material.needsUpdate = true; }
  });
};

/* Auto-fit: the camera looks at the model's centre from far enough that the whole box is in frame. */
Pane.prototype.fit = function () {
  const THREE = window.THREE;
  if (!this.group) return;
  const box = new THREE.Box3().setFromObject(this.group);
  const center = box.getCenter(new THREE.Vector3());
  const size = box.getSize(new THREE.Vector3());
  const radius = Math.max(0.01, size.length() / 2);
  this.center.copy(center); this.radius = radius; this.floorY = box.min.y;
  this.placeLights(); this.placeGround();
  this.controls.target.copy(center);
  const distance = radius / Math.sin(THREE.MathUtils.degToRad(this.camera.fov / 2)) * 1.15;
  this.camera.near = Math.max(0.01, distance - radius * 2);
  this.camera.far = distance + radius * 4;
  this.camera.position.set(center.x + distance * 0.55, center.y + distance * 0.35, center.z + distance * 0.8);
  this.camera.lookAt(center);
  this.controls.minDistance = radius * 0.2;
  this.controls.maxDistance = distance * 6;
  this.camera.updateProjectionMatrix();
  this.controls.update();
};

/* ---------- the T23 Look ---------- */

Pane.prototype.placeLights = function () {
  const THREE = window.THREE;
  const a = THREE.MathUtils.degToRad((this.look && this.look.angle) || 0);
  const dist = this.radius * 3.4;
  const lift = this.radius * 1.6;
  this.key.position.set(this.center.x + Math.cos(a) * dist, this.center.y + lift, this.center.z + Math.sin(a) * dist);
  this.fill.position.set(this.center.x - Math.sin(a) * dist, this.center.y + lift * 0.5, this.center.z + Math.cos(a) * dist);
  this.rim.position.set(this.center.x - Math.cos(a) * dist * 1.1, this.center.y + lift * 0.4, this.center.z - Math.sin(a) * dist * 1.1);
  this.key.target.position.copy(this.center);
  this.lightTarget.position.copy(this.center);
  const reach = this.radius * 1.5;
  Object.assign(this.key.shadow.camera, { left: -reach, right: reach, top: reach, bottom: -reach,
                                          near: 0.01, far: dist * 4 });
  this.key.shadow.camera.updateProjectionMatrix();
  this.key.target.updateMatrixWorld();
  this.lightTarget.updateMatrixWorld();
};

Pane.prototype.placeGround = function () {
  const THREE = window.THREE;
  const span = this.radius * 12;
  this.ground.position.set(this.center.x, this.floorY + this.radius * 0.001, this.center.z);
  this.ground.scale.set(span, span, 1);
  if (!this.grid) {
    this.grid = new THREE.GridHelper(this.radius * 6, 20, 0x9aa5b1, 0x6e7a87);
    this.grid.material.transparent = true;
    this.grid.material.opacity = 0.65;
    this.scene.add(this.grid);
  }
  this.grid.position.set(this.center.x, this.floorY, this.center.z);
};

/* Apply a look (shell.js Shell.lookRow). The model's own lights stay zero until this runs, so a
   plain viewer (stepper, snapshots) is untouched; the Preview sets a look the moment it mounts. */
Pane.prototype.setLook = function (look) {
  const THREE = window.THREE;
  this.look = { ...look };
  const preset = Shell.LOOK_LIGHTS[look.preset] || Shell.LOOK_LIGHTS.studio;
  const bg = Shell.LOOK_BACKGROUNDS[look.background] || Shell.LOOK_BACKGROUNDS.grey;
  this.scene.environment = preset.env ? this.envTexture : null;
  this.key.intensity = preset.key; this.key.color.setHex(preset.keyColour);
  this.fill.intensity = preset.fill; this.fill.color.setHex(preset.fillColour);
  this.rim.intensity = preset.rim;
  this.ambient.intensity = preset.ambient;
  this.renderer.shadowMap.enabled = !!look.shadow;
  this.key.castShadow = !!look.shadow;
  this.ground.visible = !!look.shadow;
  this.placeLights();
  if (this.group) {
    this.placeGround();
    this.grid.visible = look.grid !== false;
    this.traverseMeshes((mesh) => { if (!mesh.userData.lookHull) mesh.castShadow = !!look.shadow; });
    Shell.lookApplyFilter(this.group, look.filter);
  }
  this.stage.style.background = bg.css;
};

/* The canvas as it stands: render, then read in the same frame (no preserveDrawingBuffer needed). */
Pane.prototype.snapshot = function () {
  this.renderer.render(this.scene, this.camera);
  return this.renderer.domElement.toDataURL('image/png');
};

Pane.prototype.lookProbe = function () {
  return Shell.lookProbe(this.group);
};

Pane.prototype.buildPlay = function () {
  const host = this;
  if (this.bare) { this.playRow.hidden = true; return; }
  this.playRow.replaceChildren();
  if (!this.clips.length) { this.playRow.hidden = true; return; }
  const picker = Shell.el('select', { title: 'Animation' },
    ...this.clips.map((clip, index) => Shell.el('option', { value: String(index), text: clip.name || `Animation ${index + 1}` })));
  const playBtn = Shell.el('button', { type: 'button', text: 'Play' });
  const THREE = window.THREE;
  if (!this.mixer) this.mixer = new THREE.AnimationMixer(this.group);
  const pick = () => {
    const clip = this.clips[Number(picker.value) || 0];
    if (this.action) { this.action.stop(); this.mixer.removeAction(this.action); }
    this.action = this.mixer.clipAction(clip);
    this.action.reset().play();
    host.playing = true;
    playBtn.textContent = 'Pause';
  };
  playBtn.addEventListener('click', () => {
    host.playing = !host.playing;
    playBtn.textContent = host.playing ? 'Pause' : 'Play';
  });
  picker.addEventListener('change', pick);
  this.playRow.hidden = false;
  this.playRow.append(Shell.el('span', { class: 'label', text: 'Animation' }), picker, playBtn);
  pick();           // the first clip is ready to play the moment it is picked
  host.playing = false;
  playBtn.textContent = 'Play';
};

Pane.prototype.destroy = function () {
  this.stopped = true;
  if (this.frame) cancelAnimationFrame(this.frame);
  this.observer.disconnect();
  this.controls.dispose();
  if (this.mixer) this.mixer.stopAllAction();
  if (this.group) {
    this.traverseMeshes((mesh) => {
      mesh.geometry.dispose();
      for (const material of (Array.isArray(mesh.material) ? mesh.material : [mesh.material])) {
        for (const value of Object.values(material)) if (value && value.isTexture) value.dispose();
        material.dispose();
      }
    });
  }
  this.renderer.dispose();
  this.renderer.domElement.remove();
};

/* The viewer as the shell knows it: a box with a pane inside, closed when the view is replaced. */
Shell.viewer3d = function (asset, opts) {
  // opts.bare: the model alone (the stepper's Model step) — no download row, no bar, no animations.
  // opts.stamp: a cache-buster for a file this page just rewrote (a Turn from the stepper).
  const bare = !!(opts && opts.bare);
  const host = Shell.el('div', { class: 'viewer3d' });
  const status = Shell.el('p', { class: 'mono-sm muted' });
  let pane = null, closed = false, stamp = (opts && opts.stamp) || '';   // stamp: the file URL's cache-buster, set by a Turn
  let pendingLook = null;   // T23: the Preview's look, queued until the pane exists (the pane applies it after every show)
  const fileUrl = () => `/files/${encodeURIComponent(asset.id)}${stamp}`;
  const download = Shell.el('a', { href: fileUrl(), download: `${asset.id}.glb` }, 'Download the model (.glb)');
  const headRow = bare ? null : Shell.el('div', { class: 'row' },
    Shell.el('span', { class: 'chip kind', text: '3D model' }),
    download,
    Shell.markersLink(asset),
    Shell.el('a', { href: `/files/${encodeURIComponent(asset.id)}?format=obj`, download: `${asset.id}.obj.zip`, title: 'OBJ + MTL + textures in a ZIP (Mixamo, Blender, most 3D tools). The first download of a big model takes a little while.' }, 'Download as OBJ (.zip)'),
    Shell.turnButtons(asset, {
      onTurned: () => {
        stamp = `?turned=${Date.now()}`;   // the browser must re-read the file the box just rewrote
        download.href = fileUrl();         // and so must the download link beside it
        snapCache.delete(asset.id);        // and so must every tile's snapshot of it
        if (pane) pane.show(fileUrl());
      },
    }));
  const box = Shell.el('div', { class: 'view' },
    ...[headRow, host, status].filter(Boolean));
  Shell.loadThree().then(() => {
    if (closed) return;
    pane = new Pane(host, status, bare);
    if (pendingLook) pane.setLook(pendingLook);
    return pane.show(fileUrl());
  }).catch((error) => {
    if (!closed) status.textContent = `No 3D view here: ${error.message}`;
  });
  box.setLook = (look) => { pendingLook = look; if (pane) pane.setLook(look); };
  box.snapshot = () => (pane && !closed ? pane.snapshot() : null);
  box.lookProbe = () => (pane && !closed ? pane.lookProbe() : { meshes: 0, materials: 0, maps: 0, toon: 0, filter: 'normal' });
  box.destroy = () => { closed = true; live.delete(box); if (pane) pane.destroy(); pane = null; };
  live.add(box);
  return box;
};

/* A WebGL renderer per shown mesh: the shell calls this before it replaces the workspace or the detail panel. */
Shell.destroyViewers = function () {
  for (const box of [...live]) { try { box.destroy(); } catch (_) { /* already gone */ } }
  live.clear();
};

/* A WebGL owner built outside this file (the Animate view) joins the same set, so one route change
   closes every renderer on the page. Its box.destroy() must call Shell.freeViewer(box) itself. */
Shell.liveViewer = function (box) { live.add(box); };
Shell.freeViewer = function (box) { live.delete(box); };

/* ---------- the library's mesh snapshots ---------- */

Shell.meshSnapshot = function (asset) {
  // One small offscreen render per mesh, cached as a data URL (in memory only).
  if (snapCache.has(asset.id)) return Promise.resolve(snapCache.get(asset.id));
  if (snapWIP.has(asset.id)) return snapWIP.get(asset.id);
  const job = Shell.loadThree().then(() => new Promise((resolve) => {
    const THREE = window.THREE;
    const canvas = document.createElement('canvas');
    canvas.width = canvas.height = SNAP_SIZE;
    let renderer = null;
    try {
      renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true, preserveDrawingBuffer: true });
      renderer.outputEncoding = THREE.sRGBEncoding;
      const scene = new THREE.Scene();
      scene.environment = new THREE.PMREMGenerator(renderer).fromScene(new THREE.RoomEnvironment(), 0.04).texture;
      const camera = new THREE.PerspectiveCamera(40, 1, 0.01, 500);
      new THREE.GLTFLoader().load(`/files/${encodeURIComponent(asset.id)}`, (gltf) => {
        scene.add(gltf.scene);
        const box = new THREE.Box3().setFromObject(gltf.scene);
        const center = box.getCenter(new THREE.Vector3());
        const radius = Math.max(0.01, box.getSize(new THREE.Vector3()).length() / 2);
        const distance = radius / Math.sin(THREE.MathUtils.degToRad(camera.fov / 2)) * 1.15;
        camera.position.set(center.x + distance * 0.55, center.y + distance * 0.35, center.z + distance * 0.8);
        camera.lookAt(center);
        camera.near = Math.max(0.01, distance - radius * 2);
        camera.far = distance + radius * 4;
        camera.updateProjectionMatrix();
        renderer.setSize(SNAP_SIZE, SNAP_SIZE, false);
        renderer.render(scene, camera);
        const data = canvas.toDataURL('image/png');
        snapCache.set(asset.id, data);
        snapWIP.delete(asset.id);
        resolve(data);
      }, undefined, () => { snapWIP.delete(asset.id); resolve(null); });
    } catch (error) {  // no WebGL on this box: the tile keeps its cube icon
      snapWIP.delete(asset.id);
      resolve(null);
    }
    if (renderer) renderer.dispose();
  }));
  snapWIP.set(asset.id, job);
  return job;
};

/* A library tile for a mesh: the cube icon at once, the snapshot as soon as it is rendered. */
Shell.meshThumb = function (tile, asset) {
  const cube = Shell.cube();
  tile.append(cube);
  Shell.meshSnapshot(asset).then((data) => {
    if (!data || !tile.isConnected || tile.dataset.kind === 'image') return;
    cube.replaceWith(Shell.el('img', { src: data, alt: '', loading: 'lazy' }));
  }).catch(() => { /* the cube stays: a mesh without a snapshot is still a mesh */ });
};

})();
