"""Guided submission builder: turn answers to a profile's questions into a conforming submission.

A profile's ``question_order`` lists ``{"id", "type"}`` pairs. Each pair names an id_map rule (the
first rule of that type whose ``ids`` holds the id, the same first-match-wins order the validator
uses) and becomes a *slot*: a step of the wizard that produces objects meant to match that rule.
The builder works in three stages, all stateless (the browser resends every answer). Each request
makes one :class:`Context`, which plans and generates, and :class:`Linker` makes the links:

1. Plan (:meth:`Context.plan_steps`). The slots in order, with the fields to ask for each object. Required fields
   are what STIX requires (stixschema) or what the rule requires (property rules and required
   extensions). Properties the entry's subquestions name that neither requires are optional fields:
   unanswered, they are left out of the object. Slots start with ``min_count`` objects, less any that an uploaded submission
   already has; rules with ``min_count`` 0 start empty and are reached through "add more". When the
   profile requires ``created_by_ref`` or ``object_marking_refs``, "who are you" and the marking are
   asked first. Uploaded objects that match no rule of their type get a "which rule is this meant
   to match?" step, and uploaded objects that already answer a slot are listed in it with their
   values, so the person can change them (only the changed answers are written back). Rules that are not listed are never asked: the wizard ends when the listed
   questions are answered.
2. Generate (:meth:`Context.generate`). Each answered object becomes STIX, with ids that stay the same for
   the same answers (UUIDv4-form ids derived from a seed the browser keeps, and the deterministic
   UUIDv5 ids STIX defines for SCOs, from the ``stix2`` library), so answers to link questions stay valid between requests.
3. Link. Relationship rules and embedded reference rules are applied over all objects. A link with
   one possible target is made without asking; a real choice becomes a link question with a
   default, which the wizard can apply to every similar question at once.

The result is a list of fix operations (add_object, replace_object) run through the same preview as
every other fix, so the person sees every change, uploaded objects get a new ``modified`` when they
change, and the result is validated. Errors for rules that are not in ``question_order`` are marked
``supply_as_stix``: the profile expects that content as STIX, not from the wizard.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from validator import RuleMatches
from validator.STIXTemplateValidator import embedded_rule_name, get_path

from . import stixschema
from .documents import describe, get_objects, is_single_ref_path

# Types whose object_refs may list any other object; the linker offers every object for them.
CONTAINER_TYPES = {'report', 'grouping', 'note', 'opinion'}
# Types never offered as the target of a reference the wizard fills in.
NOT_REFERENCED = {'marking-definition', 'extension-definition', 'language-content'}
# The four TLP 1.0 markings STIX 2.1 predefines: answer value -> (name, fixed STIX id).
TLP = {
    'white': ('TLP:WHITE', 'marking-definition--613f2e26-407d-48c7-9eca-b8e91df99dc9'),
    'green': ('TLP:GREEN', 'marking-definition--34098fce-860f-48ae-8e50-ebd3cc5e41da'),
    'amber': ('TLP:AMBER', 'marking-definition--f88d31f6-486f-44da-b317-01333bde0b82'),
    'red': ('TLP:RED', 'marking-definition--5e57c739-391a-4eb3-b6be-7d15ca92d5ed'),
}
# A timestamp already in STIX form (UTC, ending in Z), used as given.
_TS = re.compile(r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z$')

# ----------------------------------------------------------------------------- classes

class BuildError(ValueError):
    """The profile cannot be built from (for example, it has no question_order)."""


class Slot:
    """One step of the wizard: the objects meant to match one id_map rule."""

    def __init__(self, key: str, obj_type: str, rule: Optional[Dict[str, Any]], rule_id: Optional[str],
                 role: Optional[str] = None, listed: bool = True):
        """Make a slot; Context._slots fills in entry and existing afterwards."""
        self.key = key  # "<type>:<rule id>", the key answers are filed under
        self.obj_type = obj_type
        self.rule = rule  # the id_map rule; None for an author step with no matching rule
        self.rule_id = rule_id
        self.role = role  # 'author' for the "who are you" step, else None
        self.listed = listed  # False for an author step the builder added itself (not in question_order)
        self.entry: Dict[str, Any] = {}  # the question_order entry: name and subquestions
        self.existing: List[str] = []  # ids of uploaded objects that already count toward the rule

    @property
    def rule_name(self) -> Optional[str]:
        """The rule's name, for display (None without a rule)."""
        return self.rule.get('name', '<unnamed>') if self.rule else None

    @property
    def min_count(self) -> int:
        """How many objects the rule needs (1 when there is no rule)."""
        if self.rule is None:
            return 1
        return int(self.rule.get('min_count', 1))

    @property
    def max_count(self) -> Optional[int]:
        """How many objects the step may hold: the rule's max_count, and only one unless the
        question_order entry says ``"multiple": true`` (an entry is answered once by default)."""
        if self.role == 'author':
            return 1
        limit = self.rule.get('max_count') if self.rule else None
        if self.entry and not self.entry.get('multiple', False):
            limit = 1 if limit is None else min(limit, 1)
        return limit

    @property
    def need(self) -> int:
        """How many new objects the step starts with: what the rule still lacks after the uploaded
        objects, but never more than the step may still hold."""
        need = max(0, self.min_count - len(self.existing))
        if self.max_count is not None:
            need = min(need, max(0, self.max_count - len(self.existing)))
        return need


class Context:
    """One plan or generate request: the profile, the uploaded submission and the answers, and the
    methods that turn them into wizard steps (plan_steps) and STIX objects (generate)."""

    def __init__(self, validator, template: Dict[str, Any], document: Any, answers: Dict[str, Any],
                 extension_dir: Optional[str], seed: Optional[str], timestamp: Optional[str]):
        """validator/template: the chosen profile. document: an uploaded submission to build on,
        or None. answers: everything the browser has collected so far (keys such as instances,
        edits, rule_choice, fixes, marking, links). seed/timestamp: sent back by the browser so
        generated ids and times stay the same between requests; new ones are made if missing.
        """
        self.validator = validator
        self.template = template
        self.document = document
        self.answers = answers if isinstance(answers, dict) else {}
        self.extension_dir = extension_dir
        self.seed = seed if isinstance(seed, str) and seed else str(uuid.uuid4())
        self.timestamp = _timestamp(timestamp)
        self.objects = [copy.deepcopy(o) for o in get_objects(document)] if document is not None else []
        # which uploaded objects already match which rules (empty when building from scratch)
        self.matches = validator.match_rules(self.objects) if self.objects else RuleMatches()
        self.author_required, self.author_targets = _required_ref(validator, 'created_by_ref')
        self.marking_required, _ = _required_ref(validator, 'object_marking_refs')
        self.slots = self._slots()

    def stix_id(self, obj_type: str, name: str) -> str:
        """A UUIDv4-form id that is the same for the same seed and name, so answers that point at
        an object (link questions) stay valid between requests."""
        digest = hashlib.sha256(f'{self.seed}|{obj_type}|{name}'.encode('utf-8')).digest()
        return f"{obj_type}--{uuid.UUID(bytes=digest[:16], version=4)}"

    def _slots(self) -> List[Slot]:
        """The wizard's steps in order: one per question_order entry, plus an author step first
        when the profile requires created_by_ref. Each slot is told which uploaded objects
        already count toward its rule."""
        v = self.validator
        slots: List[Slot] = []
        seen = set()
        for entry in self.template.get('question_order') or []:
            rule = resolve_entry(v, entry)
            if rule is None:
                continue
            key = f"{entry['type']}:{entry['id']}"
            if key in seen:
                continue
            seen.add(key)
            slot = Slot(key, entry['type'], rule, entry['id'])
            slot.entry = entry
            slots.append(slot)

        # The author step reuses the first identity step whose rule created_by_ref may point at;
        # if none is listed, an unlisted step is made for the first matching identity rule.
        if self.author_required:
            author = None
            for s in slots:
                if s.obj_type == 'identity' and (not self.author_targets or s.rule_id in self.author_targets
                                                 or set(s.rule.get('ids', [])) & set(self.author_targets)):
                    author = s
                    break
            if author is None:
                rule = None
                rule_id = None
                for target in self.author_targets:
                    rule = resolve_entry(v, {'id': target, 'type': 'identity'})
                    if rule:
                        rule_id = target
                        break
                author = Slot('identity:author', 'identity', rule, rule_id, listed=False)
            else:
                slots.remove(author)
            author.role = 'author'
            slots.insert(0, author)

        by_rule = self.matches.ids_by_rule
        unmatched = {i for ids in self.matches.unmatched.values() for i in ids}
        choices = self.answers.get('rule_choice') or {}
        for s in slots:
            if s.rule is not None:
                rule_key = v.rule_key(s.rule)
                s.existing = list(by_rule.get(s.obj_type, {}).get(rule_key, []))
                # uploaded objects the person said are meant for this rule count toward it
                s.existing += [i for i, choice in choices.items()
                               if i in unmatched and choice == rule_key]
        return slots

    @property
    def author_slot(self) -> Optional[Slot]:
        """The "who are you" slot, if the profile needs one (it is always first)."""
        return self.slots[0] if self.slots and self.slots[0].role == 'author' else None

    # ------------------------------------------------------------------------- plan

    def plan_steps(self) -> List[Dict[str, Any]]:
        """The wizard's steps, in the order the browser shows them.

        Kinds of step: 'slot' (objects for one rule, including "who are you"), 'marking' (the TLP
        marking) and 'fix' (an uploaded object that matches no rule). Each slot step carries its
        fields, the answers for each new object (with defaults filled in), the uploaded objects that
        already count, and the rule's and type's limits so the browser can enforce them.
        """
        v = self.validator
        steps: List[Dict[str, Any]] = []
        index = {o.get('id'): o for o in self.objects}

        for slot in self.slots:
            fields = apply_questions(fields_for(v, slot.obj_type, slot.rule, self.extension_dir, slot.entry), slot.entry,
                                     self.template.get('scale_mappings'))
            instances = [self._values_with_defaults(fields, values) for values in self._instances(slot)]
            if slot.role == 'author':
                title = 'Who are you?'
                help_text = ("Everything you answer is attributed to this identity (created_by_ref). "
                             + _rule_help(slot)).strip()
            else:
                title = slot.entry.get('name') or slot.rule_name or slot.obj_type
                help_text = _rule_help(slot)
            steps.append({
                'key': slot.key, 'kind': 'slot', 'role': slot.role, 'type': slot.obj_type, 'title': title,
                'name': slot.entry.get('name') or slot.rule_name or slot.obj_type,
                'rule_name': slot.rule_name, 'help': help_text,
                'min': slot.min_count, 'max': slot.max_count, 'need': slot.need, 'optional': slot.min_count == 0,
                # uploaded objects for this rule, with their answers so the person can open and change them
                'existing': [{'id': i, 'label': _label(index[i]), 'values': self._existing_values(fields, index[i])}
                             for i in slot.existing if i in index],
                # the type's own limits (object_limits), shared by every step of this type
                'type_min': (v.object_limits.get(slot.obj_type) or {}).get('min_count', 0) or 0,
                'type_max': (v.object_limits.get(slot.obj_type) or {}).get('max_count'),
                'type_existing': sum(1 for o in self.objects if o.get('type') == slot.obj_type),
                'fields': [_field_view(f) for f in asked(fields)],
                'instances': instances,
                'attribution': self.author_required and slot.role != 'author' and not stixschema.is_sco(slot.obj_type),
            })
            if slot.role == 'author' and self.marking_required:
                steps.append(self._marking_step())
        if self.marking_required and not any(s['kind'] == 'marking' for s in steps):
            steps.insert(0, self._marking_step())

        # questions about uploaded objects come right after "who are you" and the marking
        at = 0
        while at < len(steps) and (steps[at].get('role') == 'author' or steps[at]['kind'] == 'marking'):
            at += 1
        steps[at:at] = self._unmatched_steps()
        return steps

    def _instances(self, slot: Slot) -> List[Dict[str, Any]]:
        """The answers for each new object of a step: what the browser sent (trimmed to what the step
        may hold), or, on the first request, slot.need empty answer sets."""
        answered = (self.answers.get('instances') or {}).get(slot.key)
        if isinstance(answered, list):
            items = [a if isinstance(a, dict) else {} for a in answered]
            if slot.max_count is not None:
                items = items[:max(0, slot.max_count - len(slot.existing))]
            return items
        return [{} for _ in range(slot.need)]

    def _values_with_defaults(self, fields: List[Dict[str, Any]], values: Dict[str, Any]) -> Dict[str, Any]:
        """One object's answers for the asked fields, with unanswered required fields (and timestamp
        fidelities) filled with their default, or the request's timestamp for timestamps. The
        per-object _attribution choice is passed through."""
        out = {}
        for f in asked(fields):
            v = values.get(f['path'])
            if _empty(v) and (f.get('required', True) or 'pair' in f):
                if f['kind'] == 'timestamp':
                    v = self.timestamp
                elif 'default' in f:
                    v = copy.deepcopy(f['default'])
            out[f['path']] = v
        for key in ('_attribution',):
            if key in values:
                out[key] = values[key]
        return out

    def _edits(self, stix_id: str) -> Dict[str, Any]:
        """The person's changes to one uploaded object (answers['edits'][id]), as path -> value."""
        edits = (self.answers.get('edits') or {}).get(stix_id)
        return edits if isinstance(edits, dict) else {}

    def _existing_values(self, fields: List[Dict[str, Any]], obj: Dict[str, Any]) -> Dict[str, Any]:
        """An uploaded object's current answers to the step's questions, with the person's changes."""
        values = {}
        for f in asked(fields):
            value = _view_value(f, obj)
            if not _empty(value) or (f['kind'] == 'objects'):
                values[f['path']] = value
        values.update(self._edits(obj.get('id')))
        return values

    def _marking_step(self) -> Dict[str, Any]:
        """The "how is this submission marked?" step: a choice of TLP marking, TLP:GREEN by default."""
        value = self.answers.get('marking')
        if value not in TLP:
            value = 'green'
        return {'key': 'marking', 'kind': 'marking', 'title': 'How is this submission marked?',
                'help': 'Every object you create gets this marking (object_marking_refs).',
                'options': [{'value': k, 'label': label} for k, (label, _) in TLP.items()], 'value': value}

    def _unmatched_steps(self) -> List[Dict[str, Any]]:
        """For an uploaded submission: one step per object that matches no rule of its type."""
        v = self.validator
        steps = []
        index = {o.get('id'): o for o in self.objects}
        choices = self.answers.get('rule_choice') or {}
        fixes = self.answers.get('fixes') or {}
        for obj_type, ids in self.matches.unmatched.items():
            for stix_id in ids:
                obj = index.get(stix_id)
                if obj is None:
                    continue
                rules = v.object_property_map.get(obj_type, [])
                # the rules it is closest to (fewest failed checks) are offered first
                ranked = sorted(rules, key=lambda r: sum(len(x) for x in v.id_rule_failures(obj, r).values()))
                # answers name the rule by its unique key; two rules can share a name
                chosen = next((r for r in rules if v.rule_key(r) == choices.get(stix_id)), None)
                step = {
                    'key': f'fix:{stix_id}', 'kind': 'fix', 'id': stix_id, 'type': obj_type,
                    'title': f"Which rule is {_label(obj)} meant to match?",
                    'help': 'It matches none of the rules for its type. Pick one to see what it is missing, or leave it as it is.',
                    'options': [{'value': v.rule_key(r), 'label': r.get('name'),
                                 'help': r.get('description', '')} for r in ranked],
                    'value': v.rule_key(chosen) if chosen else '',
                    'fields': [], 'values': {},
                }
                if chosen:
                    entry = next((e for e in self.template.get('question_order') or []
                                  if isinstance(e, dict) and resolve_entry(v, e) is chosen), None)
                    fields = apply_questions(fields_for(v, obj_type, chosen, self.extension_dir, entry), entry,
                                             self.template.get('scale_mappings'))
                    failures = v.id_rule_failures(obj, chosen)
                    wanted = set(failures['failed_properties'])
                    ask = asked(fields)
                    # what the object is missing; every other question shows the value it already has
                    needed = [f for f in ask
                              if f['path'] in wanted or (f['required'] and _empty(get_path(obj, f['path'])))
                              or any(f['path'].startswith(f'extensions.{e}.') for e in failures['missing_extensions'])]
                    current = {f['path']: _view_value(f, obj) for f in ask}
                    given = fixes.get(stix_id) if isinstance(fixes.get(stix_id), dict) else {}
                    current.update({k: val for k, val in given.items() if k in current})
                    values = self._values_with_defaults(needed, current)
                    current.update(values)
                    step['fields'] = [_field_view(f) for f in ask]
                    step['needed'] = [f['path'] for f in needed]
                    step['values'] = current
                steps.append(step)
        return steps

    # ------------------------------------------------------------------------- generate

    def generate(self) -> Dict[str, Any]:
        """Build the objects for every answer and link them. Returns the plan steps (with the answers
        in place), the link questions, the fix operations, and problems with the answers."""
        v = self.validator
        steps = self.plan_steps()
        problems: List[str] = []
        objects = self.objects  # a copy of the uploaded objects; changes are compared to the original
        generated: set = set()
        fields_by_id: Dict[str, List[Dict[str, Any]]] = {}

        # 1. fixes to uploaded objects the person matched to a rule
        for step in steps:
            if step['kind'] == 'fix' and step['value']:
                obj = next(o for o in objects if o.get('id') == step['id'])
                rule = v.rule_by_key[step['value']]
                fields = fields_for(v, step['type'], rule, self.extension_dir)
                needed = set(step['needed'])
                # answers the person changed, compared with the object as uploaded
                changed = {f['path']: step['values'].get(f['path']) for f in asked(fields)
                           if f['path'] not in needed and f['path'] in step['values']
                           and step['values'][f['path']] != _view_value(f, obj)
                           and not (_empty(step['values'][f['path']]) and _empty(_view_value(f, obj)))}
                apply = [f for f in fields if f['path'] in needed or ('fixed' in f and _empty(get_path(obj, f['path'])))]
                self._apply_fields(obj, apply, step['values'], problems, _label(obj))
                self._apply_edits(obj, fields, changed, problems)
                fields_by_id[obj['id']] = fields

        # 2. marking: add the TLP marking-definition object if the profile allows that type
        marking_id = None
        marking_step = next((s for s in steps if s['kind'] == 'marking'), None)
        new_objects: List[Dict[str, Any]] = []
        if marking_step:
            label, marking_id = TLP[marking_step['value']]
            allowed = v.allow_additional or 'marking-definition' in v.object_limits
            if allowed and not any(o.get('id') == marking_id for o in objects):
                new_objects.append(_tlp_object(marking_step['value']))

        # 3. one new object per answer set of each slot (the author first, so every other object can
        # point at it), within the type's max_count; edits to uploaded objects are applied here too
        author_id: Optional[str] = None
        slot_by_key = {s.key: s for s in self.slots}
        values_of: Dict[str, Dict[str, Any]] = {}
        room: Dict[str, Optional[int]] = {}  # how many more objects of each type object_limits allows
        for step in steps:
            if step['kind'] != 'slot':
                continue
            slot = slot_by_key[step['key']]
            fields = fields_for(v, slot.obj_type, slot.rule, self.extension_dir, slot.entry)
            if slot.obj_type not in room:
                room[slot.obj_type] = None if step['type_max'] is None else max(0, step['type_max'] - step['type_existing'])
            # changes the person made to uploaded objects of this step
            for existing in step['existing']:
                edits = self._edits(existing['id'])
                if edits:
                    obj = next(o for o in objects if o.get('id') == existing['id'])
                    self._apply_edits(obj, fields, edits, problems)
                    fields_by_id.setdefault(obj['id'], fields)
            instances = step['instances']
            if room[slot.obj_type] is not None:
                if len(instances) > room[slot.obj_type]:
                    problems.append(f"The profile allows at most {step['type_max']} {slot.obj_type} object"
                                    f"{'' if step['type_max'] == 1 else 's'}, so {len(instances) - room[slot.obj_type]} "
                                    f"answer{'' if len(instances) - room[slot.obj_type] == 1 else 's'} for "
                                    f"{step['name']} {'was' if len(instances) - room[slot.obj_type] == 1 else 'were'} not used.")
                    instances = instances[:room[slot.obj_type]]
                room[slot.obj_type] -= len(instances)
            for i, values in enumerate(instances):
                obj = self._new_object(slot, i, fields, values, problems)
                if slot.role == 'author' and author_id is None:
                    author_id = obj['id']
                new_objects.append(obj)
                values_of[obj['id']] = values
                fields_by_id[obj['id']] = fields
            if slot.role == 'author' and author_id is None and slot.existing:
                author_id = slot.existing[0]

        def attribution(obj: Dict[str, Any], values: Optional[Dict[str, Any]] = None) -> None:
            """Set created_by_ref and marking on a new object (also used by the Linker for relationships)."""
            self._attribute(obj, values or {}, author_id, marking_id)

        for obj in new_objects:
            if obj.get('type') != 'marking-definition':
                attribution(obj, values_of.get(obj['id']))
            objects.append(obj)
            generated.add(obj['id'])

        # 4. links, in this order: references that decide rule matches, relationships, embedded
        # references, then references STIX requires
        linker = Linker(self, objects, generated, attribution)
        linker.property_refs(fields_by_id)
        linker.relationships()
        linker.embedded()
        linker.required_refs(fields_by_id)
        problems.extend(linker.problems)

        operations = self._operations(objects)
        return {'steps': steps, 'links': linker.questions, 'operations': operations, 'problems': problems,
                'objects': objects}

    def _apply_fields(self, obj: Dict[str, Any], fields: List[Dict[str, Any]], values: Dict[str, Any],
                      problems: List[str], where: str) -> None:
        """Write answers into obj. Fixed values are always written; an unanswered required field
        gets its default (or the request's timestamp); an unanswered optional one is left out.
        References are skipped (the Linker fills them), as are fields whose `when` condition (e.g.
        the impact_category that selects an extension) does not hold."""
        for f in fields:
            if f['kind'] in ('ref', 'refs', 'json'):
                continue
            when = f.get('when')
            if when and get_path(obj, when['path']) != when['value'] and values.get(when['path']) != when['value']:
                continue
            if 'fixed' in f:
                value = f['fixed']
            else:
                value = values.get(f['path'])
                if 'pair' in f:
                    # a fidelity goes with its timestamp, and only with it
                    if _empty(values.get(f['pair'])) and _empty(get_path(obj, f['pair'])):
                        continue
                    if _empty(value):
                        value = f['default']
                elif not f.get('required', True):
                    pass  # an optional question left unanswered leaves the property out
                elif _empty(value) and f['kind'] == 'timestamp':
                    value = self.timestamp
                elif _empty(value) and 'default' in f:
                    value = f['default']
                value = _convert(f, value, problems, where)
            if value is not None:
                _set_path(obj, f['path'], value)

    def _apply_edits(self, obj: Dict[str, Any], fields: List[Dict[str, Any]], edits: Dict[str, Any],
                     problems: List[str]) -> None:
        """Change an uploaded object: only the properties the person changed. A cleared optional answer
        removes the property; a required one keeps its value."""
        where = _label(obj)
        for f in asked(fields):
            if f['path'] not in edits:
                continue
            when = f.get('when')
            if when and edits.get(when['path'], get_path(obj, when['path'])) != when['value']:
                continue
            value = edits[f['path']]
            if f['kind'] == 'objects':
                raw = get_path(obj, f['path'])
                elements = copy.deepcopy(raw) if isinstance(raw, list) else []
                used: set = set()
                answers = value if isinstance(value, list) else []
                for i, item in enumerate(f.get('items', [])):
                    given = answers[i] if i < len(answers) and isinstance(answers[i], dict) else {}
                    n = _matching_element(elements, item.get('fixed', {}), used)
                    if n is None:
                        if not any(not _empty(given.get(sub['name'])) for sub in item.get('fields', [])):
                            continue
                        elements.append(dict(item.get('fixed', {})))
                        n = len(elements) - 1
                    used.add(n)
                    for sub in item.get('fields', []):
                        if _empty(given.get(sub['name'])):
                            elements[n].pop(sub['name'], None)
                        else:
                            elements[n][sub['name']] = str(given[sub['name']]).strip()
                if elements:
                    _set_path(obj, f['path'], elements)
                elif f.get('required', True):
                    problems.append(f"{where}: {f['label']} is required, so it was not cleared.")
                else:
                    _del_path(obj, f['path'])
                continue
            converted = _convert(f, value, problems, where) if not _empty(value) else None
            if converted is not None:
                _set_path(obj, f['path'], converted)
            elif _empty(value):
                if f.get('required', True) and 'pair' not in f:
                    problems.append(f"{where}: {f['label']} is required, so it was not cleared.")
                else:
                    _del_path(obj, f['path'])

    def _new_object(self, slot: Slot, index: int, fields: List[Dict[str, Any]], values: Dict[str, Any],
                    problems: List[str]) -> Dict[str, Any]:
        """A new STIX object for the index-th answer set of a slot. SDOs get a seeded id and the
        request's timestamp; an SCO's id is computed from its properties once they are set. A type
        defined by a new-SDO extension gets that extension."""
        obj: Dict[str, Any] = {'type': slot.obj_type, 'spec_version': '2.1'}
        sco = stixschema.is_sco(slot.obj_type)
        if not sco:
            obj['id'] = self.stix_id(slot.obj_type, f'{slot.key}#{index}')
            obj['created'] = self.timestamp
            obj['modified'] = self.timestamp
        where = f"{slot.rule_name or slot.obj_type} #{index + 1}"
        self._apply_fields(obj, fields, values, problems, where)
        ext_id = stixschema.new_object_extension(self.extension_dir, slot.obj_type)
        if ext_id:
            obj.setdefault('extensions', {})[ext_id] = {'extension_type': 'new-sdo'}
        if sco:
            obj['id'] = self._sco_id(obj, f'{slot.key}#{index}')
        return obj

    def _sco_id(self, obj: Dict[str, Any], name: str) -> str:
        """SCO ids are UUIDv5 over the object's id contributing properties (STIX 2.1 section 2.9)."""
        try:
            import stix2
            parsed = stix2.parse({k: v for k, v in obj.items() if k != 'id'}, allow_custom=True, version='2.1')
            if not isinstance(parsed, dict) and getattr(parsed, 'id', None):
                return parsed.id
        except Exception:  # noqa: BLE001 - an object stix2 rejects still gets an id; the validator reports why
            pass
        return self.stix_id(obj['type'], name)

    @staticmethod
    def _attribute(obj: Dict[str, Any], values: Dict[str, Any], author_id: Optional[str],
                   marking_id: Optional[str]) -> None:
        """Set created_by_ref (unless the person chose no attribution for this object, or it is an
        SCO, which has no created_by_ref) and the marking on a generated object."""
        if stixschema.is_sco(obj['type']):
            if marking_id:
                obj['object_marking_refs'] = [marking_id]
            return
        if author_id and values.get('_attribution') != 'none':
            obj['created_by_ref'] = author_id
        if marking_id:
            obj['object_marking_refs'] = [marking_id]

    def _operations(self, objects: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """The fix operations that turn the uploaded document into the built one: add_object for new
        objects, replace_object for uploaded objects that changed. service.build previews them."""
        original = {o.get('id'): o for o in get_objects(self.document)} if self.document is not None else {}
        ops = []
        for obj in objects:
            before = original.get(obj.get('id'))
            if before is None:
                ops.append({'op': 'add_object', 'object': obj})
            elif before != obj:
                ops.append({'op': 'replace_object', 'id': obj['id'], 'object': obj})
        return ops

    def supply_as_stix(self, errors: List[Dict[str, Any]]) -> List[int]:
        """Indexes of errors that concern rules the wizard does not ask about (not in question_order)."""
        asked_rules = {self.validator.rule_key(s.rule) for s in self.slots if s.rule}
        asked_types = {s.obj_type for s in self.slots}
        out = []
        for i, err in enumerate(errors):
            et, ot = err.get('error_type'), err.get('obj_type')
            if et == 'no_match' and err.get('rule_key') not in asked_rules:
                out.append(i)
            elif et == 'missing_type' and ot not in asked_types:
                out.append(i)
        return out


class Linker:
    """Adds the relationships and references the profile's rules require."""

    def __init__(self, ctx: Context, objects: List[Dict[str, Any]], generated: set, attribution):
        """objects: every object of the result (uploaded and new), changed in place.
        generated: ids of new objects; relationships the linker adds are added to it."""
        self.ctx = ctx
        self.v = ctx.validator
        self.objects = objects
        self.generated = generated
        self.attribution = attribution  # callable(obj) that sets created_by_ref and markings
        self.answers = ctx.answers.get('links') or {}
        self.questions: List[Dict[str, Any]] = []  # link questions asked so far, sent to the browser
        self.problems: List[str] = []  # links that could not be made, shown with the answers' problems
        self.asked_refs: set = set()  # (object id, path) a 'partial' rule asked about, not asked again by required_refs

    def index(self) -> Dict[str, Dict[str, Any]]:
        """The current objects by id (rebuilt on each call, as objects are added)."""
        return {o.get('id'): o for o in self.objects}

    def choose(self, key: str, group: str, prompt: str, options: List[str], default: Any, multi: bool = False) -> Any:
        """The answer to a link question, asking only when there is a real choice.

        key identifies the question between requests; group puts similar questions together so
        the browser can apply one answer to all of them. With no options the answer is None (or
        []); with one option (single choice) it is taken without asking. Otherwise the question is
        recorded in self.questions and the person's earlier answer, if still valid, or the
        default is returned.
        """
        if not options:
            return [] if multi else None
        if not multi and len(options) == 1:
            return options[0]
        index = self.index()
        answer = self.answers.get(key)
        if multi:
            value = [a for a in answer if a in options] if isinstance(answer, list) else list(default)
        else:
            value = answer if answer in options else default
        self.questions.append({
            'key': key, 'group': group, 'prompt': prompt, 'multi': multi,
            'options': [{'value': o, 'label': _label(index[o]) if o in index else o} for o in options],
            'default': default, 'value': value,
        })
        return value

    def matches(self) -> RuleMatches:
        """Run the validator's rule matching over the current objects (they change as links are made)."""
        return self.v.match_rules(self.objects)

    # -- property rules that name a referenced type (they decide which rule an object matches)
    def property_refs(self, fields_by_id: Dict[str, List[Dict[str, Any]]]) -> None:
        """Fill empty reference properties that a property rule requires (referenced_type or
        reference_list). These run first because they decide which rule an object matches."""
        index = self.index()
        for stix_id, fields in fields_by_id.items():
            obj = index[stix_id]
            for f in fields:
                if f.get('source') != 'profile' or f['kind'] not in ('ref', 'refs') or not _empty(get_path(obj, f['path'])):
                    continue
                if f['path'] in ('created_by_ref', 'object_marking_refs'):
                    continue
                options = _ref_targets(f.get('ref_types') or [], self.objects, stix_id)
                key = f"ref:{stix_id}:{f['path']}"
                prompt = f"{f['path']} of {_label(obj)}"
                value = self.choose(key, f"{obj['type']} {f['path']}", prompt, options,
                                    options if f['kind'] == 'refs' else (options[0] if options else None),
                                    multi=f['kind'] == 'refs')
                if not _empty(value):
                    _set_path(obj, f['path'], value)

    # -- relationship rules
    def relationships(self) -> None:
        """Add the relationships each relationship rule requires.

        'full' coverage on a side: every object on that side is related to every object on the
        other. 'covered': each object on that side gets at least one relationship, to a partner
        chosen by a link question when there is a choice. Rules that are 'partial' on both sides,
        or that leave a side unrestricted, need nothing. New relationships get the rule's
        relationship_type (else related-to) and any single-valued enum properties it requires.
        """
        m = self.matches()
        by_rule_id = m.ids_by_rule_id
        index = self.index()
        for rule in self.v.relationship_rules:
            name, rule_key = rule.get('name', '<unnamed>'), self.v.rule_key(rule)
            if rule.get('source_ids') is None or rule.get('target_ids') is None:
                continue
            src_cov, tgt_cov = rule.get('source_coverage'), rule.get('target_coverage')
            if src_cov == 'partial' and tgt_cov == 'partial':
                continue
            sources = sorted({i for r in rule['source_ids'] for i in by_rule_id.get(r, [])})
            targets = sorted({i for r in rule['target_ids'] for i in by_rule_id.get(r, [])})
            if not sources or not targets:
                continue
            existing = {(index[r]['source_ref'], index[r]['target_ref'])
                        for r in m.relationships_by_rule.get(rule_key, []) if r in index}
            wanted: List[Tuple[str, str]] = []
            if src_cov == 'full' or tgt_cov == 'full':
                if src_cov == 'full':
                    wanted += [(s, t) for s in sources for t in targets if s != t]
                if tgt_cov == 'full':
                    wanted += [(s, t) for t in targets for s in sources if s != t]
            have = existing | set(wanted)
            if src_cov == 'covered':
                for s in sources:
                    if not any(p[0] == s for p in have):
                        options = [t for t in targets if t != s]
                        t = self.choose(f"rel:{rule_key}:{s}", name,
                                        f"Which object does {_label(index[s])} {rule.get('relationship_type') or 'relate to'}?",
                                        options, options[0] if options else None)
                        if t:
                            wanted.append((s, t))
                            have.add((s, t))
            if tgt_cov == 'covered':
                for t in targets:
                    if not any(p[1] == t for p in have):
                        options = [s for s in sources if s != t]
                        s = self.choose(f"rel:{rule_key}:{t}:source", name,
                                        f"Which object {rule.get('relationship_type') or 'relates to'} {_label(index[t])}?",
                                        options, options[0] if options else None)
                        if s:
                            wanted.append((s, t))
                            have.add((s, t))
            for s, t in dict.fromkeys(wanted):
                if (s, t) in existing:
                    continue
                rel = {
                    'type': 'relationship', 'spec_version': '2.1',
                    'id': self.ctx.stix_id('relationship', f'rel|{rule_key}|{s}|{t}'),
                    'created': self.ctx.timestamp, 'modified': self.ctx.timestamp,
                    'relationship_type': rule.get('relationship_type') or 'related-to',
                    'source_ref': s, 'target_ref': t,
                }
                for key, prule in (rule.get('property_rules') or {}).items():
                    if prule.get('rule_type') == 'enum' and len(prule.get('values', [])) == 1:
                        rel[key] = prule['values'][0]
                self.attribution(rel)
                self.objects.append(rel)
                self.generated.add(rel['id'])
                existing.add((s, t))

    # -- embedded references
    def embedded(self) -> None:
        """Fill the reference properties that embedded reference rules require (other than
        created_by_ref and object_marking_refs, set by Context._attribute).

        A rule may name several property_paths; references at any of them count, and new ones
        are written to the first path that holds a list (or the first path, when all hold one
        reference). Single-reference rules: point each source that has no value at a target,
        preferring targets no other source uses. List rules with 'full' coverage: list every
        target. 'partial': leave a source that already references something alone; when the
        property is required and the source has none, ask which targets it lists. 'covered':
        make sure each target is listed by some source, asking which one.
        """
        m = self.matches()
        by_rule_id = m.ids_by_rule_id
        index = self.index()
        for rule in self.v.embedded_references:
            name, rule_key = embedded_rule_name(rule), self.v.rule_key(rule)
            paths = list(rule['property_paths'])
            if any(p in ('created_by_ref', 'object_marking_refs') for p in paths):
                continue
            # write new references to the first list path, or the first path when all are single
            path = next((p for p in paths if not is_single_ref_path(p)), paths[0])
            coverage, single = rule['coverage'], is_single_ref_path(path)
            optional = rule.get('optional', False)
            sources = [index[i] for i in by_rule_id.get(rule['id'], []) if i in index]
            targets: List[str] = []
            for t in rule.get('target_ids', []) or []:
                for i in by_rule_id.get(t, []):
                    if i not in targets:
                        targets.append(i)
            if not sources:
                continue
            if optional and coverage != 'covered' and all(_empty(get_path(o, p)) for o in sources for p in paths):
                continue  # an optional property that nobody set: leave it out
            if single:
                used = {r for o in sources for r in _refs_at(o, paths)}
                for o in sources:
                    if _refs_at(o, paths):
                        continue
                    options = [t for t in targets if t != o['id']]
                    free = [t for t in options if t not in used]
                    default = (free or options or [None])[0]
                    if optional and coverage != 'covered':
                        continue
                    if coverage == 'covered' and optional and not free:
                        continue
                    value = self.choose(f"emb:{rule_key}:{o['id']}", name, f"{path} of {_label(o)}", options, default)
                    if value:
                        _set_path(o, path, value)
                        used.add(value)
                continue
            if coverage == 'full':
                for o in sources:
                    current = get_path(o, path)
                    current = list(current) if isinstance(current, list) else []
                    held = set(_refs_at(o, paths))
                    add = [t for t in targets if t not in held and t != o['id']]
                    if add or _empty(current) and not held:
                        _set_path(o, path, current + add)
                continue
            if coverage == 'partial':
                for o in sources:
                    if optional or _refs_at(o, paths):
                        continue
                    options = [t for t in targets if t != o['id']]
                    if not options:
                        continue  # nothing it may list; required_refs reports it
                    value = self.choose(f"emb:{rule_key}:{o['id']}", name, f"Which objects does {_label(o)} list in {path}?",
                                        options, options[:1], multi=True)
                    self.asked_refs.add((o['id'], path))
                    if value:
                        _set_path(o, path, value)
                continue
            # covered: every target listed by at least one source, at any of the paths
            listed = {t for o in sources for t in _refs_at(o, paths)}
            for t in targets:
                if t in listed:
                    continue
                options = [o['id'] for o in sources if o['id'] != t]
                chosen = self.choose(f"emb:{rule_key}:{t}", name, f"Which object lists {_label(index[t])} in {path}?",
                                     options, options[0] if options else None)
                if chosen:
                    o = index[chosen]
                    current = get_path(o, path)
                    current = list(current) if isinstance(current, list) else []
                    _set_path(o, path, current + [t])
                    listed.add(t)

    # -- references STIX requires that no rule filled
    def required_refs(self, fields_by_id: Dict[str, List[Dict[str, Any]]]) -> None:
        """Last: fill references STIX itself requires that no profile rule filled, such as a
        report's object_refs or a sighting's sighting_of_ref, asking when there is a choice. Only
        objects the profile's embedded reference rules accept there are offered; when there is
        none, the reference is left out and a problem says what is missing."""
        index = self.index()
        by_rule_id = self.matches().ids_by_rule_id
        for stix_id, fields in fields_by_id.items():
            obj = index[stix_id]
            for f in fields:
                if f['kind'] not in ('ref', 'refs') or f.get('source') != 'stix' or not _empty(get_path(obj, f['path'])):
                    continue
                if obj['type'] == 'relationship' or (stix_id, f['path']) in self.asked_refs:
                    continue
                multi = f['kind'] == 'refs'
                if obj['type'] in CONTAINER_TYPES and f['path'] == 'object_refs':
                    options = [o['id'] for o in self.objects if o['id'] != stix_id and o.get('type') not in NOT_REFERENCED]
                elif obj['type'] == 'observed-data' and f['path'] == 'object_refs':
                    options = [o['id'] for o in self.objects if stixschema.is_sco(o.get('type', ''))]
                elif obj['type'] == 'sighting' and f['path'] == 'sighting_of_ref':
                    options = [o['id'] for o in self.objects
                               if o['id'] != stix_id and not stixschema.is_sco(o.get('type', ''))
                               and o.get('type') not in NOT_REFERENCED | {'relationship', 'sighting', 'report'}]
                else:
                    options = _ref_targets(f.get('ref_types') or [], self.objects, stix_id)
                for rule in self.v.embedded_references:
                    if (f['path'] in rule['property_paths'] and not rule.get('allow_additional', False)
                            and stix_id in by_rule_id.get(rule['id'], [])):
                        accepted = {i for t in rule.get('target_ids') or [] for i in by_rule_id.get(t, [])}
                        options = [o for o in options if o in accepted]
                        if not options:
                            self.problems.append(f"{_label(obj)} needs {f['path']}, but no object in the submission is one "
                                                 f"that rule '{embedded_rule_name(rule)}' accepts there. Add one first.")
                            break
                value = self.choose(f"ref:{stix_id}:{f['path']}", f"{obj['type']} {f['path']}",
                                    f"{f['path']} of {_label(obj)}", options,
                                    options if multi else (options[0] if options else None), multi=multi)
                if not _empty(value):
                    _set_path(obj, f['path'], value)


# ----------------------------------------------------------------------------- profile checks

def resolve_entry(validator, entry: Any) -> Optional[Dict[str, Any]]:
    """The id_map rule a question_order entry names: the first rule of its type that carries the id."""
    if not isinstance(entry, dict):
        return None
    for rule in validator.object_property_map.get(entry.get('type'), []):
        if entry.get('id') in rule.get('ids', []):
            return rule
    return None


def question_order_problems(validator, template: Dict[str, Any], extension_dir: Optional[str] = None) -> List[str]:
    """Warnings about a profile's question_order, shown with the profile. They do not stop the
    profile from being used to check submissions.

    Checks each entry (listed twice, names no rule, answered once although its rule needs more
    objects, subquestions for properties the wizard does not ask or scales on non-numbers) and
    each scale_mappings scale for overlapping ranges. Called by profiles.py at startup and by
    service.build on every builder request.
    """
    problems: List[str] = []
    seen = set()
    for n, entry in enumerate(template.get('question_order') or [], 1):
        key = (entry.get('id'), entry.get('type')) if isinstance(entry, dict) else None
        if key in seen:
            problems.append(f"question_order entry {n} ({key[1]} '{key[0]}') is listed twice; it is asked once.")
            continue
        seen.add(key)
        rule = resolve_entry(validator, entry)
        if rule is None:
            problems.append(f"question_order entry {n} ({entry.get('type')} '{entry.get('id')}') names no id_map rule; "
                            "it is skipped.")
            continue
        if not entry.get('multiple', False) and rule.get('min_count', 1) > 1:
            problems.append(f"question_order entry {n} ({key[1]} '{key[0]}') is answered once (multiple is not true), "
                            f"but its rule '{rule.get('name', '<unnamed>')}' needs {rule.get('min_count')} objects; "
                            "the rest must be supplied as STIX.")
        fields = asked(fields_for(validator, entry['type'], rule, extension_dir, entry))
        paths = question_paths(fields)
        kinds = {f['path']: f['kind'] for f in fields}
        for sub in entry.get('subquestions') or []:
            if sub.get('property_path') not in paths:
                problems.append(f"question_order entry {n} ({key[1]} '{key[0]}'): subquestion '{sub.get('name')}' is for "
                                f"{sub.get('property_path')}, which the wizard does not ask; it is not shown.")
            elif sub.get('scale_name') and kinds.get(sub['property_path']) not in ('integer', 'number'):
                problems.append(f"question_order entry {n} ({key[1]} '{key[0]}'): subquestion '{sub.get('name')}' uses "
                                f"scale '{sub['scale_name']}', but {sub['property_path']} is not a number; the scale is not "
                                "offered.")
    for name, entries in (template.get('scale_mappings') or {}).items():
        ranges: List[Tuple[float, float, str]] = []
        for e in entries or []:
            if not isinstance(e, dict) or not all(k in e for k in ('min_value', 'max_value', 'name')):
                continue  # the validator reports incomplete entries
            if e['min_value'] is None or e['max_value'] is None:
                continue  # "Not Specified": no range
            for low, high, other in ranges:
                if e['min_value'] <= high and low <= e['max_value']:
                    problems.append(f"Scale '{name}': '{e['name']}' ({e['min_value']} to {e['max_value']}) overlaps "
                                    f"'{other}' ({low} to {high}); a value in both is shown as '{other}'.")
            ranges.append((e['min_value'], e['max_value'], e['name']))
    return problems


def question_paths(fields: List[Dict[str, Any]]) -> List[str]:
    """The property paths a subquestion can name: each asked field, and for a list of objects
    (such as external_references) each value asked inside it, as <path>.<name>."""
    paths = []
    for f in fields:
        paths.append(f['path'])
        for item in f.get('items', []) or []:
            paths.extend(f"{f['path']}.{sub['name']}" for sub in item.get('fields', []))
    return paths


def apply_questions(fields: List[Dict[str, Any]], entry: Optional[Dict[str, Any]],
                    scales: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """Give fields the names and details of the entry's subquestions, and ask those first, in the
    order the subquestions list them. The STIX description stays available as stix_help. A
    subquestion's scale_name turns a numeric field into a choice of that scale's entries
    (stixschema.scaled_field)."""
    subs = {s.get('property_path'): s for s in (entry or {}).get('subquestions') or [] if isinstance(s, dict)}
    if not subs:
        return fields
    out = []
    for f in fields:
        f = dict(f)
        sub = subs.get(f['path'])
        if sub:
            f['stix_help'] = f.get('help', '')
            f['label'] = sub.get('name') or f['label']
            f['help'] = sub.get('details', '')
            f = stixschema.scaled_field(f, sub, scales)
        if f.get('items'):
            items = []
            for item in f['items']:
                item = dict(item, fields=[dict(x) for x in item.get('fields', [])])
                for x in item['fields']:
                    sx = subs.get(f"{f['path']}.{x['name']}")
                    if sx:
                        x['label'] = sx.get('name')
                        x['help'] = sx.get('details', '')
                items.append(item)
            f['items'] = items
            inner = [x for item in items for x in item['fields']]
            if not sub and len(inner) == 1 and inner[0].get('label'):
                # one value asked inside the list (a CAGE code): its question names the whole field
                f['label'], f['help'] = inner[0]['label'], inner[0].get('help', '')
                inner[0]['inline'] = True
        out.append(f)
    order = list(subs)

    def rank(f):
        """Position of the field's first subquestion (its own, or one for a value inside it);
        fields no subquestion names go last, in their original order."""
        own = [order.index(p) for p in [f['path']] + [f"{f['path']}.{x['name']}" for i in f.get('items', []) or []
                                                        for x in i.get('fields', [])] if p in subs]
        return min(own) if own else len(order)
    return sorted(out, key=rank)


def _required_ref(validator, prop: str) -> Tuple[bool, List[str]]:
    """Whether the profile requires prop (created_by_ref or object_marking_refs) on some object, and
    the rule ids its targets must match."""
    targets: List[str] = []
    required = False
    for rule in validator.embedded_references:
        if prop in (rule.get('property_paths') or []) and not rule.get('optional', False):
            required = True
            targets.extend(rule.get('target_ids') or [])
    for rules in validator.object_property_map.values():
        for rule in rules:
            if prop in (rule.get('property_rules') or {}):
                required = True
    return required, targets


# ----------------------------------------------------------------------------- fields

def fields_for(validator, obj_type: str, rule: Optional[Dict[str, Any]], extension_dir: Optional[str],
               entry: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """Every field of an object for a rule, references included (kind ref/refs: the linker fills
    those). Later entries for the same path replace earlier ones. Properties that neither STIX nor
    the rule requires but that a subquestion of the question_order entry names are added as
    optional fields (required False): left unanswered, they are left out of the object."""
    # Built up in layers, each overriding the last for the same path:
    #   STIX's own properties -> required extensions -> the rule's property rules ->
    #   impact sub-extensions -> optional properties named by subquestions.
    fields: Dict[str, Dict[str, Any]] = {}

    def put(field: Dict[str, Any]) -> None:
        """Add a field, replacing any earlier one for the same path."""
        fields[field['path']] = field

    for f in stixschema.object_fields(obj_type, extension_dir):
        put(dict(f, source='stix'))

    rule = rule or {}
    for ext_id in rule.get('required_extensions', []) or []:
        for f in stixschema.extension_fields(extension_dir, ext_id, obj_type):
            put(dict(f, source='extension'))

    # each property rule turns its property into a question of the matching kind
    for key, prule in (rule.get('property_rules') or {}).items():
        base = (fields.get(key) or ('.' in key and stixschema.path_field(obj_type, key, extension_dir))
                or stixschema.property_schema(obj_type, key, extension_dir))
        f = dict(base, path=key, name=key.split('.')[-1], source='profile')
        rt = prule.get('rule_type')
        if rt == 'enum':
            values = list(prule.get('values', []))
            f.update(kind='enum', options=values)
            f.pop('suggestions', None)
            if len(values) == 1:
                f['fixed'] = values[0]  # only one allowed value: set it without asking
        elif rt == 'string_array':
            elements = prule.get('elements', [])
            f.update(kind='multi', options=[e['value'] for e in elements],
                     locked=[e['value'] for e in elements if e.get('required')],
                     allow_other=bool(prule.get('allow_additional')))
        elif rt == 'object_array':
            items = []
            for orule in prule.get('object_rules', []) or []:
                fixed = {}
                for k, r in (orule.get('property_rules') or {}).items():
                    if r.get('rule_type') == 'enum' and len(r.get('values', [])) == 1:
                        fixed[k] = r['values'][0]
                ask = []
                if key == 'external_references':
                    # an external reference needs source_name and one of external_id, url, description
                    ask.append({'name': 'external_id', 'kind': 'text',
                                'help': f"The {fixed.get('source_name', 'external')} id."})
                items.append({'fixed': fixed, 'fields': ask})
            f.update(kind='objects', items=items)
        elif rt == 'referenced_type':
            values = list(prule.get('values', [])) + ([prule['value']] if 'value' in prule else [])
            f.update(kind='ref', ref_types=values)
        elif rt == 'reference_list':
            f.update(kind='refs', ref_types=list(prule.get('values', [])))
        put(f)

    # an impact's category names the predefined extension that holds its details
    if obj_type == 'impact':
        cat = fields.get('impact_category')
        if cat and cat.get('kind') == 'enum':
            for value in cat.get('options', []):
                for f in stixschema.sub_extension_fields(extension_dir, 'impact', f'{value}-ext') or []:
                    g = dict(f, source='extension')
                    if 'fixed' not in cat:
                        g['when'] = {'path': 'impact_category', 'value': value}
                    if fields.get(g['path'], {}).get('source') != 'profile':  # the rule's own value wins
                        put(g)

    # optional properties the profile asks about
    category = (fields.get('impact_category') or {})
    for sub in (entry or {}).get('subquestions') or []:
        path = sub.get('property_path') if isinstance(sub, dict) else None
        if not isinstance(path, str) or path in fields or any(path.startswith(p + '.') for p in fields):
            continue
        f = stixschema.path_field(obj_type, path, extension_dir)
        if f is None:
            continue
        f = dict(f, source='question', optional=True)
        parts = path.split('.')
        if (obj_type == 'impact' and len(parts) == 3 and parts[1].endswith('-ext')
                and not parts[1].startswith('extension-definition--') and 'fixed' not in category):
            f['when'] = {'path': 'impact_category', 'value': parts[1][:-len('-ext')]}
        f.pop('fixed', None)
        put(f)

    # finish every field: a label, required or not, and the default answer the wizard starts with
    out = []
    for f in fields.values():
        f = dict(f)
        f['label'] = f.get('label') or f['name'].replace('_', ' ')
        f['required'] = not f.pop('optional', False)
        if not f['required']:
            f.pop('default', None)
            if f['name'].endswith('_fidelity') and f['kind'] == 'enum' and 'day' in f.get('options', []):
                # the precision of a timestamp: day unless the person says otherwise. It is only
                # written when its timestamp is (see Context._apply_fields).
                f['default'] = 'day'
                f['pair'] = f['path'][:-len('_fidelity')]
        elif 'default' not in f:
            if 'fixed' in f:
                f['default'] = f['fixed']
            elif f['kind'] == 'boolean':
                f['default'] = False
            elif f['kind'] in ('integer', 'number') and 'minimum' in f:
                f['default'] = f['minimum']
            elif f['kind'] == 'multi':
                f['default'] = list(f.get('locked', []))
        out.append(f)
    return out


def asked(fields: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The fields shown to the person: not references, not fixed values, not raw JSON."""
    return [f for f in fields if f['kind'] not in ('ref', 'refs', 'json') and 'fixed' not in f]


def _field_view(f: Dict[str, Any]) -> Dict[str, Any]:
    """The parts of a field the browser needs to draw its input (static/builder.js)."""
    keys = ('path', 'name', 'label', 'kind', 'options', 'suggestions', 'locked', 'allow_other', 'items',
            'minimum', 'maximum', 'help', 'stix_help', 'required', 'default', 'when', 'pair', 'scale', 'value_kind', 'scale_name')
    return {k: f[k] for k in keys if k in f}


def _rule_help(slot: Slot) -> str:
    """The rule's description, shown as the step's help text ('' if it has none)."""
    if slot.rule and isinstance(slot.rule.get('description'), str):
        return slot.rule['description']
    return ''


def _convert(field: Dict[str, Any], value: Any, problems: List[str], where: str) -> Any:
    """An answer converted to the JSON value the field's property needs (number, boolean,
    timestamp, list of strings, list of objects, ...). Returns None for no answer, or for one that
    cannot be converted, in which case a message is added to problems. `where` names the object
    in that message."""
    kind = field['kind']
    if _empty(value):
        return None
    if kind == 'scale':  # the chosen entry's default_value, a number
        kind = field.get('value_kind', 'number')
        field = dict(field, kind=kind)
    try:
        if kind == 'integer':
            return int(value)
        if kind == 'number':
            number = float(value)
            return int(number) if number.is_integer() and not isinstance(value, float) else number
        if kind == 'boolean':
            return value if isinstance(value, bool) else str(value).lower() in ('true', '1', 'yes', 'on')
        if kind == 'timestamp':
            return _timestamp(value)
        if kind in ('multi', 'list'):
            items = value if isinstance(value, list) else re.split(r'[\n,]', str(value))
            items = [str(i).strip() for i in items if str(i).strip()]
            for locked in field.get('locked', []):
                if locked not in items:
                    items.insert(0, locked)
            return items or None
        if kind == 'objects':
            out = []
            answers = value if isinstance(value, list) else []
            for i, item in enumerate(field.get('items', [])):
                given = answers[i] if i < len(answers) and isinstance(answers[i], dict) else {}
                element = dict(item.get('fixed', {}))
                for sub in item.get('fields', []):
                    if not _empty(given.get(sub['name'])):
                        element[sub['name']] = str(given[sub['name']]).strip()
                out.append(element)
            return out
        return str(value).strip() if isinstance(value, str) else value
    except (TypeError, ValueError):
        problems.append(f"{where}: '{value}' is not a valid {kind} for {field['label']}.")
        return None


# ----------------------------------------------------------------------------- small helpers

def _set_path(obj: Dict[str, Any], path: str, value: Any) -> None:
    """Set a dotted property path, creating (or replacing non-dict) intermediate levels."""
    parts = path.split('.')
    current = obj
    for part in parts[:-1]:
        if not isinstance(current.get(part), dict):
            current[part] = {}
        current = current[part]
    current[parts[-1]] = value


def _del_path(obj: Dict[str, Any], path: str) -> None:
    """Remove a property, and the dictionaries it leaves empty (an extension stays while it holds
    anything)."""
    parts = path.split('.')
    chain = [obj]
    for part in parts[:-1]:
        nxt = chain[-1].get(part)
        if not isinstance(nxt, dict):
            return
        chain.append(nxt)
    chain[-1].pop(parts[-1], None)
    for depth in range(len(parts) - 1, 1, -1):  # never remove 'extensions' itself, nor a top-level dict
        if not chain[depth]:
            chain[depth - 1].pop(parts[depth - 1], None)


def _matching_element(elements: List[Any], fixed: Dict[str, Any], used: set) -> Optional[int]:
    """Index of the first list entry, not already in `used`, that has every fixed value (e.g. the
    external reference whose source_name is 'cage'); None if there is none."""
    for n, e in enumerate(elements):
        if n not in used and isinstance(e, dict) and all(e.get(k) == x for k, x in fixed.items()):
            return n
    return None


def _view_value(field: Dict[str, Any], obj: Dict[str, Any]) -> Any:
    """An uploaded object's value for a field, in the shape the wizard's input uses."""
    raw = get_path(obj, field['path'])
    if field['kind'] != 'objects':
        return copy.deepcopy(raw)
    elements = raw if isinstance(raw, list) else []
    out, used = [], set()
    for item in field.get('items', []):
        n = _matching_element(elements, item.get('fixed', {}), used)
        if n is None:
            out.append({})
            continue
        used.add(n)
        out.append({sub['name']: elements[n].get(sub['name']) for sub in item.get('fields', [])
                    if not _empty(elements[n].get(sub['name']))})
    return out


def _timestamp(value: Any) -> str:
    """value as a STIX timestamp (UTC, milliseconds, Z). Accepts any ISO 8601 text (a time
    without a zone is taken as UTC); anything else, including nothing, gives the current time."""
    if isinstance(value, str) and _TS.match(value.strip()):
        return value.strip()
    if isinstance(value, str) and value.strip():
        text = value.strip().replace('Z', '+00:00')
        try:
            parsed = datetime.fromisoformat(text)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%f')[:-3] + 'Z'
        except ValueError:
            pass
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%f')[:-3] + 'Z'


def _refs_at(obj: Dict[str, Any], paths: List[str]) -> List[str]:
    """Every reference obj holds at any of paths: a single reference or the strings of a list."""
    out: List[str] = []
    for p in paths:
        v = get_path(obj, p)
        if isinstance(v, str):
            out.append(v)
        elif isinstance(v, list):
            out.extend(x for x in v if isinstance(x, str))
    return out


def _empty(value: Any) -> bool:
    """No answer: None, an empty string, list or dict. (0 and False are answers.)"""
    return value is None or value == '' or value == [] or value == {}


def _label(obj: Dict[str, Any]) -> str:
    """A short human label for an object (documents.describe)."""
    return describe(obj)


def _ref_targets(ref_types: List[str], objects: List[Dict[str, Any]], exclude: str) -> List[str]:
    """Ids of the objects a reference may point at: of the given types (any type if ref_types is
    empty), never the object itself (exclude), relationships, or NOT_REFERENCED types."""
    ids = []
    for o in objects:
        if o.get('id') == exclude or o.get('type') in NOT_REFERENCED or o.get('type') == 'relationship':
            continue
        if ref_types and o.get('type') not in ref_types:
            continue
        ids.append(o['id'])
    return ids


def _tlp_object(name: str) -> Dict[str, Any]:
    """The predefined STIX 2.1 TLP marking-definition object for 'white', 'green', 'amber' or 'red'."""
    label, stix_id = TLP[name]
    return {
        'type': 'marking-definition', 'spec_version': '2.1', 'id': stix_id,
        'created': '2017-01-20T00:00:00.000Z', 'definition_type': 'tlp', 'name': label,
        'definition': {'tlp': name},
    }


def to_json(value: Any) -> str:
    """Pretty-printed JSON (2-space indent, non-ASCII kept)."""
    return json.dumps(value, indent=2, ensure_ascii=False)
