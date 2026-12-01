/* The Music panel: an idea, 2 takes side by side, Keep on each, expandable lyrics, Reuse. */
(function () {
'use strict';

const LENGTHS = ['30 s', '1 min', '2 min', '3 min'];
const isMine = (asset) => !!(asset.params && asset.params.idea);

let ideaIn = null, captionIn = null, lyricsTa = null, lengthSel = null, instrBox = null, seedIn = null;
let runBtn = null, status = null, resultsBox = null, jobBox = null, detachIntent = null, detachMention = null;

Studio.register('music', {
  mount(el, api) {
    ideaIn = Shell.el('textarea', { rows: 2, placeholder: 'An idea: "a sleepy synth-pop song about closing the shop at midnight"' });
    captionIn = Shell.el('input', { type: 'text', placeholder: 'caption (optional) — genre, instruments, voice' });
    lyricsTa = Shell.el('textarea', { rows: 4, placeholder: 'lyrics (optional) — [Verse] / [Chorus] sections, or [Instrumental]' });
    lengthSel = Shell.el('select', {}, ...LENGTHS.map((v) => Shell.el('option', { value: v, text: v })));
    instrBox = Shell.el('input', { type: 'checkbox' });
    seedIn = Shell.el('input', { type: 'number', value: '-1', min: '-1', style: 'width:110px' });
    runBtn = Shell.el('button', { class: 'primary', type: 'button', text: 'Write 2 takes' });
    status = Shell.el('span', { class: 'mono-sm muted' });
    resultsBox = Shell.el('div', { class: 'view' });
    jobBox = Shell.el('div', { class: 'card', hidden: true });   // the running job's step list
    // No load on focus or typing: a song starts with the lyrics writer (the chat model), so ACE-Step loads only when
    // Write is pressed, as the job's own Load step. Preloading it here only held the GPU and showed a long loading panel.
    detachMention = Shell.mentionInput(ideaIn);

    runBtn.addEventListener('click', async () => {
      try {
        runBtn.disabled = true;
        const job = await api.submit('song', {
          idea: ideaIn.value, length: lengthSel.value, instrumental: instrBox.checked,
          lyrics: lyricsTa.value, caption: captionIn.value, seed: Number(seedIn.value),
        }, []);
        status.textContent = `job ${job.id} queued`;
        api.onJob(job.id, (j) => {
          if (j.steps && j.steps.length && j.status !== 'done' && j.status !== 'failed') Shell.renderJobCard(jobBox, j);
          else jobBox.hidden = true;
          if (j.status === 'done') { status.textContent = 'done'; runBtn.disabled = false; show(); }
          else if (j.status === 'failed') { status.textContent = j.error || 'failed'; runBtn.disabled = false; }
          else {
            const pct = j.status === 'running' && j.progress ? ` ${Math.round(j.progress * 100)}%` : '';
            status.textContent = `${j.status}${j.stage ? ` · ${j.stage}` : ''}${pct}`;
          }
        });
      } catch (error) {
        runBtn.disabled = false;
        Shell.toast(error.message, 'error');
      }
    });

    async function show() {
      const assets = (await api.assets({ kind: 'audio', limit: 60 })).filter(isMine);
      const songs = [];
      for (const asset of assets) {   // assets are newest first, so each job's two takes arrive together
        const last = songs[songs.length - 1];
        if (last && last.job === asset.job) last.items.push(asset);
        else songs.push({ job: asset.job, items: [asset] });
        if (songs.length >= 12) break;
      }
      songs.sort((a, b) => b.items[0].created - a.items[0].created);
      for (const song of songs) song.items.sort((x, y) => ((x.meta && x.meta.take) || 0) - ((y.meta && y.meta.take) || 0));
      if (!songs.length) {
        resultsBox.replaceChildren(Shell.el('p', { class: 'empty', text: 'No songs yet.' }));
        return;
      }
      resultsBox.replaceChildren(...songs.map((song) => card(song, api)));
    }

    function card(song, api) {
      const first = song.items[0];
      const songMeta = (first.meta && first.meta.song) || {};
      const lyrics = songMeta.lyrics || '';
      const body = Shell.el('div', { hidden: true, class: 'view' });
      body.append(Shell.el('pre', { class: 'text-preview', text: lyrics }));
      if (songMeta.caption) body.append(Shell.el('p', { class: 'muted', text: songMeta.caption }));
      const takes = Shell.el('div', { class: 'row' },
        ...song.items.map((asset) => Shell.el('div', { class: 'card', style: 'flex:1 1 240px' },
          Shell.el('audio', { src: `/files/${encodeURIComponent(asset.id)}`, controls: true, preload: 'metadata' }),
          Shell.el('div', { class: 'row' },
            Shell.el('span', { class: 'chip kind', text: `take ${(asset.meta && asset.meta.take) || '?'}` }),
            Shell.el('button', { type: 'button', text: 'Keep', onclick: () => keep(asset) }),
            Shell.el('button', { type: 'button', text: 'Reuse', onclick: () => fillForm(asset.params) })))));
      return Shell.el('div', { class: 'card' },
        Shell.el('div', { class: 'row' },
          Shell.el('h3', { style: 'margin:0;font-family:var(--display)', text: songMeta.title || first.id }),
          songMeta.bpm ? Shell.el('span', { class: 'chip kind', text: `${songMeta.bpm} bpm` }) : null,
          songMeta.keyscale ? Shell.el('span', { class: 'chip kind', text: songMeta.keyscale }) : null,
          Shell.el('button', { type: 'button', text: 'Lyrics', onclick: () => { body.hidden = !body.hidden; } })),
        takes, body,
        (first.meta && first.meta.note) ? Shell.el('p', { class: 'mono-sm muted', text: first.meta.note }) : null);
    }

    async function keep(asset) {
      try {
        await Shell.post(`/api/assets/${encodeURIComponent(asset.id)}`, { favorite: 1 });
        Shell.toast(`Kept take ${(asset.meta && asset.meta.take) || '?'}.`);
        Shell.emit('assets:changed');
      } catch (error) { Shell.toast(error.message, 'error'); }
    }

    el.replaceChildren(Shell.el('div', { class: 'view' },
      Shell.el('span', { class: 'label', text: 'Idea' }), ideaIn,
      Shell.el('span', { class: 'label', text: 'Caption and lyrics (optional — leave empty and the writer does it)' }),
      captionIn, lyricsTa,
      Shell.el('div', { class: 'row' },
        lengthSel,
        Shell.el('label', { class: 'row' }, instrBox, Shell.el('span', { text: 'instrumental' })),
        Shell.el('span', { class: 'label', text: 'Seed' }), seedIn),
      Shell.el('div', { class: 'row' }, runBtn, status),
      jobBox,
      Shell.el('div', { class: 'row' }, Shell.el('span', { class: 'label', text: 'Songs' })),
      resultsBox));
    show().catch(() => {});
  },

  unmount() {
    if (detachIntent) detachIntent();
    if (detachMention) detachMention();
    detachIntent = null; detachMention = null; ideaIn = null;
  },

  fill(params) { fillForm(params); },   // the shell hands us a job's params (the Reuse path)
});

/* The form refill at module scope: the Reuse buttons live inside mount's closures, where a method of
   the registered object is not in scope — calling fill() there threw "fill is not defined". */
function fillForm(params) {
  if (!ideaIn) return;
  ideaIn.value = params.idea || '';
  captionIn.value = params.caption || '';
  lyricsTa.value = params.lyrics || '';
  if (params.length) lengthSel.value = params.length;
  instrBox.checked = !!params.instrumental;
  if (params.seed !== undefined && params.seed !== null) seedIn.value = String(params.seed);
}

})();
