"""Thin adapter over the validator's public rule matching helpers.

The guidance needs to know which objects each rule matched and whether one rule holds for one
object. The validator records its rule matches during validation (last_matches), and
property_rule_holds, relationship_matches_rule and types_for_rule_ids answer the rest with its
own logic, so suggestions cannot drift from what the validator enforces. This module only reshapes the answers and looks rules up by name.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set


@dataclass
class RuleMatches:
    """Which objects each profile rule matched in the last validation run (read from
    validator.last_matches by stored_matches)."""
    # rule id (from id_map "ids" or relationship_rules "ids") -> STIX ids of objects carrying it
    ids_by_rule_id: Dict[str, List[str]] = field(default_factory=dict)
    # object type -> id_map rule name -> STIX ids the rule matched (first match wins)
    ids_by_rule_name: Dict[str, Dict[str, List[str]]] = field(default_factory=dict)
    # STIX id -> name of the id_map rule that claimed it
    rule_of_object: Dict[str, str] = field(default_factory=dict)
    # relationship rule name -> relationship ids it matched
    relationships_by_rule: Dict[str, List[str]] = field(default_factory=dict)


def stored_matches(validator) -> RuleMatches:
    """The rule matches the validator recorded during its last validate_stix_document call
    (validator.last_matches). Empty when validation stopped before rules were matched; no error
    that needs matches can be reported in that case."""
    result = getattr(validator, 'last_matches', None) or {}
    return RuleMatches(
        ids_by_rule_id=result.get('ids_by_rule_id', {}),
        ids_by_rule_name=result.get('ids_by_rule_name', {}),
        rule_of_object=result.get('rule_of_object', {}),
        relationships_by_rule=result.get('relationships_by_rule', {}),
    )


def property_rule_holds(validator, obj: Dict[str, Any], key: str, rule: Dict[str, Any]) -> bool:
    """True if obj meets one property rule (the rule found under property_rules[key]), judged by
    the validator itself. explain.py uses it to tell which checks an object fails."""
    return validator.property_rule_holds(obj, key, rule)


def relationship_matches_rule(validator, relationship: Dict[str, Any], rule: Dict[str, Any]) -> bool:
    """True if a relationship object has the rule's relationship_type (when the rule sets one) and
    meets its property rules, judged by the validator; the rule's source and target sets are not
    checked. guidance.py uses it to spot a relationship that would meet a rule but was already
    claimed by an earlier one."""
    return validator.relationship_matches_rule(relationship, rule)


def types_for_rule_ids(validator, rule_ids: Optional[List[str]]) -> Set[str]:
    """The STIX object types whose id rules carry any of the given rule ids, e.g. to say which
    types a relationship rule's source_ids allow."""
    return validator.types_for_rule_ids(rule_ids)


@dataclass
class RuleIndex:
    """The profile's rules keyed by the names errors use, built once per validation run."""
    # (object type, id_map rule name) -> rule
    id_rules: Dict[tuple, Dict[str, Any]] = field(default_factory=dict)
    # relationship rule name -> rule
    relationship_rules: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    # embedded reference rule name -> rule
    embedded_rules: Dict[str, Dict[str, Any]] = field(default_factory=dict)


def rule_index(validator) -> RuleIndex:
    """Index the validator's loaded profile rules by the names errors use. Rules without a name
    get the same fallback names the validator gives them ('<unnamed>', or for embedded rules
    '<id> <property_paths>', see embedded_rule_name); if two rules share a name, the first one is kept."""
    index = RuleIndex()
    for obj_type, rules in validator.object_property_map.items():
        for rule in rules:
            index.id_rules.setdefault((obj_type, rule.get('name', '<unnamed>')), rule)
    for rule in validator.relationship_rules:
        index.relationship_rules.setdefault(rule.get('name', '<unnamed>'), rule)
    for rule in validator.embedded_references:
        index.embedded_rules.setdefault(embedded_rule_name(rule), rule)
    return index


def embedded_rule_name(rule: Dict[str, Any]) -> str:
    """The name the validator gives an embedded reference rule in its errors: the rule's own name,
    or '<id> <paths>' with its property_paths joined by ', ' (the same fallback as the validator's
    embedded_rule_name)."""
    return rule.get('name') or f"{rule['id']} {', '.join(rule.get('property_paths') or [])}"
