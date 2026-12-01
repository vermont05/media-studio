# The Studio module panel API

A module panel is a plain JS file (`ui` in `module.json`, default `ui.js`), served from
`/modules/<id>/<ui>` and loaded by the shell as a `<script>` the first time the module's tab is opened
(it is cached in the page, so later visits are instant). The file registers itself:

```js
Studio.register("<module id>", {
  mount(el, api) { /* build the panel inside el */ },
  unmount() { /* the tab was left: drop listeners/timers */ },
  fill(params) { /* optional: prefill from an asset's saved params (Reuse) or an action handoff */ },
});
```

`mount` gets a clean element and the `api` object below. The shell calls `unmount` when the route
leaves the module. `fill` is called right after `mount` when the user arrived from **Reuse** (an
asset's `params`) or from an asset's **Use this asset** action button, where `fill` receives
`{ action: "<action id>", inputs: ["<asset id>", …] }` — apply them to your form.

## api

| call | what it does |
|---|---|
| `api.submit(action, body, inputs)` | POST `/api/jobs` with `{module: <this module>, action, ...body, inputs}`. Resolves to the created job. `body` is your params (the server hands them to `create()`). |
| `api.assets(query)` | GET `/api/assets`. `query` may hold `kind`, `q`, `project`, `parent`, `favorite`, `limit`, `before`. Resolves to the asset list, newest first. Drafts (a creation's in-between files) are hidden, like a module panel's dismissed variants; `drafts: 1` lists them too. |
| `Shell.json('/api/assets?grouped=1')` | The same library as one entry per *creation* (the assets linked through `parents`): `{groups: [{group, kind, created, start, final, current, asset, start_asset, final_asset, drafts, members}]}`. A card's `asset` is the creation's current output. |
| `Shell.json('/api/groups/<root>')` | One creation with the roles of every file in it (`start` / `final` / `current` / `draft` / `kept`), newest first, plus `draft_days`. |
| `Shell.post('/api/assets/<id>/keep', {keep})` | Pin a file (never drafted, never trashed) or let it go. |
| `Shell.post('/api/assets/<id>/restore', {})` | Make a draft the creation's current output again. |
| `Shell.creationHistory(card, box)` | The History drawer of a creation, opened inside `box` (Keep / Make current / Delete for each of its older files). `card` is a `grouped=1` entry. |
| `api.upload(file)` | POST a raw `File`/`Blob` to `/api/upload` (name goes in the `X-Filename` header). Resolves to the new asset. |
| `api.onJob(jobId, cb)` | Calls `cb(job)` on each tray poll (every 2 s while jobs are active) until the job is done/failed, then unsubscribes. Returns an unsubscribe function. Jobs this panel created are always in the tray's newest-20 window. |
| `api.select(assetId)` | Opens the asset (`#asset/<id>`): big preview center, detail panel right. |
| `api.intent(model?)` | One POST `/api/intent` for this module (model defaults to the module's first). Use `Studio.watchIntent` instead of calling this per keystroke. |
| `api.pick(kind?)` | Opens the library picker (filter chips by `kind`, search). Resolves to the picked asset id, or `null` if cancelled. |
| `api.actions()` / `api.models()` | This module's manifest `actions` / `models`, straight from `/api/box`. |

## Studio.watchIntent(el, module, model?)

**Off by default (`Shell.PRELOAD_ON_INTENT = false`): models load only when a job runs, as its Load step.**
Nothing loads on opening a tab, focusing a field or typing.

With the switch on, it fires POST `/api/intent` on focus or the first keystroke, at most once per 10 s per
module+model, and the residency manager loads the model when the GPU is free. Modules keep calling it either
way; it returns a detach function.

```js
Studio.watchIntent(textarea, "image", "sd-model");
```

## Rules the shell assumes

* Render all text with `textContent` (the shell does the same, everywhere).
* Don't fetch your own `ui` file, don't use iframes, don't touch the nav/tray/detail DOM — use the `api`.
* A panel that throws in `mount` shows an error message; the shell keeps running.

## Tabs: order and visibility are manifest data

The page's top bar carries one pill tab per module, in `order` (from `module.json`) among the core views
(Library, `data-order="2"` in `index.html`). A box with fewer modules shows fewer tabs. The tab row scrolls
sideways by itself; the page never does. `module.json` may add a `"nav"` key:

* missing — the tab is the module's `title`, in its `order`, opening `#m/<id>` (the default);
* `"nav": false` — no tab. The module keeps its `#m/<id>` route, panel and API (Demo has no tab);
* `"nav": {"tab": "mesh", "tabTitle": "Mesh", "tabIcon": "⬡"}` — the module joins a **shared tab**
  `#m/mesh`. Its `order` places the tab; the manifest that first claims the tab gives it its title and
  icon. Unavailable modules stay dimmed, as usual.

## Shared tabs: a page + panels that fill the advanced box

A shared tab (`#m/mesh` = Characters + Objects) is composed by the shell from two pieces:

**1. The tab's own page**, registered by a plain script (web/mesh.js) — not a module panel:

```js
Shell.registerTab("mesh", function (view, group) {
  const node = Shell.el("div", { class: "view" } /* … */);
  return {
    node,                                  // appended to the tab's view
    mount() { /* page starts: fetch, render, watch */ },
    fill(params) { return true; },         // a handoff (Reuse, Rig it, …): true takes it, false passes it on
                                           // (an async fill is fine: the shell awaits it)
    unmount() { /* page cleans up: watchers, WebGL boxes */ },
  };
});
```

**2. The member panels**, mounted with a third argument — **slots**, the shared
**"All options (advanced)"** box at the bottom of the page. Panels keep their whole option forms there;
their everyday flow lives in the page:

```js
Studio.register("characters", {
  mount(el, api, slots) {   // slots: {advanced} — the shared box
    if (slots && slots.advanced) { slots.advanced.append(heading, myForm); }
    else { /* your own page, as when you own your tab */ }
  },
});
```

Handoffs (`fill(params)`) go to the page first — they name creations, not forms; when the page answers
`false` they land in the panel whose manifest owns the `action`, as before. `#m/characters` and
`#m/objects` open `#m/mesh`.

## Shell.stepper: a reusable step flow (T19)

`Shell.stepper(host)` appends an accordion where **one step is open at a time**: finished steps collapse
to one line (✓, a summary, `Edit`), future steps are greyed one-liners, a step whose job is running shows
the job inside it (status chip, the shared step list, eta, Cancel), and a step whose result was outranked
by a newer earlier result is marked `out` (kept, "out of date", `Edit`). The open step shows what its
`build` makes and **one primary button at its bottom right**; secondary actions are plain text links.

```js
const stepper = Shell.stepper(hostEl);
stepper.render(defs, openIndex);           // repaints; the open step's build() runs, its cleanup runs next
// defs[i] = {
//   title, one,                          // the name; the greyed-step line
//   state: "done"|"out"|"todo"|"na"|"working",
//   summary,                             // the collapsed line
//   job,                                 // for "working": the live job row
//   build(host) -> optional cleanup fn,  // content of the open step (runs on each repaint)
//   primary: {label, title, disabled, onclick},
//   secondaries: [{label, title, disabled, onclick}],
//   error,                               // a job of this step that failed: its message, shown with a Retry
//   onRetry(), retryLabel, retryTitle,  // what Retry presses (the page re-presses its own job)
//   onEdit(),                            // the "Edit" button on a collapsed finished step
// }
```

A step whose job failed is never left spinning: `error` shows the job's own message in the step with a
`Retry` link beside it, and the step's own answers stay usable (T21). Background work (a picture read,
T21) is the page's business — the component only ever shows a job that is actually running.

## Shell.preview3d: the shared 3D preview (T22)

`Shell.preview3d(host, asset)` renders one mesh as the **thing you look at**, not a step of the flow: a
rigged model shows the Animate player (its clips, the Mixamo library, Show bones) with the export links
under it; an unrigged one shows the big orbit viewer (Reset view) with its `.glb` / OBJ download row.
The caller owns the header (name, badge, Edit…); this piece owns only the 3D content, so the Mesh tab's
Preview and the Library's asset detail show a model the same way. It returns the body with `destroy()`;
its renderer also joins `Shell.destroyViewers`, so a route change hands it back.

**The Look row (T23)** sits under both bodies, built by `Shell.lookRow(body, asset)` from the look saved
in localStorage per viewer (`studio.preview.look`): lighting presets `Shell.LOOK_LIGHTS` (Studio, Soft,
Sunset, Rim, Flat) + a light-direction slider, backdrop swatches `Shell.LOOK_BACKGROUNDS` (grey, white,
black, gradient, transparent-checker), Floor grid and Shadow, material filters, and a **Snapshot**
(`Shell.lookSnapshot` → `Shell.upload(file, null, parent)`, the server's `X-Parent` header files the PNG
under the model). Every change goes to `body.setLook(look)` — both the viewer box and the animate box
implement `setLook` / `snapshot` / `lookProbe`, queueing the look until their model is in.
`Shell.lookApplyFilter(group, filter)` swaps materials (Toon keeps the colour texture and adds an
inverted-hull outline bound to the skeleton, so it follows a rigged, animating mesh; Clay, Wireframe,
Normals; Normal restores the originals exactly). Phones fold the row into a "Look…" button.

The Mesh tab's Preview rides a deep link: `#m/<tab>/preview/<root>` re-parse (mount, reload, Back) opens
that creation's Preview — `Shell.parseHash` publishes its root as `Shell.pendingPreview`, which the tab
page consumes on `mount()`; every route that is not a preview clears the handoff, so the plain `#m/mesh`
a Close or Back lands on mounts the collection, not a stale Preview. Clicking a Collection card sets
that hash; Done / Finish land on it; the stepper opens only from the Preview's **Edit** (furthest step)
or **Rig it** (Rig step).

The Mesh page feeds it, and the step **state is derived, not stored**: `studio/lineage.py`
`step_state(assets, jobs)` reads a creation's assets (latest picture, latest mesh, rigged mesh, running
job, and the out-of-date rule) and `/api/groups/<root>` answers it as `"steps"` (per-step
`{i, title, state, summary, job}`, plus `busy`, `open`, `furthest`); the card keys `badge` / `engine` /
`stopped` / `humanoid` ride on `group_card`, so a Collection card can read "Rigged character · Pixal3D ·
Rigged & animated" without extra calls. The client mirrors only the small `JOB_STEP` table (action → the
step a job works in) for jobs pressed before the server's answer refreshes.

The page's marker editor uses `POST /api/assets/<id>/front-view` `{turn}` → `{run, file, info,
png(data URL)}`, and the characters action `rig_markers` sends the eight points
(`chin`, `groin`, `LeftElbow`, `RightElbow`, `LeftWrist`, `RightWrist`, `LeftKnee`, `RightKnee`) as model
`[x, y]` pairs — the character faces +Z, its own left is +X.
