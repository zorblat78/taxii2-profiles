"""Explain why an object does not meet a profile rule, and suggest concrete changes.

Whether a rule holds is always decided by the validator (introspect.property_rule_holds). This
module only words the reason and proposes values that would make the rule hold.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from . import introspect
from .documents import get_path, ref_type

MAX_CANDIDATES = 5


def _q(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def _fix(label: str, operations: List[Dict[str, Any]]) -> Dict[str, Any]:
    return {'label': label, 'operations': operations}


def _set(obj_id: str, path: str, value: Any) -> Dict[str, Any]:
    return {'op': 'set_property', 'id': obj_id, 'path': path, 'value': value}


def _a(word: str) -> str:
    return ('an ' if word[:1].lower() in 'aeiou' else 'a ') + word


def _ids_of_types(doc_objects: List[Dict[str, Any]], types: List[str], exclude: Optional[str] = None) -> List[str]:
    return [o['id'] for o in doc_objects
            if o.get('type') in types and isinstance(o.get('id'), str) and o.get('id') != exclude]


def describe_property_rule(key: str, rule: Dict[str, Any]) -> str:
    """One line saying what a property rule requires."""
    rt = rule.get('rule_type')
    if rt == 'enum':
        return f"`{key}` is one of {', '.join(_q(v) for v in rule.get('values', []))}"
    if rt == 'string_array':
        req = [e['value'] for e in rule.get('elements', []) if e.get('required')]
        allowed = [e['value'] for e in rule.get('elements', [])]
        text = f"`{key}` is a list of strings"
        if req:
            text += f" containing {', '.join(_q(v) for v in req)}"
        if not rule.get('allow_additional', False):
            text += f", using only {', '.join(_q(v) for v in allowed)}"
        return text
    if rt == 'referenced_type':
        types = list(rule.get('values', [])) + ([rule['value']] if 'value' in rule else [])
        return f"`{key}` references {_a(' or '.join(types))}"
    if rt == 'reference_list':
        types = rule.get('values', [])
        n = rule.get('required_matches', 1)
        text = f"`{key}` holds at least {n} reference(s) to {' / '.join(types)}"
        if not rule.get('allow_additional', False):
            text += " and nothing else"
        return text
    if rt == 'object_array':
        parts = []
        for orule in rule.get('object_rules', []):
            inner = '; '.join(describe_property_rule(k, r) for k, r in orule.get('property_rules', {}).items())
            parts.append(f"an entry where {inner}")
        text = f"`{key}` is a list of objects with {' and '.join(parts) or 'any entries'}"
        if not rule.get('allow_additional', False):
            text += " (no other entries)"
        return text
    return f"`{key}` meets a {rt} rule"


def describe_id_rule(rule: Dict[str, Any]) -> List[str]:
    lines = [describe_property_rule(k, r) for k, r in rule.get('property_rules', {}).items()]
    for ext in rule.get('required_extensions', []):
        lines.append(f"the extension `{ext}` is present")
    return lines


def explain_property(validator, obj: Dict[str, Any], key: str, rule: Dict[str, Any],
                     doc_objects: List[Dict[str, Any]], known_failing: bool = False) -> Optional[Dict[str, Any]]:
    """None if the rule holds; otherwise {'text': ..., 'fixes': [...]}. known_failing skips the
    check when the validator already reported this rule as failing."""
    if not known_failing and introspect.property_rule_holds(validator, obj, key, rule):
        return None
    obj_id = obj.get('id')
    rt = rule.get('rule_type')
    value = obj.get(key) if key in obj else get_path(obj, key)
    missing = key not in obj and value is None
    fixes: List[Dict[str, Any]] = []

    if rt == 'enum':
        values = rule.get('values', [])
        text = (f"`{key}` is missing" if missing else f"`{key}` is {_q(value)}") + \
               f"; it must be one of {', '.join(_q(v) for v in values)}."
        fixes = [_fix(f"Set {key} to {_q(v)}", [_set(obj_id, key, v)]) for v in values[:MAX_CANDIDATES]]
        return {'text': text, 'fixes': fixes}

    if rt == 'string_array':
        elements = rule.get('elements', [])
        required = [e['value'] for e in elements if e.get('required')]
        known = [e['value'] for e in elements]
        if missing or not isinstance(value, list):
            text = f"`{key}` is {'missing' if missing else 'not a list'}; it must be a list of strings"
            text += f" containing {', '.join(_q(v) for v in required)}." if required else "."
            new_value = required or known[:1]
            if new_value:
                fixes = [_fix(f"Set {key} to {_q(new_value)}", [_set(obj_id, key, new_value)])]
            return {'text': text, 'fixes': fixes}
        problems = []
        absent = [v for v in required if v not in value]
        if absent:
            problems.append(f"it lacks the required value(s) {', '.join(_q(v) for v in absent)}")
        non_str = [v for v in value if not isinstance(v, str)]
        if non_str:
            problems.append(f"it holds non-string value(s) {', '.join(_q(v) for v in non_str)}")
        extra = [v for v in value if isinstance(v, str) and v not in known] if not rule.get('allow_additional', False) else []
        if extra:
            problems.append(f"{', '.join(_q(v) for v in extra)} {'is' if len(extra) == 1 else 'are'} not allowed "
                            f"(allowed: {', '.join(_q(v) for v in known)})")
        new_value = [v for v in value if isinstance(v, str) and v not in extra] + absent
        text = f"`{key}` is {_q(value)}: " + '; '.join(problems or ['it does not meet the rule']) + '.'
        if new_value != value:
            fixes = [_fix(f"Change {key} to {_q(new_value)}", [_set(obj_id, key, new_value)])]
        return {'text': text, 'fixes': fixes}

    if rt == 'referenced_type':
        types = list(rule.get('values', [])) + ([rule['value']] if 'value' in rule else [])
        if missing:
            text = f"`{key}` is missing; it must reference {_a(' or '.join(types))}."
        else:
            text = f"`{key}` references {_q(value)} ({_a(ref_type(value) or 'non-reference value')}); it must reference {_a(' or '.join(types))}."
        candidates = _ids_of_types(doc_objects, types, exclude=obj_id)
        fixes = [_fix(f"Point {key} at {c}", [_set(obj_id, key, c)]) for c in candidates[:MAX_CANDIDATES]]
        if not candidates:
            text += f" There is no {' or '.join(types)} in the submission to point at; add one first."
        return {'text': text, 'fixes': fixes}

    if rt == 'reference_list':
        types = rule.get('values', [])
        need = rule.get('required_matches', 1)
        if missing or not isinstance(value, list):
            current: List[Any] = []
            text = f"`{key}` is {'missing' if missing else 'not a list'}; it must hold at least {need} reference(s) to {' / '.join(types)}."
        else:
            current = value
            matching = [v for v in value if ref_type(v) in types]
            bad = [v for v in value if ref_type(v) not in types] if not rule.get('allow_additional', False) else []
            problems = []
            if len(matching) < need:
                problems.append(f"only {len(matching)} of the required {need} reference(s) point at {' / '.join(types)}")
            if bad:
                problems.append(f"{', '.join(bad)} {'is' if len(bad) == 1 else 'are'} not {_a(' / '.join(types))} and extra references are not allowed")
            text = f"`{key}`: " + '; '.join(problems or ['does not meet the rule']) + '.'
        kept = [v for v in current if rule.get('allow_additional', False) or ref_type(v) in types]
        have = len([v for v in kept if ref_type(v) in types])
        candidates = [c for c in _ids_of_types(doc_objects, types, exclude=obj_id) if c not in kept]
        to_add = candidates[:max(0, need - have)]
        if have + len(to_add) >= need:
            new_value = kept + to_add
            if new_value != current:
                fixes = [_fix(f"Change {key} to {len(new_value)} reference(s)" +
                              (f", adding {', '.join(to_add)}" if to_add else ", dropping the disallowed ones"),
                              [_set(obj_id, key, new_value)])]
        else:
            text += f" The submission does not hold enough {' / '.join(types)} objects to reference; add more first."
        return {'text': text, 'fixes': fixes}

    if rt == 'object_array':
        object_rules = rule.get('object_rules', [])
        if missing or not isinstance(value, list):
            needs = '; '.join(describe_property_rule(k, r) for o in object_rules for k, r in o.get('property_rules', {}).items())
            return {'text': f"`{key}` is {'missing' if missing else 'not a list'}; it needs an entry where {needs}.", 'fixes': []}

        def element_ok(element, orule):
            return all(introspect.property_rule_holds(validator, element, k, r)
                       for k, r in orule.get('property_rules', {}).items())

        problems = []
        for orule in object_rules:
            if not any(isinstance(e, dict) and element_ok(e, orule) for e in value):
                inner = '; '.join(describe_property_rule(k, r) for k, r in orule.get('property_rules', {}).items())
                problems.append(f"no entry where {inner}")
                # an entry that fails only on enum values can be corrected in place
                for idx, element in enumerate(value):
                    if not isinstance(element, dict):
                        continue
                    sub_fixes = []
                    for k, r in orule.get('property_rules', {}).items():
                        if r.get('rule_type') == 'enum' and not introspect.property_rule_holds(validator, element, k, r) and k in element:
                            sub_fixes.append((k, r.get('values', [None])[0]))
                    if sub_fixes and len(sub_fixes) == len([1 for k, r in orule.get('property_rules', {}).items()
                                                            if not introspect.property_rule_holds(validator, element, k, r)]):
                        new_list = json.loads(json.dumps(value))
                        for k, v in sub_fixes:
                            new_list[idx][k] = v
                        label = ', '.join(f"{k} {_q(element.get(k))} → {_q(v)}" for k, v in sub_fixes)
                        fixes.append(_fix(f"Change {key}[{idx}]: {label}", [_set(obj_id, key, new_list)]))
        if not rule.get('allow_additional', False):
            stray = [i for i, e in enumerate(value)
                     if not (isinstance(e, dict) and any(element_ok(e, r) for r in object_rules))]
            if stray:
                problems.append(f"entries {', '.join(f'[{i}]' for i in stray)} match no allowed entry shape and extra entries are not allowed")
                new_list = [e for i, e in enumerate(value) if i not in stray]
                if new_list:
                    fixes.append(_fix(f"Remove {key} entries {', '.join(f'[{i}]' for i in stray)}", [_set(obj_id, key, new_list)]))
        text = f"`{key}`: " + '; '.join(problems or ['does not meet the rule']) + '.'
        return {'text': text, 'fixes': fixes}

    return {'text': f"`{key}` does not meet its {rt} rule.", 'fixes': []}


def explain_failures(validator, obj: Dict[str, Any], rule: Dict[str, Any], failures: Dict[str, Any],
                     doc_objects: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Explain the checks the validator reported as failing (missing_extensions and
    failed_properties from a no_match candidate or an unmatched_object closest rule)."""
    problems: List[Dict[str, Any]] = []
    for ext in failures.get('missing_extensions', []):
        problems.append({'text': f"it does not carry the required extension `{ext}`.", 'fixes': []})
    property_rules = rule.get('property_rules', {})
    for key in failures.get('failed_properties', []):
        if key in property_rules:
            problem = explain_property(validator, obj, key, property_rules[key], doc_objects, known_failing=True)
            if problem:
                problems.append(problem)
    return problems


def combined_fix(obj_id: str, rule_name: str, problems: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """One fix applying the first suggestion for every problem, when every problem has one."""
    if len(problems) < 2 or not all(p['fixes'] for p in problems):
        return None
    ops = [op for p in problems for op in p['fixes'][0]['operations']]
    return _fix(f"Apply all changes so {obj_id} matches “{rule_name}”", ops)
