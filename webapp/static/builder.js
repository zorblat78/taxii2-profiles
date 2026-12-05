// Guided builder: ask the profile's questions (question_order) and build a submission that meets it.
// The server keeps no state: every request sends the profile, the uploaded submission (if any) and
// all answers so far, plus a seed so generated ids stay the same between requests.
// Uses el(), $(), post(), render(), diffView() and download() from app.js.
'use strict';

const wiz = {
  open: false,
  profile: '',
  document: null,        // the uploaded submission text, or null when starting empty
  seed: '',
  timestamp: '',
  answers: null,         // {instances, marking, rule_choice, fixes, links}
  steps: [],
  index: 0,              // current step; steps.length is the review
  last: null,            // latest /api/build/generate answer
  seq: 0,
};

function newSeed() {
  return (crypto.randomUUID ? crypto.randomUUID() : String(Math.random()).slice(2) + Date.now());
}

function buildPayload() {
  return {
    profile: wiz.profile, document: wiz.document, answers: wiz.answers,
    seed: wiz.seed, timestamp: wiz.timestamp,
  };
}

async function openWizard(fromDocument) {
  const profile = $('profile').value;
  const p = state.profiles[profile];
  if (!p || !p.has_questions) return;
  wiz.profile = profile;
  wiz.document = fromDocument ? $('document').value : null;
  wiz.seed = newSeed();
  wiz.timestamp = new Date().toISOString();
  wiz.answers = { instances: {}, rule_choice: {}, fixes: {}, links: {} };
  wiz.index = 0;
  wiz.last = null;
  $('wizard-title').textContent = (fromDocument ? 'Answer the remaining questions for “' : 'Build a submission for “') + p.label + '”';
  const plan = await post('/api/build/plan', buildPayload());
  if (plan.status !== 'ok') {
    render({ status: plan.status === 'profile_error' ? 'profile_error' : 'input_error', messages: plan.messages || [] });
    return;
  }
  adoptPlan(plan);
  wiz.open = true;
  $('wizard').hidden = false;
  $('result').hidden = true;
  showStep();
  refreshPreview();
  $('wizard').scrollIntoView({ behavior: 'smooth', block: 'start' });
}

// keep the server's view of the steps, and take its defaults for anything not answered yet
function adoptPlan(plan) {
  wiz.steps = plan.steps;
  for (const step of wiz.steps) {
    if (step.kind === 'slot') wiz.answers.instances[step.key] = step.instances.map((v) => ({ ...v }));
    else if (step.kind === 'marking') wiz.answers.marking = step.value;
    else if (step.kind === 'fix') {
      if (step.value) {
        wiz.answers.rule_choice[step.id] = step.value;
        wiz.answers.fixes[step.id] = { ...step.values };
      }
    }
  }
}

function closeWizard() {
  wiz.open = false;
  $('wizard').hidden = true;
}

// ---------------------------------------------------------------- progress

function stepName(step) {
  if (step.kind === 'marking') return 'Marking';
  if (step.kind === 'fix') return 'Uploaded ' + step.type;
  if (step.role === 'author') return 'You';
  const same = wiz.steps.filter((s) => s.kind === 'slot' && s.title === step.title).length > 1;
  return same ? `${step.title} (${step.type})` : step.title;
}

function showProgress() {
  const list = $('wizard-progress');
  list.replaceChildren();
  [...wiz.steps.map(stepName), 'Review'].forEach((name, i) => {
    list.append(el('li', {
      class: i === wiz.index ? 'current' : (i < wiz.index ? 'done' : ''),
      onclick: () => { if (i <= wiz.index || stepComplete(wiz.index)) goTo(i); },
    }, `${i + 1}. ${name}`));
  });
}

// the diagram and the review are rebuilt only on Next, Add another and Apply, not on every keystroke
function goTo(i) {
  if (i > wiz.index && !stepComplete(wiz.index, true)) return;
  const forward = i > wiz.index;
  wiz.index = Math.max(0, Math.min(i, wiz.steps.length));
  if (wiz.index >= wiz.steps.length) wiz.last = null;  // the review waits for a fresh build
  showStep();
  if (forward) refreshPreview();
}

// ---------------------------------------------------------------- one step

function showStep() {
  showProgress();
  $('wizard-error').hidden = true;
  $('wizard-back').disabled = wiz.index === 0;
  $('wizard-next').hidden = wiz.index >= wiz.steps.length;
  const box = $('wizard-step');
  box.replaceChildren();
  if (wiz.index >= wiz.steps.length) { showReview(box); return; }
  const step = wiz.steps[wiz.index];
  box.append(el('h3', {}, step.title));
  if (step.help) box.append(el('p', { class: 'step-help' }, step.help));
  if (step.kind === 'slot') slotStep(box, step);
  else if (step.kind === 'marking') markingStep(box, step);
  else if (step.kind === 'fix') fixStep(box, step);
}

function slotStep(box, step) {
  if (step.existing.length) {
    box.append(el('div', { class: 'existing' }, 'Already in your submission: ',
      el('ul', {}, step.existing.map((e) => el('li', {}, e.label)))));
  }
  const list = wiz.answers.instances[step.key];
  const canRemove = (i) => i >= step.need;
  list.forEach((values, i) => {
    const name = step.role === 'author' && i === 0 ? 'You' : `${step.rule_name || step.type} ${i + 1}`;
    const set = el('fieldset', { class: 'instance' }, el('legend', {}, name));
    if (!step.fields.length) set.append(el('p', { class: 'hint' }, 'Nothing to fill in: this object is made from the profile alone.'));
    step.fields.forEach((f) => set.append(fieldInput(f, values)));
    if (step.attribution) {
      const box2 = el('input', { type: 'checkbox' });
      box2.checked = values._attribution !== 'none';
      box2.addEventListener('change', () => { values._attribution = box2.checked ? 'author' : 'none'; });
      set.append(el('label', { class: 'hint' }, box2, ' Created by you (created_by_ref)'));
    }
    if (canRemove(i)) {
      set.append(el('div', {}, el('button', { class: 'fix', onclick: () => { list.splice(i, 1); showStep(); } }, 'Remove')));
    }
    box.append(set);
  });
  const room = step.max === null || step.max === undefined || step.existing.length + list.length < step.max;
  if (room) {
    const label = list.length || step.existing.length ? 'Add another' : (step.optional ? 'Add more (optional)' : 'Add one');
    box.append(el('button', { onclick: () => { list.push(defaults(step.fields)); showStep(); refreshPreview(); } }, label));
  }
  if (!list.length && step.optional) {
    box.append(el('p', { class: 'hint' }, 'This is optional. Press Next to skip it.'));
  }
}

function defaults(fields) {
  const values = {};
  fields.forEach((f) => {
    if (f.kind === 'timestamp') values[f.path] = wiz.timestamp.replace(/(\.\d{3})\d*Z$/, '$1Z');
    else if (f.default !== undefined) values[f.path] = JSON.parse(JSON.stringify(f.default));
  });
  return values;
}

// nothing but default or empty values
function untouched(fields, values) {
  const d = defaults(fields);
  return Object.entries(values).every(([k, v]) => v === null || v === undefined || v === ''
    || JSON.stringify(v) === JSON.stringify(d[k]) || (fields.find((f) => f.path === k) || {}).kind === 'timestamp');
}

function markingStep(box, step) {
  const group = el('div', { class: 'checks' });
  step.options.forEach((o) => {
    const radio = el('input', { type: 'radio', name: 'marking', value: o.value });
    radio.checked = wiz.answers.marking === o.value;
    radio.addEventListener('change', () => { wiz.answers.marking = o.value; });
    group.append(el('label', {}, radio, ' ' + o.label));
  });
  box.append(group);
}

function fixStep(box, step) {
  const select = el('select', {});
  select.append(el('option', { value: '' }, 'Leave it as it is'));
  step.options.forEach((o) => select.append(el('option', { value: o.value }, o.label)));
  select.value = wiz.answers.rule_choice[step.id] || '';
  select.addEventListener('change', async () => {
    if (select.value) wiz.answers.rule_choice[step.id] = select.value;
    else delete wiz.answers.rule_choice[step.id];
    delete wiz.answers.fixes[step.id];
    await replan();
  });
  box.append(el('div', { class: 'field' }, el('label', {}, 'Meant to match'), select));
  const chosen = step.options.find((o) => o.value === select.value);
  if (chosen && chosen.help) box.append(el('p', { class: 'step-help' }, chosen.help));
  if (select.value) {
    const values = wiz.answers.fixes[step.id] || (wiz.answers.fixes[step.id] = { ...step.values });
    if (!step.fields.length) box.append(el('p', { class: 'hint' }, 'Nothing to fill in: the missing parts are added for you.'));
    step.fields.forEach((f) => box.append(fieldInput(f, values)));
    box.append(el('p', { class: 'hint' }, 'Your object is changed only when you use the result, and the review shows every change first.'));
  }
}

// a new plan when an answer changes which questions are asked
async function replan() {
  // slots nobody has typed in yet are planned afresh (an uploaded object may now cover them)
  for (const step of wiz.steps) {
    const list = wiz.answers.instances[step.key];
    if (step.kind === 'slot' && list && list.every((v) => untouched(step.fields, v))) {
      delete wiz.answers.instances[step.key];
    }
  }
  const plan = await post('/api/build/plan', buildPayload());
  if (plan.status !== 'ok') return;
  const keep = wiz.answers.instances;
  const before = Object.fromEntries(wiz.steps.filter((s) => s.kind === 'slot').map((s) => [s.key, s.existing.length]));
  adoptPlan(plan);
  // keep what was typed, unless the uploaded objects now cover a slot differently
  for (const step of wiz.steps) {
    if (step.kind === 'slot' && keep[step.key] && before[step.key] === step.existing.length) {
      wiz.answers.instances[step.key] = keep[step.key];
    }
  }
  showStep();
}

// ---------------------------------------------------------------- fields

function fieldInput(f, values, onChange = () => {}) {
  const id = 'f-' + Math.random().toString(36).slice(2);
  const row = el('div', { class: 'field', 'data-path': f.path });
  const set = (v) => { values[f.path] = v; row.classList.remove('missing'); onChange(); };
  let input;
  const v = values[f.path];
  if (f.kind === 'enum') {
    input = el('select', { id });
    input.append(el('option', { value: '' }, 'Choose…'));
    f.options.forEach((o) => input.append(el('option', { value: o }, String(o))));
    input.value = v ?? '';
    input.addEventListener('change', () => { set(input.value); refreshWhen(row.parentNode, values); });
  } else if (f.kind === 'multi') {
    input = el('div', { class: 'checks', id });
    const chosen = new Set(Array.isArray(v) ? v : []);
    f.options.forEach((o) => {
      const box = el('input', { type: 'checkbox' });
      box.checked = chosen.has(o) || (f.locked || []).includes(o);
      box.disabled = (f.locked || []).includes(o);
      box.addEventListener('change', () => { if (box.checked) chosen.add(o); else chosen.delete(o); set([...chosen, ...other()]); });
      input.append(el('label', {}, box, ' ' + o));
    });
    const extra = el('input', { type: 'text', placeholder: 'Other values, separated by commas' });
    const other = () => (f.allow_other ? extra.value.split(',').map((x) => x.trim()).filter(Boolean) : []);
    if (f.allow_other) {
      withSuggestions(extra, { suggestions: (f.suggestions || []).filter((x) => !f.options.includes(x)) }, row, id);
      extra.value = (Array.isArray(v) ? v : []).filter((x) => !f.options.includes(x)).join(', ');
      extra.addEventListener('input', () => set([...chosen, ...other()]));
      input.append(extra);
    }
  } else if (f.kind === 'list') {
    // a list of free values: type (with suggestions from the open vocabulary) and press Add
    input = el('div', { id });
    const items = Array.isArray(v) ? [...v] : [];
    const chips = el('div', { class: 'chips' });
    const showChips = () => {
      chips.replaceChildren(...items.map((x, n) => el('span', { class: 'chip' }, x,
        el('button', { type: 'button', title: 'Remove', onclick: () => { items.splice(n, 1); showChips(); set([...items]); } }, '×'))));
    };
    const entry = el('input', { type: 'text', placeholder: f.suggestions && f.suggestions.length ? 'Type or pick a value' : 'Type a value' });
    const add = () => {
      const x = entry.value.trim();
      if (x && !items.includes(x)) { items.push(x); showChips(); set([...items]); }
      entry.value = '';
    };
    entry.addEventListener('keydown', (ev) => { if (ev.key === 'Enter') { ev.preventDefault(); add(); } });
    entry.addEventListener('change', () => { if (f.suggestions && f.suggestions.includes(entry.value.trim())) add(); });
    withSuggestions(entry, f, row, id);
    showChips();
    input.append(chips, el('div', { class: 'chip-entry' }, entry, el('button', { type: 'button', onclick: add }, 'Add')));
  } else if (f.kind === 'boolean') {
    input = el('input', { id, type: 'checkbox' });
    input.checked = !!v;
    input.addEventListener('change', () => set(input.checked));
  } else if (f.kind === 'integer' || f.kind === 'number') {
    input = el('input', { id, type: 'number', step: f.kind === 'integer' ? '1' : 'any', min: f.minimum, max: f.maximum });
    input.value = v ?? '';
    input.addEventListener('input', () => set(input.value === '' ? null : Number(input.value)));
  } else if (f.kind === 'objects') {
    input = el('div', { id });
    const items = Array.isArray(v) ? v : (values[f.path] = f.items.map(() => ({})));
    f.items.forEach((item, i) => {
      const fixed = Object.entries(item.fixed || {}).map(([k, x]) => `${k}: ${x}`).join(', ');
      const sub = el('div', { class: 'sub-item' }, fixed ? el('div', { class: 'hint' }, fixed) : null);
      (item.fields || []).forEach((sf) => {
        const t = el('input', { type: 'text', placeholder: sf.help || sf.name });
        t.value = (items[i] && items[i][sf.name]) || '';
        t.addEventListener('input', () => { items[i] = { ...(items[i] || {}), [sf.name]: t.value }; set(items); });
        sub.append(el('label', { class: 'hint' }, sf.name.replace(/_/g, ' ')), t);
      });
      input.append(sub);
    });
  } else {
    const multiline = f.kind === 'textarea';
    input = el(multiline ? 'textarea' : 'input', { id, type: multiline ? undefined : 'text',
      placeholder: f.kind === 'timestamp' ? 'YYYY-MM-DDTHH:MM:SS.sssZ' : '' });
    input.value = v ?? '';
    withSuggestions(input, f, row, id);
    input.addEventListener('input', () => set(input.value));
  }
  row.prepend(el('label', { for: id }, f.label), input);
  if (f.help) row.append(el('div', { class: 'help' }, f.help));
  if (f.when) row.dataset.when = JSON.stringify(f.when);
  row.hidden = !whenHolds(f, values);
  return row;
}

// an open vocabulary: offer its values as an optional dropdown, while any other value can be typed
function withSuggestions(input, f, row, id) {
  if (!f.suggestions || !f.suggestions.length) return;
  const listId = id + '-list';
  input.setAttribute('list', listId);
  input.setAttribute('autocomplete', 'off');
  row.append(el('datalist', { id: listId }, f.suggestions.map((s) => el('option', { value: s }))));
}

function whenHolds(f, values) {
  return !f.when || values[f.when.path] === f.when.value;
}

function refreshWhen(container, values) {
  if (!container) return;
  container.querySelectorAll('.field[data-when]').forEach((row) => {
    const when = JSON.parse(row.dataset.when);
    row.hidden = values[when.path] !== when.value;
  });
}

function emptyValue(f, v) {
  if (f.kind === 'boolean') return false;
  if (f.kind === 'objects') {
    return !Array.isArray(v) || f.items.some((item, i) => (item.fields || []).some((sf) => !(v[i] && String(v[i][sf.name] || '').trim())));
  }
  return v === undefined || v === null || v === '' || (Array.isArray(v) && !v.length);
}

// every required field of the step is filled in (marks the empty ones when show is true)
function stepComplete(i, show = false) {
  const step = wiz.steps[i];
  if (!step) return true;
  let ok = true;
  const check = (fields, values, root) => fields.forEach((f) => {
    if (!f.required || !whenHolds(f, values)) return;
    if (emptyValue(f, values[f.path])) {
      ok = false;
      if (show && root) root.querySelectorAll(`.field[data-path="${CSS.escape(f.path)}"]`).forEach((r) => r.classList.add('missing'));
    }
  });
  const root = $('wizard-step');
  if (step.kind === 'slot') {
    const sets = root.querySelectorAll('fieldset.instance');
    (wiz.answers.instances[step.key] || []).forEach((values, n) => check(step.fields, values, show ? sets[n] : null));
  } else if (step.kind === 'fix' && wiz.answers.rule_choice[step.id]) {
    check(step.fields, wiz.answers.fixes[step.id] || {}, show ? root : null);
  }
  if (!ok && show) {
    $('wizard-error').textContent = 'Fill in the highlighted fields first.';
    $('wizard-error').hidden = false;
  }
  return ok;
}

// ---------------------------------------------------------------- generate and review

async function refreshPreview() {
  const seq = ++wiz.seq;
  let res;
  try { res = await post('/api/build/generate', buildPayload()); } catch (e) { return; }
  if (seq !== wiz.seq || !wiz.open) return;
  wiz.last = res;
  if (res.status !== 'ok') {
    if (wiz.index >= wiz.steps.length) showStep();
    return;
  }
  const objects = (res.document && res.document.objects) || [];
  // mark problems only on the review: while questions are still open, gaps are expected
  const flagged = new Set();
  if (wiz.index >= wiz.steps.length) {
    ((res.result && res.result.errors) || []).filter((e) => !e.supply_as_stix)
      .forEach((e) => (e.guidance.objects || []).forEach((id) => flagged.add(id)));
  }
  drawDiagram(objects, flagged, null, 'wizard-diagram');
  if (wiz.index >= wiz.steps.length) showStep();
}

function showReview(box) {
  box.append(el('h3', {}, 'Review'));
  const res = wiz.last;
  if (!res) { box.append(el('p', { class: 'hint' }, 'Building…')); return; }
  if (res.status !== 'ok') {
    box.append(el('p', { class: 'error-text' }, (res.messages || ['The submission could not be built.']).join(' ')));
    return;
  }
  const incomplete = wiz.steps.map((s, i) => (stepComplete(i) ? null : stepName(s))).filter(Boolean);
  if (incomplete.length) {
    box.append(el('p', { class: 'error-text' }, 'Some questions are not answered yet: ' + incomplete.join(', ') + '.'));
  }
  if (res.problems.length) box.append(el('ul', { class: 'error-text' }, res.problems.map((p) => el('li', {}, p))));

  if (res.links.length) {
    box.append(el('p', { class: 'step-help' }, 'These links had more than one possible target. The first choice is picked for you; change any of them here.'));
    linkQuestions(box, res.links);
  }

  const r = res.result;
  const errors = r.errors || [];
  const later = errors.filter((e) => e.supply_as_stix);
  const now = errors.filter((e) => !e.supply_as_stix);
  if (r.status === 'pass') box.append(el('p', { class: 'after pass' }, `The submission passes “${r.profile}”.`));
  else if (r.status === 'fail' && !now.length) {
    box.append(el('p', { class: 'after pass' }, 'Everything the questions cover is complete.'));
  } else if (r.status === 'fail') {
    box.append(el('p', { class: 'after fail' }, `${now.length} problem${now.length === 1 ? '' : 's'} with the answers:`),
      el('ul', {}, now.map((e) => el('li', {}, e.guidance.headline))));
  } else box.append(el('p', { class: 'after fail' }, (r.messages || []).join(' ')));
  if (later.length) {
    box.append(el('div', { class: 'stix-later' },
      el('strong', {}, 'Supply as STIX. '),
      'The profile also needs content the questions do not ask for. Add these objects as STIX after you use this submission (paste or upload them):',
      el('ul', {}, later.map((e) => el('li', {}, e.guidance.headline)))));
  }

  box.append(el('h3', {}, `What will change (${res.changes.length})`));
  res.changes.forEach((c) => {
    const verb = { removed: 'Remove', added: 'Add', modified: 'Change' }[c.kind];
    box.append(el('details', { class: 'change ' + c.kind },
      el('summary', { class: 'change-head' }, el('span', { class: 'badge ' + c.kind }, verb), ' ', c.label),
      c.notes.length && c.kind !== 'added' ? el('ul', {}, c.notes.map((n) => el('li', {}, n))) : null,
      diffView(c.diff)));
  });

  const text = JSON.stringify(res.document, null, 2);
  box.append(el('div', { class: 'controls' },
    el('button', { class: 'primary', onclick: () => useResult(text, res.result) }, 'Use this submission'),
    el('button', { onclick: () => download(text, 'built-submission.json') }, 'Download')));
}

function linkQuestions(box, links) {
  const apply = el('button', { class: 'primary', hidden: '' }, 'Apply link choices');
  apply.addEventListener('click', () => refreshPreview());
  const changed = () => { apply.hidden = false; };
  const selects = {};  // question key -> its select, so bulk choices show at once
  const choose = (q, value) => {
    wiz.answers.links[q.key] = value;
    if (selects[q.key]) selects[q.key].value = value;
    changed();
  };
  const groups = new Map();
  links.forEach((q) => { if (!groups.has(q.group)) groups.set(q.group, []); groups.get(q.group).push(q); });
  for (const [group, qs] of groups) {
    const g = el('div', { class: 'link-group' }, el('strong', {}, group));
    const sameOptions = qs.every((q) => !q.multi && JSON.stringify(q.options.map((o) => o.value)) === JSON.stringify(qs[0].options.map((o) => o.value)));
    if (qs.length > 1 && sameOptions) {
      const all = el('select', {}, el('option', { value: '' }, 'Set all to…'), qs[0].options.map((o) => el('option', { value: o.value }, o.label)));
      all.addEventListener('change', () => { if (all.value) qs.forEach((q) => choose(q, all.value)); });
      g.append(el('div', { class: 'bulk' }, `${qs.length} questions with the same choices:`, all));
    }
    qs.forEach((q, n) => {
      let input;
      if (q.multi) {
        input = el('div', { class: 'checks' });
        const chosen = new Set(q.value || []);
        q.options.forEach((o) => {
          const c = el('input', { type: 'checkbox' });
          c.checked = chosen.has(o.value);
          c.addEventListener('change', () => {
            if (c.checked) chosen.add(o.value); else chosen.delete(o.value);
            wiz.answers.links[q.key] = [...chosen];
            changed();
          });
          input.append(el('label', {}, c, ' ' + o.label));
        });
      } else {
        input = el('select', {}, q.options.map((o) => el('option', { value: o.value }, o.label)));
        input.value = q.value;
        selects[q.key] = input;
        let use = null;
        input.addEventListener('change', () => {
          choose(q, input.value);
          // after a change, offer the same answer for the rest of the group
          const rest = qs.slice(n + 1).filter((r) => !r.multi && r.options.some((o) => o.value === input.value));
          if (use) use.remove();
          use = null;
          if (rest.length) {
            const value = input.value;
            use = el('button', { class: 'fix', onclick: () => { rest.forEach((r) => choose(r, value)); use.remove(); } },
              `Use this for the ${rest.length} remaining`);
            input.after(use);
          }
        });
      }
      g.append(el('div', { class: 'field' }, el('label', {}, q.prompt), input));
    });
    box.append(g);
  }
  box.append(apply);
}

function useResult(text, result) {
  state.history.push($('document').value);
  $('document').value = text;
  state.fileName = wiz.document === null ? 'built-submission.json' : state.fileName;
  state.modified = true;
  updateButtons();
  closeWizard();
  state.checkSeq++;
  render(result);
}

// after a check: offer the questions the uploaded submission has not answered yet
function offerQuestions(result) {
  const p = state.profiles[$('profile').value];
  if (!p || !p.has_questions || !['pass', 'fail'].includes(result.status)) return;
  $('banner').append(el('div', { class: 'note' },
    el('button', { id: 'build-remaining', onclick: () => openWizard(true) }, 'Answer remaining questions'),
    ' Build the rest of this submission from the profile\'s questions.'));
}

// ---------------------------------------------------------------- wiring

function updateBuildButton() {
  const p = state.profiles[$('profile').value];
  $('build-new').hidden = !(p && p.has_questions);
}

$('profile').addEventListener('change', () => { updateBuildButton(); if (wiz.open) closeWizard(); });
$('build-new').addEventListener('click', () => openWizard(false));
$('wizard-close').addEventListener('click', closeWizard);
$('wizard-back').addEventListener('click', () => goTo(wiz.index - 1));
$('wizard-next').addEventListener('click', () => {
  if (!stepComplete(wiz.index, true)) return;
  goTo(wiz.index + 1);
});
// profiles load asynchronously in app.js; show the button once they are known
new MutationObserver(updateBuildButton).observe($('profile'), { childList: true });
