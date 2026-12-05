"""Guided submission builder: turn answers to a profile's questions into a conforming submission.

A profile's ``question_order`` lists ``{"id", "type"}`` pairs. Each pair names an id_map rule (the
first rule of that type whose ``ids`` holds the id, the same first-match-wins order the validator
uses) and becomes a *slot*: a step of the wizard that produces objects meant to match that rule.
The builder works in three stages, all stateless (the browser resends every answer):

1. Plan (:func:`plan`). The slots in order, with the fields to ask for each object. Fields are only
   what STIX requires (stixschema) or what the rule requires (property rules and required
   extensions). Slots start with ``min_count`` objects, less any that an uploaded submission
   already has; rules with ``min_count`` 0 start empty and are reached through "add more". When the
   profile requires ``created_by_ref`` or ``object_marking_refs``, "who are you" and the marking are
   asked first. Uploaded objects that match no rule of their type get a "which rule is this meant
   to match?" step. Rules that are not listed are never asked: the wizard ends when the listed
   questions are answered.
2. Generate (:func:`generate`). Each answered object becomes STIX, with ids that stay the same for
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

from . import stixschema
from .documents import describe, get_objects, get_path

CONTAINER_TYPES = {'report', 'grouping', 'note', 'opinion'}
NOT_REFERENCED = {'marking-definition', 'extension-definition', 'language-content'}
TLP = {
    'white': ('TLP:WHITE', 'marking-definition--613f2e26-407d-48c7-9eca-b8e91df99dc9'),
    'green': ('TLP:GREEN', 'marking-definition--34098fce-860f-48ae-8e50-ebd3cc5e41da'),
    'amber': ('TLP:AMBER', 'marking-definition--f88d31f6-486f-44da-b317-01333bde0b82'),
    'red': ('TLP:RED', 'marking-definition--5e57c739-391a-4eb3-b6be-7d15ca92d5ed'),
}
_TS = re.compile(r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z$')


class BuildError(ValueError):
    """The profile cannot be built from (for example, it has no question_order)."""


# ----------------------------------------------------------------------------- profile checks

def resolve_entry(validator, entry: Any) -> Optional[Dict[str, Any]]:
    """The id_map rule a question_order entry names: the first rule of its type that carries the id."""
    if not isinstance(entry, dict):
        return None
    for rule in validator.object_property_map.get(entry.get('type'), []):
        if entry.get('id') in rule.get('ids', []):
            return rule
    return None


def question_order_problems(validator, template: Dict[str, Any]) -> List[str]:
    """Warnings about a profile's question_order, shown with the profile. They do not stop the
    profile from being used to check submissions."""
    problems: List[str] = []
    seen = set()
    for n, entry in enumerate(template.get('question_order') or [], 1):
        key = (entry.get('id'), entry.get('type')) if isinstance(entry, dict) else None
        if key in seen:
            problems.append(f"question_order entry {n} ({key[1]} '{key[0]}') is listed twice; it is asked once.")
            continue
        seen.add(key)
        if resolve_entry(validator, entry) is None:
            problems.append(f"question_order entry {n} ({entry.get('type')} '{entry.get('id')}') names no id_map rule; "
                            "it is skipped.")
    return problems


# ----------------------------------------------------------------------------- small helpers

def _set_path(obj: Dict[str, Any], path: str, value: Any) -> None:
    parts = path.split('.')
    current = obj
    for part in parts[:-1]:
        if not isinstance(current.get(part), dict):
            current[part] = {}
        current = current[part]
    current[parts[-1]] = value


def _timestamp(value: Any) -> str:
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


def _empty(value: Any) -> bool:
    return value is None or value == '' or value == [] or value == {}


def _label(obj: Dict[str, Any]) -> str:
    return describe(obj)


def _ref_targets(ref_types: List[str], objects: List[Dict[str, Any]], exclude: str) -> List[str]:
    ids = []
    for o in objects:
        if o.get('id') == exclude or o.get('type') in NOT_REFERENCED or o.get('type') == 'relationship':
            continue
        if ref_types and o.get('type') not in ref_types:
            continue
        ids.append(o['id'])
    return ids


# ----------------------------------------------------------------------------- slots and fields

class Slot:
    def __init__(self, key: str, obj_type: str, rule: Optional[Dict[str, Any]], rule_id: Optional[str],
                 role: Optional[str] = None, listed: bool = True):
        self.key = key
        self.obj_type = obj_type
        self.rule = rule
        self.rule_id = rule_id
        self.role = role
        self.listed = listed
        self.existing: List[str] = []

    @property
    def rule_name(self) -> Optional[str]:
        return self.rule.get('name', '<unnamed>') if self.rule else None

    @property
    def min_count(self) -> int:
        if self.rule is None:
            return 1
        return int(self.rule.get('min_count', 1))

    @property
    def max_count(self) -> Optional[int]:
        if self.role == 'author':
            return 1
        return self.rule.get('max_count') if self.rule else None

    @property
    def need(self) -> int:
        return max(0, self.min_count - len(self.existing))


def fields_for(validator, obj_type: str, rule: Optional[Dict[str, Any]], extension_dir: Optional[str]) -> List[Dict[str, Any]]:
    """Every field of an object for a rule, references included (kind ref/refs: the linker fills
    those). Later entries for the same path replace earlier ones."""
    fields: Dict[str, Dict[str, Any]] = {}

    def put(field: Dict[str, Any]) -> None:
        fields[field['path']] = field

    for f in stixschema.object_fields(obj_type, extension_dir):
        put(dict(f, source='stix'))

    rule = rule or {}
    for ext_id in rule.get('required_extensions', []) or []:
        for f in stixschema.extension_fields(extension_dir, ext_id, obj_type):
            put(dict(f, source='extension'))

    for key, prule in (rule.get('property_rules') or {}).items():
        base = fields.get(key) or stixschema.property_schema(obj_type, key, extension_dir)
        f = dict(base, path=key, name=key, source='profile')
        rt = prule.get('rule_type')
        if rt == 'enum':
            values = list(prule.get('values', []))
            f.update(kind='enum', options=values)
            f.pop('suggestions', None)
            if len(values) == 1:
                f['fixed'] = values[0]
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
                    put(g)

    out = []
    for f in fields.values():
        f = dict(f)
        f['label'] = f.get('label') or f['name'].replace('_', ' ')
        f['required'] = True
        if 'default' not in f:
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


# ----------------------------------------------------------------------------- requirements

def _required_ref(validator, prop: str) -> Tuple[bool, List[str]]:
    """Whether the profile requires prop (created_by_ref or object_marking_refs) on some object, and
    the rule ids its targets must match."""
    targets: List[str] = []
    required = False
    for rule in validator.embedded_references:
        if rule.get('property_path') == prop and not rule.get('optional', False):
            required = True
            targets.extend(rule.get('target_ids') or [])
    for rules in validator.object_property_map.values():
        for rule in rules:
            if prop in (rule.get('property_rules') or {}):
                required = True
    return required, targets


class Context:
    """Everything one plan or generate request needs."""

    def __init__(self, validator, template: Dict[str, Any], document: Any, answers: Dict[str, Any],
                 extension_dir: Optional[str], seed: Optional[str], timestamp: Optional[str]):
        self.validator = validator
        self.template = template
        self.document = document
        self.answers = answers if isinstance(answers, dict) else {}
        self.extension_dir = extension_dir
        self.seed = seed if isinstance(seed, str) and seed else str(uuid.uuid4())
        self.timestamp = _timestamp(timestamp)
        self.objects = [copy.deepcopy(o) for o in get_objects(document)] if document is not None else []
        self.matches = validator.match_rules(self.objects) if self.objects else {
            'ids_by_rule_id': {}, 'ids_by_rule_name': {}, 'rule_of_object': {}, 'relationships_by_rule': {},
            'unmatched': {}}
        self.author_required, self.author_targets = _required_ref(validator, 'created_by_ref')
        self.marking_required, _ = _required_ref(validator, 'object_marking_refs')
        self.slots = self._slots()

    def stix_id(self, obj_type: str, name: str) -> str:
        """A UUIDv4-form id that is the same for the same seed and name, so answers that point at
        an object (link questions) stay valid between requests."""
        digest = hashlib.sha256(f'{self.seed}|{obj_type}|{name}'.encode('utf-8')).digest()
        return f"{obj_type}--{uuid.UUID(bytes=digest[:16], version=4)}"

    def _slots(self) -> List[Slot]:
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
            slots.append(Slot(key, entry['type'], rule, entry['id']))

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

        by_rule = self.matches.get('ids_by_rule_name', {})
        unmatched = {i for ids in (self.matches.get('unmatched') or {}).values() for i in ids}
        choices = self.answers.get('rule_choice') or {}
        for s in slots:
            if s.rule is not None:
                s.existing = list(by_rule.get(s.obj_type, {}).get(s.rule_name, []))
                # uploaded objects the person said are meant for this rule count toward it
                s.existing += [i for i, name in choices.items()
                               if i in unmatched and name == s.rule_name and i.startswith(s.obj_type + '--')]
        return slots

    @property
    def author_slot(self) -> Optional[Slot]:
        return self.slots[0] if self.slots and self.slots[0].role == 'author' else None


# ----------------------------------------------------------------------------- plan

def _instances(ctx: Context, slot: Slot) -> List[Dict[str, Any]]:
    answered = (ctx.answers.get('instances') or {}).get(slot.key)
    if isinstance(answered, list):
        items = [a if isinstance(a, dict) else {} for a in answered]
        if slot.max_count is not None:
            items = items[:max(0, slot.max_count - len(slot.existing))]
        return items
    return [{} for _ in range(slot.need)]


def _values_with_defaults(fields: List[Dict[str, Any]], values: Dict[str, Any], ctx: Context) -> Dict[str, Any]:
    out = {}
    for f in asked(fields):
        v = values.get(f['path'])
        if _empty(v):
            if f['kind'] == 'timestamp':
                v = ctx.timestamp
            elif 'default' in f:
                v = copy.deepcopy(f['default'])
        out[f['path']] = v
    for key in ('_attribution',):
        if key in values:
            out[key] = values[key]
    return out


def _field_view(f: Dict[str, Any]) -> Dict[str, Any]:
    keys = ('path', 'name', 'label', 'kind', 'options', 'suggestions', 'locked', 'allow_other', 'items',
            'minimum', 'maximum', 'help', 'required', 'default', 'when')
    return {k: f[k] for k in keys if k in f}


def _rule_help(slot: Slot) -> str:
    if slot.rule and isinstance(slot.rule.get('description'), str):
        return slot.rule['description']
    return ''


def plan_steps(ctx: Context) -> List[Dict[str, Any]]:
    v = ctx.validator
    steps: List[Dict[str, Any]] = []
    index = {o.get('id'): o for o in ctx.objects}

    for slot in ctx.slots:
        fields = fields_for(v, slot.obj_type, slot.rule, ctx.extension_dir)
        instances = [_values_with_defaults(fields, values, ctx) for values in _instances(ctx, slot)]
        if slot.role == 'author':
            title = 'Who are you?'
            help_text = ("Everything you answer is attributed to this identity (created_by_ref). "
                         + _rule_help(slot)).strip()
        else:
            title = slot.rule_name or slot.obj_type
            help_text = _rule_help(slot)
        steps.append({
            'key': slot.key, 'kind': 'slot', 'role': slot.role, 'type': slot.obj_type, 'title': title,
            'rule_name': slot.rule_name, 'help': help_text,
            'min': slot.min_count, 'max': slot.max_count, 'need': slot.need, 'optional': slot.min_count == 0,
            'existing': [{'id': i, 'label': _label(index[i])} for i in slot.existing if i in index],
            'fields': [_field_view(f) for f in asked(fields)],
            'instances': instances,
            'attribution': ctx.author_required and slot.role != 'author' and not stixschema.is_sco(slot.obj_type),
        })
        if slot.role == 'author' and ctx.marking_required:
            steps.append(_marking_step(ctx))
    if ctx.marking_required and not any(s['kind'] == 'marking' for s in steps):
        steps.insert(0, _marking_step(ctx))

    # questions about uploaded objects come right after "who are you" and the marking
    at = 0
    while at < len(steps) and (steps[at].get('role') == 'author' or steps[at]['kind'] == 'marking'):
        at += 1
    steps[at:at] = _unmatched_steps(ctx)
    return steps


def _marking_step(ctx: Context) -> Dict[str, Any]:
    value = ctx.answers.get('marking')
    if value not in TLP:
        value = 'green'
    return {'key': 'marking', 'kind': 'marking', 'title': 'How is this submission marked?',
            'help': 'Every object you create gets this marking (object_marking_refs).',
            'options': [{'value': k, 'label': label} for k, (label, _) in TLP.items()], 'value': value}


def _unmatched_steps(ctx: Context) -> List[Dict[str, Any]]:
    """For an uploaded submission: one step per object that matches no rule of its type."""
    v = ctx.validator
    steps = []
    index = {o.get('id'): o for o in ctx.objects}
    choices = ctx.answers.get('rule_choice') or {}
    fixes = ctx.answers.get('fixes') or {}
    for obj_type, ids in (ctx.matches.get('unmatched') or {}).items():
        for stix_id in ids:
            obj = index.get(stix_id)
            if obj is None:
                continue
            rules = v.object_property_map.get(obj_type, [])
            ranked = sorted(rules, key=lambda r: sum(len(x) for x in v.id_rule_failures(obj, r).values()))
            chosen_name = choices.get(stix_id)
            chosen = next((r for r in rules if r.get('name') == chosen_name), None)
            step = {
                'key': f'fix:{stix_id}', 'kind': 'fix', 'id': stix_id, 'type': obj_type,
                'title': f"Which rule is {_label(obj)} meant to match?",
                'help': 'It matches none of the rules for its type. Pick one to see what it is missing, or leave it as it is.',
                'options': [{'value': r.get('name'), 'label': r.get('name'),
                             'help': r.get('description', '')} for r in ranked],
                'value': chosen.get('name') if chosen else '',
                'fields': [], 'values': {},
            }
            if chosen:
                fields = fields_for(v, obj_type, chosen, ctx.extension_dir)
                failures = v.id_rule_failures(obj, chosen)
                wanted = set(failures['failed_properties'])
                ask = [f for f in asked(fields)
                       if f['path'] in wanted or _empty(get_path(obj, f['path']))
                       or any(f['path'].startswith(f'extensions.{e}.') for e in failures['missing_extensions'])]
                current = {f['path']: get_path(obj, f['path']) for f in ask}
                given = fixes.get(stix_id) if isinstance(fixes.get(stix_id), dict) else {}
                current.update({k: val for k, val in given.items() if not _empty(val)})
                step['fields'] = [_field_view(f) for f in ask]
                step['values'] = _values_with_defaults(ask, current, ctx)
            steps.append(step)
    return steps


# ----------------------------------------------------------------------------- generate

def _convert(field: Dict[str, Any], value: Any, problems: List[str], where: str) -> Any:
    kind = field['kind']
    if _empty(value):
        return None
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


def _apply_fields(obj: Dict[str, Any], fields: List[Dict[str, Any]], values: Dict[str, Any], ctx: Context,
                  problems: List[str], where: str) -> None:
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
            if _empty(value) and f['kind'] == 'timestamp':
                value = ctx.timestamp
            elif _empty(value) and 'default' in f:
                value = f['default']
            value = _convert(f, value, problems, where)
        if value is not None:
            _set_path(obj, f['path'], value)


def _new_object(ctx: Context, slot: Slot, index: int, fields: List[Dict[str, Any]], values: Dict[str, Any],
                problems: List[str]) -> Dict[str, Any]:
    obj: Dict[str, Any] = {'type': slot.obj_type, 'spec_version': '2.1'}
    sco = stixschema.is_sco(slot.obj_type)
    if not sco:
        obj['id'] = ctx.stix_id(slot.obj_type, f'{slot.key}#{index}')
        obj['created'] = ctx.timestamp
        obj['modified'] = ctx.timestamp
    where = f"{slot.rule_name or slot.obj_type} #{index + 1}"
    _apply_fields(obj, fields, values, ctx, problems, where)
    ext_id = stixschema.new_object_extension(ctx.extension_dir, slot.obj_type)
    if ext_id:
        obj.setdefault('extensions', {})[ext_id] = {'extension_type': 'new-sdo'}
    if sco:
        obj['id'] = _sco_id(ctx, obj, f'{slot.key}#{index}')
    return obj


def _sco_id(ctx: Context, obj: Dict[str, Any], name: str) -> str:
    """SCO ids are UUIDv5 over the object's id contributing properties (STIX 2.1 section 2.9)."""
    try:
        import stix2
        parsed = stix2.parse({k: v for k, v in obj.items() if k != 'id'}, allow_custom=True, version='2.1')
        if not isinstance(parsed, dict) and getattr(parsed, 'id', None):
            return parsed.id
    except Exception:  # noqa: BLE001 - an object stix2 rejects still gets an id; the validator reports why
        pass
    return ctx.stix_id(obj['type'], name)


def _attribute(ctx: Context, obj: Dict[str, Any], values: Dict[str, Any], author_id: Optional[str],
               marking_id: Optional[str]) -> None:
    if stixschema.is_sco(obj['type']):
        if marking_id:
            obj['object_marking_refs'] = [marking_id]
        return
    if author_id and values.get('_attribution') != 'none':
        obj['created_by_ref'] = author_id
    if marking_id:
        obj['object_marking_refs'] = [marking_id]


class Linker:
    """Adds the relationships and references the profile's rules require."""

    def __init__(self, ctx: Context, objects: List[Dict[str, Any]], generated: set, attribution):
        self.ctx = ctx
        self.v = ctx.validator
        self.objects = objects
        self.generated = generated
        self.attribution = attribution  # callable(obj) that sets created_by_ref and markings
        self.answers = ctx.answers.get('links') or {}
        self.questions: List[Dict[str, Any]] = []

    def index(self) -> Dict[str, Dict[str, Any]]:
        return {o.get('id'): o for o in self.objects}

    def choose(self, key: str, group: str, prompt: str, options: List[str], default: Any, multi: bool = False) -> Any:
        """The answer to a link question, asking only when there is a real choice."""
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

    def matches(self) -> Dict[str, Any]:
        return self.v.match_rules(self.objects)

    # -- property rules that name a referenced type (they decide which rule an object matches)
    def property_refs(self, fields_by_id: Dict[str, List[Dict[str, Any]]]) -> None:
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
        m = self.matches()
        by_rule_id = m['ids_by_rule_id']
        index = self.index()
        for rule in self.v.relationship_rules:
            name = rule.get('name', '<unnamed>')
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
                        for r in m['relationships_by_rule'].get(name, []) if r in index}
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
                        t = self.choose(f"rel:{name}:{s}", name,
                                        f"Which object does {_label(index[s])} {rule.get('relationship_type') or 'relate to'}?",
                                        options, options[0] if options else None)
                        if t:
                            wanted.append((s, t))
                            have.add((s, t))
            if tgt_cov == 'covered':
                for t in targets:
                    if not any(p[1] == t for p in have):
                        options = [s for s in sources if s != t]
                        s = self.choose(f"rel:{name}:{t}:source", name,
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
                    'id': self.ctx.stix_id('relationship', f'rel|{name}|{s}|{t}'),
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
        m = self.matches()
        by_rule_id = m['ids_by_rule_id']
        index = self.index()
        for rule in self.v.embedded_references:
            name = rule.get('name', f"{rule['id']} {rule['property_path']}")
            path, coverage, single = rule['property_path'], rule['coverage'], rule['rule_type'] == 'single'
            if path in ('created_by_ref', 'object_marking_refs'):
                continue
            optional = rule.get('optional', False)
            sources = [index[i] for i in by_rule_id.get(rule['id'], []) if i in index]
            targets: List[str] = []
            for t in rule.get('target_ids', []) or []:
                for i in by_rule_id.get(t, []):
                    if i not in targets:
                        targets.append(i)
            if not sources:
                continue
            if optional and coverage != 'covered' and all(_empty(get_path(o, path)) for o in sources):
                continue  # an optional property that nobody set: leave it out
            if single:
                used = {get_path(o, path) for o in sources}
                for o in sources:
                    if not _empty(get_path(o, path)):
                        continue
                    options = [t for t in targets if t != o['id']]
                    free = [t for t in options if t not in used]
                    default = (free or options or [None])[0]
                    if optional and coverage != 'covered':
                        continue
                    if coverage == 'covered' and optional and not free:
                        continue
                    value = self.choose(f"emb:{name}:{o['id']}", name, f"{path} of {_label(o)}", options, default)
                    if value:
                        _set_path(o, path, value)
                        used.add(value)
                continue
            if coverage == 'full' or (coverage == 'partial' and not optional):
                for o in sources:
                    current = get_path(o, path)
                    current = list(current) if isinstance(current, list) else []
                    add = [t for t in targets if t not in current and t != o['id']]
                    if add or _empty(current):
                        _set_path(o, path, current + add)
                continue
            # covered: every target listed by at least one source
            listed = {t for o in sources for t in (get_path(o, path) or []) if isinstance(get_path(o, path), list)}
            for t in targets:
                if t in listed:
                    continue
                options = [o['id'] for o in sources if o['id'] != t]
                chosen = self.choose(f"emb:{name}:{t}", name, f"Which object lists {_label(index[t])} in {path}?",
                                     options, options[0] if options else None)
                if chosen:
                    o = index[chosen]
                    current = get_path(o, path)
                    current = list(current) if isinstance(current, list) else []
                    _set_path(o, path, current + [t])
                    listed.add(t)

    # -- references STIX requires that no rule filled
    def required_refs(self, fields_by_id: Dict[str, List[Dict[str, Any]]]) -> None:
        index = self.index()
        for stix_id, fields in fields_by_id.items():
            obj = index[stix_id]
            for f in fields:
                if f['kind'] not in ('ref', 'refs') or f.get('source') != 'stix' or not _empty(get_path(obj, f['path'])):
                    continue
                if obj['type'] == 'relationship':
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
                value = self.choose(f"ref:{stix_id}:{f['path']}", f"{obj['type']} {f['path']}",
                                    f"{f['path']} of {_label(obj)}", options,
                                    options if multi else (options[0] if options else None), multi=multi)
                if not _empty(value):
                    _set_path(obj, f['path'], value)


def generate(ctx: Context) -> Dict[str, Any]:
    """Build the objects for every answer and link them. Returns the plan steps (with the answers
    in place), the link questions, the fix operations, and problems with the answers."""
    v = ctx.validator
    steps = plan_steps(ctx)
    problems: List[str] = []
    objects = ctx.objects  # a copy of the uploaded objects; changes are compared to the original
    generated: set = set()
    fields_by_id: Dict[str, List[Dict[str, Any]]] = {}

    # fixes to uploaded objects the person matched to a rule
    for step in steps:
        if step['kind'] == 'fix' and step['value']:
            obj = next(o for o in objects if o.get('id') == step['id'])
            rule = next(r for r in v.object_property_map.get(step['type'], []) if r.get('name') == step['value'])
            fields = fields_for(v, step['type'], rule, ctx.extension_dir)
            ask_paths = {f['path'] for f in step['fields']}
            apply = [f for f in fields if f['path'] in ask_paths or ('fixed' in f and _empty(get_path(obj, f['path'])))]
            _apply_fields(obj, apply, step['values'], ctx, problems, _label(obj))
            fields_by_id[obj['id']] = fields

    # marking
    marking_id = None
    marking_step = next((s for s in steps if s['kind'] == 'marking'), None)
    new_objects: List[Dict[str, Any]] = []
    if marking_step:
        label, marking_id = TLP[marking_step['value']]
        allowed = v.allow_additional or 'marking-definition' in v.object_limits
        if allowed and not any(o.get('id') == marking_id for o in objects):
            new_objects.append(_tlp_object(marking_step['value']))

    # author first, so every other object can point at it
    author_id: Optional[str] = None
    slot_by_key = {s.key: s for s in ctx.slots}
    values_of: Dict[str, Dict[str, Any]] = {}
    for step in steps:
        if step['kind'] != 'slot':
            continue
        slot = slot_by_key[step['key']]
        fields = fields_for(v, slot.obj_type, slot.rule, ctx.extension_dir)
        for i, values in enumerate(step['instances']):
            obj = _new_object(ctx, slot, i, fields, values, problems)
            if slot.role == 'author' and author_id is None:
                author_id = obj['id']
            new_objects.append(obj)
            values_of[obj['id']] = values
            fields_by_id[obj['id']] = fields
        if slot.role == 'author' and author_id is None and slot.existing:
            author_id = slot.existing[0]

    def attribution(obj: Dict[str, Any], values: Optional[Dict[str, Any]] = None) -> None:
        _attribute(ctx, obj, values or {}, author_id, marking_id)

    for obj in new_objects:
        if obj.get('type') != 'marking-definition':
            attribution(obj, values_of.get(obj['id']))
        objects.append(obj)
        generated.add(obj['id'])

    linker = Linker(ctx, objects, generated, attribution)
    linker.property_refs(fields_by_id)
    linker.relationships()
    linker.embedded()
    linker.required_refs(fields_by_id)

    operations = _operations(ctx, objects)
    return {'steps': steps, 'links': linker.questions, 'operations': operations, 'problems': problems,
            'objects': objects}


def _tlp_object(name: str) -> Dict[str, Any]:
    label, stix_id = TLP[name]
    return {
        'type': 'marking-definition', 'spec_version': '2.1', 'id': stix_id,
        'created': '2017-01-20T00:00:00.000Z', 'definition_type': 'tlp', 'name': label,
        'definition': {'tlp': name},
    }


def _operations(ctx: Context, objects: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    original = {o.get('id'): o for o in get_objects(ctx.document)} if ctx.document is not None else {}
    ops = []
    for obj in objects:
        before = original.get(obj.get('id'))
        if before is None:
            ops.append({'op': 'add_object', 'object': obj})
        elif before != obj:
            ops.append({'op': 'replace_object', 'id': obj['id'], 'object': obj})
    return ops


def supply_as_stix(ctx: Context, errors: List[Dict[str, Any]]) -> List[int]:
    """Indexes of errors that concern rules the wizard does not ask about (not in question_order)."""
    asked_rules = {(s.obj_type, s.rule_name) for s in ctx.slots}
    asked_types = {s.obj_type for s in ctx.slots}
    out = []
    for i, err in enumerate(errors):
        et, ot, rn = err.get('error_type'), err.get('obj_type'), err.get('rule_name')
        if et == 'no_match' and (ot, rn) not in asked_rules:
            out.append(i)
        elif et == 'missing_type' and ot not in asked_types:
            out.append(i)
    return out


def to_json(value: Any) -> str:
    return json.dumps(value, indent=2, ensure_ascii=False)
