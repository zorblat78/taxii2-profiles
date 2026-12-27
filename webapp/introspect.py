"""Thin adapter over the validator's public rule matching helpers.

The guidance needs to know which objects each rule matched and whether one rule holds for one
object. The validator records its rule matches during validation (validator.matches), and
property_rule_holds, relationship_matches_rule and types_for_rule_ids answer the rest with its
own logic, so suggestions cannot drift from what the validator enforces. This module only reshapes the answers and looks rules up by key.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Set

from validator import RuleMatches


def stored_matches(validator) -> RuleMatches:
    """The rule matches of the validator's last validate_stix_document call (validator.matches).
    Empty when validation stopped before rules were matched."""
    return validator.matches or RuleMatches()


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


def rule_for_key(validator, rule_key: Optional[str]) -> Dict[str, Any]:
    """The profile rule an error's rule_key identifies ({} when there is none). Always look rules up
    this way and not by rule_name: names are for display, and two rules can share one."""
    return validator.rule_by_key.get(rule_key) or {}


def embedded_rule_name(rule: Dict[str, Any]) -> str:
    """The name the validator gives an embedded reference rule in its errors: the rule's own name,
    or '<id> <paths>' with its property_paths joined by ', ' (the same fallback as the validator's
    embedded_rule_name)."""
    return rule.get('name') or f"{rule['id']} {', '.join(rule.get('property_paths') or [])}"
