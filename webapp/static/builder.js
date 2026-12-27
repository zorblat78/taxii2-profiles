// Guided builder: ask the profile's questions (question_order) and build a submission that meets it.
// The server keeps no state: every request sends the profile, the uploaded submission (if any) and
// all answers so far, plus a seed so generated ids stay the same between requests.
// Uses el(), $(), post(), render(), diffView() and download() from app.js.
'use strict';

// The wizard's state. answers is sent whole with every request (see buildPayload); the server
// answers with steps (/api/build/plan) or a built and checked submission (/api/build/generate).
const wiz = {
  open: false,
  profile: '',
  document: null,        // the uploaded submission text, or null when starting empty
  seed: '',
  timestamp: '',
  answers: null,         // {instances, marking, rule_choice, fixes, edits, links}
  opened: new Set(),     // uploaded objects whose answers are open for editing
  steps: [],
  index: 0,              // current step; steps.length is the review
  last: null,            // latest /api/build/generate answer (built only by Check submission)
  lastKey: '',           // the answers it was built from, to tell when it is out of date
  seq: 0,
};

/**
 * Make a random seed for this wizard session.
 *
 * The server derives every generated id from it, so the same answers give the same ids on every request.
 *
 * @returns {string} The seed.
 */
function newSeed() {
  return (crypto.randomUUID ? crypto.randomUUID() : String(Math.random()).slice(2) + Date.now());
}

/**
 * Make the body of every /api/build/* request: the profile, the uploaded submission, all answers so far, and
 * the seed and timestamp that keep generated ids and times stable.
 *
 * @returns {Object} The body.
 */
function buildPayload() {
  return {
    profile: wiz.profile, document: wiz.document, answers: wiz.answers,
    seed: wiz.seed, timestamp: wiz.timestamp,
  };
}

/**
 * Start the wizard for the chosen profile: fetch the first plan and show step 1.
 *
 * @param {boolean} fromDocument True to build on the submission in the box ("Answer remaining questions"),
 *   false to start empty ("Build a submission").
 * @returns {Promise<void>} Resolves when the wizard is open, or the problem is shown.
 */
async function openWizard(fromDocument) {
  const profile = $('profile').value;
  const p = state.profiles[profile];
  if (!p || !p.has_questions) return;
  wiz.profile = profile;
  wiz.document = fromDocument ? $('document').value : null;
  wiz.seed = newSeed();
  wiz.timestamp = new Date().toISOString();
  wiz.answers = { instances: {}, rule_choice: {}, fixes: {}, edits: {}, links: {} };
  wiz.opened = new Set();
  wiz.index = 0;
  wiz.last = null;
  wiz.lastKey = '';
  wiz.checking = false;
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
  clearDiagram();
  $('wizard').scrollIntoView({ behavior: 'smooth', block: 'start' });
}

/**
 * Keep the server's view of the steps, and take the answers it gives for them.
 *
 * @param {Object} plan The answer of /api/build/plan.
 */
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

/**
 * Hide the wizard. Its answers are kept until it is opened again, which starts afresh.
 */
function closeWizard() {
  wiz.open = false;
  $('wizard').hidden = true;
}

// ---------------------------------------------------------------- progress

/**
 * Name a step for the progress list. Step titles shared by several steps get the object type added.
 *
 * @param {Object} step The step, from the plan.
 * @returns {string} The short name.
 */
function stepName(step) {
  if (step.kind === 'marking') return 'Marking';
  if (step.kind === 'fix') return 'Uploaded ' + step.type;
  if (step.role === 'author') return 'You';
  const same = wiz.steps.filter((s) => s.kind === 'slot' && s.title === step.title).length > 1;
  return same ? `${step.title} (${step.type})` : step.title;
}

/**
 * Draw the numbered progress list.
 *
 * Earlier steps can always be revisited; later ones only when the current step is complete.
 */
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

/**
 * Move to another step. Going forward is refused, with the empty fields marked, while the current step is
 * incomplete.
 *
 * Moving never calls the server to build: only Check submission on the review does.
 *
 * @param {number} i The index of the step; the number of steps means the review.
 */
function goTo(i) {
  if (i > wiz.index && !stepComplete(wiz.index, true)) return;
  wiz.index = Math.max(0, Math.min(i, wiz.steps.length));
  showStep();
}

/**
 * Check whether the answers have changed since the last check.
 *
 * @returns {boolean} True if they have changed, or if there was no check yet.
 */
function outOfDate() {
  return !wiz.last || JSON.stringify(buildPayload()) !== wiz.lastKey;
}

/**
 * Replace the wizard's diagram with a hint on how to get one.
 */
function clearDiagram() {
  $('wizard-diagram').replaceChildren(el('p', { class: 'hint diagram-empty' },
    'The diagram of your submission appears here when you press Check submission on the review.'));
}

// ---------------------------------------------------------------- one step

/**
 * Draw the current step, or the review after the last one, in the wizard box.
 */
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

/**
 * Draw a step for one rule: the uploaded objects that already count toward it (folded, editable), one
 * fieldset per new object, and Add/Remove buttons within the rule's and the type's limits.
 *
 * @param {HTMLElement} box The element to draw it in.
 * @param {Object} step The step, from the plan.
 */
function slotStep(box, step) {
  if (step.existing.length) {
    box.append(el('p', { class: 'existing' }, 'Already in your submission. Open one to see or change its answers:'));
    step.existing.forEach((e) => box.append(existingObject(step, e)));
  }
  const list = wiz.answers.instances[step.key];
  /**
   * Check whether a new object can be removed. Those below the number the rule needs cannot.
   *
   * @param {number} i The position of the object in the step's list.
   * @returns {boolean} True if it can be removed.
   */
  const canRemove = (i) => i >= step.need;
  list.forEach((values, i) => {
    const name = step.role === 'author' && i === 0 ? 'You' : (list.length + step.existing.length > 1 || i > 0 ? `${step.name} ${i + 1}` : step.name);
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
  const room = (step.max === null || step.max === undefined || step.existing.length + list.length < step.max)
    && typeRoom(step.type) > 0;
  if (room) {
    const label = list.length || step.existing.length ? 'Add another' : (step.optional ? 'Add more (optional)' : 'Add one');
    box.append(el('button', { onclick: () => { list.push(defaults(step.fields)); showStep(); } }, label));
  }
  if (!list.length && step.optional) {
    box.append(el('p', { class: 'hint' }, typeRoom(step.type) > 0 ? 'This is optional. Press Next to skip it.'
      : `The profile allows no more ${step.type} objects, so there is nothing to add here. Press Next.`));
  } else if (typeRoom(step.type) <= 0 && step.type_max !== null && step.type_max !== undefined && (step.max === null || step.max === undefined || step.existing.length + list.length < step.max)) {
    box.append(el('p', { class: 'hint' }, `The profile allows at most ${step.type_max} ${step.type} object${step.type_max === 1 ? '' : 's'} in all.`));
  }
}

/**
 * Create the view of an uploaded object of a step: its answers, folded away until opened.
 *
 * Only the answers the person changes are sent (answers.edits), and the object keeps everything else it has.
 *
 * @param {Object} step The step the object belongs to.
 * @param {Object} e The object's entry in step.existing: its id, label and values.
 * @returns {HTMLElement} The view.
 */
function existingObject(step, e) {
  const edited = wiz.answers.edits[e.id] || {};
  const values = { ...e.values, ...edited };
  const changed = Object.keys(edited).length;
  const summary = el('summary', {}, e.label, changed ? el('span', { class: 'optional' }, ' (changed)') : null);
  const set = el('details', { class: 'existing-object', 'data-id': e.id }, summary);
  set.open = wiz.opened.has(e.id);
  set.addEventListener('toggle', () => { if (set.open) wiz.opened.add(e.id); else wiz.opened.delete(e.id); });
  const body = el('fieldset', { class: 'instance-existing' });
  if (!step.fields.length) body.append(el('p', { class: 'hint' }, 'Nothing to answer for this object.'));
  step.fields.forEach((f) => body.append(fieldInput(f, values, () => {
    const edits = wiz.answers.edits[e.id] || (wiz.answers.edits[e.id] = {});
    edits[f.path] = values[f.path];
    if (!summary.querySelector('.optional')) summary.append(el('span', { class: 'optional' }, ' (changed)'));
  })));
  if (changed) {
    body.append(el('div', {}, el('button', { class: 'fix', onclick: () => { delete wiz.answers.edits[e.id]; showStep(); } }, 'Undo my changes')));
  }
  body.append(el('p', { class: 'hint' }, 'Your object is changed only when you use the result, and the review shows every change first.'));
  set.append(body);
  return set;
}

/**
 * Count the objects of a type planned so far: uploaded ones and every step's answers. Used for
 * object_limits.
 *
 * @param {string} type The STIX object type.
 * @returns {number} The count; 0 if no step asks for the type.
 */
function typeCount(type) {
  const steps = wiz.steps.filter((s) => s.kind === 'slot' && s.type === type);
  if (!steps.length) return 0;
  return steps[0].type_existing + steps.reduce((n, s) => n + (wiz.answers.instances[s.key] || []).length, 0);
}

/**
 * Work out how many more objects of a type the profile allows.
 *
 * @param {string} type The STIX object type.
 * @returns {number} The number left, or Infinity when the profile sets no max_count.
 */
function typeRoom(type) {
  const step = wiz.steps.find((s) => s.kind === 'slot' && s.type === type);
  if (!step || step.type_max === null || step.type_max === undefined) return Infinity;
  return step.type_max - typeCount(type);
}

/**
 * Make the starting answers for a new object: each field's default, or the wizard's timestamp for a time.
 *
 * @param {Object[]} fields The fields of the step.
 * @returns {Object} The answers, by field path.
 */
function defaults(fields) {
  const values = {};
  fields.forEach((f) => {
    if (f.required === false && f.default === undefined) return;  // optional questions start unanswered
    if (f.kind === 'timestamp') values[f.path] = wiz.timestamp.replace(/(\.\d{3})\d*Z$/, '$1Z');
    else if (f.default !== undefined) values[f.path] = JSON.parse(JSON.stringify(f.default));
  });
  return values;
}

/**
 * Check whether an object's answers are still only defaults or empty, so a new plan may replace them.
 * Timestamps are not looked at.
 *
 * @param {Object[]} fields The fields of the step.
 * @param {Object} values The answers, by field path.
 * @returns {boolean} True if nothing else was filled in.
 */
function untouched(fields, values) {
  const d = defaults(fields);
  return Object.entries(values).every(([k, v]) => v === null || v === undefined || v === ''
    || JSON.stringify(v) === JSON.stringify(d[k]) || (fields.find((f) => f.path === k) || {}).kind === 'timestamp');
}

/**
 * Draw the TLP marking step: one radio button per marking.
 *
 * @param {HTMLElement} box The element to draw it in.
 * @param {Object} step The step, from the plan.
 */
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

/**
 * Draw a step for an uploaded object that matches no rule.
 *
 * The person picks the rule it is meant to match, which asks the server for a new plan, then answers what it
 * is missing. Its other answers are shown with their current values and can be changed too.
 *
 * @param {HTMLElement} box The element to draw it in.
 * @param {Object} step The step, from the plan.
 */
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
    // what the object is missing comes first; its other answers follow with the values it has
    const needed = step.fields.filter((f) => (step.needed || []).includes(f.path));
    const rest = step.fields.filter((f) => !(step.needed || []).includes(f.path));
    if (!needed.length) box.append(el('p', { class: 'hint' }, 'Nothing to fill in: the missing parts are added for you.'));
    else box.append(el('h4', {}, 'What it is missing'));
    needed.forEach((f) => box.append(fieldInput(f, values)));
    if (rest.length) {
      box.append(el('h4', {}, 'What it already has'));
      rest.forEach((f) => box.append(fieldInput(f, values)));
    }
    box.append(el('p', { class: 'hint' }, 'Your object is changed only when you use the result, and the review shows every change first.'));
  }
}

/**
 * Ask the server for a new plan, when an answer changes which questions are asked, and show the step again.
 *
 * @returns {Promise<void>} Resolves when the new plan is shown.
 */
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

/**
 * Create one question: a label, an input suited to the field's kind (see webapp/stixschema.py for the kinds)
 * and its help text. It is hidden while its `when` condition does not hold.
 *
 * @param {Object} f The field, from the plan.
 * @param {Object} values The answers of the object, by field path; every change is written to them.
 * @param {function(): void} [onChange] Called after every change.
 * @returns {HTMLElement} The question.
 */
function fieldInput(f, values, onChange = () => {}) {
  const id = 'f-' + Math.random().toString(36).slice(2);
  const row = el('div', { class: 'field', 'data-path': f.path });
  /**
   * Store a new answer and clear the question's "missing" mark.
   *
   * @param {*} v The answer.
   */
  const set = (v) => { values[f.path] = v; row.classList.remove('missing'); onChange(); };
  let input;
  const v = values[f.path];
  if (f.kind === 'enum') {
    input = el('select', { id });
    input.append(el('option', { value: '' }, f.required === false ? '(no answer)' : 'Choose…'));
    f.options.forEach((o) => input.append(el('option', { value: o }, String(o))));
    input.value = v ?? '';
    input.addEventListener('change', () => {
      set(input.value);
      refreshWhen(row.parentNode, values);
      // a time fidelity sets the precision of its timestamp's picker
      if (f.path.endsWith('_fidelity') && row.parentNode) {
        const pair = row.parentNode.querySelector(`.field[data-path="${CSS.escape(f.path.slice(0, -'_fidelity'.length))}"] .timestamp`);
        if (pair) pair.refresh();
      }
    });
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
    /**
     * Read the values typed in the "Other values" box.
     *
     * @returns {string[]} The values; empty if the field does not allow others.
     */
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
    /**
     * Draw the values of the list, each with a button that removes it.
     */
    const showChips = () => {
      chips.replaceChildren(...items.map((x, n) => el('span', { class: 'chip' }, x,
        el('button', { type: 'button', title: 'Remove', onclick: () => { items.splice(n, 1); showChips(); set([...items]); } }, '×'))));
    };
    const entry = el('input', { type: 'text', placeholder: f.suggestions && f.suggestions.length ? 'Type or pick a value' : 'Type a value' });
    /**
     * Add the typed value to the list, unless it is empty or already there, and clear the box.
     */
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
  } else if (f.kind === 'boolean' && f.required === false) {
    // an optional yes/no can also be left unanswered
    input = el('select', { id });
    [['', '(no answer)'], ['true', 'Yes'], ['false', 'No']].forEach(([x, t]) => input.append(el('option', { value: x }, t)));
    input.value = v === true ? 'true' : v === false ? 'false' : '';
    input.addEventListener('change', () => set(input.value === '' ? null : input.value === 'true'));
  } else if (f.kind === 'boolean') {
    input = el('input', { id, type: 'checkbox' });
    input.checked = !!v;
    input.addEventListener('change', () => set(input.checked));
  } else if (f.kind === 'scale') {
    input = scaleInput(id, f, v, set);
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
        if (sf.inline) {
          t.placeholder = '';
          t.id = id + '-' + i;
          sub.append(t);
        } else {
          sub.append(el('label', { class: 'hint' }, sf.label || sf.name.replace(/_/g, ' ')), t);
          if (sf.label && sf.help) sub.append(el('div', { class: 'hint' }, sf.help));
        }
      });
      input.append(sub);
    });
  } else if (f.kind === 'timestamp') {
    input = timestampInput(id, v, set, () => values[`${f.path}_fidelity`]);
  } else {
    const multiline = f.kind === 'textarea';
    input = el(multiline ? 'textarea' : 'input', { id, type: multiline ? undefined : 'text',
      placeholder: f.kind === 'timestamp' ? 'YYYY-MM-DDTHH:MM:SS.sssZ' : '' });
    input.value = v ?? '';
    withSuggestions(input, f, row, id);
    input.addEventListener('input', () => set(input.value));
  }
  row.prepend(el('label', { for: id, title: f.path }, f.label,
    f.required === false ? el('span', { class: 'optional' }, ' (optional)') : null), input);
  if (f.help) row.append(el('div', { class: 'help' }, f.help));
  // a profile's own wording replaces the STIX description; that stays one click away
  if (f.stix_help && f.stix_help !== f.help) row.append(el('details', { class: 'help' }, el('summary', {}, `STIX: ${f.path}`), f.stix_help));
  if (f.when) row.dataset.when = JSON.stringify(f.when);
  row.hidden = !whenHolds(f, values);
  return row;
}

/**
 * Create the input for a number with a named scale (scale_mappings): a choice of the scale's entries, never
 * a typed number.
 *
 * Choosing an entry gives its default_value. An entry with no value (such as "Not Specified") leaves the
 * property out, so for a property STIX requires it is shown but not offered.
 *
 * @param {string} id The id for the input.
 * @param {Object} f The field, from the plan.
 * @param {?number} v The current answer.
 * @param {function(?number): void} set Called with the new answer.
 * @returns {HTMLElement} The input, with the chosen entry's description under it.
 */
function scaleInput(id, f, v, set) {
  /**
   * Check whether a scale entry has no value.
   *
   * @param {Object} e The entry.
   * @returns {boolean} True if it has none.
   */
  const empty = (e) => e.default_value === null || e.default_value === undefined;
  const blank = f.scale.findIndex(empty);
  const select = el('select', { id });
  if (blank < 0 || f.required !== false) {
    select.append(el('option', { value: '' }, f.required === false ? '(no answer)' : 'Choose…'));
  }
  f.scale.forEach((e, n) => {
    const option = el('option', { value: String(n) },
      e.name + (empty(e) && f.required !== false ? ' (a value is required)' : ''));
    if (empty(e) && f.required !== false) option.disabled = true;
    select.append(option);
  });
  const note = el('div', { class: 'hint scale-note' });
  /**
   * Find the scale entry for a value: the one whose min_value to max_value range holds it.
   *
   * @param {?number} value The value.
   * @returns {number} The index of the entry, or -1 if there is none.
   */
  const entryFor = (value) => {
    if (value === null || value === undefined || value === '') return f.required === false ? blank : -1;
    return f.scale.findIndex((e) => !empty(e) && Number(value) >= e.min_value && Number(value) <= e.max_value);
  };
  /**
   * Select a scale entry and show its description.
   *
   * @param {number} n The index of the entry, or -1 for none.
   */
  const show = (n) => {
    select.value = n >= 0 ? String(n) : '';
    note.textContent = n >= 0 ? (f.scale[n].description || '') : '';
  };
  show(entryFor(v));
  select.addEventListener('change', () => {
    const e = f.scale[Number(select.value)];
    const value = select.value === '' || !e || empty(e) ? null : e.default_value;
    show(select.value === '' ? -1 : Number(select.value));
    set(value);
  });
  return el('div', {}, select, note);
}

// a STIX timestamp (UTC, YYYY-MM-DDTHH:MM:SS[.sss]Z): typed as text, or picked with the browser's
// date and time picker, or set to now. When the object has a fidelity for it (start_time_fidelity
// for start_time), the picker asks only for that precision and the value carries no finer detail:
// second, minute and hour are picked in local time and stored in UTC; day, month and year are
// calendar dates, stored as midnight UTC on the first day of the period.
const FIDELITY_PICKER = {
  second: { type: 'datetime-local', step: '1' }, minute: { type: 'datetime-local', step: '60' },
  hour: { type: 'datetime-local', step: '3600' }, day: { type: 'date' }, month: { type: 'month' },
  year: { type: 'number', min: '1', max: '9999', step: '1', placeholder: 'Year' },
};

/**
 * Write a date as a STIX timestamp.
 *
 * With a fidelity, the parts finer than it are zeroed (month and day become 01), so the value carries no
 * more precision than it claims.
 *
 * @param {Date} d The date.
 * @param {string} [fidelity] The precision, a key of FIDELITY_PICKER.
 * @returns {string} The timestamp, in UTC.
 */
function stixTime(d, fidelity) {
  /**
   * Write a number with leading zeros.
   *
   * @param {number} n The number.
   * @param {number} [w] The width to fill.
   * @returns {string} The padded number.
   */
  const pad = (n, w = 2) => String(n).padStart(w, '0');
  if (!fidelity) return d.toISOString();
  const u = { y: d.getUTCFullYear(), mo: d.getUTCMonth() + 1, d: d.getUTCDate(), h: d.getUTCHours(),
    mi: d.getUTCMinutes(), s: d.getUTCSeconds() };
  const order = ['year', 'month', 'day', 'hour', 'minute', 'second'];
  const keep = order.indexOf(fidelity);
  /**
   * Choose between a part of the date and its empty value, depending on the fidelity.
   *
   * @param {number} i The position of the part in order.
   * @param {number} value The part of the date.
   * @param {number} empty What to use when the part is finer than the fidelity.
   * @returns {number} The value to write.
   */
  const part = (i, value, empty) => (keep >= i ? value : empty);
  return `${pad(u.y, 4)}-${pad(part(1, u.mo, 1))}-${pad(part(2, u.d, 1))}T${pad(part(3, u.h, 0))}:`
    + `${pad(part(4, u.mi, 0))}:${pad(part(5, u.s, 0))}Z`;
}

/**
 * Create the input for a timestamp: a text box (the STIX value), a date/time picker kept in step with it,
 * and a Now button.
 *
 * @param {string} id The id for the text box.
 * @param {?string} v The current answer.
 * @param {function(string): void} set Called with the new answer.
 * @param {function(): (string|undefined)} [fidelityOf] Reads the object's matching *_fidelity answer, which
 *   decides the picker.
 * @returns {HTMLElement} The input. Its refresh() rebuilds the picker after the fidelity changes.
 */
function timestampInput(id, v, set, fidelityOf = () => undefined) {
  /**
   * Write a number with leading zeros.
   *
   * @param {number} n The number.
   * @param {number} [w] The width to fill.
   * @returns {string} The padded number.
   */
  const pad = (n, w = 2) => String(n).padStart(w, '0');
  const text = el('input', { id, type: 'text', placeholder: 'YYYY-MM-DDTHH:MM:SS.sssZ' });
  let picker = null;
  const box = el('div', { class: 'timestamp' }, text);
  /**
   * Read the current fidelity.
   *
   * @returns {string|undefined} The fidelity, or undefined if there is none or it has no picker.
   */
  const fidelity = () => (FIDELITY_PICKER[fidelityOf()] ? fidelityOf() : undefined);
  /**
   * Show a timestamp in the picker, or empty the picker if it is not a valid one.
   *
   * @param {string} value The timestamp.
   */
  const toPicker = (value) => {
    const d = new Date(value);
    if (!value || Number.isNaN(d.getTime())) { picker.value = ''; return; }
    const f = fidelity();
    if (f === 'year') picker.value = String(d.getUTCFullYear());
    else if (f === 'month') picker.value = `${pad(d.getUTCFullYear(), 4)}-${pad(d.getUTCMonth() + 1)}`;
    else if (f === 'day') picker.value = `${pad(d.getUTCFullYear(), 4)}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())}`;
    else {
      const sec = !f || f === 'second' ? `:${pad(d.getSeconds())}` : ':00';
      const min = f === 'hour' ? '00' : pad(d.getMinutes());
      picker.value = `${pad(d.getFullYear(), 4)}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${min}${sec}`;
    }
  };
  /**
   * Read the date chosen in the picker.
   *
   * @returns {?Date} The date, or null if none is chosen or it is not valid.
   */
  const fromPicker = () => {
    const f = fidelity();
    const x = picker.value;
    if (!x) return null;
    if (f === 'year') return /^\d{1,4}$/.test(x) ? new Date(Date.UTC(Number(x), 0, 1)) : null;
    if (f === 'month' || f === 'day') {
      const [y, m, d] = x.split('-').map(Number);
      return new Date(Date.UTC(y, m - 1, d || 1));
    }
    const d = new Date(x);  // no zone given: read as local time
    return Number.isNaN(d.getTime()) ? null : d;
  };
  /**
   * Take a timestamp as the answer, and show it in the text box and the picker.
   *
   * @param {string} value The timestamp.
   */
  const use = (value) => { text.value = value; toPicker(value); set(value); };
  /**
   * Build the picker, or rebuild it when the fidelity changes, and trim the value to the fidelity.
   */
  box.refresh = () => {
    const f = fidelity();
    const spec = FIDELITY_PICKER[f] || FIDELITY_PICKER.second;
    const next = el('input', { ...spec, class: 'picker', title: f ? `Pick the ${f} (${f === 'day' || f === 'month' || f === 'year' ? 'UTC' : 'your local time'})` : 'Pick a date and time (your local time)',
      'aria-label': 'Pick a date and time' });
    next.addEventListener('change', () => { const d = fromPicker(); if (d) use(stixTime(d, fidelity())); });
    if (picker) picker.replaceWith(next); else box.append(next);
    picker = next;
    const d = new Date(text.value);
    if (f && text.value && !Number.isNaN(d.getTime())) {
      const trimmed = stixTime(d, f);
      if (trimmed !== text.value) use(trimmed); else toPicker(text.value);
    } else {
      toPicker(text.value);
    }
  };
  text.value = v ?? '';
  box.refresh();
  text.addEventListener('input', () => { toPicker(text.value); set(text.value); });
  box.append(el('button', { type: 'button', class: 'now', onclick: () => use(stixTime(new Date(), fidelity())) }, 'Now'));
  return box;
}

/**
 * Offer the values of an open vocabulary as an optional dropdown, while any other value can be typed.
 *
 * @param {HTMLElement} input The text input.
 * @param {Object} f The field; nothing happens if it has no suggestions.
 * @param {HTMLElement} row The question's element, which the list of values is added to.
 * @param {string} id The id of the input, used to name the list.
 */
function withSuggestions(input, f, row, id) {
  if (!f.suggestions || !f.suggestions.length) return;
  const listId = id + '-list';
  input.setAttribute('list', listId);
  input.setAttribute('autocomplete', 'off');
  row.append(el('datalist', { id: listId }, f.suggestions.map((s) => el('option', { value: s }))));
}

/**
 * Check whether a field applies: it has no `when`, or the answer it depends on has the given value.
 *
 * @param {Object} f The field, from the plan.
 * @param {Object} values The answers of the object, by field path.
 * @returns {boolean} True if the field applies.
 */
function whenHolds(f, values) {
  return !f.when || values[f.when.path] === f.when.value;
}

/**
 * Show or hide a container's conditional fields after an answer they depend on changed.
 *
 * @param {?HTMLElement} container The element holding the questions; nothing happens without one.
 * @param {Object} values The answers of the object, by field path.
 */
function refreshWhen(container, values) {
  if (!container) return;
  container.querySelectorAll('.field[data-when]').forEach((row) => {
    const when = JSON.parse(row.dataset.when);
    row.hidden = values[when.path] !== when.value;
  });
}

/**
 * Check whether a field has no answer.
 *
 * A checkbox always has one (false). A list of objects needs every value asked inside it.
 *
 * @param {Object} f The field, from the plan.
 * @param {*} v The answer.
 * @returns {boolean} True if there is no answer.
 */
function emptyValue(f, v) {
  if (f.kind === 'boolean') return false;
  if (f.kind === 'objects') {
    return !Array.isArray(v) || f.items.some((item, i) => (item.fields || []).some((sf) => !(v[i] && String(v[i][sf.name] || '').trim())));
  }
  return v === undefined || v === null || v === '' || (Array.isArray(v) && !v.length);
}

/**
 * Check whether a step is complete: every required field is filled in, and the number of objects is within
 * the type's limits.
 *
 * @param {number} i The index of the step.
 * @param {boolean} [show] Whether to mark the empty fields and show a message.
 * @returns {boolean} True if it is complete. The review always is.
 */
function stepComplete(i, show = false) {
  const step = wiz.steps[i];
  if (!step) return true;
  let ok = true;
  /**
   * Check the required fields of one object, and set ok to false if any is empty.
   *
   * @param {Object[]} fields The fields to check.
   * @param {Object} values The answers of the object, by field path.
   * @param {?HTMLElement} root The element whose empty questions to mark, or null to mark none.
   */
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
    // a required answer of an uploaded object cannot be cleared
    step.existing.forEach((e) => {
      const edits = wiz.answers.edits[e.id];
      if (!edits) return;
      const box = root.querySelector(`details.existing-object[data-id="${CSS.escape(e.id)}"]`);
      const before = ok;
      check(step.fields.filter((f) => f.path in edits), { ...e.values, ...edits }, show ? box : null);
      if (show && box && before && !ok) box.open = true;
    });
  } else if (step.kind === 'fix' && wiz.answers.rule_choice[step.id]) {
    check(step.fields, wiz.answers.fixes[step.id] || {}, show ? root : null);
  }
  if (!ok && show) {
    $('wizard-error').textContent = 'Fill in the highlighted fields first.';
    $('wizard-error').hidden = false;
    return ok;
  }
  // the last step for a type checks the type's min_count and max_count (object_limits)
  if (step.kind === 'slot') {
    const last = wiz.steps.map((s, n) => [s, n]).filter(([s]) => s.kind === 'slot' && s.type === step.type).pop()[1];
    const count = typeCount(step.type);
    let message = '';
    if (i === last && count < step.type_min) {
      const names = wiz.steps.filter((s) => s.kind === 'slot' && s.type === step.type).map(stepName);
      message = `The profile needs at least ${step.type_min} ${step.type} object${step.type_min === 1 ? '' : 's'} and you have ${count}. `
        + `Add ${step.type_min - count} more` + (names.length > 1 ? ` in any of: ${names.join(', ')}.` : '.');
    } else if (step.type_max !== null && step.type_max !== undefined && count > step.type_max) {
      message = `The profile allows at most ${step.type_max} ${step.type} object${step.type_max === 1 ? '' : 's'} and you have ${count}. Remove ${count - step.type_max}.`;
    }
    if (message) {
      ok = false;
      if (show) { $('wizard-error').textContent = message; $('wizard-error').hidden = false; }
    }
  }
  return ok;
}

// ---------------------------------------------------------------- generate and review

/**
 * Build and check the submission from the current answers (/api/build/generate), then show the review and
 * the diagram.
 *
 * Errors marked supply_as_stix are not highlighted, because the questions do not cover them. wiz.seq drops
 * answers to older requests.
 *
 * @returns {Promise<void>} Resolves when the result is shown or dropped.
 */
async function checkSubmission() {
  const seq = ++wiz.seq;
  const payload = buildPayload();
  const key = JSON.stringify(payload);
  wiz.checking = true;
  showStep();
  let res;
  try { res = await post('/api/build/generate', payload); } catch (e) { res = { status: 'request_error', messages: [String(e)] }; }
  if (seq !== wiz.seq || !wiz.open) return;
  wiz.checking = false;
  wiz.last = res;
  wiz.lastKey = key;
  if (res.status === 'ok') {
    const flagged = new Set();
    ((res.result && res.result.errors) || []).filter((e) => !e.supply_as_stix)
      .forEach((e) => (e.guidance.objects || []).forEach((id) => flagged.add(id)));
    drawDiagram((res.document && res.document.objects) || [], flagged, null, 'wizard-diagram');
  }
  if (wiz.index >= wiz.steps.length) showStep();
}

/**
 * Draw the review step.
 *
 * It has the Check submission button, unanswered steps, problems with the answers, link questions, the check
 * result (split into problems with the answers and content to supply as STIX), every change with its diff,
 * and Use this submission / Download (only for an up-to-date result).
 *
 * @param {HTMLElement} box The element to draw it in.
 */
function showReview(box) {
  box.append(el('h3', {}, 'Review'));
  const stale = outOfDate();
  const check = el('button', { class: 'primary', id: 'wizard-check', onclick: () => checkSubmission() }, 'Check submission');
  if (wiz.checking) { check.disabled = true; check.textContent = 'Checking…'; }
  box.append(el('div', { class: 'controls' }, check));
  const res = wiz.last;
  if (!res || wiz.checking) {
    if (!wiz.checking) box.append(el('p', { class: 'hint' }, 'Press Check submission to build the submission from your answers and check it against the profile.'));
    return;
  }
  if (stale) box.append(el('p', { class: 'error-text' }, 'Your answers changed since the last check. Press Check submission again to see the result for them.'));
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
  const use = el('button', { class: 'primary', onclick: () => useResult(text, res.result) }, 'Use this submission');
  const save = el('button', { onclick: () => download(text, 'built-submission.json') }, 'Download');
  use.disabled = save.disabled = stale;  // only a result checked from the current answers can be used
  box.append(el('div', { class: 'controls' }, use, save));
}

/**
 * Draw the link questions the server asked (which object a reference or relationship should point at), in
 * groups.
 *
 * Groups whose questions share the same choices get a "Set all to…" list, and changing one answer offers to
 * use it for the rest of the group. Answers are used at the next check.
 *
 * @param {HTMLElement} box The element to draw them in.
 * @param {Object[]} links The questions, from the answer of /api/build/generate.
 */
function linkQuestions(box, links) {
  const apply = el('p', { class: 'hint', hidden: '' }, 'Press Check submission to use these link choices.');
  /**
   * Show the hint that the new choices need another check.
   */
  const changed = () => { apply.hidden = false; };
  const selects = {};  // question key -> its select, so bulk choices show at once
  /**
   * Store the answer to a link question and show it in the question's list.
   *
   * @param {Object} q The question.
   * @param {string} value The chosen object.
   */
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

/**
 * Put the built submission in the checker's submission box (undoable) and show its check result.
 *
 * @param {string} text The submission.
 * @param {Object} result Its check result.
 */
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

/**
 * Offer the questions the uploaded submission has not answered yet, after a check.
 *
 * @param {Object} result The check result, as given to render.
 */
function offerQuestions(result) {
  const p = state.profiles[$('profile').value];
  if (!p || !p.has_questions || !['pass', 'fail'].includes(result.status)) return;
  $('banner').append(el('div', { class: 'note' },
    el('button', { id: 'build-remaining', onclick: () => openWizard(true) }, 'Answer remaining questions'),
    ' Build the rest of this submission from the profile\'s questions.'));
}

// ---------------------------------------------------------------- wiring

/**
 * Show "Build a submission" only for profiles that have questions.
 */
function updateBuildButton() {
  const p = state.profiles[$('profile').value];
  $('build-new').hidden = !(p && p.has_questions);
}

// Wiring: the wizard's buttons, and closing the wizard when another profile is chosen.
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
