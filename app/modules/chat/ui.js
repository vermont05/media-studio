/* The Chat panel: a conversation streamed from POST /api/chat, kept in localStorage, replies saveable as text. */
(function () {
'use strict';

const KEY = 'chat.history';
const MAX_SAVED = 60;

let list = null, input = null, sendBtn = null, stopBtn = null, status = null;
let messages = [], controller = null;

function load() {
  const saved = Shell.store.get(KEY, []);
  messages = Array.isArray(saved) ? saved.filter((m) => m && typeof m.content === 'string'
    && (m.role === 'user' || m.role === 'assistant')).slice(-MAX_SAVED) : [];
}

Studio.register('chat', {
  mount(el, api) {
    load();
    // Chat is the one tab that loads on open: choosing Chat means talking now, so the chat model takes the GPU
    // right away (the studio model is unloaded first; a box that doesn't manage its chat model ignores this).
    // Agents do the same with POST /api/intent {"module": "chat"}; any studio job takes the GPU back.
    Shell.sendIntent('chat', 'chat-llm');
    list = Shell.el('div', { class: 'view' });
    input = Shell.el('textarea', { rows: 3, placeholder: 'Ask something. Enter sends, Shift+Enter starts a new line.' });
    sendBtn = Shell.el('button', { class: 'primary', type: 'button', text: 'Send' });
    stopBtn = Shell.el('button', { type: 'button', text: 'Stop', hidden: true });
    status = Shell.el('span', { class: 'mono-sm muted' });

    const save = () => Shell.store.set(KEY, messages.slice(-MAX_SAVED));
    const bubble = (message) => {
      const body = Shell.el('div', { class: 'prompt md' });   // answers arrive as a Markdown subset
      if (message.role === 'assistant' && Shell.markdown) Shell.renderMarkdown(body, message.content);
      else body.textContent = message.content;
      return Shell.el('div', { class: 'card' },
        Shell.el('div', { class: 'row' }, Shell.el('span', { class: 'chip kind', text: message.role })),
        body,
        message.role === 'assistant' ? Shell.el('div', { class: 'row' },
          Shell.el('button', { type: 'button', text: 'Save as text',
            onclick: () => saveAsText(message) })) : null);
    };

    async function saveAsText(message) {
      try {
        const prompt = messages.filter((m) => m.role === 'user').slice(-1)[0];
        const data = await Shell.post('/api/assets/text',
          { text: message.content, prompt: (prompt && prompt.content) || 'chat reply' });
        Shell.toast(`Saved as asset ${data.asset.id}.`);
        Shell.emit('assets:changed');
      } catch (error) { Shell.toast(error.message, 'error'); }
    }

    function render() {
      list.replaceChildren(...messages.map((message) => bubble(message)));
      list.scrollTop = list.scrollHeight;
    }

    function send() {
      const text = input.value.trim();
      if (!text || controller) return;
      messages.push({ role: 'user', content: text });
      input.value = '';
      const reply = { role: 'assistant', content: '' };
      messages.push(reply);
      save();
      render();
      const replyNode = list.lastChild ? list.lastChild.querySelector('.prompt') : null;
      runStream(reply, replyNode);
    }

    async function runStream(reply, replyNode) {
      controller = new AbortController();
      sendBtn.disabled = true; stopBtn.hidden = false; status.textContent = 'thinking…';
      let buffer = '';
      try {
        const response = await fetch('/api/chat', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ messages: messages.slice(0, -1) }),  // the empty reply is not sent back
          signal: controller.signal,
        });
        if (!response.ok || !response.body) {
          let note = `Request failed (${response.status})`;
          try { note = (await response.json()).error || note; } catch (_) { /* not json */ }
          status.textContent = note;
          finish();
          return;
        }
        const reader = response.body.getReader();
        const decoder = new TextDecoder();
        for (;;) {
          const chunk = await reader.read();
          if (chunk.done) break;
          buffer += decoder.decode(chunk.value, { stream: true });
          let split = buffer.indexOf('\n\n');
          while (split >= 0) {
            const block = buffer.slice(0, split);
            buffer = buffer.slice(split + 2);
            split = buffer.indexOf('\n\n');
            if (!handleEvent(block, reply, replyNode)) { status.textContent = 'stopped'; finish(); return; }
          }
        }
        status.textContent = '';
      } catch (error) {
        status.textContent = (error && error.name === 'AbortError') ? 'stopped' : (error.message || 'the chat failed');
      } finally {
        finish();
      }
    }

    function handleEvent(block, reply, replyNode) {
      for (const line of block.split('\n')) {
        if (!line.startsWith('data:')) continue;
        let payload = null;
        try { payload = JSON.parse(line.slice(5).trim()); } catch (_) { continue; }
        if (payload.delta) {
          reply.content += payload.delta;
          if (replyNode) replyNode.textContent = reply.content;
        } else if (payload.error) {
          Shell.toast(payload.error, 'error');
          return false;
        }
      }
      return true;
    }

    function finish() {
      controller = null;
      sendBtn.disabled = false;
      stopBtn.hidden = true;
      save();
      render();
    }

    input.addEventListener('keydown', (event) => {
      if (event.key === 'Enter' && !event.shiftKey) {   // Enter sends, Shift+Enter is a newline
        event.preventDefault();
        send();
      }
    });
    sendBtn.addEventListener('click', send);
    stopBtn.addEventListener('click', () => { if (controller) controller.abort(); });
    const clear = () => { messages = []; Shell.store.set(KEY, []); render(); status.textContent = ''; };
    const newBtn = Shell.el('button', { type: 'button', text: 'New chat', onclick: clear });

    el.replaceChildren(Shell.el('div', { class: 'view' },
      Shell.el('div', { class: 'row' },
        Shell.el('span', { class: 'label', text: 'Chat' }),
        Shell.el('span', { class: 'mono-sm muted', text: 'No GPU: this tab answers straight from the box model.' }),
        newBtn),
      list,
      input,
      Shell.el('div', { class: 'row' }, sendBtn, stopBtn, status)));
    render();
  },

  unmount() {
    if (controller) controller.abort();
    controller = null; list = null; input = null;
  },
});

})();
