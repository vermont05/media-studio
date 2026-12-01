/* Scenes is a core view (#scenes, web/scenes.js). This panel exists only so opening a scenes job
   from the tray lands on a pointer instead of an error — exporting itself runs in core code. */
(function () {
'use strict';

Studio.register('scenes', {
  mount(el) {
    el.replaceChildren(Shell.el('div', { class: 'view' },
      Shell.el('p', { class: 'message', text: 'Scenes live in the Scenes view on the left. Exported clips show up in the Library with all their source clips as parents.' }),
      Shell.el('div', { class: 'row' },
        Shell.el('button', { class: 'primary', type: 'button', text: 'Open Scenes',
          onclick: () => { location.hash = '#scenes'; } }))));
  },
});

})();
