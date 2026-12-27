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

How it fits together: build_guidance() (at the bottom) is the entry point that service.py calls
after a failed check. It makes one Context for the run and hands each error to the builder in
BUILDERS registered for that error's error_type. Each builder reads the error's details (filled
in by validator/STIXTemplateValidator.py), looks up the rule it names, and returns a block made
with _block(). Explanations of individual failed checks, and the fixes for them, come from
explain.py. Rules are always looked up by rule_key, never by rule_name: names are for display, and
two rules can share one.
"""

from __future__ import annotations

import re
import uuid
from typing import Any, Dict, List, Optional

from validator import RuleMatches
from validator.STIXTemplateValidator import get_path, ref_type

from . import explain
from .documents import get_objects, index_by_id, describe, is_single_ref_path
from .fixes import stix_now

# Most alternatives (options, or fixes that each pick a different object) offered for one error,
# so a large submission does not produce an unreadably long list.
MAX_OPTIONS = 8


class Context:
    """Everything the guidance builders share for one validation run."""

    def __init__(self, validator, document: Any, errors: List[Any]):
        """Index the submission and read back what the validator recorded while checking it.

        validator: the STIXTemplateValidator that just ran validate_stix_document(document).
        document:  the submission (a bundle or a list of objects).
        errors:    the ProfileValidationErrors that run returned, in order; errors refer to
                   each other by position in this list (related_errors).
        """
        self.v = validator
        self.document = document
        self.objects = get_objects(document)
        self.by_id = index_by_id(self.objects)
        self.errors = errors
        # recorded by validate_stix_document; None when it stopped before rules were matched
        self.matches = validator.matches or RuleMatches()

    def related(self, e, error_type: str) -> List[Any]:
        """The errors of one type that the validator linked to e (e.related_errors)."""
        return [self.errors[i] for i in e.related_errors
                if 0 <= i < len(self.errors) and self.errors[i].error_type == error_type]

    def label(self, stix_id: str) -> str:
        """A readable name for an object in the submission (e.g. 'identity “ACME”'), or the bare
        id when the object is not in the submission."""
        obj = self.by_id.get(stix_id)
        return describe(obj) if obj else stix_id

    def ids_for_rule_ids(self, rule_ids: Optional[List[str]]) -> Optional[List[str]]:
        """The STIX ids of the submission's objects that matched any of the given rule ids
        (the 'ids' a profile rule declares, which relationship and embedded rules point at),
        without duplicates and in match order.

        Returns None when rule_ids is None, meaning the profile rule did not restrict that
        side, so callers can tell "anything allowed" apart from "nothing matched" ([]).
        """
        if rule_ids is None:
            return None
        out: List[str] = []
        for rid in rule_ids:
            for sid in self.matches.ids_by_rule_id.get(rid, []):
                if sid not in out:
                    out.append(sid)
        return out


def _object_id(e) -> Optional[str]:
    """The object at fault, for error types about one object (None when the error names none)."""
    return e.stix_ids[0] if e.stix_ids else None


def _remove_fix(ctx: Context, stix_id: str, verb: str = "Remove") -> Dict[str, Any]:
    """A fix that deletes one object. fixes.py's remove_object also strips references to it
    from other objects and drops relationships that point at it; the GUI preview shows those."""
    return {'label': f"{verb} {ctx.label(stix_id)}", 'operations': [{'op': 'remove_object', 'id': stix_id}]}


def _new_relationship(source: str, rel_type: str, target: str, extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """A new, valid STIX 2.1 relationship object from source to target, with a fresh id and
    the current time. extra holds additional properties (e.g. ones a relationship rule
    requires) and overrides the defaults."""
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
    """'1 word' or 'n words' (adds an s; good enough for the words used here)."""
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


# ----------------------------------------------------------------------------------------------
# one builder per error type
# ----------------------------------------------------------------------------------------------

def _missing_type(ctx: Context, e) -> Dict[str, Any]:
    """missing_type: the submission has fewer objects of a type than the profile's min_count.

    No fix is offered (a whole new object cannot be made up); instead each of the type's rules
    is listed with how many objects it needs, how many it has, and what a matching object
    looks like, so the user knows what to add.
    """
    required, found = e.details.get('required', 1), e.details.get('found', 0)
    short = required - found
    g = _block(f"The submission needs at least {_plural(required, e.obj_type + ' object')}, "
               f"but it has {found}. Add {short} more.")
    for rule in ctx.v.object_property_map.get(e.obj_type, []):
        wants = explain.describe_id_rule(rule)
        n = rule.get('min_count', 1)
        have = len(ctx.matches.ids_by_rule.get(e.obj_type, {}).get(ctx.v.rule_key(rule), []))
        if n == 0 and not wants:  # an optional catch-all rule says nothing useful here
            continue
        text = f"Rule “{rule.get('name')}” needs {n} (has {have})"
        text += (": " + article(e.obj_type) + " where " + "; ".join(wants)) if wants else ": any " + e.obj_type
        g['lines'].append(text + ".")
    return g


def _forbidden_type(ctx: Context, e) -> Dict[str, Any]:
    """forbidden_type: an object of a type the profile does not list. Offers to remove it."""
    stix_id = _object_id(e)
    allowed = ', '.join(sorted(ctx.v.object_limits)) or 'none'
    g = _block(f"{ctx.label(stix_id)} is a {e.obj_type}, a type this profile does not allow.", objects=[stix_id])
    g['lines'].append(f"The profile only accepts the types it lists (allow_additional is false): {allowed}.")
    g['lines'].append("Removing it also removes relationships that point at it and its id from other objects' reference lists; the preview shows each change.")
    g['fixes'].append(_remove_fix(ctx, stix_id))
    return g


def _extra_matches(ctx: Context, e) -> Dict[str, Any]:
    """extra_matches: more objects (e.stix_ids) than a max_count allows. e.rule_name is the id rule
    they matched, or empty when the limit is the type's own. The fixes offer to remove objects;
    the user picks which.
    """
    max_count, found = e.details.get('max_count'), e.details.get('found')
    ids = [i for i in e.stix_ids if i in ctx.by_id]
    if e.rule_name:
        g = _block(f"{_plural(found, e.obj_type + ' object')} match rule “{e.rule_name}”, but it allows at most {max_count}. "
                   f"Remove {found - max_count}, or change some so they no longer match this rule.", objects=ids)
    else:
        g = _block(f"The submission has {_plural(found, e.obj_type + ' object')}, but the profile allows at most {max_count}. "
                   f"Remove {found - max_count}.", objects=ids)
    g['lines'].append("Choose which to remove:")
    g['fixes'].extend(_remove_fix(ctx, sid) for sid in ids)
    return g


def _rule_candidates(ctx: Context, e, rule: Dict[str, Any]) -> List[Dict[str, Any]]:
    """An option per no_match candidate (details.candidates) that could be changed to match the rule.
    Each candidate already says which rule claimed it and which of this rule's checks it fails.

    Candidates are only the objects no earlier rule claimed: rules are meant to be ordered most
    specific first, so an object an earlier rule claimed belongs there and is not offered.
    candidate['matched_rule'] is the name of the later rule that claims the object (None if no
    rule does). The validator can only fill it in after every rule of the type has
    claimed its objects (see "matched_rule is known only once every rule has claimed its
    objects" in validator/STIXTemplateValidator.py); this function is the reason it exists.
    It is used here twice: to warn that changing an object may leave its current rule short,
    and to rank the options, best first:
      0 - objects also reported as unmatched_object (the type is id_required and no rule
          claimed them), since fixing one clears both errors;
      1 - other objects no rule claimed;
      2 - objects a later rule already counts;
    and within each group, the objects with the fewest failed checks first.
    At most MAX_OPTIONS options are returned.
    """
    options = []
    rule_name = rule.get('name')
    unmatched_ids = {_object_id(u) for u in ctx.related(e, 'unmatched_object')}
    for cand in e.details.get('candidates', []):
        sid = cand.get('id')
        obj = ctx.by_id.get(sid)
        if obj is None:
            continue
        owner = cand.get('matched_rule')
        problems = explain.explain_failures(ctx.v, obj, rule, cand, ctx.objects)
        lines = []
        if owner:
            lines.append(f"It now counts for the later rule “{owner}”. Changing it to match this rule moves it here, "
                         f"which may leave “{owner}” short instead; adding a new object is usually better.")
        elif sid in unmatched_ids:
            lines.append("It matches no rule right now (that is also reported as an unmatched object), so fixing it here clears both errors.")
        lines.extend(p['text'][0].upper() + p['text'][1:] for p in problems)
        fixes = [f for p in problems for f in p['fixes']]
        combined = explain.combined_fix(sid, rule_name, problems)
        if combined:  # "fix everything at once" goes before the one-problem fixes
            fixes.insert(0, combined)
        options.append({'title': ctx.label(sid), 'id': sid, 'lines': lines, 'fixes': fixes,
                        '_rank': (0 if sid in unmatched_ids else 1 if not owner else 2, len(problems))})
    options.sort(key=lambda o: o['_rank'])
    for o in options:
        o.pop('_rank')  # only used for sorting; not part of the block sent to the GUI
    return options[:MAX_OPTIONS]


def _no_match(ctx: Context, e) -> Dict[str, Any]:
    """no_match: an id rule matched fewer objects than its min_count.

    Says what a matching object looks like and offers, as options, the closest existing objects
    of the type that could be changed to match (see _rule_candidates). When every candidate is
    already counted by a later rule, or there is none, it says that adding a new object is the simpler fix.
    """
    rule = ctx.v.rule_by_key.get(e.rule_key, {})
    required, found = e.details.get('required', 1), e.details.get('found', 0)
    wants = explain.describe_id_rule(rule)
    g = _block(f"Rule “{e.rule_name}” needs {_plural(required, e.obj_type)} that "
               f"{'match' if required != 1 else 'matches'} it, but {'none were' if found == 0 else f'only {found} were'} found.")
    if wants:
        g['lines'].append(f"{article(e.obj_type).capitalize()} matches when " + "; ".join(wants) + ".")
    options = _rule_candidates(ctx, e, rule)
    # every candidate shown is owned by a later rule: changing one would just move the shortage
    if options and all(c.get('matched_rule') for c in e.details.get('candidates', []) if c.get('id') in {o['id'] for o in options}):
        g['lines'].append(f"Every {e.obj_type} that could be changed is already counted by a later rule, "
                          f"so the simplest fix is to add another {e.obj_type} for this rule.")
    if options:
        g['lines'].append(f"These {e.obj_type} objects are the closest; each could be changed to match:")
        g['options'] = options
        g['objects'] = [o['id'] for o in options]
    else:
        g['lines'].append(f"No other {e.obj_type} in the submission is free to change (any others already match an earlier rule), "
                          f"so add a new one that meets the rule.")
    return g


def _unmatched_object(ctx: Context, e) -> Dict[str, Any]:
    """unmatched_object: an object matched none of its type's rules, and the type is id_required.

    Offers one option per rule of the type (details.closest_rules, closest first), each with the
    changes that would make the object match it. Rules that are also short of objects (a related
    no_match error) come first, because matching one of them fixes two errors. Removing the
    object is always offered as well.
    """
    stix_id = _object_id(e)
    obj = ctx.by_id.get(stix_id, {})
    g = _block(f"{ctx.label(stix_id)} matches none of the profile's rules for {e.obj_type}, "
               f"and every {e.obj_type} must match one (id_required).", objects=[stix_id])
    short_rules = {n.rule_key for n in ctx.related(e, 'no_match')}
    options = []
    # closest_rules is already ordered by how few checks fail
    for closest in e.details.get('closest_rules', []):
        name = closest.get('rule_name')
        rule = ctx.v.rule_by_key.get(closest.get('rule_key'), {})
        if not rule:
            continue
        problems = explain.explain_failures(ctx.v, obj, rule, closest, ctx.objects)
        lines = [p['text'] for p in problems]
        short = closest.get('rule_key') in short_rules
        if short:
            lines.insert(0, "This rule is short of objects (reported as “no match”), so matching it fixes both errors.")
        fixes = [f for p in problems for f in p['fixes']]
        combined = explain.combined_fix(stix_id, name, problems)
        if combined:
            fixes.insert(0, combined)
        options.append({'title': f"Change it to match “{name}”", 'lines': lines, 'fixes': fixes,
                        '_rank': 0 if short else 1})
    options.sort(key=lambda o: o['_rank'])  # stable: keeps the validator's closest-first order
    for o in options:
        o.pop('_rank')
    g['options'] = options[:MAX_OPTIONS]
    g['lines'].append("Change it so it matches a rule, or remove it.")
    g['fixes'].append(_remove_fix(ctx, stix_id))
    return g


def _extra_relationships(ctx: Context, e) -> Dict[str, Any]:
    """extra_relationships: an object is the source (or target, see details.side) of more
    relationships of a rule than its source_max (or target_max). e.additional_values lists every
    counted relationship. The fixes offer to remove them; the user picks which.
    """
    stix_id = _object_id(e)
    rels = [r for r in e.additional_values if r in ctx.by_id]
    found, limit = e.details.get('found'), e.details.get('max')
    g = _block(f"{ctx.label(stix_id)} is the {e.details.get('side')} of {found} “{e.rule_name}” relationships, "
               f"but at most {limit} {'is' if limit == 1 else 'are'} allowed. Remove {found - limit}.",
               objects=[stix_id] + rels)
    g['lines'].append("Choose which relationship to remove:")
    g['fixes'].extend(_remove_fix(ctx, r) for r in rels)
    return g


def _forbidden_relationship(ctx: Context, e) -> Dict[str, Any]:
    """forbidden_relationship: a relationship the profile does not allow. details.reason says why:
      'source_additional' / 'target_additional' - the relationship fits a rule except that its
                                                   target (or source) is not one the rule allows;
                                                   offers to re-point it at an allowed object;
      'unmatched'                                - it fits no relationship rule and extra
                                                   relationships are not allowed; lists the
                                                   allowed shapes.
    Removing the relationship is offered in every case.
    """
    stix_id = _object_id(e)
    reason = e.details.get('reason')
    rule = ctx.v.rule_by_key.get(e.rule_key, {})

    rel = ctx.by_id.get(stix_id, {})
    g = _block(f"The {ctx.label(stix_id)} is not allowed.", objects=[stix_id])
    if reason in ('source_additional', 'target_additional'):
        side = 'target' if reason == 'target_additional' else 'source'
        other_ids = rule.get('target_ids' if side == 'target' else 'source_ids')
        allowed = ctx.ids_for_rule_ids(other_ids) or []
        g['lines'].append(f"It has the right type and {'source' if side == 'target' else 'target'} for rule “{e.rule_name}”, "
                          f"but its {side} ({rel.get(side + '_ref')}) is not one the rule allows, and {reason} is false.")
        if allowed:
            g['lines'].append(f"Point it at an allowed {side}, or remove it:")
            g['fixes'].extend({'label': f"Change its {side} to {ctx.label(a)}",
                               'operations': [{'op': 'set_property', 'id': stix_id, 'path': side + '_ref', 'value': a}]}
                              for a in allowed[:MAX_OPTIONS])
    elif reason == 'unmatched':
        g['lines'].append("It matches no relationship rule, and the profile does not allow other relationships (allow_additional_relationships is false).")
        for r in ctx.v.relationship_rules:
            src = ', '.join(sorted(ctx.v.types_for_rule_ids(r.get('source_ids')))) or 'anything'
            tgt = ', '.join(sorted(ctx.v.types_for_rule_ids(r.get('target_ids')))) or 'anything'
            g['lines'].append(f"Allowed: “{r.get('name')}”, {src} --{r.get('relationship_type') or 'any type'}--> {tgt}.")
    g['fixes'].append(_remove_fix(ctx, stix_id, "Remove the"))
    return g


def _wanted_objects(ctx: Context, rule_ids: Optional[List[str]]) -> List[str]:
    """A line for each id_map rule that assigns any of the given rule ids, saying what an object
    that matches it looks like. Used when the submission has no such object to link to."""
    lines = []
    for obj_type, rules in ctx.v.object_property_map.items():
        for r in rules:
            if set(r.get('ids', [])) & set(rule_ids or []):
                wants = explain.describe_id_rule(r)
                lines.append(f"Rule “{r.get('name')}” accepts " + (f"{article(obj_type)} where " + "; ".join(wants)
                                                                  if wants else f"any {obj_type}") + ".")
    return lines


def _missing_relationship(ctx: Context, e) -> Dict[str, Any]:
    """missing_relationship: an object (e.stix_ids) lacks relationships a relationship rule requires.

    details.side says whether the object should be the source or the target. With full coverage
    the validator lists the exact partners it must be related to (details.missing); otherwise
    any one relationship to an allowed partner will do. Only objects the rule accepts are ever
    offered; when there is none, it says what to add instead. Fixes add new relationships, prefilled
    with the enum properties the rule requires. Separately, existing relationships from/to the
    object that almost match the rule are offered as options with the changes they need, and a
    relationship that already matches but was claimed by an earlier rule is reported as a
    conflict in the profile itself.
    """
    stix_id = _object_id(e)
    rule = ctx.v.rule_by_key.get(e.rule_key, {})
    side, coverage = e.details.get('side'), e.details.get('coverage')
    missing = e.details.get('missing') or []
    rel_type = rule.get('relationship_type')
    shown_type = rel_type or 'related-to'
    related_line = None
    other_side = 'target' if side == 'source' else 'source'
    other_rule_ids = rule.get(other_side + '_ids')
    allowed_others = ctx.ids_for_rule_ids(other_rule_ids)  # None: the rule accepts any object there

    # Properties the rule requires on its relationships: an enum can be prefilled with its first
    # allowed value; anything else is only described, for the user to fill in.
    extra: Dict[str, Any] = {}
    unfillable = []
    for key, prule in rule.get('property_rules', {}).items():
        if prule.get('rule_type') == 'enum' and prule.get('values'):
            extra[key] = prule['values'][0]
        else:
            unfillable.append(explain.describe_property_rule(key, prule))

    def make(partner: str) -> Dict[str, Any]:
        """An add_object operation for a relationship between the object and partner, with
        the object on the side the rule wants."""
        src, tgt = (stix_id, partner) if side == 'source' else (partner, stix_id)
        return {'op': 'add_object', 'object': _new_relationship(src, shown_type, tgt, extra)}

    if coverage == 'full' and missing:
        head = (f"{ctx.label(stix_id)} is missing {_plural(len(missing), 'relationship')} required by rule "
                f"“{e.rule_name}” (every {side} must be related to every "
                f"{'target' if side == 'source' else 'source'}).")
        g = _block(head, objects=[stix_id] + missing)
        for m in missing:
            g['lines'].append(f"Missing: {ctx.label(m)}.")
        partners = missing
        if len(missing) > 1:
            g['fixes'].append({'label': f"Add all {len(missing)} “{shown_type}” relationships",
                               'operations': [make(m) for m in missing]})
    else:
        g = _block(f"{ctx.label(stix_id)} needs at least one “{shown_type}” relationship as the {side} "
                   f"for rule “{e.rule_name}”, and has none.", objects=[stix_id])
        # possible partners: objects that matched the rule's other side, or, only when that side is
        # unrestricted, every non-relationship object in the submission (but not the object itself)
        partners = allowed_others
        if partners is None:
            partners = [o['id'] for o in ctx.objects if o.get('type') != 'relationship' and o.get('id')]
        partners = [p for p in partners if p != stix_id]
        if partners:
            related_line = "It could be related to:"
        else:
            g['lines'].append(f"No {'other ' if allowed_others else ''}object in the submission can be its {other_side}. "
                              f"Add one, then relate it to this object.")
            g['lines'].extend(_wanted_objects(ctx, other_rule_ids))

    for p in partners[:MAX_OPTIONS]:
        src, tgt = (stix_id, p) if side == 'source' else (p, stix_id)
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
        if rel.get('type') != 'relationship' or rel.get(ref_key) != stix_id:
            continue
        if rel.get('id') in ctx.matches.relationships_by_rule.get(e.rule_key, []):
            continue
        # its other end is an object the rule does not accept: no change to its type or properties
        # would make it count, so it is not offered
        if allowed_others is not None and rel.get(other_side + '_ref') not in allowed_others:
            continue
        # which (earlier) rule, if any, already counts this relationship
        owner_keys = ctx.matches.rules_of_object.get(rel.get('id'))
        owner = ctx.v.rule_by_key.get(owner_keys[0], {}).get('name') if owner_keys else None
        if owner and ctx.v.relationship_matches_rule(rel, rule):
            # It would satisfy this rule, but the earlier rule keeps it. Adding relationships
            # cannot help, so the "add relationship" fixes are withdrawn.
            g['lines'].append(f"The existing {ctx.label(rel['id'])} already meets this rule, but the earlier rule "
                              f"\u201c{owner}\u201d counts it first and does not pass relationships on to later rules "
                              f"(allow_passthrough is false). A new relationship of the same kind would be taken by "
                              f"\u201c{owner}\u201d too, so this cannot be fixed in the submission: the profile's rules "
                              f"conflict. Ask the profile owner whether \u201c{owner}\u201d should set allow_passthrough.")
            g['objects'].append(rel['id'])
            g['fixes'] = [f for f in g['fixes'] if not all(op['op'] == 'add_object' for op in f['operations'])]
            continue
        # otherwise: list what this relationship gets wrong, as an alternative to adding a new one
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
    """unresolved_reference: an object refers (at e.paths) to an id that is not in the submission
    (nor in the object store, when lookups are on).

    Offers to remove the reference. When the reference is source_ref, target_ref or
    sighting_of_ref, the referring object cannot exist without it, so the fix removes that
    whole object instead.
    """
    stix_id = _object_id(e)
    ref, path = e.additional_values[0], e.paths[0]
    g = _block(f"{ctx.label(stix_id)} references {ref} (in {path}), which is not in the submission.",
               objects=[stix_id])
    # a profile that accepts missing objects only refuses one because of its type rules
    if ctx.v.unresolved_object_behavior == 'allowed':
        g['lines'].append(f"Its type, {ref_type(ref)}, is not allowed by the profile's type rules either, so it cannot be left out.")
    g['lines'].append(f"Include the {ref_type(ref)} object {ref} in this submission. If it should not be part of it, remove the reference instead.")
    leaf = path.split('.')[-1]
    holder = ctx.by_id.get(stix_id, {})
    if leaf in ('source_ref', 'target_ref', 'sighting_of_ref'):
        g['fixes'].append(_remove_fix(ctx, stix_id, "Remove the referring object,"))
    # only offer remove_ref when the path really holds this ref (or a list that may contain it)
    elif get_path(holder, path) == ref or isinstance(get_path(holder, path), list):
        g['fixes'].append({'label': f"Remove the reference to {ref} from {path}",
                           'operations': [{'op': 'remove_ref', 'id': stix_id, 'path': path, 'value': ref}]})
    return g


def _object_limit_exceeded(ctx: Context, e) -> Dict[str, Any]:
    """object_limit_exceeded: the check would analyze more objects than the service's
    --max-objects allows. details.stage says when the limit was hit: 'resolution' means while
    looking up referenced objects from the object store; otherwise the submission itself is
    too large. Only advice is given; there are no automatic fixes."""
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


# Matches stix2-validator's message for a value outside an enumeration, e.g.
#   "identity_class: robot is not one of ['individual', 'group', ...]"
# so _invalid_stix can offer one fix per allowed value.
_ENUM_REASON = re.compile(r"^(?P<path>[A-Za-z0-9_.\-]+): (?P<val>.+) is not one of \[(?P<opts>.*)\]$")


def _invalid_stix(ctx: Context, e) -> Dict[str, Any]:
    """invalid_stix: an object fails the STIX 2.1 specification check (details.reason is the
    stix2-validator message).

    For an object in the submission it offers to remove it, marks it 'editable' so the GUI lets
    the user edit its JSON by hand, and, when the message is about an enum value, offers one fix
    per allowed value. For an object looked up from the store (its id is not in the submission) it can only
    advise including a corrected copy.
    """
    stix_id = _object_id(e)
    reason = e.details.get('reason', '')
    if stix_id and stix_id not in ctx.by_id:
        g = _block(f"The referenced object {stix_id}, looked up from outside the submission, is not valid STIX 2.1: {reason}")
        g['lines'].append("Include a corrected copy of it in the submission.")
        return g
    g = _block(f"{ctx.label(stix_id)} is not valid STIX 2.1: {reason}", objects=[stix_id])
    g['lines'].append("STIX problems stop validation before the profile is checked, so fix these first. "
                      "Remove the object, or edit it here and re-check.")
    m = _ENUM_REASON.match(reason)
    if m and stix_id in ctx.by_id:
        options = re.findall(r"'([^']*)'", m.group('opts'))
        for opt in options[:MAX_OPTIONS]:
            g['fixes'].append({'label': f"Set {m.group('path')} to “{opt}”",
                               'operations': [{'op': 'set_property', 'id': stix_id, 'path': m.group('path'), 'value': opt}]})
    if stix_id in ctx.by_id:
        g['editable'] = stix_id
        g['fixes'].append(_remove_fix(ctx, stix_id))
    return g


def _embedded_targets(ctx: Context, rule: Dict[str, Any]) -> List[str]:
    """The STIX ids an embedded-reference rule may point at: objects that matched one of the
    rule's target_ids, without duplicates. Unlike Context.ids_for_rule_ids, a rule with no
    target_ids gives []."""
    out: List[str] = []
    for tid in rule.get('target_ids', []):
        for sid in ctx.matches.ids_by_rule_id.get(tid, []):
            if sid not in out:
                out.append(sid)
    return out


def _rule_paths(rule: Dict[str, Any], e) -> List[str]:
    """The property paths an embedded-reference error is about: the rule's property_paths, or
    e.paths when the rule is unknown."""
    return list(rule.get('property_paths') or e.paths)


def _missing_embedded(ctx: Context, e) -> Dict[str, Any]:
    """missing_embedded: an embedded-reference rule (e.g. a report's object_refs, or a property
    such as created_by_ref) is not met. A rule may name several property_paths; references at
    any of them count, so fixes are offered per path. There are four cases, handled in order:

      1. An object (e.stix_ids) is missing some required references (e.missing_references) and every
         path holds a single reference (ends in _ref): it would have to point at several, which
         is impossible; suggests removing extra targets or changing the profile.
      2. An object is missing some required references; offers to add them to each list path.
      3. An object has no value at any of the paths; offers to set one to the allowed targets.
      4. No e.stix_ids ('covered' coverage): some targets are referenced by no source object;
         offers to add them to a source's list path, point a source's empty single path at
         them, or remove the unreferenced targets.
    """
    stix_id = _object_id(e)
    rule = ctx.v.rule_by_key.get(e.rule_key, {})
    paths = _rule_paths(rule, e)
    list_paths = [p for p in paths if not is_single_ref_path(p)]
    single_paths = [p for p in paths if is_single_ref_path(p)]
    where = paths[0] if len(paths) == 1 else ' or '.join(paths)

    if stix_id and e.missing_references and not list_paths:
        g = _block(f"Rule \u201c{e.rule_name}\u201d requires {ctx.label(stix_id)} to point at every target in {where}, "
                   f"but {where} holds a single reference, so it can only point at "
                   f"{'one' if len(paths) == 1 else _plural(len(paths), 'object')}.",
                   objects=[stix_id] + e.missing_references)
        for m in e.missing_references:
            g['lines'].append(f"Not pointed at: {ctx.label(m)}.")
        g['lines'].append("With more targets than references this rule cannot be met. Keep fewer targets in the submission "
                          "(remove the others), or ask the profile owner whether the rule should use covered coverage.")
        g['fixes'].extend(_remove_fix(ctx, m) for m in e.missing_references[:MAX_OPTIONS] if m in ctx.by_id)
        return g

    if stix_id and e.missing_references:
        g = _block(f"{ctx.label(stix_id)} must reference {_plural(len(e.missing_references), 'more object')} in {where}.",
                   objects=[stix_id] + e.missing_references)
        for m in e.missing_references:
            g['lines'].append(f"Missing: {ctx.label(m)}.")
        for path in list_paths:
            label = f"Add the {_plural(len(e.missing_references), 'missing reference')}"
            g['fixes'].append({'label': label + (f" to {path}" if len(list_paths) > 1 else ''),
                               'operations': [{'op': 'add_ref', 'id': stix_id, 'path': path, 'value': m}
                                              for m in e.missing_references]})
        return g

    targets = _embedded_targets(ctx, rule)
    if stix_id:
        g = _block(f"{ctx.label(stix_id)} has no {where}, which rule “{e.rule_name}” requires.", objects=[stix_id])
        if not targets:
            types = ', '.join(sorted(ctx.v.types_for_rule_ids(rule.get('target_ids')))) or 'target'
            g['lines'].append(f"The submission has no object it could point at ({types}). Add one and reference it here, or remove this object.")
            g['fixes'].append(_remove_fix(ctx, stix_id))
            return g
        for path in paths:
            if not is_single_ref_path(path):
                g['lines'].append(f"{path} should list these objects:")
                if rule.get('coverage') == 'full' or len(targets) > 1:
                    g['fixes'].append({'label': f"Set {path} to all {len(targets)} target(s)",
                                       'operations': [{'op': 'set_property', 'id': stix_id, 'path': path, 'value': targets}]})
                if rule.get('coverage') != 'full':
                    g['fixes'].extend({'label': f"Set {path} to [{ctx.label(t)}]",
                                       'operations': [{'op': 'set_property', 'id': stix_id, 'path': path, 'value': [t]}]}
                                      for t in targets[:MAX_OPTIONS])
            else:
                g['lines'].append(f"{path} should point at one of these objects:")
                g['fixes'].extend({'label': f"Point {path} at {ctx.label(t)}",
                                   'operations': [{'op': 'set_property', 'id': stix_id, 'path': path, 'value': t}]}
                                  for t in targets[:MAX_OPTIONS])
        return g

    # covered: some targets are referenced by no source object
    missing = e.missing_references
    sources = [s for s in e.details.get('sources', []) if s in ctx.by_id]
    g = _block(f"{_plural(len(missing), 'object')} must be referenced from {where} of {article(e.obj_type)}, but nothing references "
               f"{'it' if len(missing) == 1 else 'them'}.", objects=missing + sources)
    for m in missing:
        g['lines'].append(f"Not referenced: {ctx.label(m)}.")
    if list_paths and sources:
        g['lines'].append(f"Add {'it' if len(missing) == 1 else 'them'} to one of these objects:")
        for s in sources[:MAX_OPTIONS]:
            for path in list_paths:
                g['fixes'].append({'label': f"Add to {path} of {ctx.label(s)}",
                                   'operations': [{'op': 'add_ref', 'id': s, 'path': path, 'value': m} for m in missing]})
    empty_by_path = {path: [s for s in sources if get_path(ctx.by_id[s], path) is None] for path in single_paths}
    # with a list path to add to, only mention the single paths when one of them is still free
    if single_paths and (not list_paths or any(empty_by_path.values())):
        g['lines'].append(f"Each {e.obj_type} can point at only one object from {' or '.join(single_paths)}, so add "
                          f"{article(e.obj_type)} for each, or point {article(e.obj_type)} that has no value there yet at it.")
        for path in single_paths:
            empty = empty_by_path[path]
            for s in empty[:MAX_OPTIONS]:
                for m in missing[:MAX_OPTIONS]:
                    g['fixes'].append({'label': f"Point {path} of {ctx.label(s)} at {ctx.label(m)}",
                                       'operations': [{'op': 'set_property', 'id': s, 'path': path, 'value': m}]})
    if not sources:
        g['lines'].append(f"There is no {e.obj_type} matching the rule to add {'it' if len(missing) == 1 else 'them'} to.")
    g['lines'].append("If an object does not belong in the submission, remove it instead.")
    g['fixes'].extend(_remove_fix(ctx, m) for m in missing[:MAX_OPTIONS] if m in ctx.by_id)
    return g


def _forbidden_embedded(ctx: Context, e) -> Dict[str, Any]:
    """forbidden_embedded: an embedded reference points where the rule does not allow.

    With e.additional_values, the object references objects the rule does not allow: for a
    single-reference (*_ref) property it offers to re-point the reference at an allowed target, for a list rule to
    remove the disallowed entries. Otherwise the value at e.paths has the wrong shape (e.g. a
    list where one reference is expected) and it offers to replace it with the allowed targets.
    """
    stix_id = _object_id(e)
    rule = ctx.v.rule_by_key.get(e.rule_key, {})
    targets = _embedded_targets(ctx, rule)
    path = e.paths[0]
    single = is_single_ref_path(path)
    if e.additional_values:
        g = _block(f"{ctx.label(stix_id)} references {_plural(len(e.additional_values), 'object')} in {path} "
                   f"that rule “{e.rule_name}” does not allow.", objects=[stix_id] + e.additional_values)
        for a in e.additional_values:
            g['lines'].append(f"Not allowed: {ctx.label(a)}.")
        if single:
            if targets:
                g['lines'].append("Point it at an allowed object instead:")
                g['fixes'].extend({'label': f"Point {path} at {ctx.label(t)}",
                                   'operations': [{'op': 'set_property', 'id': stix_id, 'path': path, 'value': t}]}
                                  for t in targets[:MAX_OPTIONS])
            g['fixes'].append(_remove_fix(ctx, stix_id))
        else:
            if targets:
                g['lines'].append("Allowed targets: " + ", ".join(ctx.label(t) for t in targets[:MAX_OPTIONS]) + ".")
            g['fixes'].append({'label': f"Remove the {_plural(len(e.additional_values), 'disallowed reference')} from {path}",
                               'operations': [{'op': 'remove_ref', 'id': stix_id, 'path': path, 'value': a}
                                              for a in e.additional_values]})
        return g
    g = _block(f"{path} on {ctx.label(stix_id)} has the wrong shape: it must be a string or list of strings.", objects=[stix_id])
    if single and targets:
        g['fixes'].extend({'label': f"Set {path} to {ctx.label(t)}",
                           'operations': [{'op': 'set_property', 'id': stix_id, 'path': path, 'value': t}]}
                          for t in targets[:MAX_OPTIONS])
    elif targets:
        g['fixes'].append({'label': f"Set {path} to the {len(targets)} allowed target(s)",
                           'operations': [{'op': 'set_property', 'id': stix_id, 'path': path, 'value': targets}]})
    return g


def _block(headline: str, objects: Optional[List[str]] = None) -> Dict[str, Any]:
    """An empty guidance block (see the module docstring) that the builders then fill in."""
    return {'headline': headline, 'lines': [], 'objects': list(objects or []), 'fixes': [], 'options': []}


# error_type (as set by the validator) -> the function that writes guidance for it.
# Error types not listed here get a block holding only the validator's own message.
BUILDERS = {
    'missing_type': _missing_type,
    'forbidden_type': _forbidden_type,
    'extra_matches': _extra_matches,
    'no_match': _no_match,
    'unmatched_object': _unmatched_object,
    'forbidden_relationship': _forbidden_relationship,
    'extra_relationships': _extra_relationships,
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
        # drop empty and repeated ids, keeping the first occurrence of each
        g['objects'] = [o for i, o in enumerate(g['objects']) if o and o not in g['objects'][:i]]
        out.append(g)
    return out
