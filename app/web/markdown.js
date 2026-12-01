/* A safe Markdown subset for chat answers: paragraphs, **bold**, *italic*, `code`, fenced code blocks,
   bullet and numbered lists, and links as text + href (http/https only). Every node is built with
   createElement and textContent — model text is never pasted as HTML. */
(function () {
'use strict';

const TOKEN = new RegExp([
  '\\*\\*[^*]+\\*\\*',        // **bold**
  '`[^`]+`',                  // `code`
  '\\[[^\\]]+\\]\\([^\\s)]+\\)',  // [text](url)
  '\\*[^*\\s][^*]*\\*',       // *italic*
].join('|'), 'g');
const FENCE = /^\s*```/;
const ITEM = /^\s*([-*+]|\d+[.)])\s+/;

function link(text, url) {
  if (!/^https?:\/\//i.test(url)) return `${text} (${url})`;   // not a web link: show it, link nothing
  return Shell.el('a', { href: url, target: '_blank', rel: 'noopener' }, text);
}

function inline(text) {
  // The model's text as nodes: plain runs between **bold**, `code`, [text](url) and *italic*.
  const nodes = [];
  let at = 0;
  TOKEN.lastIndex = 0;
  let match = TOKEN.exec(text);
  while (match) {
    if (match.index > at) nodes.push(document.createTextNode(text.slice(at, match.index)));
    const token = match[0];
    if (token.startsWith('**')) nodes.push(Shell.el('b', { text: token.slice(2, -2) }));
    else if (token.startsWith('`')) nodes.push(Shell.el('code', { class: 'md-inline', text: token.slice(1, -1) }));
    else if (token.startsWith('[')) {
      const split = token.indexOf('](');
      nodes.push(link(token.slice(1, split), token.slice(split + 2, -1)));
    }
    else nodes.push(Shell.el('i', { text: token.slice(1, -1) }));
    at = match.index + token.length;
    match = TOKEN.exec(text);
  }
  if (at < text.length) nodes.push(document.createTextNode(text.slice(at)));
  return nodes;
}

function paragraph(lines) {
  const node = Shell.el('p', { class: 'md-p' });
  node.append(...inline(lines.join(' ')));
  return node;
}

function list(lines, start) {
  // Consecutive items (and their indented continuation lines) into one ul/ol.
  const ordered = ITEM.test(lines[start]) && /^\s*\d/.test(lines[start]);
  const items = [];
  let index = start, current = null;
  while (index < lines.length) {
    const line = lines[index];
    if (ITEM.test(line)) {
      current = [line.replace(ITEM, '').trim()];
      items.push(current);
      index++;
    } else if (current && /^\s{2,}\S/.test(line)) {
      current.push(line.trim());
      index++;
    } else break;
  }
  const node = Shell.el(ordered ? 'ol' : 'ul', { class: 'md-list' });
  for (const parts of items) node.append(Shell.el('li', {}, ...inline(parts.join(' '))));
  return [node, index];
}

Shell.markdown = function (text) {
  const fragment = document.createDocumentFragment();
  const lines = String(text == null ? '' : text).replace(/\r\n/g, '\n').split('\n');
  let index = 0;
  while (index < lines.length) {
    const line = lines[index];
    if (FENCE.test(line)) {
      const body = [];
      index++;
      while (index < lines.length && !FENCE.test(lines[index])) { body.push(lines[index]); index++; }
      index++;   // the closing fence, or the end of the answer
      fragment.append(Shell.el('pre', { class: 'md-code', text: body.join('\n') }));
      continue;
    }
    if (ITEM.test(line)) {
      const [node, next] = list(lines, index);
      fragment.append(node);
      index = next;
      continue;
    }
    if (!line.trim()) { index++; continue; }
    const para = [];
    while (index < lines.length && lines[index].trim() && !FENCE.test(lines[index]) && !ITEM.test(lines[index])) {
      para.push(lines[index].trim());
      index++;
    }
    fragment.append(paragraph(para));
  }
  return fragment;
};

Shell.renderMarkdown = function (host, text) {
  host.replaceChildren(Shell.markdown(text));
};

})();
