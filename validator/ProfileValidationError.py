"""Structured error model for profile validation.

ProfileValidationError is used to pass information about validation errors in a STIX input
These should be able to be used to both generate user friendly debug text and provide an automated system
with enough information to fill in potential fixes in an input GUI as a document is being drafted.
"""

from __future__ import annotations

from typing import Dict, Any, List, Optional


class ProfileValidationError:
    """Represents a single profile validation error.

    Attributes:
        VALID_ERROR_TYPES: set[str] - allowed `error_type` string values.

    Instance attributes:
        error_type: str - one of the allowed error types.
        obj_type: str - the STIX object type the rule applies to.
        rule_name: str - the profile rule that failed, empty when no single rule is behind the error
                   (a type limit or a profile-wide setting).
        rule_key: str - the unique internal key of that rule ("identity 2"), empty when rule_name is. Rule names can
                  repeat, so look the rule up with this (validator.rule_by_key) and show rule_name.
        stix_ids: List[str] - ids of the STIX objects at fault: one for most errors, every counted object for
                  'extra_matches', none when something is missing. Objects that are only involved, or could be
                  part of a fix, are listed in details instead.
        paths: List[str] - the field paths within a STIX object that failed validation; several when a rule
                 names several property_paths and is judged across them.
        missing_references: List[str] - STIX ids an embedded reference must hold but does not ('missing_embedded' only).
        additional_values: List[str] - values that were found but are not permitted: the disallowed ids of a
                           'forbidden_embedded', the id an 'unresolved_reference' points at, or every
                           relationship counted for an 'extra_relationships' (only the excess has to go).
        details: Dict[str, Any] - additional structured details (counts, etc.).
        related_errors: List[int] - positions, in the list validate_stix_document returned, of the other errors
                        that involve any of the same objects. The validator fills it in last.
    """

    VALID_ERROR_TYPES = {
        'missing_type',            # a type did not reach its min_count
        'forbidden_type',          # a type is not allowed
        'extra_matches',           # a type or an id_map rule exceeded its max_count
        'no_match',                # an id_map rule did not reach its min_count
        'unmatched_object',        # an object of an id_required type did not match any id_map rule
        'missing_relationship',    # a relationship rule's coverage requirement was not met
        'forbidden_relationship',  # a relationship is not allowed (additional, unmatched)
        'extra_relationships',     # an object has more relationships of a rule than its source_max or target_max
        'unresolved_reference',    # a _ref/_refs value points at an object that is not present or resolvable
        'object_limit_exceeded',   # the envelope, or the envelope plus resolved objects, is over max_objects
        'invalid_stix',            # an object fails STIX 2.1 specification validation (stix2-validator)
        'missing_embedded',        # an embedded reference is missing or does not cover its targets
        'forbidden_embedded',      # an embedded reference holds values that are not permitted
    }

    def __init__(
        self,
        error_type: str,
        obj_type: str = "",
        rule_name: str = "",
        stix_ids: Optional[List[str]] = None,
        paths: Optional[List[str]] = None,
        missing_references: Optional[List[str]] = None,
        additional_values: Optional[List[str]] = None,
        details: Optional[Dict[str, Any]] = None,
        rule_key: str = "",
    ):
        """Initialize a `ProfileValidationError`.

        Args:
            error_type: The type of the validation error.
            obj_type: The STIX object type the rule targets (e.g. 'attack-pattern').
            rule_name: The name of the profile rule that failed; leave out when no rule is behind the error.
            stix_ids: Ids of the STIX objects at fault. Empty ids (objects without one) are dropped.
            paths: Paths to the fields that failed validation.
            missing_references: List of STIX ids that are required but not referenced.
            additional_values: List of values that are not allowed.
            details: Optional mapping with extra context (counts, paths, etc.).
            rule_key: The unique key of the profile rule that failed (STIXTemplateValidator.rule_key).

        Raises:
            ValueError: if `error_type` is not one of `VALID_ERROR_TYPES`.
        """

        if error_type not in self.VALID_ERROR_TYPES:
            raise ValueError(f"Unsupported error_type: {error_type}")

        self.error_type = error_type
        self.obj_type = obj_type
        self.rule_name = rule_name
        self.rule_key = rule_key
        self.stix_ids = [i for i in (stix_ids or []) if i]
        self.paths = list(paths or [])
        self.missing_references = list(missing_references or [])
        self.additional_values = list(additional_values or [])
        self.details = details or {}
        self.related_errors: List[int] = []

    @property
    def message(self) -> str:
        """Human-friendly message synthesized from structured fields.

        The returned string is derived from the `error_type`, `rule_*`
        fields and any `details` provided. Tests should prefer the
        structured fields or `to_dict()` over matching this text.
        """

        stix_id = ', '.join(self.stix_ids)
        path = ', '.join(self.paths)

        if self.error_type == 'missing_type':
            required = self.details.get('required')
            found = self.details.get('found')
            if required is not None and found is not None:
                return f"Missing required object type '{self.obj_type}' with at least {required} instance(s); found {found}."
            return f"Missing required object type '{self.obj_type}'."

        if self.error_type == 'forbidden_type':
            found = f"; found {stix_id}" if stix_id else ""
            return f"Object type '{self.obj_type}' is forbidden by the profile{found}."

        if self.error_type == 'extra_matches':
            max_count = self.details.get('max_count')
            found = self.details.get('found')
            if not self.rule_name:  # the type's own limit, not a rule's
                return f"Object type '{self.obj_type}' has more instances than allowed by max_count ({found} > {max_count})."
            return f"Rule '{self.rule_name}' for object type '{self.obj_type}' matched more instances than allowed by max_count ({found} > {max_count})."

        if self.error_type == 'no_match':
            required = self.details.get('required')
            found = self.details.get('found')
            if stix_id:
                return f"STIX object '{stix_id}' did not match profile rule '{self.rule_name}'."
            if required is not None and found is not None:
                return f"Rule '{self.rule_name}' for object type '{self.obj_type}' did not match enough instances ({found} of {required})."
            return f"Rule '{self.rule_name}' for object type '{self.obj_type}' did not match any instances."

        if self.error_type == 'unmatched_object':
            return f"STIX object '{stix_id}' ({self.obj_type}) did not match any id_map rule, but its type requires one (id_required)."

        if self.error_type == 'missing_relationship':
            missing = self.details.get('missing', [])
            side = self.details.get('side', '')
            suffix = f"; it has no matching relationship with: {', '.join(missing)}" if missing else ""
            if stix_id:
                return f"STIX object '{stix_id}' is missing a required relationship ({side} {self.details.get('coverage', '')} coverage) for rule '{self.rule_name}'{suffix}."
            return f"Missing required relationship for rule '{self.rule_name}'."

        if self.error_type == 'invalid_stix':
            return f"STIX object '{stix_id}' is not valid STIX 2.1: {self.details.get('reason')}"

        if self.error_type == 'object_limit_exceeded':
            limit = self.details.get('max_objects')
            if self.details.get('stage') == 'resolution':
                return (f"Looking up {self.details.get('requested')} referenced object(s) at level {self.details.get('level')} "
                        f"could bring the total to {self.details.get('analyzed', 0) + self.details.get('requested', 0)}, "
                        f"which exceeds the limit of {limit} objects that can be analyzed (max_objects). The lookup was not made.")
            return f"The document holds {self.details.get('found')} objects, which exceeds the limit of {limit} objects that can be analyzed (max_objects)."

        if self.error_type == 'unresolved_reference':
            return (f"STIX object '{stix_id}' references '{', '.join(self.additional_values)}' at '{path}', which is not in the "
                    f"envelope and could not be resolved, and the profile does not accept it as missing.")

        if self.error_type == 'extra_relationships':
            return (f"STIX object '{stix_id}' has more relationships than allowed by {self.details.get('side')}_max for rule "
                    f"'{self.rule_name}' ({self.details.get('found')} > {self.details.get('max')}).")

        if self.error_type == 'forbidden_relationship':
            reason = self.details.get('reason')
            if reason == 'source_additional' or reason == 'target_additional':
                side = 'source' if reason == 'source_additional' else 'target'
                return f"Relationship '{stix_id}' has a {side} that does not match rule '{self.rule_name}' and {reason} is false."
            if reason == 'unmatched':
                return f"Relationship '{stix_id}' does not match any relationship rule and allow_additional_relationships is false."
            if stix_id:
                return f"STIX object '{stix_id}' has a forbidden relationship for rule '{self.rule_name}'."
            return f"Forbidden relationship for rule '{self.rule_name}'."

        if self.error_type == 'missing_embedded':
            subject = f"STIX object '{stix_id}' ({self.obj_type})" if stix_id else f"Objects of type '{self.obj_type}'"
            where = ("any of " + ", ".join(f"'{p}'" for p in self.paths)) if len(self.paths) > 1 else f"'{path}'"
            if self.missing_references:
                verb = 'does' if stix_id else 'do'
                return f"{subject} {verb} not reference required value(s) at {where} for rule '{self.rule_name}': {', '.join(self.missing_references)}"
            if len(self.paths) > 1:
                return f"{subject} has none of the embedded fields {', '.join(repr(p) for p in self.paths)} for rule '{self.rule_name}'."
            return f"{subject} is missing embedded field '{path}' for rule '{self.rule_name}'."

        if self.error_type == 'forbidden_embedded':
            if self.additional_values:
                return f"STIX object '{stix_id}' has forbidden embedded reference(s) at '{path}' for rule '{self.rule_name}'; The following values are not permitted: {', '.join(self.additional_values)}"
            return f"STIX object '{stix_id}' has an invalid embedded field at '{path}' for rule '{self.rule_name}' (it must be a string or list of strings)."

        return "Unknown profile validation error."

    def __str__(self):
        """Return the human-friendly error message.

        This makes printing or formatting the exception convenient in
        CLIs or logs. Prefer `to_dict()` for programmatic access.
        """

        return self.message

    def __repr__(self):
        return f"ProfileValidationError({self.to_dict()!r})"

    def __eq__(self, value):
        if isinstance(value, ProfileValidationError):
            return (
                self.error_type == value.error_type and
                self.obj_type == value.obj_type and
                self.rule_name == value.rule_name and
                self.rule_key == value.rule_key and
                self.stix_ids == value.stix_ids and
                self.paths == value.paths and
                self.missing_references == value.missing_references and
                self.additional_values == value.additional_values and
                self.details == value.details and
                self.related_errors == value.related_errors
            )
        elif isinstance(value, dict):
            return self.to_dict() == value
        elif isinstance(value, str):
            return self.message == value

        return False

    @staticmethod
    def to_string_list(errors: List['ProfileValidationError']) -> List[str]:
        """Convert a list of errors to a list of messages."""
        return list((str(e) for e in errors))

    def to_dict(self) -> Dict[str, Any]:
        """Serialize the error to a dictionary.

        The resulting mapping contains all structured fields plus the
        derived `message` for convenience in tests and CLI output.
        """

        return {
            'error_type': self.error_type,
            'obj_type': self.obj_type,
            'rule_name': self.rule_name,
            'rule_key': self.rule_key,
            'stix_ids': self.stix_ids,
            'paths': self.paths,
            'missing_references': self.missing_references,
            'additional_values': self.additional_values,
            'details': self.details,
            'related_errors': self.related_errors,
            'message': self.message,
        }
