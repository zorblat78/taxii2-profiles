"""
STIX Template Validator Library

This library provides functionality to validate:
1. Template schema files against the TAXII Template Schema
2. STIX JSON documents (TAXII envelopes, bundles or plain object lists) against a template

Validation runs in stages. See validator/README.md for the full order of operations.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Dict, Any, Set, Tuple, List, Optional, Union
from jsonschema import Draft202012Validator, ValidationError

try:
    from validator.ProfileValidationError import ProfileValidationError
    from validator.ObjectStore import ObjectStore, NullObjectStore, LocalFolderObjectStore, ChainedObjectStore, is_stix_id
    from validator.SpecValidator import SpecValidator
except ImportError:
    from ProfileValidationError import ProfileValidationError
    from ObjectStore import ObjectStore, NullObjectStore, LocalFolderObjectStore, ChainedObjectStore, is_stix_id
    from SpecValidator import SpecValidator

# Key added to placeholder objects created for unresolved references when
# unresolved_object_behavior is "counted". Placeholders have only a type and id.
PLACEHOLDER_KEY = "__unresolved_placeholder__"

UNRESOLVED_BEHAVIORS = ("forbidden", "allowed", "counted")

DEFAULT_MAX_DEPTH = 1


class _ObjectLimitExceeded(Exception):
    """Raised internally when a lookup could push the object count past max_objects."""

    def __init__(self, pending_refs: List[str], pending_by_type: Dict[str, int], analyzed: int, level: int):
        super().__init__(pending_refs)
        self.pending_refs = pending_refs
        self.pending_by_type = pending_by_type
        self.analyzed = analyzed
        self.level = level


def _ref_type(ref: Any) -> str:
    if isinstance(ref, str) and "--" in ref:
        return ref.split("--", 1)[0]
    return ""


def embedded_rule_name(rule: Dict[str, Any]) -> str:
    """The name errors use for an embedded reference rule: its own name, or '<id> <paths>' with
    the property_paths joined by ', ' when it has none."""
    return rule.get("name") or f"{rule['id']} {', '.join(rule.get('property_paths') or [])}"


def _is_placeholder(obj: Dict[str, Any]) -> bool:
    return bool(obj.get(PLACEHOLDER_KEY, False))


class STIXTemplateValidator:
    """Validator for TAXII template schemas and STIX documents."""

    def __init__(self, schema: Any, template: Dict[str, Any], object_store: Optional[ObjectStore] = None,
                 max_depth: int = DEFAULT_MAX_DEPTH, max_objects: Optional[int] = None,
                 local_store_dir: Optional[Union[str, Path]] = None,
                 stix_validation: bool = True, extension_dir: Optional[Union[str, Path]] = None):
        """
        Initialize the validator with the TAXII Template Schema and a template.

        Args:
            schema: Either a path to the schema JSON file or a loaded schema dictionary.
            template: The template dictionary to validate documents against.
            object_store: Store used to resolve references to objects that are not in the
                envelope when the template sets resolve_external to true. Defaults to
                NullObjectStore, which resolves nothing.
            max_depth: How many levels of references to resolve when resolve_external is true.
                1 (the default) resolves only references made by envelope objects; 2 also
                resolves references made by those resolved objects, and so on. 0 resolves nothing.
                Kept small by default to limit resource exhaustion from deep reference chains.
            max_objects: The most objects (envelope plus resolved) that will be analyzed. None
                means no limit. A document over the limit is rejected with an
                object_limit_exceeded error before any rule is checked.
            local_store_dir: Folder of <STIX id>.json files to resolve references from (a local
                cache). When object_store is also given, the folder is checked first and
                object_store is tried for anything the folder does not have.
            stix_validation: Check every object (envelope and resolved) against the STIX 2.1
                specification with stix2-validator before any template rule runs. On by default.
            extension_dir: Folder of extension schemas named <extension-definition id>.json, such
                as extensions/incident-ef7. Objects that use one of these extensions are also
                checked against its schema. Only used when stix_validation is on.

        Raises:
            FileNotFoundError: If schema file does not exist when a path is provided
            json.JSONDecodeError: If schema file is not valid JSON when a path is provided
            TypeError: If schema is not a dict or valid path
            ValidationError: If the template is not valid
            ValueError: If max_depth is not a non-negative integer, max_objects is not None or a
                positive integer, or local_store_dir or extension_dir is not an existing folder
        """
        if isinstance(max_depth, bool) or not isinstance(max_depth, int) or max_depth < 0:
            raise ValueError(f"max_depth must be a non-negative integer, got {max_depth!r}")
        if max_objects is not None and (isinstance(max_objects, bool) or not isinstance(max_objects, int) or max_objects < 1):
            raise ValueError(f"max_objects must be None or a positive integer, got {max_objects!r}")

        if isinstance(schema, (str, Path)):
            schema_path = str(schema)
            if not os.path.exists(schema_path):
                raise FileNotFoundError(f"Schema file not found: {schema_path}")
            with open(schema_path, 'r', encoding='utf-8') as f:
                self.template_schema = json.load(f)
        elif isinstance(schema, dict):
            self.template_schema = schema
        else:
            raise TypeError("schema must be a dict or path to a JSON schema file")

        if local_store_dir is not None:
            local_store = LocalFolderObjectStore(local_store_dir)
            object_store = local_store if object_store is None else ChainedObjectStore(local_store, object_store)
        self.object_store: ObjectStore = object_store if object_store is not None else NullObjectStore()
        self.max_depth = max_depth
        self.max_objects = max_objects
        self.spec_validator: Optional[SpecValidator] = SpecValidator(extension_dir) if stix_validation else None
        self._reset_template_state()
        self._load_template(template)

    # ------------------------------------------------------------------
    # Template loading
    # ------------------------------------------------------------------

    def _reset_template_state(self) -> None:
        self.name: Optional[str] = None
        self.description: Optional[str] = None
        self.resolve_external = False
        self.unresolved_object_behavior: Optional[str] = None
        self.allow_additional = True
        self.allow_additional_relationships = True
        self.object_limits: Dict[str, Any] = {}
        self.object_property_map: Dict[str, List[Dict[str, Any]]] = {}
        self.relationship_rules: List[Dict[str, Any]] = []
        self.embedded_references: List[Dict[str, Any]] = []
        self.types_for_rule_id: Dict[str, Set[str]] = {}
        # rule matches recorded by the last validate_stix_document call (see last_matches)
        self.last_matches: Optional[Dict[str, Any]] = None

    def _schema_errors(self, template: Dict[str, Any]) -> List[str]:
        validator = Draft202012Validator(self.template_schema)
        errors = []
        for error in sorted(validator.iter_errors(template), key=str):
            location = "/".join(str(p) for p in error.absolute_path)
            errors.append(f"{location}: {error.message}" if location else error.message)
        return errors

    def _semantic_errors(self, template: Dict[str, Any]) -> List[str]:
        """Checks that the JSON schema cannot express."""
        errors = []
        for obj_type, limits in template.get('object_limits', {}).items():
            type_min = limits.get('min_count', 0)
            type_max = limits.get('max_count', None)
            if type_max is not None and type_min > type_max:
                errors.append(f"Object type '{obj_type}' has a min_count of {type_min} that is greater than its max_count of {type_max}.")

            required_min = 0
            for id_rule in limits.get('id_map', []):
                rule_name = id_rule.get('name', '<unnamed>')
                rule_min = id_rule.get('min_count', 1)
                rule_max = id_rule.get('max_count', None)
                required_min += rule_min
                if type_max is not None and rule_max is not None and rule_max > type_max:
                    errors.append(f"Object type '{obj_type}' has a max_count of {type_max} but rule '{rule_name}' has a larger max_count of {rule_max}.")
                if rule_max is not None and rule_min > rule_max:
                    errors.append(f"Rule '{rule_name}' for object type '{obj_type}' has a min_count of {rule_min} that is greater than its max_count of {rule_max}.")

            if type_min < required_min:
                errors.append(f"Object type '{obj_type}' has a min_count of {type_min} that is less than the sum of the min_counts for its rules which is {required_min}.")
            if type_max is not None and required_min > type_max:
                errors.append(f"Object type '{obj_type}' has a max_count of {type_max} that is less than the sum of the min_counts for its rules which is {required_min}.")
        errors.extend(self._scale_errors(template))
        return errors

    @staticmethod
    def _scale_errors(template: Dict[str, Any]) -> List[str]:
        """scale_mappings entries must be complete and keep min_value <= default_value <= max_value
        (or have all three null: an answer that leaves the property out), and every scale_name a
        question uses must be defined."""
        errors = []
        scales = template.get('scale_mappings', {}) or {}
        for scale_name, entries in scales.items():
            for n, entry in enumerate(entries, 1):
                label = f"Scale '{scale_name}' entry {n}" + (f" ('{entry['name']}')" if isinstance(entry.get('name'), str) else '')
                missing = [k for k in ('name', 'default_value', 'min_value', 'max_value') if k not in entry]
                if missing:
                    errors.append(f"{label} is missing {', '.join(missing)}.")
                    continue
                low, default, high = entry['min_value'], entry['default_value'], entry['max_value']
                if low is None and default is None and high is None:
                    continue  # an answer such as "Not Specified": the property is left out
                if low is None or default is None or high is None:
                    errors.append(f"{label} must have all of min_value, default_value and max_value null (an answer "
                                  f"that leaves the property out) or none of them; it has {low}, {default} and {high}.")
                    continue
                if not low <= default <= high:
                    errors.append(f"{label} must have min_value <= default_value <= max_value; it has "
                                  f"{low}, {default} and {high}.")
        for n, entry in enumerate(template.get('question_order', []) or [], 1):
            for sub in entry.get('subquestions', []) or []:
                name = sub.get('scale_name')
                if name is not None and name not in scales:
                    errors.append(f"question_order entry {n} ({entry.get('type')} '{entry.get('id')}'): subquestion "
                                  f"'{sub.get('name')}' uses scale '{name}', which scale_mappings does not define.")
        return errors

    def _load_template(self, template: Dict[str, Any]) -> None:
        """
        Validates and loads the template

        Args:
            template: Loaded template schema dictionary
        """

        if not isinstance(template, dict):
            raise TypeError("Template must be a dictionary")

        errors = self._schema_errors(template)
        if not errors:
            errors = self._semantic_errors(template)
        if errors:
            raise ValidationError("Template schema validation failed:\n" + "\n".join(errors))

        self._reset_template_state()
        self.name = template.get('name', None)
        self.description = template.get('description', None)
        self.resolve_external = template.get('resolve_external', False)
        self.unresolved_object_behavior = template.get('unresolved_object_behavior', None)
        self.allow_additional = template.get('allow_additional', True)
        self.allow_additional_relationships = template.get('allow_additional_relationships', True)
        self.object_limits = template.get('object_limits', {})
        self.relationship_rules = template.get('relationship_rules', [])
        self.embedded_references = template.get('embedded_references', [])

        for obj_type, limits in self.object_limits.items():
            if "id_map" in limits:
                self.object_property_map[obj_type] = limits["id_map"]
                for id_rule in limits["id_map"]:
                    for rule_id in id_rule["ids"]:
                        self.types_for_rule_id.setdefault(rule_id, set()).add(obj_type)

    def validate_template_schema(self, template: Any) -> Tuple[bool, List[str]]:
        """
        Validate a template against the TAXII template schema and, if valid, load it.

        Args:
            template: Path to a template JSON file or loaded template dictionary.

        Returns:
            Tuple of (is_valid: bool, errors: List[str])
        """
        if isinstance(template, (str, Path)):
            template_path = str(template)
            if not os.path.exists(template_path):
                raise FileNotFoundError(f"Template file not found: {template_path}")
            with open(template_path, 'r', encoding='utf-8') as f:
                template = json.load(f)

        if not isinstance(template, dict):
            raise TypeError("Template must be a dictionary")

        errors = self._schema_errors(template)
        if not errors:
            errors = self._semantic_errors(template)
        if errors:
            return False, errors

        self._load_template(template)
        return True, []

    # ------------------------------------------------------------------
    # Document validation
    # ------------------------------------------------------------------

    @staticmethod
    def _normalize_objects(stix_objects: Union[List[Dict[str, Any]], Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Accept a TAXII envelope, a STIX bundle, a list of objects or a single object."""
        if isinstance(stix_objects, list):
            return list(stix_objects)
        if isinstance(stix_objects, dict):
            if 'objects' in stix_objects:
                return list(stix_objects.get('objects') or [])
            if stix_objects.get('type') == 'bundle' or 'more' in stix_objects or 'next' in stix_objects:
                return []
            return [stix_objects]
        raise TypeError("STIX input must be a TAXII envelope, a bundle, a list of objects or a single object")

    def validate_stix_document(self, stix_objects: Union[List[Dict[str, Any]], Dict[str, Any]]) -> List[ProfileValidationError]:
        """
        Validate a STIX payload against the loaded template.

        Args:
            stix_objects: Loaded STIX payload (TAXII envelope, bundle dict or list of objects)

        Returns:
            List of ProfileValidationError objects. An empty list means the document is valid.

        The rule matches worked out along the way are kept in self.last_matches (same shape as
        match_rules returns), so tools can use them without matching again. It is None when
        validation stopped before rules were matched (object limits, invalid STIX, type limits).

        Before the errors are returned, one final pass adds two details to every error:
        related_ids (every STIX id the error involves) and related_errors (positions in the returned
        list of the other errors that involve any of the same objects).
        """
        self.last_matches = None
        errors = self._validate(stix_objects)
        self._link_errors(errors)
        return errors

    def _validate(self, stix_objects: Union[List[Dict[str, Any]], Dict[str, Any]]) -> List[ProfileValidationError]:
        """Steps 0 to 6 of validate_stix_document, before errors are linked."""
        envelope_objects = self._normalize_objects(stix_objects)
        errors: List[ProfileValidationError] = []

        # Step 0: refuse oversized envelopes before doing any work
        if self.max_objects is not None and len(envelope_objects) > self.max_objects:
            return [ProfileValidationError(
                error_type='object_limit_exceeded',
                rule_name='max_objects',
                details={'max_objects': self.max_objects, 'found': len(envelope_objects), 'stage': 'envelope'},
            )]

        # Step 0b: STIX 2.1 specification validation of the envelope
        spec_errors = self._spec_errors(envelope_objects, 'envelope')
        if spec_errors:
            return spec_errors

        # Step 1: build the full object set, resolving references that are not in the envelope
        try:
            all_objects, _resolved_ids, unresolved = self._build_object_set(envelope_objects)
        except _ObjectLimitExceeded as exc:
            return [ProfileValidationError(
                error_type='object_limit_exceeded',
                rule_name='max_objects',
                details={'max_objects': self.max_objects, 'stage': 'resolution', 'level': exc.level,
                         'analyzed': exc.analyzed, 'requested': len(exc.pending_refs),
                         'pending_refs': exc.pending_refs, 'pending_by_type': exc.pending_by_type},
            )]

        # Step 1b: resolved objects come from outside the document, so check them too
        spec_errors = self._spec_errors([o for o in all_objects if o.get('id') in _resolved_ids], 'resolution')
        if spec_errors:
            return spec_errors

        # Step 2: apply unresolved_object_behavior (may add placeholders or errors)
        allowed_unresolved = self._handle_unresolved(all_objects, unresolved, errors)

        # Step 3: sort by type and check type limits
        objects_by_type = self._load_objects_by_type(all_objects, errors)
        relationships = objects_by_type.pop("relationship", [])
        if errors:
            return errors

        # Step 4: id_map rules and id_required
        objects_by_id: Dict[str, List[Dict[str, Any]]] = {}
        matched_by_type: Dict[str, Dict[str, List[Dict[str, Any]]]] = {}
        for obj_type in self.object_limits.keys():
            matched_by_type[obj_type] = {}
            self._load_objects_by_id(objects_by_id, obj_type, objects_by_type.get(obj_type, []), errors,
                                     matched_by_type[obj_type])

        # Step 5: relationship rules (adds relationship ids to objects_by_id)
        present_ids = set()
        for obj_type, objs in objects_by_type.items():
            present_ids.update(o.get('id') for o in objs if o.get('id'))
        rel_matches: Dict[str, List[Dict[str, Any]]] = {}
        errors.extend(self._validate_relationships(objects_by_id, relationships, present_ids, allowed_unresolved,
                                                   rel_matches))
        self.last_matches = self._summarize_matches(objects_by_type, objects_by_id, matched_by_type, rel_matches)

        # Step 6: embedded references
        if not errors:
            errors.extend(self._validate_embedded_references(objects_by_id))

        return errors

    # ------------------------------------------------------------------
    # Final pass: link errors through the objects they involve
    # ------------------------------------------------------------------

    _ID_LIST_DETAILS = ('objects', 'matched', 'relationships', 'sources', 'missing')

    @classmethod
    def _error_ids(cls, error: ProfileValidationError) -> List[str]:
        """Every STIX id an error involves, in a stable order without repeats."""
        ids: List[str] = []

        def add(value: Any) -> None:
            if isinstance(value, str) and value and value not in ids:
                ids.append(value)

        add(error.stix_id)
        for v in error.missing_values + error.additional_values:
            add(v)
        details = error.details
        add(details.get('unresolved_ref'))
        for key in cls._ID_LIST_DETAILS:
            for v in details.get(key) or []:
                add(v)
        for c in details.get('candidates') or []:
            add(c.get('id') if isinstance(c, dict) else c)
        return ids

    def _link_errors(self, errors: List[ProfileValidationError]) -> None:
        """Add details.related_ids and details.related_errors to every error (see
        validate_stix_document)."""
        ids_per_error = [self._error_ids(e) for e in errors]
        errors_by_id: Dict[str, List[int]] = {}
        for index, ids in enumerate(ids_per_error):
            for sid in ids:
                errors_by_id.setdefault(sid, []).append(index)
        for index, (error, ids) in enumerate(zip(errors, ids_per_error)):
            related = sorted({other for sid in ids for other in errors_by_id[sid] if other != index})
            error.details['related_ids'] = ids
            error.details['related_errors'] = related

    # ------------------------------------------------------------------
    # Rule matching (public helpers for tools built on the validator)
    # ------------------------------------------------------------------

    def match_rules(self, stix_objects: Union[List[Dict[str, Any]], Dict[str, Any]]) -> Dict[str, Any]:
        """
        Report which template rules the objects in a document match, worked out exactly as
        validate_stix_document does in steps 4 and 5 (id_map rules, first match wins, then
        relationship rules). Nothing is validated or rejected, and only the objects in the document
        are used: references are not resolved from the object store.

        After validate_stix_document, use self.last_matches instead: it holds the same answer for the
        validated objects (including any resolved from the store) without a second matching run.

        Args:
            stix_objects: A TAXII envelope, bundle, list of objects or single object.

        Returns:
            A dictionary with:
              ids_by_rule_id: {rule id: [STIX ids]} for id_map and relationship rule ids
              ids_by_rule_name: {object type: {id_map rule name: [STIX ids]}}
              rule_of_object: {STIX id: name of the id_map rule that matched it}
              relationships_by_rule: {relationship rule name: [relationship ids]}
              unmatched: {object type: [STIX ids of objects that matched no id_map rule]}
        """
        objects = [o for o in self._normalize_objects(stix_objects) if isinstance(o, dict)]
        by_type: Dict[str, List[Dict[str, Any]]] = {}
        for obj in objects:
            by_type.setdefault(obj.get('type'), []).append(obj)
        relationships = by_type.pop('relationship', [])

        objects_by_id: Dict[str, List[Dict[str, Any]]] = {}
        matched_by_type: Dict[str, Dict[str, List[Dict[str, Any]]]] = {}
        ignored_errors: List[ProfileValidationError] = []
        for obj_type in self.object_limits.keys():
            matched_by_type[obj_type] = {}
            self._load_objects_by_id(objects_by_id, obj_type, by_type.get(obj_type, []), ignored_errors,
                                     matched_by_type[obj_type])

        present_ids = {o.get('id') for objs in by_type.values() for o in objs if o.get('id')}
        rel_matches: Dict[str, List[Dict[str, Any]]] = {}
        self._validate_relationships(objects_by_id, relationships, present_ids, set(), rel_matches)
        return self._summarize_matches(by_type, objects_by_id, matched_by_type, rel_matches)

    def _summarize_matches(self, objects_by_type: Dict[str, List[Dict[str, Any]]],
                           objects_by_id: Dict[str, List[Dict[str, Any]]],
                           matched_by_type: Dict[str, Dict[str, List[Dict[str, Any]]]],
                           rel_matches: Dict[str, List[Dict[str, Any]]]) -> Dict[str, Any]:
        """Turn the matching done in steps 4 and 5 into the id-only shape of last_matches."""
        ids_by_rule_name: Dict[str, Dict[str, List[str]]] = {}
        rule_of_object: Dict[str, str] = {}
        unmatched: Dict[str, List[str]] = {}
        for obj_type, matched_by_rule in matched_by_type.items():
            ids_by_rule_name[obj_type] = {name: [o.get('id') for o in objs] for name, objs in matched_by_rule.items()}
            claimed: Set[int] = set()
            for name, objs in matched_by_rule.items():
                for o in objs:
                    rule_of_object[o.get('id')] = name
                    claimed.add(id(o))
            if self.object_property_map.get(obj_type):
                unmatched[obj_type] = [o.get('id') for o in objects_by_type.get(obj_type, []) if id(o) not in claimed]

        ids_by_rule_id: Dict[str, List[str]] = {}
        for rule_id, objs in objects_by_id.items():
            ids = ids_by_rule_id.setdefault(rule_id, [])
            for o in objs:
                if o.get('id') not in ids:
                    ids.append(o.get('id'))
        return {
            'ids_by_rule_id': ids_by_rule_id,
            'ids_by_rule_name': ids_by_rule_name,
            'rule_of_object': rule_of_object,
            'relationships_by_rule': {name: [r.get('id') for r in rels] for name, rels in rel_matches.items()},
            'unmatched': unmatched,
        }

    def property_rule_holds(self, obj: Dict[str, Any], key: str, property_rule: Dict[str, Any]) -> bool:
        """True when obj[key] satisfies a property rule (any of the five rule types). A missing
        property never satisfies a rule."""
        return self._validate_property_rule(obj, key, property_rule)

    def relationship_matches_rule(self, relationship: Dict[str, Any], rule: Dict[str, Any]) -> bool:
        """True when a relationship has a relationship rule's relationship_type (if set) and meets
        its property rules. The rule's source and target sets are not checked."""
        return self._relationship_matches_rule(relationship, rule)

    def types_for_rule_ids(self, rule_ids: Optional[List[str]]) -> Set[str]:
        """The object types whose id_map rules assign any of the given rule ids."""
        return self._types_for_rule_ids(rule_ids)

    # -- Step 1 ----------------------------------------------------------

    @staticmethod
    def _references_to_resolve(obj: Any, path: str = "") -> List[Tuple[str, str]]:
        """
        Every STIX id held in a property ending in _ref or _refs, at any depth (including inside
        extensions and lists of sub-objects). Returns (property_path, referenced_id) pairs.
        """
        refs: List[Tuple[str, str]] = []
        if isinstance(obj, dict):
            for key, value in obj.items():
                key_path = f"{path}.{key}" if path else key
                if key.endswith("_ref") and is_stix_id(value):
                    refs.append((key_path, value))
                elif key.endswith("_refs") and isinstance(value, list):
                    refs.extend((key_path, v) for v in value if is_stix_id(v))
                elif isinstance(value, (dict, list)):
                    refs.extend(STIXTemplateValidator._references_to_resolve(value, key_path))
        elif isinstance(obj, list):
            for item in obj:
                refs.extend(STIXTemplateValidator._references_to_resolve(item, path))
        return refs

    def _spec_errors(self, objects: List[Dict[str, Any]], stage: str) -> List[ProfileValidationError]:
        if self.spec_validator is None or not objects:
            return []
        return [ProfileValidationError(
                    error_type='invalid_stix',
                    obj_type=v.obj_type,
                    rule_name='stix2-validator',
                    stix_id=v.stix_id,
                    details={'reason': v.message, 'stage': stage},
                ) for v in self.spec_validator.validate_objects(objects)]

    def _build_object_set(self, envelope_objects: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], Set[str], Dict[str, List[Dict[str, Any]]]]:
        """
        Aggregate envelope objects with any referenced objects that can be resolved.

        Every _ref and _refs property of every object is collected. Resolution works one level at
        a time: all ids referenced from the current level that are not already known are gathered
        first, then looked up together with a single object_store.get_many() call, so a remote
        store can fetch them in bulk or in parallel instead of stopping for each id. Objects found
        form the next level, up to max_depth levels. Nothing is looked up unless resolve_external
        is true.

        Raises:
            _ObjectLimitExceeded: before a lookup, if the objects already collected plus every id in
                the batch (the most the lookup could return) would exceed max_objects. The lookup
                is not made.

        Returns:
            (all_objects, resolved_ids, unresolved) where unresolved maps each id that could not
            be found to the objects and properties that reference it.
        """
        present: Dict[str, Dict[str, Any]] = {o['id']: o for o in envelope_objects if isinstance(o, dict) and 'id' in o}
        all_objects: List[Dict[str, Any]] = list(envelope_objects)
        resolved: Set[str] = set()
        unresolved: Dict[str, List[Dict[str, Any]]] = {}

        level: List[Dict[str, Any]] = [o for o in envelope_objects if isinstance(o, dict)]
        depth = 0
        while level:
            # 1. gather every unknown reference made by this level. pending is keyed by STIX type and
            #    holds id strings: the sets deduplicate ids, and the keys give a count of unique
            #    objects per type before anything is fetched. Who referenced each id is kept
            #    separately, because it is only needed to report ids that stay unresolved.
            pending: Dict[str, Set[str]] = {}
            referrers: Dict[str, List[Dict[str, Any]]] = {}
            for obj in level:
                for path, ref in self._references_to_resolve(obj):
                    if ref in present:
                        continue
                    referrer = {'id': obj.get('id'), 'type': obj.get('type', ''), 'path': path}
                    if ref in unresolved:
                        unresolved[ref].append(referrer)
                    else:
                        pending.setdefault(_ref_type(ref), set()).add(ref)
                        referrers.setdefault(ref, []).append(referrer)
            if not pending:
                break
            batch = sorted(ref for refs in pending.values() for ref in refs)

            # 2. look them all up in one batch, unless the batch could break max_objects: the
            #    lookup can return at most len(batch) objects, so abort before calling the store
            found: Dict[str, Any] = {}
            if self.resolve_external and depth < self.max_depth:
                if self.max_objects is not None and len(all_objects) + len(batch) > self.max_objects:
                    raise _ObjectLimitExceeded(batch, {t: len(ids) for t, ids in sorted(pending.items())},
                                               len(all_objects), depth + 1)
                found = self.object_store.get_many(batch) or {}

            # 3. add what was found; the rest is unresolved
            next_level: List[Dict[str, Any]] = []
            for ref in batch:
                fetched = found.get(ref)
                if isinstance(fetched, dict) and fetched.get('id') == ref:
                    present[ref] = fetched
                    resolved.add(ref)
                    all_objects.append(fetched)
                    next_level.append(fetched)  # resolved objects can reference further objects
                else:
                    unresolved[ref] = referrers[ref]

            level = next_level
            depth += 1

        return all_objects, resolved, unresolved

    # -- Step 2 ----------------------------------------------------------

    def _unresolved_error(self, ref: str, referrer: Dict[str, Any], reason: str) -> ProfileValidationError:
        return ProfileValidationError(
            error_type='unresolved_reference',
            obj_type=referrer['type'],
            rule_name='unresolved_object_behavior',
            stix_id=referrer['id'],
            path=referrer['path'],
            details={'reason': reason, 'unresolved_ref': ref},
        )

    def _handle_unresolved(self, all_objects: List[Dict[str, Any]], unresolved: Dict[str, List[Dict[str, Any]]],
                           errors: List[ProfileValidationError]) -> Set[str]:
        """Apply unresolved_object_behavior. Returns the unresolved ids accepted as 'allowed'."""
        behavior = self.unresolved_object_behavior or "forbidden"
        allowed: Set[str] = set()

        if behavior == "forbidden":
            for ref in sorted(unresolved):
                for referrer in unresolved[ref]:
                    errors.append(self._unresolved_error(ref, referrer, 'unresolved_ref'))

        elif behavior == "counted":
            for ref in sorted(unresolved):
                all_objects.append({'type': _ref_type(ref), 'id': ref, PLACEHOLDER_KEY: True})

        elif behavior == "allowed":
            counts: Dict[str, int] = {}
            for obj in all_objects:
                if obj.get('type') != 'relationship':
                    counts[obj.get('type')] = counts.get(obj.get('type'), 0) + 1

            for ref in sorted(unresolved):
                ref_type = _ref_type(ref)
                counts[ref_type] = counts.get(ref_type, 0) + 1
                permitted = True
                if not self.allow_additional and ref_type not in self.object_limits:
                    permitted = False
                type_max = self.object_limits.get(ref_type, {}).get('max_count', None)
                if type_max is not None and counts[ref_type] > type_max:
                    permitted = False

                if permitted:
                    allowed.add(ref)
                else:
                    for referrer in unresolved[ref]:
                        errors.append(self._unresolved_error(ref, referrer, 'unresolved_type'))

        return allowed

    # -- Step 3 ----------------------------------------------------------

    def _load_objects_by_type(self, objects: List[Dict[str, Any]], errors: List[ProfileValidationError]) -> Dict[str, List[Dict[str, Any]]]:
        objects_by_type: Dict[str, List[Dict[str, Any]]] = {}

        for obj in objects:
            obj_type = obj.get('type')

            if not self.allow_additional and obj_type != "relationship" and obj_type not in self.object_limits:
                errors.append(ProfileValidationError(
                    error_type='forbidden_type',
                    obj_type=obj_type,
                    rule_name='allow_additional',
                    stix_id=obj.get('id', None),
                    details={'found': 1}
                ))
                continue

            objects_by_type.setdefault(obj_type, []).append(obj)

        # max_count is reported once per type with the final count
        for obj_type, objs in objects_by_type.items():
            if obj_type == "relationship":
                continue
            type_max = self.object_limits.get(obj_type, {}).get('max_count', None)
            if type_max is not None and len(objs) > type_max:
                errors.append(ProfileValidationError(
                    error_type='forbidden_type',
                    obj_type=obj_type,
                    rule_name='max_count',
                    stix_id=None,
                    details={'max_count': type_max, 'found': len(objs), 'objects': [o.get('id') for o in objs]}
                ))

        for obj_type, limits in self.object_limits.items():
            obj_count = len(objects_by_type.get(obj_type, []))
            if limits.get('min_count', 0) > obj_count:
                errors.append(ProfileValidationError(
                    error_type='missing_type',
                    obj_type=obj_type,
                    rule_name='min_count',
                    stix_id=None,
                    details={'required': limits.get('min_count', 0), 'found': obj_count}
                ))

        return objects_by_type

    # -- Step 4 ----------------------------------------------------------

    def id_rule_failures(self, obj: Dict[str, Any], rule: Dict[str, Any]) -> Dict[str, List[str]]:
        """Why obj does not match an id_map rule: the rule's required extensions it lacks and the
        keys of its property_rules that do not hold. Both lists are empty when it matches."""
        required_extensions = list(rule.get("required_extensions", []))
        property_rules = rule.get("property_rules", {})
        if _is_placeholder(obj):
            return {'missing_extensions': required_extensions, 'failed_properties': list(property_rules)}
        extensions = obj.get('extensions', {})
        if not isinstance(extensions, dict):
            extensions = {}
        return {
            'missing_extensions': [ext for ext in required_extensions if ext not in extensions],
            'failed_properties': [key for key, prule in property_rules.items()
                                    if not self._validate_property_rule(obj, key, prule)],
        }
        

    def _load_objects_by_id(self, objects_by_id: Dict[str, List[Dict[str, Any]]], obj_type: str,
                            object_list: List[Dict[str, Any]], errors: List[ProfileValidationError],
                            matched_by_rule: Optional[Dict[str, List[Dict[str, Any]]]] = None) -> Dict[str, List[Dict[str, Any]]]:
        """Assign objects to id_map rules (first match wins). matched_by_rule, if given, is filled
        with rule name -> objects that rule matched."""
        remaining = list(object_list)
        owner_of: Dict[int, str] = {}  # id(obj) -> name of the rule that claimed it
        pending_candidates: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []  # (candidate entry, obj)

        for rule in self.object_property_map.get(obj_type, []):
            min_count = rule.get("min_count", 1)
            max_count = rule.get("max_count", None)
            matched = []
            unmatched = []

            # first matching rule wins: matched objects are removed from later rules
            for obj in remaining:
                failures = self.id_rule_failures(obj, rule)
                if not failures['missing_extensions'] and not failures['failed_properties']:
                    matched.append(obj)
                    for rule_id in rule["ids"]:
                        objects_by_id.setdefault(rule_id, []).append(obj)
                else:
                    unmatched.append((obj, failures))

            rule_name = rule.get("name", "<unnamed>")
            for obj in matched:
                owner_of[id(obj)] = rule_name
            if matched_by_rule is not None:
                matched_by_rule[rule_name] = matched
            if len(matched) < min_count:
                # objects no earlier rule claimed could be changed to match this one; their failures
                # were found above. Objects an earlier rule claimed are left out: rules are meant to be
                # ordered most specific first, so those objects belong where they are
                candidates = []
                for o, failures in unmatched:
                    entry = dict(id=o.get('id'), matched_rule=None, **failures)
                    candidates.append(entry)
                    pending_candidates.append((entry, o))
                errors.append(ProfileValidationError(
                    error_type='no_match',
                    obj_type=obj_type,
                    rule_name=rule_name,
                    stix_id=None,
                    details={'required': min_count, 'found': len(matched), 'candidates': candidates}
                ))
            elif max_count is not None and len(matched) > max_count:
                errors.append(ProfileValidationError(
                    error_type='forbidden_type',
                    obj_type=obj_type,
                    rule_name=rule_name,
                    stix_id=None,
                    details={'max_count': max_count, 'found': len(matched), 'matched': [o.get('id') for o in matched]}
                ))

            remaining = [o for o, _ in unmatched]  # avoids hidden n^2 cost for removing elements from the middle of a list

        # matched_rule is known only once every rule has claimed its objects
        for entry, obj in pending_candidates:
            entry['matched_rule'] = owner_of.get(id(obj))

        if self.object_limits.get(obj_type, {}).get('id_required', False):
            for obj in remaining:
                closest = [dict(rule_name=r.get("name", "<unnamed>"), **self.id_rule_failures(obj, r))
                           for r in self.object_property_map.get(obj_type, [])]
                closest.sort(key=lambda c: len(c['missing_extensions']) + len(c['failed_properties']))
                errors.append(ProfileValidationError(
                    error_type='unmatched_object',
                    obj_type=obj_type,
                    rule_name='id_required',
                    stix_id=obj.get('id'),
                    details={'closest_rules': closest},
                ))

        return objects_by_id

    def _validate_property_rule(self, obj: Dict[str, Any], key: str, property_rule: Dict[str, Any]) -> bool:
        """Return True if the property at key satisfies the property rule. A missing property never
        matches. A key with dots is a path through nested objects, like
        an embedded_references property_paths entry ("extensions.confidentiality-ext.information_type"); a
        property whose own name has a dot is still found under that name first."""
        if not isinstance(obj, dict):
            return False
        if key in obj:
            value = obj[key]
        elif '.' in key:
            value = obj
            for part in key.split('.'):
                if not isinstance(value, dict) or part not in value:
                    return False
                value = value[part]
        else:
            return False
        rule_type = property_rule.get("rule_type")

        if rule_type == "enum":
            return value in property_rule.get("values", [])

        if rule_type == "string_array":
            if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                return False
            elements = property_rule.get("elements", [])
            known = {e["value"] for e in elements}
            for element in elements:
                if element.get("required", False) and element["value"] not in value:
                    return False
            if not property_rule.get("allow_additional", False) and any(v not in known for v in value):
                return False
            return True

        if rule_type == "referenced_type":
            if not isinstance(value, str) or "--" not in value:
                return False
            allowed_types = list(property_rule.get("values", []))
            if "value" in property_rule:
                allowed_types.append(property_rule["value"])
            return _ref_type(value) in allowed_types

        if rule_type == "reference_list":
            if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                return False
            allowed_types = property_rule.get("values", [])
            matching = [v for v in value if _ref_type(v) in allowed_types]
            if not property_rule.get("allow_additional", False) and len(matching) != len(value):
                return False
            return len(matching) >= property_rule.get("required_matches", 1)

        if rule_type == "object_array":
            if not isinstance(value, list) or not all(isinstance(v, dict) for v in value):
                return False
            object_rules = property_rule.get("object_rules", [])

            def element_matches(element: Dict[str, Any], object_rule: Dict[str, Any]) -> bool:
                return all(self._validate_property_rule(element, k, r)
                           for k, r in object_rule.get("property_rules", {}).items())

            # every object rule must be met by at least one element
            for object_rule in object_rules:
                if not any(element_matches(e, object_rule) for e in value):
                    return False
            # unless additional elements are allowed, every element must meet some object rule
            if not property_rule.get("allow_additional", False):
                for element in value:
                    if not any(element_matches(element, r) for r in object_rules):
                        return False
            return True

        return False

    # -- Step 5 ----------------------------------------------------------

    def _ids_for_rule_ids(self, rule_ids: Optional[List[str]], objects_by_id: Dict[str, List[Dict[str, Any]]]) -> Optional[Set[str]]:
        """Resolve template rule ids to the STIX ids of objects that matched them. None means 'any'."""
        if rule_ids is None:
            return None
        stix_ids: Set[str] = set()
        for rule_id in rule_ids:
            stix_ids.update(obj.get("id") for obj in objects_by_id.get(rule_id, []))
        return stix_ids

    def _types_for_rule_ids(self, rule_ids: Optional[List[str]]) -> Set[str]:
        types: Set[str] = set()
        for rule_id in rule_ids or []:
            types.update(self.types_for_rule_id.get(rule_id, set()))
        return types

    def _relationship_matches_rule(self, relationship: Dict[str, Any], rule: Dict[str, Any]) -> bool:
        rel_type = rule.get("relationship_type", None)
        if rel_type is not None and relationship.get("relationship_type") != rel_type:
            return False
        for key, prop_rule in rule.get("property_rules", {}).items():
            if not self._validate_property_rule(relationship, key, prop_rule):
                return False
        return True

    def _validate_relationships(
        self,
        objects_by_id: Dict[str, List[Dict[str, Any]]],
        relationships: List[Dict[str, Any]],
        present_ids: Set[str],
        allowed_unresolved: Set[str],
        matched_by_rule: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    ) -> List[ProfileValidationError]:
        """Check relationship rules. matched_by_rule, if given, is filled with rule name ->
        relationships that rule matched."""
        errors: List[ProfileValidationError] = []
        available = list(relationships)
        matched_by_any: Set[str] = set()
        additional_violations: Dict[str, Tuple[str, str]] = {}

        for rule in self.relationship_rules:
            rule_name = rule.get("name", "<unnamed>")
            source_set = self._ids_for_rule_ids(rule.get("source_ids", None), objects_by_id)
            target_set = self._ids_for_rule_ids(rule.get("target_ids", None), objects_by_id)
            source_types = self._types_for_rule_ids(rule.get("source_ids", None))
            target_types = self._types_for_rule_ids(rule.get("target_ids", None))

            def endpoint_matches(ref: Any, id_set: Optional[Set[str]], types: Set[str]) -> bool:
                if id_set is None:
                    return True
                if ref in id_set:
                    return True
                # an allowed unresolved object can only match by its type
                return ref in allowed_unresolved and _ref_type(ref) in types

            matches: List[Dict[str, Any]] = []
            for relationship in available:
                if not self._relationship_matches_rule(relationship, rule):
                    continue
                src_ok = endpoint_matches(relationship.get("source_ref"), source_set, source_types)
                tgt_ok = endpoint_matches(relationship.get("target_ref"), target_set, target_types)
                if src_ok and tgt_ok:
                    matches.append(relationship)
                elif src_ok and not rule.get("target_additional", False):
                    additional_violations.setdefault(relationship.get("id"), (rule_name, "target_additional"))
                elif tgt_ok and not rule.get("source_additional", False):
                    additional_violations.setdefault(relationship.get("id"), (rule_name, "source_additional"))

            if matched_by_rule is not None:
                matched_by_rule[rule_name] = list(matches)
            for relationship in matches:
                matched_by_any.add(relationship.get("id"))
                for rule_id in rule.get("ids", []):
                    objects_by_id.setdefault(rule_id, []).append(relationship)
                if not rule.get("allow_passthrough", False):
                    available.remove(relationship)

            errors.extend(self._check_relationship_coverage(rule, rule_name, matches, source_set, target_set,
                                                            present_ids, allowed_unresolved))
            errors.extend(self._check_relationship_max(rule, rule_name, matches))

        for relationship in relationships:
            rel_id = relationship.get("id")
            if rel_id in matched_by_any:
                continue
            if rel_id in additional_violations:
                rule_name, reason = additional_violations[rel_id]
                errors.append(ProfileValidationError(
                    error_type='forbidden_relationship',
                    obj_type='relationship',
                    rule_name=rule_name,
                    stix_id=rel_id,
                    details={'reason': reason},
                ))
            elif not self.allow_additional_relationships:
                errors.append(ProfileValidationError(
                    error_type='forbidden_relationship',
                    obj_type='relationship',
                    rule_name='allow_additional_relationships',
                    stix_id=rel_id,
                    details={'reason': 'unmatched'},
                ))

        return errors

    def _check_relationship_coverage(self, rule, rule_name, matches, source_set, target_set,
                                     present_ids, allowed_unresolved) -> List[ProfileValidationError]:
        errors: List[ProfileValidationError] = []
        # relationships to allowed unresolved objects never satisfy coverage
        covering = [r for r in matches
                    if r.get("source_ref") not in allowed_unresolved and r.get("target_ref") not in allowed_unresolved]

        partners: Dict[str, Dict[str, Set[str]]] = {"source": {}, "target": {}}
        for r in covering:
            partners["source"].setdefault(r.get("source_ref"), set()).add(r.get("target_ref"))
            partners["target"].setdefault(r.get("target_ref"), set()).add(r.get("source_ref"))

        sides = (
            ("source", rule["source_coverage"], source_set, target_set),
            ("target", rule["target_coverage"], target_set, source_set),
        )
        for side, coverage, own_set, other_set in sides:
            if coverage == "partial":
                continue
            own_universe = own_set if own_set is not None else present_ids
            other_universe = other_set if other_set is not None else present_ids
            for stix_id in sorted(own_universe):
                have = partners[side].get(stix_id, set())
                missing: Optional[List[str]] = None
                if coverage == "covered":
                    if not have:
                        missing = []
                elif coverage == "full":  # full: related to every object on the other side
                    gap = sorted(other_universe - have - {stix_id})
                    if gap:
                        missing = gap
                if missing is not None:
                    errors.append(ProfileValidationError(
                        error_type='missing_relationship',
                        obj_type=_ref_type(stix_id),
                        rule_name=rule_name,
                        stix_id=stix_id,
                        details={'side': side, 'coverage': coverage, 'missing': missing},
                    ))
        return errors

    def _check_relationship_max(self, rule, rule_name, matches) -> List[ProfileValidationError]:
        errors: List[ProfileValidationError] = []
        for side, field in (("source", "source_ref"), ("target", "target_ref")):
            limit = rule.get(f"{side}_max", None)
            if limit is None:
                continue
            by_endpoint: Dict[str, List[str]] = {}
            for r in matches:
                by_endpoint.setdefault(r.get(field), []).append(r.get("id"))
            for stix_id in sorted(by_endpoint):
                if len(by_endpoint[stix_id]) > limit:
                    errors.append(ProfileValidationError(
                        error_type='forbidden_relationship',
                        obj_type=_ref_type(stix_id),
                        rule_name=rule_name,
                        stix_id=stix_id,
                        details={'reason': f'{side}_max', 'max': limit, 'found': len(by_endpoint[stix_id]),
                                 'relationships': by_endpoint[stix_id]},
                    ))
        return errors

    # -- Step 6 ----------------------------------------------------------

    def _validate_embedded_references(self, objects_by_id: Dict[str, List[Dict[str, Any]]]) -> List[ProfileValidationError]:
        """Step 6: check the embedded reference rules.

        Each rule names one or more property_paths. The references a source object holds are the
        union of the values at all of its paths, so coverage, allow_additional and the targets
        are judged across every path together: with paths ["sample_ref", "analysis_sco_refs"] a
        file counts as referenced whether it is a sample, a result, or both. Errors about one
        value carry that value's path; errors about the rule as a whole carry every path joined
        with ", " in path and the list in details['paths'].
        """
        errors: List[ProfileValidationError] = []

        for ref_rule in self.embedded_references:
            source_rule_id = ref_rule["id"]
            coverage = ref_rule["coverage"]
            property_paths: List[str] = list(ref_rule["property_paths"])
            allow_additional = ref_rule.get("allow_additional", False)
            rule_name = embedded_rule_name(ref_rule)
            all_paths = ", ".join(property_paths)
            path_details = {'paths': property_paths} if len(property_paths) > 1 else {}

            full_set: Set[str] = set()
            for target_id in ref_rule.get('target_ids', []):
                full_set.update(obj.get('id') for obj in objects_by_id.get(target_id, []))
            remaining_set = set(full_set)

            sources = [o for o in objects_by_id.get(source_rule_id, []) if not _is_placeholder(o)]
            for obj in sources:
                values: List[str] = []
                present = False
                for property_path in property_paths:
                    field_value = self._get_referenced_field(obj, property_path)
                    if field_value is None:
                        continue
                    present = True
                    # The shape is inferred from the value: one reference (a string, as in a
                    # *_ref property) or a list of references (a *_refs property). Anything
                    # else cannot hold references at all.
                    if isinstance(field_value, str):
                        path_values = [field_value]
                    elif isinstance(field_value, list) and all(isinstance(v, str) for v in field_value):
                        path_values = field_value
                    else:
                        errors.append(ProfileValidationError(
                            error_type='forbidden_embedded', obj_type=obj.get('type', ''), rule_name=rule_name,
                            stix_id=obj.get('id', ''), path=property_path,
                            details={'reason': 'embedded reference fields must be a string or list of strings'}))
                        continue

                    extra = sorted({v for v in path_values if v not in full_set})
                    if extra and not allow_additional:
                        errors.append(ProfileValidationError(
                            error_type='forbidden_embedded',
                            obj_type=obj.get('type', ''),
                            rule_name=rule_name,
                            stix_id=obj.get('id', ''),
                            path=property_path,
                            additional_values=extra,
                        ))
                    values.extend(path_values)

                if not present:
                    if not ref_rule.get("optional", False):
                        errors.append(ProfileValidationError(
                            error_type='missing_embedded',
                            obj_type=obj.get('type', ''),
                            rule_name=rule_name,
                            stix_id=obj.get('id', ''),
                            path=all_paths,
                            details=dict(path_details),
                        ))
                    continue

                remaining_set.difference_update(values)

                if coverage == "full":
                    missing = sorted(full_set - set(values))
                    if missing:
                        errors.append(ProfileValidationError(
                            error_type='missing_embedded',
                            obj_type=obj.get('type', ''),
                            rule_name=rule_name,
                            stix_id=obj.get('id', ''),
                            path=all_paths,
                            missing_values=missing,
                            details=dict(path_details),
                        ))

            if coverage == "covered" and remaining_set:
                source_types = sorted({o.get('type', '') for o in sources}) or sorted(self._types_for_rule_ids([source_rule_id]))
                errors.append(ProfileValidationError(
                    error_type='missing_embedded',
                    obj_type=", ".join(source_types),
                    path=all_paths,
                    rule_name=rule_name,
                    missing_values=sorted(remaining_set),
                    details=dict(path_details, sources=[o.get('id') for o in sources]),
                ))

        return errors

    def _get_referenced_field(self, obj: Dict[str, Any], path_str: str) -> Any:
        current_level: Any = obj
        for path_part in path_str.split('.'):
            if not isinstance(current_level, dict) or path_part not in current_level:
                return None
            current_level = current_level[path_part]
        return current_level
