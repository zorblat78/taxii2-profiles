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
    return validator.property_rule_holds(obj, key, rule)


def relationship_matches_rule(validator, relationship: Dict[str, Any], rule: Dict[str, Any]) -> bool:
    return validator.relationship_matches_rule(relationship, rule)


def types_for_rule_ids(validator, rule_ids: Optional[List[str]]) -> Set[str]:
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
    index = RuleIndex()
    for obj_type, rules in validator.object_property_map.items():
        for rule in rules:
            index.id_rules.setdefault((obj_type, rule.get('name', '<unnamed>')), rule)
    for rule in validator.relationship_rules:
        index.relationship_rules.setdefault(rule.get('name', '<unnamed>'), rule)
    for rule in validator.embedded_references:
        index.embedded_rules.setdefault(rule.get('name', f"{rule['id']} {rule['property_path']}"), rule)
    return index
