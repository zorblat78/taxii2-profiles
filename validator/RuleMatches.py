"""Which template rules the objects of one document matched."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List


@dataclass
class RuleMatches:
    """The rule matches of one matching run, holding ids only.

    Each run creates its own and fills it in as rules claim objects (steps 4 and 5), so runs never
    share or overwrite each other's matches. validate_stix_document keeps its latest one in
    validator.matches; match_rules returns one.
    """
    # Rules are identified by their unique rule key, "<type> <count>" ("identity 2", "relationship 1";
    # see STIXTemplateValidator.rule_key), never by name: names are for display and can repeat.

    # STIX id -> keys of the rules it matched, in rule order. An object matches at most one id_map
    # rule (first match wins); a relationship can match several when a rule sets allow_passthrough.
    # Objects that matched nothing are absent.
    rules_of_object: Dict[str, List[str]] = field(default_factory=dict)
    # rule id (from id_map "ids" or relationship_rules "ids") -> STIX ids carrying it, no repeats
    ids_by_rule_id: Dict[str, List[str]] = field(default_factory=dict)
    # object type -> id_map rule key -> STIX ids it matched (an empty list when it matched none)
    ids_by_rule: Dict[str, Dict[str, List[str]]] = field(default_factory=dict)
    # relationship rule key -> relationship ids it matched (an empty list when it matched none)
    relationships_by_rule: Dict[str, List[str]] = field(default_factory=dict)
    # object type -> STIX ids that matched no id_map rule, for types that have id_map rules
    unmatched: Dict[str, List[str]] = field(default_factory=dict)

    def add_id_rule(self, obj_type: str, rule_key: str, rule: Dict[str, Any], objects: List[Dict[str, Any]]) -> None:
        """Record the objects an id_map rule matched (possibly none)."""
        self._add(self.ids_by_rule.setdefault(obj_type, {}), rule_key, rule, objects)

    def add_relationship_rule(self, rule_key: str, rule: Dict[str, Any], relationships: List[Dict[str, Any]]) -> None:
        """Record the relationships a relationship rule matched (possibly none)."""
        self._add(self.relationships_by_rule, rule_key, rule, relationships)

    def _add(self, ids_by_key: Dict[str, List[str]], rule_key: str, rule: Dict[str, Any],
             objects: List[Dict[str, Any]]) -> None:
        ids = [o.get('id') for o in objects]
        ids_by_key[rule_key] = ids
        unique_ids = list(dict.fromkeys(ids))
        for stix_id in unique_ids:
            self.rules_of_object.setdefault(stix_id, []).append(rule_key)
        if unique_ids:
            for rule_id in rule.get('ids', []):
                carried = self.ids_by_rule_id.setdefault(rule_id, [])
                already = set(carried)
                carried.extend(i for i in unique_ids if i not in already)
