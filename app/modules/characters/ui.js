/* The Characters panel — T19 slim. The five-step stepper in the Mesh tab (web/mesh.js) is what a
   person uses now: it asks the questions, shows the answers, and runs the jobs. What stays here is
   the turnaround app's whole Generate form, mounted into the tab's shared "All options (advanced)"
   box by the shell (see web/MODULE_API.md): engine, pose, styles, texture, hands, the sheet picker —
   everything the stepper's "More options" doesn't offer, on the same submit path (characters/api.py).
   Handoffs (Reuse, Rig it, …) go to the Mesh page first; the ones it declines — bare option fills —
   land in this form, so an asset view's Reuse keeps working. */
(function () {
'use strict';

const ENGINES = [['auto', 'Automatic'], ['pixal3d', 'Pixal3D (one picture)'], ['multiview', 'Multi-view (a sheet)']];
const STYLES = [['hybrid', 'Hybrid'], ['inferred', 'Inferred'], ['projection', 'Projection']];

let sheet = null, engineSel = null, styleBoxes = null, poseSel = null, nameIn = null, keepIn = null;
let runBtn = null, status = null, jobBox = null, sheetBox = null, showSheet = () => {};
let texSel = null, textureBox = null, pixalRow = null, mvRow = null, textureHint = null, updateTexture = () => {};
let handsOn = null, handFingers = null, handThickness = null, handWrist = null, handSmooth = null, handsBox = null, handRows = null;
let apiRef = null;   // mount's api, kept for the action handoffs fill() receives

// The hand replacement the turnaround app runs on A-pose models (MANO hands, separate fingers that bend
// when rigged). Defaults = the user's approved ones: 5 fingers, thickness 1.6.
function slider(min, max, step, value) {
  const input = Shell.el('input', { type: 'range', min, max, step, value: String(value) });
  const out = Shell.el('output', { class: 'mono-sm', text: String(value) });
  input.addEventListener('input', () => { out.textContent = input.value; });
  return [input, out];
}
function chosenHands() {
  if (!handsOn.checked || poseSel.value === 'drawn') return null;
  return { fingers: Number(handFingers.value), thickness: Number(handThickness[0].value),
           wrist: Number(handWrist[0].value), smooth: Number(handSmooth[0].value) };
}

const panel = {
  mount(el, api, slots) {
    sheet = null;
    apiRef = api;

    // ---------------------------------------------------------------- all options (advanced): the form as it was
    engineSel = Shell.el('select', { title: '3D method' }, ...ENGINES.map(([v, t]) => Shell.el('option', { value: v, text: t })));
    styleBoxes = Shell.el('div', { class: 'row' },
      ...STYLES.map(([value, label]) => Shell.el('label', { class: 'row' },
        Shell.el('input', { type: 'checkbox', value, checked: value === 'hybrid' }),
        Shell.el('span', { text: label }))));
    poseSel = Shell.el('select', { title: 'Pose' },
      Shell.el('option', { value: 'apose', text: 'A-pose (arms out, rigged)' }),
      Shell.el('option', { value: 'apose_view', text: 'A-pose but keep perspective (Pixal3D)',
        title: 'Redraw the pose from the picture\'s own camera angle instead of turning it to face front. Built with Pixal3D from that one picture, then turned to face front for the hands and the rig.' }),
      Shell.el('option', { value: 'drawn', text: 'As drawn' }));
    nameIn = Shell.el('input', { type: 'text', maxlength: '60', placeholder: 'the run name', style: 'width:220px' });
    keepIn = Shell.el('input', { type: 'text', maxlength: '500', placeholder: 'One black wristband on his left wrist only.' });
    runBtn = Shell.el('button', { class: 'primary', type: 'button', text: 'Generate' });
    status = Shell.el('span', { class: 'mono-sm muted' });
    jobBox = Shell.el('div', { class: 'card', hidden: true });   // the running job's step list
    sheetBox = Shell.el('div', { class: 'row' });
    handsOn = Shell.el('input', { type: 'checkbox' });   // off by default: many characters (a Mewtwo) have no human hands
    handFingers = Shell.el('select', { title: 'Fingers' },
      Shell.el('option', { value: '5', text: '5 fingers' }), Shell.el('option', { value: '4', text: '4 fingers (cartoon)' }));
    handThickness = slider(1.0, 2.0, 0.1, 1.6);
    handWrist = slider(0.8, 1.4, 0.05, 1.0);
    handSmooth = slider(0, 3, 0.25, 1.5);
    handRows = Shell.el('div', { class: 'view' },
      Shell.el('div', { class: 'row' }, Shell.el('span', { class: 'label', text: 'Fingers' }), handFingers),
      Shell.el('div', { class: 'row' }, Shell.el('span', { class: 'label', text: 'Finger thickness' }), ...handThickness),
      Shell.el('div', { class: 'row' }, Shell.el('span', { class: 'label', text: 'Wrist thickness' }), ...handWrist),
      Shell.el('div', { class: 'row' }, Shell.el('span', { class: 'label', text: 'Smooth the join' }), ...handSmooth));
    handsBox = Shell.el('div', { class: 'card' },
      Shell.el('label', { class: 'row' }, handsOn, Shell.el('b', { text: 'Replace the hands' }),
        Shell.el('span', { class: 'muted', text: 'Modelled hands with separate fingers that bend when rigged. Adds about 5 minutes. MANO model: non-commercial research licence.' })),
      handRows);
    // One Texture card: each 3D method has its own texture choice, shown only when that method can run.
    texSel = Shell.el('select', { title: 'Pixal3D texture' },
      Shell.el('option', { value: 'native', text: 'Pixal3D\'s own texture (as on EM680)' }),
      Shell.el('option', { value: 'supratex', text: 'Repaint with SUPRA-Tex (older; needed to replace the hands)' }));
    pixalRow = Shell.el('div', { class: 'row' }, Shell.el('span', { class: 'label', text: 'Pixal3D' }), texSel);
    mvRow = Shell.el('div', { class: 'row' }, Shell.el('span', { class: 'label', text: 'Multi-view' }), styleBoxes);
    textureHint = Shell.el('span', { class: 'muted' });
    textureBox = Shell.el('div', { class: 'card' },
      Shell.el('div', { class: 'row' }, Shell.el('b', { text: 'Texture' }), textureHint), pixalRow, mvRow);
    updateTexture = () => {
      const method = poseSel.value === 'apose_view' ? 'pixal3d' : engineSel.value;
      pixalRow.hidden = method === 'multiview';
      mvRow.hidden = method === 'pixal3d';
      textureHint.textContent = method === 'auto'
        ? 'Automatic picks the method from the sheet: one picture → Pixal3D, two or more views → Multi-view. Each uses its own row below.'
        : method === 'pixal3d' ? 'Pixal3D paints the model itself, from the picture.'
          : 'Hybrid, Inferred and Projection are the multi-view painter\'s styles (one model each).';
    };
    engineSel.addEventListener('change', () => updateTexture());
    poseSel.addEventListener('change', () => {
      handsBox.querySelectorAll('input,select').forEach((node) => { node.disabled = poseSel.value === 'drawn'; });
      // keep perspective = one picture into Pixal3D: the 3D method and texture styles don't apply
      const single = poseSel.value === 'apose_view';
      engineSel.disabled = single;
      if (single) engineSel.value = 'pixal3d';
      for (const box of styleBoxes.querySelectorAll('input')) box.disabled = single;
      updateTexture();
    });
    updateTexture();

    showSheet = () => {
      sheetBox.replaceChildren(
        Shell.el('span', { class: 'label', text: 'Turnaround sheet' }),
        Shell.el('span', { class: 'chip kind' }, sheet
          ? Shell.el('a', { href: `#asset/${encodeURIComponent(sheet)}`, text: sheet, style: 'color:inherit;text-decoration:none' })
          : Shell.el('span', { class: 'muted', text: 'none' })),
        Shell.el('button', { type: 'button', text: sheet ? 'Change sheet' : 'Pick sheet', onclick: async () => {
          const id = await api.pick('image');
          if (id) { sheet = id; showSheet(); }
        } }),
        sheet ? Shell.el('button', { type: 'button', text: '×', title: 'Remove',
          onclick: () => { sheet = null; showSheet(); } }) : '');
    };
    showSheet();

    runBtn.addEventListener('click', async () => {
      if (!sheet) { Shell.toast('Pick a turnaround sheet first.', 'error'); return; }
      try {
        runBtn.disabled = true;
        const styles = [...styleBoxes.querySelectorAll('input:checked')].map((input) => input.value);
        const job = await api.submit('from_sheet', { engine: engineSel.value, styles, pose: poseSel.value,
                                                     name: nameIn.value, keep: keepIn.value, hands: chosenHands(),
                                                     texture: texSel.value }, [sheet]);
        status.textContent = `job ${job.id} queued`;
        api.onJob(job.id, (j) => {
          if (j.steps && j.steps.length && j.status !== 'done' && j.status !== 'failed') Shell.renderJobCard(jobBox, j);
          else jobBox.hidden = true;
          if (j.status === 'done') { status.textContent = 'done'; runBtn.disabled = false; }
          else if (j.status === 'failed') { status.textContent = j.error || 'failed'; runBtn.disabled = false; }
          else status.textContent = `${j.status}${j.stage ? ` · ${j.stage}` : ''}`;
        });
      } catch (error) {
        runBtn.disabled = false;
        Shell.toast(error.message, 'error');
      }
    });

    const advancedForm = Shell.el('div', { class: 'view' },
        sheetBox,
        Shell.el('div', { class: 'row' },
          Shell.el('span', { class: 'label', text: '3D method' }), engineSel,
          Shell.el('span', { class: 'label', text: 'Pose' }), poseSel,
          Shell.el('span', { class: 'label', text: 'Name' }), nameIn),
        textureBox,
        Shell.el('div', { class: 'row' }, Shell.el('span', { class: 'label', text: 'Details to keep' }), keepIn),
        handsBox,
        Shell.el('div', { class: 'row' }, runBtn, status),
        Shell.el('div', { class: 'row' }, Shell.el('span', { class: 'muted mono-sm',
          text: 'The Mesh tab steps do the everyday flow; this form is the turnaround app\'s whole Generate form — same job, same sheet.' })));
    // the box the page wraps the form in; a host tab wraps its own (one "All options (advanced)" for the tab)
    const advanced = Shell.el('details', { class: 'card' },
      Shell.el('summary', { text: 'All options (advanced)' }), advancedForm);

    if (slots && slots.advanced) {
      slots.advanced.append(Shell.el('div', { class: 'row' },
        Shell.el('b', { text: 'Characters — the whole Generate form' })), advancedForm, jobBox);
    } else {
      el.replaceChildren(Shell.el('div', { class: 'view' }, advanced, jobBox));
    }
  },

  unmount() {
    sheet = null;
    if (jobBox) jobBox.hidden = true;
  },

  fill(params) {
    if (!engineSel) return;
    // Rigging handoffs run in the model's own asset view; the Mesh page takes redraws and sheet fills.
    // What lands here is a bare option fill (Reuse from an asset view), same as before.
    if (params.action === 'autorig' || params.action === 'export_clips') {
      const id = (params.inputs || [])[0];
      if (status) {
        status.textContent = params.action === 'autorig'
          ? 'Rig it from the model\'s asset view: 3D stages → Rig it.'
          : 'Bake clips in the Animate view: tick clips in the Mixamo library, then Export.';
      }
      if (id && apiRef) apiRef.select(id);
      return;
    }
    if (params.engine) engineSel.value = params.engine;
    if (params.pose) { poseSel.value = params.pose; poseSel.dispatchEvent(new Event('change')); }
    nameIn.value = params.name || '';
    keepIn.value = params.keep || '';
    if (params.texture) texSel.value = params.texture === 'supratex' ? 'supratex' : 'native';
    handsOn.checked = !!params.hands;
    handRows.hidden = !handsOn.checked;
    if (params.hands) {
      handFingers.value = String(params.hands.fingers || 5);
      for (const [pair, key] of [[handThickness, 'thickness'], [handWrist, 'wrist'], [handSmooth, 'smooth']]) {
        if (params.hands[key] != null) { pair[0].value = String(params.hands[key]); pair[1].textContent = String(params.hands[key]); }
      }
    }
    const styles = Array.isArray(params.styles) ? params.styles : ['hybrid'];
    for (const input of styleBoxes.querySelectorAll('input')) input.checked = styles.includes(input.value);
    if (params.inputs && params.inputs[0]) { sheet = params.inputs[0]; showSheet(); }
  },
};

Studio.register('characters', panel);

})();
