"""Validation and fix preview, independent of the web framework.

The Flask app in app.py is a thin layer over validate() and preview(), and the tests call these
directly as well as through HTTP.
"""

from __future__ import annotations

import json
import os
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:  # the validator library lives beside this app in the repo
    sys.path.insert(0, str(REPO_ROOT))

from jsonschema import ValidationError  # noqa: E402

from validator import STIXTemplateValidator  # noqa: E402

from . import guidance  # noqa: E402
from .documents import get_objects  # noqa: E402
from .fixes import apply_operations, FixError  # noqa: E402

SCHEMA_PATH = Path(os.environ.get('TEMPLATE_SCHEMA', REPO_ROOT / 'schema.json'))
EXTENSION_DIR = Path(os.environ.get('EXTENSION_DIR', REPO_ROOT / 'extensions'))
STORE_DIR = os.environ.get('STORE_DIR') or None           # optional folder of <STIX id>.json files
MAX_OBJECTS = int(os.environ['MAX_OBJECTS']) if os.environ.get('MAX_OBJECTS') else None

_schema_cache: Optional[Dict[str, Any]] = None


def _schema() -> Dict[str, Any]:
    global _schema_cache
    if _schema_cache is None:
        with open(SCHEMA_PATH, 'r', encoding='utf-8') as fh:
            _schema_cache = json.load(fh)
    return _schema_cache


class InputError(ValueError):
    """The profile or the submission could not be read."""

    def __init__(self, which: str, message: str):
        super().__init__(message)
        self.which = which
        self.message = message


def parse_json(text_or_value: Any, which: str) -> Any:
    """Accept JSON text or an already parsed value."""
    if isinstance(text_or_value, str):
        if not text_or_value.strip():
            raise InputError(which, f"The {which} is empty.")
        try:
            return json.loads(text_or_value)
        except json.JSONDecodeError as exc:
            raise InputError(which, f"The {which} is not valid JSON: {exc.msg} (line {exc.lineno}, column {exc.colno}).")
    if text_or_value is None:
        raise InputError(which, f"No {which} was given.")
    return text_or_value


def build_validator(profile: Any, options: Optional[Dict[str, Any]] = None) -> STIXTemplateValidator:
    """Raises InputError for a profile the validator rejects."""
    options = options or {}
    if not isinstance(profile, dict):
        raise InputError('profile', "The profile must be a JSON object.")
    max_objects = options.get('max_objects', MAX_OBJECTS)
    try:
        return STIXTemplateValidator(
            _schema(), profile,
            stix_validation=bool(options.get('stix_validation', True)),
            extension_dir=EXTENSION_DIR if EXTENSION_DIR.is_dir() else None,
            local_store_dir=STORE_DIR,
            max_objects=int(max_objects) if max_objects not in (None, '') else None,
        )
    except ValidationError as exc:
        lines = [l for l in str(exc.message).splitlines() if l.strip()]
        if lines and lines[0].startswith('Template schema validation failed'):
            lines = lines[1:]
        raise InputError('profile', "\n".join(lines) or str(exc.message))
    except (TypeError, ValueError) as exc:
        raise InputError('profile', str(exc))


def validate(profile_in: Any, document_in: Any, options: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Validate a submission against a profile and attach guidance to every error.

    Returns {"status": "pass" | "fail" | "profile_error" | "input_error", ...}.
    """
    try:
        profile = parse_json(profile_in, 'profile')
        validator = build_validator(profile, options)
    except InputError as exc:
        status = 'profile_error' if exc.which == 'profile' else 'input_error'
        return {'status': status, 'which': exc.which, 'messages': exc.message.splitlines()}

    try:
        document = parse_json(document_in, 'submission')
        if not isinstance(document, (dict, list)):
            raise InputError('submission', "The submission must be a TAXII envelope, a STIX bundle or a list of objects.")
        errors = validator.validate_stix_document(document)
    except InputError as exc:
        return {'status': 'input_error', 'which': exc.which, 'messages': exc.message.splitlines()}
    except (TypeError, ValueError) as exc:
        return {'status': 'input_error', 'which': 'submission', 'messages': [str(exc)]}

    objects = get_objects(document)
    if not errors:
        return {'status': 'pass', 'object_count': len(objects), 'errors': [], 'summary': {}}

    blocks = guidance.build_guidance(validator, document, errors)
    out_errors: List[Dict[str, Any]] = []
    for err, block in zip(errors, blocks):
        item = err.to_dict()
        item['guidance'] = block
        out_errors.append(item)
    return {
        'status': 'fail',
        'object_count': len(objects),
        'errors': out_errors,
        'summary': dict(Counter(e.error_type for e in errors)),
        'stopped_early': errors[0].error_type in ('invalid_stix', 'object_limit_exceeded'),
    }


def preview(profile_in: Any, document_in: Any, operations: List[Dict[str, Any]],
            options: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Apply a fix to a copy of the submission, list the changes and re-validate the result."""
    try:
        document = parse_json(document_in, 'submission')
    except InputError as exc:
        return {'status': 'input_error', 'which': exc.which, 'messages': exc.message.splitlines()}
    try:
        new_document, changes = apply_operations(document, operations)
    except FixError as exc:
        return {'status': 'fix_error', 'messages': [str(exc)]}
    return {
        'status': 'ok',
        'changes': changes,
        'document': new_document,
        'result': validate(profile_in, new_document, options),
    }
