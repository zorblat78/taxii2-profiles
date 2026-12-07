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
        rule_name: str - the profile rule name that failed.
        stix_id: Optional[str] - the `id` of a STIX object this error applies to.
        path: Optional[str] - the field path within a STIX object that failed validation.
        missing_values: List[str] - values that were required but not found.
        additional_values: List[str] - values that were found but are not permitted.
        details: Dict[str, Any] - additional structured details (counts, etc.).
    """

    VALID_ERROR_TYPES = {
        'missing_type',            # a type did not reach its min_count
        'forbidden_type',          # a type or id rule exceeded max_count, or a type is not allowed
        'no_match',                # an id_map rule did not reach its min_count
        'unmatched_object',        # an object of an id_required type did not match any id_map rule
        'missing_relationship',    # a relationship rule's coverage requirement was not met
        'forbidden_relationship',  # a relationship is not allowed (limits, additional, unmatched)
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
        stix_id: Optional[str] = None,
        path: Optional[str] = None,
        missing_values: Optional[List[str]] = None,
        additional_values: Optional[List[str]] = None,
        details: Optional[Dict[str, Any]] = None,
    ):
        """Initialize a `ProfileValidationError`.

        Args:
            error_type: The type of the validation error.
            obj_type: The STIX object type the rule targets (e.g. 'attack-pattern').
            rule_name: The identifier/name of the profile rule that failed.
            stix_id: Optional STIX object `id` that this error references.
            path: Optional path to the field that failed validation.
            missing_values: List of values that are missing.
            additional_values: List of values that are not allowed.
            details: Optional mapping with extra context (counts, paths, etc.).

        Raises:
            ValueError: if `error_type` is not one of `VALID_ERROR_TYPES`.
        """

        if error_type not in self.VALID_ERROR_TYPES:
            raise ValueError(f"Unsupported error_type: {error_type}")

        self.error_type = error_type
        self.obj_type = obj_type
        self.rule_name = rule_name
        self.stix_id = stix_id
        self.path = path
        self.missing_values = list(missing_values or [])
        self.additional_values = list(additional_values or [])
        self.details = details or {}

    @property
    def message(self) -> str:
        """Human-friendly message synthesized from structured fields.

        The returned string is derived from the `error_type`, `rule_*`
        fields and any `details` provided. Tests should prefer the
        structured fields or `to_dict()` over matching this text.
        """

        if self.error_type == 'missing_type':
            required = self.details.get('required')
            found = self.details.get('found')
            if required is not None and found is not None:
                return f"Missing required object type '{self.obj_type}' with at least {required} instance(s); found {found}."
            return f"Missing required object type '{self.obj_type}'."

        if self.error_type == 'forbidden_type':
            max_count = self.details.get('max_count')
            found = self.details.get('found')
            if max_count is not None and found is not None:
                if self.rule_name and self.rule_name != 'max_count':
                    return f"Rule '{self.rule_name}' for object type '{self.obj_type}' matched more instances than allowed by max_count ({found} > {max_count})."
                return f"Object type '{self.obj_type}' has more instances than allowed by max_count ({found} > {max_count})."
            if self.stix_id:
                return f"STIX object '{self.stix_id}' has type '{self.obj_type}' which is forbidden by the profile."
            return f"Object type '{self.obj_type}' is forbidden by the profile."

        if self.error_type == 'no_match':
            required = self.details.get('required')
            found = self.details.get('found')
            if self.stix_id:
                return f"STIX object '{self.stix_id}' did not match profile rule '{self.rule_name}'."
            if required is not None and found is not None:
                return f"Rule '{self.rule_name}' for object type '{self.obj_type}' did not match enough instances ({found} of {required})."
            return f"Rule '{self.rule_name}' for object type '{self.obj_type}' did not match any instances."

        if self.error_type == 'unmatched_object':
            return f"STIX object '{self.stix_id}' ({self.obj_type}) did not match any id_map rule, but its type requires one (id_required)."

        if self.error_type == 'missing_relationship':
            missing = self.details.get('missing', [])
            side = self.details.get('side', '')
            suffix = f"; it has no matching relationship with: {', '.join(missing)}" if missing else ""
            if self.stix_id:
                return f"STIX object '{self.stix_id}' is missing a required relationship ({side} {self.details.get('coverage', '')} coverage) for rule '{self.rule_name}'{suffix}."
            return f"Missing required relationship for rule '{self.rule_name}'."

        if self.error_type == 'invalid_stix':
            where = "resolved object" if self.details.get('stage') == 'resolution' else "STIX object"
            return f"{where} '{self.stix_id}' is not valid STIX 2.1: {self.details.get('reason')}"

        if self.error_type == 'object_limit_exceeded':
            limit = self.details.get('max_objects')
            if self.details.get('stage') == 'resolution':
                return (f"Looking up {self.details.get('requested')} referenced object(s) at level {self.details.get('level')} "
                        f"could bring the total to {self.details.get('analyzed', 0) + self.details.get('requested', 0)}, "
                        f"which exceeds the limit of {limit} objects that can be analyzed (max_objects). The lookup was not made.")
            return f"The document holds {self.details.get('found')} objects, which exceeds the limit of {limit} objects that can be analyzed (max_objects)."

        if self.error_type == 'unresolved_reference':
            ref = self.details.get('unresolved_ref')
            if self.details.get('reason') == 'unresolved_type':
                return f"STIX object '{self.stix_id}' references '{ref}' at '{self.path}', which is not in the envelope and whose type is not permitted by the profile's type rules."
            return f"STIX object '{self.stix_id}' references '{ref}' at '{self.path}', which is not in the envelope and could not be resolved."

        if self.error_type == 'forbidden_relationship':
            reason = self.details.get('reason')
            if reason == 'source_max' or reason == 'target_max':
                return f"STIX object '{self.stix_id}' has more relationships than allowed by {reason} for rule '{self.rule_name}' ({self.details.get('found')} > {self.details.get('max')})."
            if reason == 'source_additional' or reason == 'target_additional':
                side = 'source' if reason == 'source_additional' else 'target'
                return f"Relationship '{self.stix_id}' has a {side} that does not match rule '{self.rule_name}' and {reason} is false."
            if reason == 'unmatched':
                return f"Relationship '{self.stix_id}' does not match any relationship rule and allow_additional_relationships is false."
            if self.stix_id:
                return f"STIX object '{self.stix_id}' has a forbidden relationship for rule '{self.rule_name}'."
            return f"Forbidden relationship for rule '{self.rule_name}'."

        if self.error_type == 'missing_embedded':
            subject = f"STIX object '{self.stix_id}' ({self.obj_type})" if self.stix_id else f"Objects of type '{self.obj_type}'"
            # a rule with several property_paths lists them all in details['paths']
            paths = self.details.get('paths') or []
            where = ("any of " + ", ".join(f"'{p}'" for p in paths)) if len(paths) > 1 else f"'{self.path}'"
            if self.missing_values:
                verb = 'does' if self.stix_id else 'do'
                return f"{subject} {verb} not reference required value(s) at {where} for rule '{self.rule_name}': {', '.join(self.missing_values)}"
            if len(paths) > 1:
                return f"{subject} has none of the embedded fields {', '.join(repr(p) for p in paths)} for rule '{self.rule_name}'."
            return f"{subject} is missing embedded field '{self.path}' for rule '{self.rule_name}'."

        if self.error_type == 'forbidden_embedded':
            if self.additional_values:
                return f"STIX object '{self.stix_id}' has forbidden embedded reference(s) at '{self.path}' for rule '{self.rule_name}'; The following values are not permitted: {', '.join(self.additional_values)}"
            reason = self.details.get('reason', 'invalid value')
            return f"STIX object '{self.stix_id}' has an invalid embedded field at '{self.path}' for rule '{self.rule_name}' ({reason})."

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
                self.stix_id == value.stix_id and
                self.path == value.path and
                self.missing_values == value.missing_values and
                self.additional_values == value.additional_values and
                self.details == value.details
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
            'stix_id': self.stix_id,
            'path': self.path,
            'missing_values': self.missing_values,
            'additional_values': self.additional_values,
            'details': self.details,
            'message': self.message,
        }
