// STIX submission checker: plain JavaScript, no build step.
// All text from the server or the user's files is inserted with textContent, never as HTML.
'use strict';

const $ = (id) => document.getElementById(id);

const ERROR_TITLES = {
  missing_type: 'Missing objects',
  forbidden_type: 'Objects not allowed',
  no_match: 'No object matches a rule',
  unmatched_object: 'Object matches no rule',
  missing_relationship: 'Missing relationship',
  forbidden_relationship: 'Relationship not allowed',
  unresolved_reference: 'Reference to an object that is not included',
  object_limit_exceeded: 'Submission too large',
  invalid_stix: 'Not valid STIX 2.1',
  missing_embedded: 'Missing reference',
  forbidden_embedded: 'Reference not allowed',
};

const state = {
  history: [],        // earlier submission texts, for undo
  modified: false,    // has a fix been applied since the file was loaded?
  fileName: 'submission.json',
  pending: null,      // the preview being shown: {operations, response}
  checkSeq: 0,        // only the latest check's answer is shown
  profiles: {},       // name -> profile summary from /api/profiles
};

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === 'class') node.className = v;
    else if (k === 'onclick') node.addEventListener('click', v);
    else if (v !== undefined && v !== null) node.setAttribute(k, v);
  }
  for (const c of children.flat()) {
    if (c === null || c === undefined || c === false) continue;
    node.appendChild(typeof c === 'string' ? document.createTextNode(c) : c);
  }
  return node;
}


async function post(url, payload) {
  const res = await fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  return res.json();
}

// ---------------------------------------------------------------- inputs

function readFile(input, target, isDocument) {
  input.addEventListener('change', () => {
    const file = input.files[0];
    if (!file) return;
    file.text().then((text) => {
      $(target).value = text;
      if (isDocument) { state.fileName = file.name; resetHistory(); }
    });
    input.value = '';
  });
}

function resetHistory() {
  state.history = [];
  state.modified = false;
  updateButtons();
}

function updateButtons() {
  $('undo').hidden = state.history.length === 0;
  $('download').hidden = !state.modified;
}

async function loadProfiles() {
  const data = await (await fetch('/api/profiles')).json();
  const select = $('profile');
  select.replaceChildren();
  const usable = data.profiles.filter((p) => p.valid);
  select.appendChild(el('option', { value: '' }, usable.length ? 'Choose a profile…' : 'No usable profiles'));
  data.profiles.forEach((p) => {
    state.profiles[p.name] = p;
    const opt = el('option', { value: p.name, title: p.valid ? p.file : 'Not valid: ' + p.errors.join(' ') },
      p.valid ? p.label : `${p.label} (not valid)`);
    if (!p.valid) opt.disabled = true;
    select.appendChild(opt);
  });
  if (usable.length === 1) select.value = usable[0].name;
  showDescription();
  const bad = data.profiles.length - usable.length;
  $('profile-note').textContent = `${data.profiles.length} profile(s) in ${data.folder}` +
    (bad ? `; ${bad} could not be used (hover for why)` : '');
}

function showDescription() {
  const p = state.profiles[$('profile').value];
  const box = $('profile-description');
  box.textContent = p && p.description ? p.description : '';
  const warnings = p && p.warnings ? p.warnings : [];
  if (warnings.length) box.append(el('ul', { class: 'hint' }, warnings.map((w) => el('li', {}, w))));
  box.hidden = !(p && (p.description || warnings.length));
  $('profile-download').disabled = !p;
}

function downloadProfile() {
  const name = $('profile').value;
  if (!name) return;
  const a = el('a', { href: `/api/profiles/${encodeURIComponent(name)}/file`, download: state.profiles[name].file });
  document.body.appendChild(a);
  a.click();
  a.remove();
}

async function loadExamples() {
  const names = await (await fetch('/api/examples')).json();
  names.forEach((n) => $('example').appendChild(el('option', { value: n }, n)));
  $('example').hidden = names.length === 0;
}

async function pickExample() {
  const name = $('example').value;
  if (!name) return;
  $('document').value = await (await fetch('/api/examples/file?name=' + encodeURIComponent(name))).text();
  state.fileName = name;
  $('example').value = '';
  resetHistory();
  if ($('profile').value) check();
}

// ---------------------------------------------------------------- checking

async function check() {
  if (!$('profile').value) {
    render({ status: 'request_error', messages: ['Choose a profile first.'] });
    return;
  }
  const seq = ++state.checkSeq;
  $('check').disabled = true;
  try {
    const result = await post('/api/validate', { profile: $('profile').value, document: $('document').value });
    if (seq === state.checkSeq) render(result);
  } catch (err) {
    if (seq === state.checkSeq) render({ status: 'request_error', messages: [String(err)] });
  } finally {
    if (seq === state.checkSeq) $('check').disabled = false;
  }
}

function currentObjects() {
  try {
    const doc = JSON.parse($('document').value);
    if (Array.isArray(doc)) return doc;
    if (doc && Array.isArray(doc.objects)) return doc.objects;
    if (doc && doc.type && doc.id) return [doc];
  } catch (e) { /* shown as an input error by the server */ }
  return [];
}

function render(result) {
  $('result').hidden = false;
  const banner = $('banner');
  banner.replaceChildren();
  $('errors').replaceChildren();
  const s = result.status;

  if (s === 'pass') {
    banner.className = 'banner pass';
    banner.append(el('strong', {}, 'Passes. '),
      `The submission's ${result.object_count} object(s) meet the profile “${result.profile}”.`);
  } else if (s === 'fail') {
    banner.className = 'banner fail';
    const n = result.errors.length;
    const counts = Object.entries(result.summary).map(([t, c]) => `${c} × ${ERROR_TITLES[t] || t}`).join(', ');
    banner.append(el('strong', {}, `Does not pass “${result.profile}”: ${n} problem${n === 1 ? '' : 's'}. `), counts + '.');
    if (result.stopped_early) {
      banner.append(el('div', { class: 'note' },
        'Checking stopped at this step, so more problems may appear once these are fixed.'));
    }
  } else if (s === 'profile_error') {
    banner.className = 'banner warn';
    banner.append(el('strong', {}, 'The profile itself is not valid, so the submission was not checked.'),
      el('ul', {}, result.messages.map((m) => el('li', {}, m))));
  } else {
    banner.className = 'banner warn';
    banner.append(el('strong', {}, 'Could not read the input. '),
      el('ul', {}, (result.messages || []).map((m) => el('li', {}, m))));
  }

  const highlighted = new Set();
  (result.errors || []).forEach((err, i) => {
    $('errors').appendChild(errorCard(err, i));
    (err.guidance.objects || []).forEach((id) => highlighted.add(id));
  });
  const shown = s === 'profile_error' || s === 'input_error' ? [] : currentObjects();
  renderObjects(shown, highlighted);
  $('diagram-box').hidden = !shown.length;
  if (shown.length) drawDiagram(shown, highlighted, showObject);
  if (typeof offerQuestions === 'function') offerQuestions(result);  // builder.js
}

function idLink(id) {
  return el('a', { href: '#obj-' + id, class: 'id-link', onclick: (ev) => { ev.preventDefault(); showObject(id); } }, id);
}

// turn STIX ids inside a sentence into links to the object list
function linkify(text) {
  const frag = document.createDocumentFragment();
  const re = /[a-z][a-z0-9]*(?:-[a-z0-9]+)*--[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/g;
  const known = new Set(currentObjects().map((o) => o.id));
  let last = 0;
  for (const m of text.matchAll(re)) {
    frag.append(text.slice(last, m.index));
    frag.append(known.has(m[0]) ? idLink(m[0]) : el('code', {}, m[0]));
    last = m.index + m[0].length;
  }
  frag.append(text.slice(last));
  return frag;
}

function fixButton(fix) {
  return el('button', { class: 'fix', onclick: () => previewFix(fix.label, fix.operations) }, fix.label);
}

function errorCard(err, index) {
  const g = err.guidance;
  const card = el('article', { class: 'error-card', id: 'err-' + index },
    el('div', { class: 'error-type' }, ERROR_TITLES[err.error_type] || err.error_type,
      el('span', { class: 'code' }, err.error_type)),
    el('p', { class: 'headline' }, linkify(g.headline)));
  if (g.lines.length) card.appendChild(el('ul', { class: 'lines' }, g.lines.map((l) => el('li', {}, linkify(l)))));

  (g.options || []).forEach((opt) => {
    const box = el('details', { class: 'option', open: '' },
      el('summary', {}, linkify(opt.title)),
      opt.lines.length ? el('ul', {}, opt.lines.map((l) => el('li', {}, linkify(l)))) : null,
      (opt.fixes.length || opt.id) ? el('div', { class: 'fixes' }, opt.fixes.map(fixButton),
        opt.id ? el('button', { class: 'fix', onclick: () => openEditor(opt.id) }, 'Edit this object by hand') : null) : null);
    card.appendChild(box);
  });
  const fixes = (g.fixes || []).map(fixButton);
  if (g.editable) {
    fixes.unshift(el('button', { class: 'fix', onclick: () => openEditor(g.editable) }, 'Edit this object'));
  }
  if (fixes.length) card.appendChild(el('div', { class: 'fixes' }, fixes));

  card.appendChild(el('details', { class: 'raw' }, el('summary', {}, 'Validator output'),
    el('pre', {}, JSON.stringify({ ...err, guidance: undefined }, null, 2))));
  return card;
}

function renderObjects(objects, highlighted) {
  const box = $('objects');
  box.replaceChildren();
  if (!objects.length) { box.append(el('p', { class: 'hint' }, 'No objects to show.')); return; }
  objects.forEach((obj) => {
    const name = obj.name || obj.value || (obj.type === 'relationship'
      ? `${obj.source_ref} → ${obj.relationship_type} → ${obj.target_ref}` : '');
    box.appendChild(el('details', { class: 'object' + (highlighted.has(obj.id) ? ' flagged' : ''), id: 'obj-' + obj.id },
      el('summary', {}, el('span', { class: 'type' }, obj.type || '?'), ' ', name ? el('span', { class: 'name' }, String(name)) : null,
        el('div', { class: 'oid' }, obj.id || '(no id)')),
      el('pre', {}, JSON.stringify(obj, null, 2)),
      obj.id ? el('button', { class: 'fix', onclick: () => openEditor(obj.id) }, 'Edit') : null));
  });
}

function showObject(id) {
  const node = document.getElementById('obj-' + id);
  if (!node) return;
  node.open = true;
  node.scrollIntoView({ behavior: 'smooth', block: 'center' });
  node.classList.add('pulse');
  setTimeout(() => node.classList.remove('pulse'), 1200);
}

// ---------------------------------------------------------------- fixes

async function previewFix(label, operations) {
  const response = await post('/api/preview', {
    profile: $('profile').value, document: $('document').value, operations,
  });
  const body = $('preview-body');
  body.replaceChildren();
  $('preview-title').textContent = label;
  if (response.status !== 'ok') {
    body.append(el('p', { class: 'error-text' }, (response.messages || ['This change could not be made.']).join(' ')));
    $('preview-apply').disabled = true;
    $('preview-download').disabled = true;
  } else {
    $('preview-apply').disabled = false;
    $('preview-download').disabled = false;
    body.append(el('h3', {}, 'What will change'));
    response.changes.forEach((c) => {
      const verb = { removed: 'Remove', added: 'Add', modified: 'Change' }[c.kind];
      body.append(el('div', { class: 'change ' + c.kind },
        el('div', { class: 'change-head' }, el('span', { class: 'badge ' + c.kind }, verb), ' ', c.label),
        el('ul', {}, c.notes.map((n) => el('li', {}, n))),
        el('details', {}, el('summary', {}, 'Show diff'), diffView(c.diff))));
    });
    const r = response.result;
    body.append(el('h3', {}, 'After this change'));
    if (r.status === 'pass') body.append(el('p', { class: 'after pass' }, 'The submission passes.'));
    else if (r.status === 'fail') {
      body.append(el('p', { class: 'after fail' },
        `${r.errors.length} problem${r.errors.length === 1 ? '' : 's'} remain${r.errors.length === 1 ? 's' : ''}:`),
        el('ul', {}, r.errors.slice(0, 8).map((e) => el('li', {}, e.guidance.headline)),
          r.errors.length > 8 ? el('li', {}, `…and ${r.errors.length - 8} more`) : null));
    } else body.append(el('p', { class: 'after fail' }, (r.messages || []).join(' ')));
  }
  state.pending = { operations, response };
  $('preview').showModal();
}

function diffView(diff) {
  const pre = el('pre', { class: 'diff' });
  diff.split('\n').forEach((line) => {
    const cls = line.startsWith('+') && !line.startsWith('+++') ? 'add'
      : line.startsWith('-') && !line.startsWith('---') ? 'del' : '';
    pre.append(el('span', { class: cls }, line + '\n'));
  });
  return pre;
}

function applyPending() {
  const p = state.pending;
  if (!p || p.response.status !== 'ok') return;
  state.history.push($('document').value);
  $('document').value = JSON.stringify(p.response.document, null, 2);
  state.modified = true;
  updateButtons();
  $('preview').close();
  state.checkSeq++;
  render(p.response.result);
}

function download(text, name) {
  const blob = new Blob([text], { type: 'application/json' });
  const a = el('a', { href: URL.createObjectURL(blob), download: name });
  document.body.appendChild(a);
  a.click();
  setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 0);
}

function fixedName() {
  return state.fileName.replace(/(\.json)?$/i, '-fixed.json');
}

function openEditor(id) {
  const obj = currentObjects().find((o) => o.id === id);
  if (!obj) return;
  $('editor-text').value = JSON.stringify(obj, null, 2);
  $('editor-error').textContent = '';
  $('editor').dataset.id = id;
  $('editor').showModal();
}

function previewEdit() {
  let obj;
  try { obj = JSON.parse($('editor-text').value); } catch (e) {
    $('editor-error').textContent = 'That is not valid JSON: ' + e.message;
    return;
  }
  const id = $('editor').dataset.id;
  $('editor').close();
  previewFix('Edit ' + id, [{ op: 'replace_object', id, object: obj }]);
}

// ---------------------------------------------------------------- wiring

readFile($('document-file'), 'document', true);
$('profile').addEventListener('change', () => {
  showDescription();
  if ($('profile').value && $('document').value.trim()) check();
});
$('profile-download').addEventListener('click', downloadProfile);
$('example').addEventListener('change', pickExample);
$('check').addEventListener('click', check);
$('preview-apply').addEventListener('click', applyPending);
$('preview-download').addEventListener('click', () => {
  const p = state.pending;
  if (p && p.response.status === 'ok') download(JSON.stringify(p.response.document, null, 2), fixedName());
});
$('preview-cancel').addEventListener('click', () => $('preview').close());
$('editor-preview').addEventListener('click', previewEdit);
$('editor-cancel').addEventListener('click', () => $('editor').close());
$('undo').addEventListener('click', () => {
  if (!state.history.length) return;
  $('document').value = state.history.pop();
  state.modified = state.history.length > 0;
  updateButtons();
  check();
});
$('download').addEventListener('click', () => download($('document').value, fixedName()));
loadProfiles();
loadExamples();
