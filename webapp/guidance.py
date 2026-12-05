"""Turn validator errors into guidance a submitter can act on.

Every error gets a guidance block:

    {
      "headline": one sentence saying what is wrong,
      "lines":    further explanation, in order,
      "objects":  STIX ids the error is about (the GUI links and highlights them),
      "fixes":    [{"label", "operations"}]  ready-made changes (see fixes.py),
      "options":  [{"title", "lines", "fixes"}]  alternative ways to fix it, e.g. one per
                  candidate object,
      "editable": STIX id the user may edit by hand (invalid_stix only)
    }

Fixes are only suggestions: the GUI previews each one, re-validates the result and lets the user
accept or discard it.
"""

from __future__ import annotations

import re
import uuid
from typing import Any, Dict, List, Optional

from . import explain, introspect
from .documents import get_objects, index_by_id, ref_type, get_path, describe
from .fixes import stix_now

MAX_OPTIONS = 8


class Context:
    """Everything the guidance builders share for one validation run."""

    def __init__(self, validator, document: Any, errors: List[Any]):
        self.v = validator
        self.document = document
        self.objects = get_objects(document)
        self.by_id = index_by_id(self.objects)
        self.errors = errors
        self.matches = introspect.stored_matches(validator)  # recorded by validate_stix_document
        self.rules = introspect.rule_index(validator)  # errors name rules; look them up here

    def related(self, e, error_type: str) -> List[Any]:
        """The errors of one type that the validator linked to e (details.related_errors)."""
        return [self.errors[i] for i in e.details.get('related_errors', [])
                if 0 <= i < len(self.errors) and self.errors[i].error_type == error_type]

    def label(self, stix_id: str) -> str:
        obj = self.by_id.get(stix_id)
        return describe(obj) if obj else stix_id

    def ids_for_rule_ids(self, rule_ids: Optional[List[str]]) -> Optional[List[str]]:
        if rule_ids is None:
            return None
        out: List[str] = []
        for rid in rule_ids:
            for sid in self.matches.ids_by_rule_id.get(rid, []):
                if sid not in out:
                    out.append(sid)
        return out


def _remove_fix(ctx: Context, stix_id: str, verb: str = "Remove") -> Dict[str, Any]:
    return {'label': f"{verb} {ctx.label(stix_id)}", 'operations': [{'op': 'remove_object', 'id': stix_id}]}


def _new_relationship(source: str, rel_type: str, target: str, extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    now = stix_now()
    rel = {
        'type': 'relationship', 'spec_version': '2.1', 'id': f"relationship--{uuid.uuid4()}",
        'created': now, 'modified': now, 'relationship_type': rel_type,
        'source_ref': source, 'target_ref': target,
    }
    rel.update(extra or {})
    return rel


def article(word: str) -> str:
    """'a' or 'an' before a STIX type or other word."""
    return ('an ' if word[:1].lower() in 'aeiou' else 'a ') + word


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


# ----------------------------------------------------------------------------------------------
# one builder per error type
# ----------------------------------------------------------------------------------------------

def _missing_type(ctx: Context, e) -> Dict[str, Any]:
    required, found = e.details.get('required', 1), e.details.get('found', 0)
    short = required - found
    g = _block(f"The submission needs at least {_plural(required, e.obj_type + ' object')}, "
               f"but it has {found}. Add {short} more.")
    for rule in ctx.v.object_property_map.get(e.obj_type, []):
        wants = explain.describe_id_rule(rule)
        n = rule.get('min_count', 1)
        have = len(ctx.matches.ids_by_rule_name.get(e.obj_type, {}).get(rule.get('name'), []))
        if n == 0 and not wants:
            continue
        text = f"Rule “{rule.get('name')}” needs {n} (has {have})"
        text += (": " + article(e.obj_type) + " where " + "; ".join(wants)) if wants else ": any " + e.obj_type
        g['lines'].append(text + ".")
    return g


def _forbidden_type(ctx: Context, e) -> Dict[str, Any]:
    if e.rule_name == 'allow_additional' and e.stix_id:
        allowed = ', '.join(sorted(ctx.v.object_limits)) or 'none'
        g = _block(f"{ctx.label(e.stix_id)} is a {e.obj_type}, a type this profile does not allow.",
                   objects=[e.stix_id])
        g['lines'].append(f"The profile only accepts the types it lists (allow_additional is false): {allowed}.")
        g['lines'].append("Removing it also removes relationships that point at it and its id from other objects' reference lists; the preview shows each change.")
        g['fixes'].append(_remove_fix(ctx, e.stix_id))
        return g

    max_count, found = e.details.get('max_count'), e.details.get('found')
    if e.rule_name == 'max_count':
        ids = [i for i in e.details.get('objects', []) if i in ctx.by_id]
        g = _block(f"The submission has {_plural(found, e.obj_type + ' object')}, but the profile allows at most {max_count}. "
                   f"Remove {found - max_count}.", objects=ids)
    else:
        ids = [i for i in e.details.get('matched', []) if i in ctx.by_id]
        g = _block(f"{_plural(found, e.obj_type + ' object')} match rule “{e.rule_name}”, but it allows at most {max_count}. "
                   f"Remove {found - max_count}, or change some so they no longer match this rule.", objects=ids)
    g['lines'].append("Choose which to remove:")
    g['fixes'].extend(_remove_fix(ctx, sid) for sid in ids)
    return g


def _rule_candidates(ctx: Context, e, rule: Dict[str, Any]) -> List[Dict[str, Any]]:
    """An option per no_match candidate (details.candidates) that could be changed to match the rule.
    Each candidate already says which rule claimed it and which of this rule's checks it fails."""
    options = []
    rule_name = rule.get('name')
    unmatched_ids = {u.stix_id for u in ctx.related(e, 'unmatched_object')}
    for cand in e.details.get('candidates', []):
        sid = cand.get('id')
        obj = ctx.by_id.get(sid)
        if obj is None:
            continue
        owner = cand.get('matched_rule')
        problems = explain.explain_failures(ctx.v, obj, rule, cand, ctx.objects)
        lines = []
        if owner:
            lines.append(f"It already matches the earlier rule “{owner}”, and an object counts for the first rule it matches only. "
                         f"Changing it may leave “{owner}” short instead; adding a new object is usually better.")
        elif sid in unmatched_ids:
            lines.append("It matches no rule right now (that is also reported as an unmatched object), so fixing it here clears both errors.")
        if not problems and owner:
            lines.append("It already meets this rule's conditions.")
        lines.extend(p['text'][0].upper() + p['text'][1:] for p in problems)
        fixes = [f for p in problems for f in p['fixes']]
        combined = explain.combined_fix(sid, rule_name, problems)
        if combined:
            fixes.insert(0, combined)
        options.append({'title': ctx.label(sid), 'id': sid, 'lines': lines, 'fixes': fixes,
                        '_rank': (0 if sid in unmatched_ids else 1 if not owner else 2, len(problems))})
    options.sort(key=lambda o: o['_rank'])
    for o in options:
        o.pop('_rank')
    return options[:MAX_OPTIONS]


def _no_match(ctx: Context, e) -> Dict[str, Any]:
    rule = ctx.rules.id_rules.get((e.obj_type, e.rule_name)) or {}
    required, found = e.details.get('required', 1), e.details.get('found', 0)
    wants = explain.describe_id_rule(rule)
    g = _block(f"Rule “{e.rule_name}” needs {_plural(required, e.obj_type)} that "
               f"{'match' if required != 1 else 'matches'} it, but {'none were' if found == 0 else f'only {found} were'} found.")
    if wants:
        g['lines'].append(f"{article(e.obj_type).capitalize()} matches when " + "; ".join(wants) + ".")
    options = _rule_candidates(ctx, e, rule)
    if options and all(c.get('matched_rule') for c in e.details.get('candidates', []) if c.get('id') in {o['id'] for o in options}):
        g['lines'].append(f"Every {e.obj_type} in the submission is already counted by an earlier rule, "
                          f"so the simplest fix is to add another {e.obj_type} for this rule.")
    if options:
        g['lines'].append(f"These {e.obj_type} objects are the closest; each could be changed to match:")
        g['options'] = options
        g['objects'] = [o['id'] for o in options]
    else:
        g['lines'].append(f"There is no other {e.obj_type} in the submission to change, so add a new one that meets the rule.")
    return g


def _unmatched_object(ctx: Context, e) -> Dict[str, Any]:
    obj = ctx.by_id.get(e.stix_id, {})
    g = _block(f"{ctx.label(e.stix_id)} matches none of the profile's rules for {e.obj_type}, "
               f"and every {e.obj_type} must match one (id_required).", objects=[e.stix_id])
    short_rules = {n.rule_name for n in ctx.related(e, 'no_match')}
    options = []
    # closest_rules is already ordered by how few checks fail
    for closest in e.details.get('closest_rules', []):
        name = closest.get('rule_name')
        rule = ctx.rules.id_rules.get((e.obj_type, name))
        if rule is None:
            continue
        problems = explain.explain_failures(ctx.v, obj, rule, closest, ctx.objects)
        lines = [p['text'] for p in problems]
        short = name in short_rules
        if short:
            lines.insert(0, "This rule is short of objects (reported as “no match”), so matching it fixes both errors.")
        fixes = [f for p in problems for f in p['fixes']]
        combined = explain.combined_fix(e.stix_id, name, problems)
        if combined:
            fixes.insert(0, combined)
        options.append({'title': f"Change it to match “{name}”", 'lines': lines, 'fixes': fixes,
                        '_rank': 0 if short else 1})
    options.sort(key=lambda o: o['_rank'])  # stable: keeps the validator's closest-first order
    for o in options:
        o.pop('_rank')
    g['options'] = options[:MAX_OPTIONS]
    g['lines'].append("Change it so it matches a rule, or remove it.")
    g['fixes'].append(_remove_fix(ctx, e.stix_id))
    return g


def _forbidden_relationship(ctx: Context, e) -> Dict[str, Any]:
    reason = e.details.get('reason')
    rule = ctx.rules.relationship_rules.get(e.rule_name) or {}

    if reason in ('source_max', 'target_max'):
        rels = [r for r in e.details.get('relationships', []) if r in ctx.by_id]
        found, limit = e.details.get('found'), e.details.get('max')
        role = 'source' if reason == 'source_max' else 'target'
        g = _block(f"{ctx.label(e.stix_id)} is the {role} of {found} “{e.rule_name}” relationships, "
                   f"but at most {limit} {'is' if limit == 1 else 'are'} allowed. Remove {found - limit}.",
                   objects=[e.stix_id] + rels)
        g['lines'].append("Choose which relationship to remove:")
        g['fixes'].extend(_remove_fix(ctx, r) for r in rels)
        return g

    rel = ctx.by_id.get(e.stix_id, {})
    g = _block(f"The {ctx.label(e.stix_id)} is not allowed.", objects=[e.stix_id])
    if reason in ('source_additional', 'target_additional'):
        side = 'target' if reason == 'target_additional' else 'source'
        other_ids = rule.get('target_ids' if side == 'target' else 'source_ids')
        allowed = ctx.ids_for_rule_ids(other_ids) or []
        g['lines'].append(f"It has the right type and {'source' if side == 'target' else 'target'} for rule “{e.rule_name}”, "
                          f"but its {side} ({rel.get(side + '_ref')}) is not one the rule allows, and {reason} is false.")
        if allowed:
            g['lines'].append(f"Point it at an allowed {side}, or remove it:")
            g['fixes'].extend({'label': f"Change its {side} to {ctx.label(a)}",
                               'operations': [{'op': 'set_property', 'id': e.stix_id, 'path': side + '_ref', 'value': a}]}
                              for a in allowed[:MAX_OPTIONS])
    elif reason == 'unmatched':
        g['lines'].append("It matches no relationship rule, and the profile does not allow other relationships (allow_additional_relationships is false).")
        for r in ctx.v.relationship_rules:
            src = ', '.join(sorted(introspect.types_for_rule_ids(ctx.v, r.get('source_ids')))) or 'anything'
            tgt = ', '.join(sorted(introspect.types_for_rule_ids(ctx.v, r.get('target_ids')))) or 'anything'
            g['lines'].append(f"Allowed: “{r.get('name')}”, {src} --{r.get('relationship_type') or 'any type'}--> {tgt}.")
    g['fixes'].append(_remove_fix(ctx, e.stix_id, "Remove the"))
    return g


def _missing_relationship(ctx: Context, e) -> Dict[str, Any]:
    rule = ctx.rules.relationship_rules.get(e.rule_name) or {}
    side, coverage = e.details.get('side'), e.details.get('coverage')
    missing = e.details.get('missing') or []
    rel_type = rule.get('relationship_type')
    shown_type = rel_type or 'related-to'
    related_line = None
    other_rule_ids = rule.get('target_ids' if side == 'source' else 'source_ids')

    extra: Dict[str, Any] = {}
    unfillable = []
    for key, prule in rule.get('property_rules', {}).items():
        if prule.get('rule_type') == 'enum' and prule.get('values'):
            extra[key] = prule['values'][0]
        else:
            unfillable.append(explain.describe_property_rule(key, prule))

    def make(partner: str) -> Dict[str, Any]:
        src, tgt = (e.stix_id, partner) if side == 'source' else (partner, e.stix_id)
        return {'op': 'add_object', 'object': _new_relationship(src, shown_type, tgt, extra)}

    if coverage == 'full' and missing:
        head = (f"{ctx.label(e.stix_id)} is missing {_plural(len(missing), 'relationship')} required by rule "
                f"“{e.rule_name}” (every {side} must be related to every "
                f"{'target' if side == 'source' else 'source'}).")
        g = _block(head, objects=[e.stix_id] + missing)
        for m in missing:
            g['lines'].append(f"Missing: {ctx.label(m)}.")
        partners = missing
        if len(missing) > 1:
            g['fixes'].append({'label': f"Add all {len(missing)} “{shown_type}” relationships",
                               'operations': [make(m) for m in missing]})
    else:
        g = _block(f"{ctx.label(e.stix_id)} needs at least one “{shown_type}” relationship as the {side} "
                   f"for rule “{e.rule_name}”, and has none.", objects=[e.stix_id])
        partners = [p for p in (ctx.ids_for_rule_ids(other_rule_ids) or
                                [o['id'] for o in ctx.objects if o.get('type') != 'relationship' and o.get('id')])
                    if p != e.stix_id]
        if partners:
            related_line = "It could be related to:"

    for p in partners[:MAX_OPTIONS]:
        src, tgt = (e.stix_id, p) if side == 'source' else (p, e.stix_id)
        g['fixes'].append({'label': f"Add relationship {ctx.label(src)} --{shown_type}--> {ctx.label(tgt)}",
                           'operations': [make(p)]})
    if not rel_type:
        g['lines'].append("The rule accepts any relationship type; the suggested relationships use “related-to”.")
    if extra:
        g['lines'].append("New relationships get " + ", ".join(f"{k} = {v!r}" for k, v in extra.items()) + ", which the rule requires.")
    if unfillable:
        g['lines'].append("The rule also requires " + "; ".join(unfillable) + ". Fill that in on any relationship you add.")

    # an existing relationship that nearly matches is usually the real problem
    ref_key = 'source_ref' if side == 'source' else 'target_ref'
    for rel in ctx.objects:
        if rel.get('type') != 'relationship' or rel.get(ref_key) != e.stix_id:
            continue
        if rel.get('id') in ctx.matches.relationships_by_rule.get(e.rule_name, []):
            continue
        owner = next((name for name, ids in ctx.matches.relationships_by_rule.items() if rel.get('id') in ids), None)
        if owner and introspect.relationship_matches_rule(ctx.v, rel, rule):
            g['lines'].append(f"The existing {ctx.label(rel['id'])} already meets this rule, but the earlier rule "
                              f"\u201c{owner}\u201d counts it first and does not pass relationships on to later rules "
                              f"(allow_passthrough is false). A new relationship of the same kind would be taken by "
                              f"\u201c{owner}\u201d too, so this cannot be fixed in the submission: the profile's rules "
                              f"conflict. Ask the profile owner whether \u201c{owner}\u201d should set allow_passthrough.")
            g['objects'].append(rel['id'])
            g['fixes'] = [f for f in g['fixes'] if not all(op['op'] == 'add_object' for op in f['operations'])]
            continue
        problems = []
        if rel_type and rel.get('relationship_type') != rel_type:
            problems.append({'text': f"its relationship_type is “{rel.get('relationship_type')}”, not “{rel_type}”.",
                             'fixes': [{'label': f"Change its relationship_type to “{rel_type}”",
                                        'operations': [{'op': 'set_property', 'id': rel['id'], 'path': 'relationship_type', 'value': rel_type}]}]})
        for key, prule in rule.get('property_rules', {}).items():
            p = explain.explain_property(ctx.v, rel, key, prule, ctx.objects)
            if p:
                problems.append(p)
        if problems:
            fixes = [f for p in problems for f in p['fixes']]
            combined = explain.combined_fix(rel['id'], e.rule_name, problems)
            if combined:
                fixes.insert(0, combined)
            g.setdefault('options', []).append({
                'title': f"Or fix the existing {ctx.label(rel['id'])}", 'id': rel['id'],
                'lines': [p['text'] for p in problems], 'fixes': fixes})
            g['objects'].append(rel['id'])
    if related_line and g['fixes']:
        g['lines'].append(related_line)
    return g


def _unresolved_reference(ctx: Context, e) -> Dict[str, Any]:
    ref = e.details.get('unresolved_ref')
    g = _block(f"{ctx.label(e.stix_id)} references {ref} (in {e.path}), which is not in the submission.",
               objects=[e.stix_id])
    if e.details.get('reason') == 'unresolved_type':
        g['lines'].append(f"Its type, {ref_type(ref)}, is not allowed by the profile's type rules either, so it cannot be left out.")
    g['lines'].append(f"Include the {ref_type(ref)} object {ref} in this submission. If it should not be part of it, remove the reference instead.")
    leaf = (e.path or '').split('.')[-1]
    holder = ctx.by_id.get(e.stix_id, {})
    if leaf in ('source_ref', 'target_ref', 'sighting_of_ref'):
        g['fixes'].append(_remove_fix(ctx, e.stix_id, "Remove the referring object,"))
    elif e.path and (get_path(holder, e.path) == ref or isinstance(get_path(holder, e.path), list)):
        g['fixes'].append({'label': f"Remove the reference to {ref} from {e.path}",
                           'operations': [{'op': 'remove_ref', 'id': e.stix_id, 'path': e.path, 'value': ref}]})
    return g


def _object_limit_exceeded(ctx: Context, e) -> Dict[str, Any]:
    limit = e.details.get('max_objects')
    if e.details.get('stage') == 'resolution':
        requested = e.details.get('requested', 0)
        g = _block(f"Checking this submission would mean looking up {requested} referenced objects that are not in it, "
                   f"which would pass this service's limit of {limit} objects.")
        by_type = e.details.get('pending_by_type', {})
        if by_type:
            g['lines'].append("Objects that would be looked up: " + ", ".join(f"{n} {t}" for t, n in by_type.items()) + ".")
        g['lines'].append("Reduce the number of references to objects outside the submission, or split it into smaller submissions.")
        g['objects'] = [r for r in e.details.get('pending_refs', []) if r in ctx.by_id]
        return g
    found = e.details.get('found')
    g = _block(f"The submission holds {found} objects; this service checks at most {limit}. "
               f"Split it into smaller submissions or remove at least {found - limit} objects.")
    g['lines'].append("Large lists of references (object_refs and similar) are a common cause: only include objects the submission needs.")
    return g


_ENUM_REASON = re.compile(r"^(?P<path>[A-Za-z0-9_.\-]+): (?P<val>.+) is not one of \[(?P<opts>.*)\]$")


def _invalid_stix(ctx: Context, e) -> Dict[str, Any]:
    reason = e.details.get('reason', '')
    stage = e.details.get('stage')
    if stage == 'resolution':
        g = _block(f"The referenced object {e.stix_id}, looked up from outside the submission, is not valid STIX 2.1: {reason}")
        g['lines'].append("Include a corrected copy of it in the submission.")
        return g
    g = _block(f"{ctx.label(e.stix_id)} is not valid STIX 2.1: {reason}", objects=[e.stix_id])
    g['lines'].append("STIX problems stop validation before the profile is checked, so fix these first. "
                      "Remove the object, or edit it here and re-check.")
    m = _ENUM_REASON.match(reason)
    if m and e.stix_id in ctx.by_id:
        options = re.findall(r"'([^']*)'", m.group('opts'))
        for opt in options[:MAX_OPTIONS]:
            g['fixes'].append({'label': f"Set {m.group('path')} to “{opt}”",
                               'operations': [{'op': 'set_property', 'id': e.stix_id, 'path': m.group('path'), 'value': opt}]})
    if e.stix_id in ctx.by_id:
        g['editable'] = e.stix_id
        g['fixes'].append(_remove_fix(ctx, e.stix_id))
    return g


def _embedded_targets(ctx: Context, rule: Dict[str, Any]) -> List[str]:
    out: List[str] = []
    for tid in rule.get('target_ids', []):
        for sid in ctx.matches.ids_by_rule_id.get(tid, []):
            if sid not in out:
                out.append(sid)
    return out


def _missing_embedded(ctx: Context, e) -> Dict[str, Any]:
    rule = ctx.rules.embedded_rules.get(e.rule_name) or {}
    is_list = rule.get('rule_type', 'list') == 'list'
    path = e.path

    if e.stix_id and e.missing_values and rule.get('rule_type') == 'single':
        g = _block(f"Rule \u201c{e.rule_name}\u201d requires {ctx.label(e.stix_id)} to point at every target in {path}, "
                   f"but {path} holds a single reference, so it can only point at one.",
                   objects=[e.stix_id] + e.missing_values)
        for m in e.missing_values:
            g['lines'].append(f"Not pointed at: {ctx.label(m)}.")
        g['lines'].append("With more than one target this rule cannot be met. Keep one target in the submission "
                          "(remove the others), or ask the profile owner whether the rule should use covered coverage.")
        g['fixes'].extend(_remove_fix(ctx, m) for m in e.missing_values[:MAX_OPTIONS] if m in ctx.by_id)
        return g

    if e.stix_id and e.missing_values:
        g = _block(f"{ctx.label(e.stix_id)} must reference {_plural(len(e.missing_values), 'more object')} in {path}.",
                   objects=[e.stix_id] + e.missing_values)
        for m in e.missing_values:
            g['lines'].append(f"Missing: {ctx.label(m)}.")
        g['fixes'].append({'label': f"Add the {_plural(len(e.missing_values), 'missing reference')} to {path}",
                           'operations': [{'op': 'add_ref', 'id': e.stix_id, 'path': path, 'value': m} for m in e.missing_values]})
        return g

    targets = _embedded_targets(ctx, rule)
    if e.stix_id:
        g = _block(f"{ctx.label(e.stix_id)} has no {path}, which rule “{e.rule_name}” requires.", objects=[e.stix_id])
        if not targets:
            types = ', '.join(sorted(introspect.types_for_rule_ids(ctx.v, rule.get('target_ids')))) or 'target'
            g['lines'].append(f"The submission has no object it could point at ({types}). Add one and reference it here, or remove this object.")
            g['fixes'].append(_remove_fix(ctx, e.stix_id))
            return g
        g['lines'].append(f"It should {'list' if is_list else 'point at'} " +
                          ('these objects:' if is_list else 'one of these objects:'))
        if is_list:
            if rule.get('coverage') == 'full' or len(targets) > 1:
                g['fixes'].append({'label': f"Set {path} to all {len(targets)} target(s)",
                                   'operations': [{'op': 'set_property', 'id': e.stix_id, 'path': path, 'value': targets}]})
            if rule.get('coverage') != 'full':
                g['fixes'].extend({'label': f"Set {path} to [{ctx.label(t)}]",
                                   'operations': [{'op': 'set_property', 'id': e.stix_id, 'path': path, 'value': [t]}]}
                                  for t in targets[:MAX_OPTIONS])
        else:
            g['fixes'].extend({'label': f"Point {path} at {ctx.label(t)}",
                               'operations': [{'op': 'set_property', 'id': e.stix_id, 'path': path, 'value': t}]}
                              for t in targets[:MAX_OPTIONS])
        return g

    # covered: some targets are referenced by no source object
    missing = e.missing_values
    sources = [s for s in e.details.get('sources', []) if s in ctx.by_id]
    g = _block(f"{_plural(len(missing), 'object')} must be referenced from {path} of {article(e.obj_type)}, but nothing references "
               f"{'it' if len(missing) == 1 else 'them'}.", objects=missing + sources)
    for m in missing:
        g['lines'].append(f"Not referenced: {ctx.label(m)}.")
    if is_list and sources:
        g['lines'].append(f"Add {'it' if len(missing) == 1 else 'them'} to one of these objects:")
        for s in sources[:MAX_OPTIONS]:
            g['fixes'].append({'label': f"Add to {path} of {ctx.label(s)}",
                               'operations': [{'op': 'add_ref', 'id': s, 'path': path, 'value': m} for m in missing]})
    elif not is_list:
        g['lines'].append(f"Each {e.obj_type} can point at only one object, so add {article(e.obj_type)} for each, "
                          f"or point {article(e.obj_type)} that has no {path} yet at it.")
        empty = [s for s in sources if get_path(ctx.by_id[s], path) is None]
        for s in empty[:MAX_OPTIONS]:
            for m in missing[:MAX_OPTIONS]:
                g['fixes'].append({'label': f"Point {path} of {ctx.label(s)} at {ctx.label(m)}",
                                   'operations': [{'op': 'set_property', 'id': s, 'path': path, 'value': m}]})
    else:
        g['lines'].append(f"There is no {e.obj_type} matching the rule to add {'it' if len(missing) == 1 else 'them'} to.")
    g['lines'].append("If an object does not belong in the submission, remove it instead.")
    g['fixes'].extend(_remove_fix(ctx, m) for m in missing[:MAX_OPTIONS] if m in ctx.by_id)
    return g


def _forbidden_embedded(ctx: Context, e) -> Dict[str, Any]:
    rule = ctx.rules.embedded_rules.get(e.rule_name) or {}
    targets = _embedded_targets(ctx, rule)
    if e.additional_values:
        g = _block(f"{ctx.label(e.stix_id)} references {_plural(len(e.additional_values), 'object')} in {e.path} "
                   f"that rule “{e.rule_name}” does not allow.", objects=[e.stix_id] + e.additional_values)
        for a in e.additional_values:
            g['lines'].append(f"Not allowed: {ctx.label(a)}.")
        if rule.get('rule_type') == 'single':
            if targets:
                g['lines'].append("Point it at an allowed object instead:")
                g['fixes'].extend({'label': f"Point {e.path} at {ctx.label(t)}",
                                   'operations': [{'op': 'set_property', 'id': e.stix_id, 'path': e.path, 'value': t}]}
                                  for t in targets[:MAX_OPTIONS])
            g['fixes'].append(_remove_fix(ctx, e.stix_id))
        else:
            if targets:
                g['lines'].append("Allowed targets: " + ", ".join(ctx.label(t) for t in targets[:MAX_OPTIONS]) + ".")
            g['fixes'].append({'label': f"Remove the {_plural(len(e.additional_values), 'disallowed reference')} from {e.path}",
                               'operations': [{'op': 'remove_ref', 'id': e.stix_id, 'path': e.path, 'value': a}
                                              for a in e.additional_values]})
        return g
    reason = e.details.get('reason', 'invalid value')
    g = _block(f"{e.path} on {ctx.label(e.stix_id)} has the wrong shape: {reason}.", objects=[e.stix_id])
    if rule.get('rule_type') == 'single' and targets:
        g['fixes'].extend({'label': f"Set {e.path} to {ctx.label(t)}",
                           'operations': [{'op': 'set_property', 'id': e.stix_id, 'path': e.path, 'value': t}]}
                          for t in targets[:MAX_OPTIONS])
    elif targets:
        g['fixes'].append({'label': f"Set {e.path} to the {len(targets)} allowed target(s)",
                           'operations': [{'op': 'set_property', 'id': e.stix_id, 'path': e.path, 'value': targets}]})
    return g


def _block(headline: str, objects: Optional[List[str]] = None) -> Dict[str, Any]:
    return {'headline': headline, 'lines': [], 'objects': list(objects or []), 'fixes': [], 'options': []}


BUILDERS = {
    'missing_type': _missing_type,
    'forbidden_type': _forbidden_type,
    'no_match': _no_match,
    'unmatched_object': _unmatched_object,
    'forbidden_relationship': _forbidden_relationship,
    'missing_relationship': _missing_relationship,
    'unresolved_reference': _unresolved_reference,
    'object_limit_exceeded': _object_limit_exceeded,
    'invalid_stix': _invalid_stix,
    'missing_embedded': _missing_embedded,
    'forbidden_embedded': _forbidden_embedded,
}


def build_guidance(validator, document: Any, errors: List[Any]) -> List[Dict[str, Any]]:
    """One guidance block per error, in the same order. Call it right after
    validator.validate_stix_document(document), which recorded the rule matches it reuses."""
    ctx = Context(validator, document, errors)
    out = []
    for e in errors:
        builder = BUILDERS.get(e.error_type)
        try:
            g = builder(ctx, e) if builder else _block(e.message)
        except Exception as exc:  # guidance must never hide the error itself
            g = _block(e.message)
            g['lines'].append(f"(No guidance could be worked out for this error: {exc})")
        g['objects'] = [o for i, o in enumerate(g['objects']) if o and o not in g['objects'][:i]]
        out.append(g)
    return out
