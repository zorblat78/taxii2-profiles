"""Validation and fix preview, independent of the web framework.

The Flask app in app.py is a thin layer over validate() and preview(), and the tests call these
directly as well as through HTTP.
"""

from __future__ import annotations

import json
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

# Defaults when the caller passes no setting. Settings come only from the caller (the command line
# in app.py), never from environment variables.
DEFAULT_SCHEMA_PATH = REPO_ROOT / 'schema.json'
DEFAULT_EXTENSION_DIR = REPO_ROOT / 'extensions'
# Written by validator/QuestionTypes.py (the container build runs it); without it question types are not checked
STIX_TYPES_PATH = REPO_ROOT / 'stix_types.json'

# Parsed schema files by absolute path, so schema.json is read once per process.
_schema_cache: Dict[Path, Dict[str, Any]] = {}


def _schema(path: Optional[str | Path] = None) -> Dict[str, Any]:
    """The JSON file at path (default: schema.json in the repository), read once and cached."""
    key = Path(path or DEFAULT_SCHEMA_PATH).resolve()
    if key not in _schema_cache:
        with open(key, 'r', encoding='utf-8') as fh:
            _schema_cache[key] = json.load(fh)
    return _schema_cache[key]


class InputError(ValueError):
    """The profile or the submission could not be read."""

    def __init__(self, which: str, message: str):
        """which: 'profile' or 'submission', the input that failed, so the response can say
        which box in the GUI to look at. message: may hold several lines, one per problem."""
        super().__init__(message)
        self.which = which
        self.message = message


def parse_json(text_or_value: Any, which: str) -> Any:
    """Accept JSON text or an already parsed value.

    which ('profile' or 'submission') names the input in error messages. Raises InputError for
    empty text, invalid JSON or None.
    """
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
    """Create a validator for one profile with the service's settings.

    Raises InputError for a profile the validator rejects (schema problems or inconsistent rules),
    with one line per problem.

    options (all optional): schema_path, extension_dir, store_dir, max_depth, max_objects, stix_validation.
    """
    options = options or {}
    if not isinstance(profile, dict):
        raise InputError('profile', "The profile must be a JSON object.")
    max_objects = options.get('max_objects')
    extension_dir = Path(options.get('extension_dir') or DEFAULT_EXTENSION_DIR)
    try:
        return STIXTemplateValidator(
            _schema(options.get('schema_path')), profile,
            stix_validation=bool(options.get('stix_validation', True)),
            extension_dir=extension_dir if extension_dir.is_dir() else None,
            stix_types=_schema(STIX_TYPES_PATH) if STIX_TYPES_PATH.is_file() else None,
            local_store_dir=options.get('store_dir'),
            max_depth=int(options['max_depth']) if options.get('max_depth') is not None else 1,
            max_objects=int(max_objects) if max_objects not in (None, '') else None,
        )
    except ValidationError as exc:
        # the profile breaks schema.json: keep the validator's details, without its heading line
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

    # The validator recorded its rule matches during validate_stix_document; build_guidance
    # reads them, so it must run before the validator is used again.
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
        # these errors stop the validator before the profile's rules are checked, so the GUI
        # warns that more errors may appear once they are fixed
        'stopped_early': errors[0].error_type in ('invalid_stix', 'object_limit_exceeded'),
    }


def preview(profile_in: Any, document_in: Any, operations: List[Dict[str, Any]],
            options: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Apply a fix to a copy of the submission, list the changes and re-validate the result.

    operations is a fix's operation list (see fixes.py). Returns {"status": "ok", "changes",
    "document" (the changed submission), "result" (validate() of it)}, or a status of
    'input_error' / 'fix_error' with messages.
    """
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


def build(profile_in: Any, document_in: Any, answers: Any, options: Optional[Dict[str, Any]] = None,
          seed: Optional[str] = None, timestamp: Optional[str] = None, generate: bool = True) -> Dict[str, Any]:
    """Plan or generate a submission from answers to the profile's question_order (see builder.py).

    With generate False, returns the wizard steps only. With generate True, also builds the objects,
    links them, and runs the result through the fix preview: the changes, the new document and its
    validation, with errors for rules the wizard does not ask about marked supply_as_stix.
    """
    from . import builder  # noqa: WPS433 - keeps the builder out of plain validation

    try:
        profile = parse_json(profile_in, 'profile')
        validator = build_validator(profile, options)
    except InputError as exc:
        status = 'profile_error' if exc.which == 'profile' else 'input_error'
        return {'status': status, 'which': exc.which, 'messages': exc.message.splitlines()}
    if not profile.get('question_order'):
        return {'status': 'profile_error', 'which': 'profile',
                'messages': ["This profile has no question_order, so there are no questions to ask."]}

    document = None
    if not (document_in is None or (isinstance(document_in, str) and not document_in.strip())):
        try:
            document = parse_json(document_in, 'submission')
        except InputError as exc:
            return {'status': 'input_error', 'which': exc.which, 'messages': exc.message.splitlines()}
        if not isinstance(document, (dict, list)):
            return {'status': 'input_error', 'which': 'submission',
                    'messages': ["The submission must be a TAXII envelope, a STIX bundle or a list of objects."]}

    options = options or {}
    extension_dir = Path(options.get('extension_dir') or DEFAULT_EXTENSION_DIR)
    ctx = builder.Context(validator, profile, document, answers if isinstance(answers, dict) else {},
                          str(extension_dir) if extension_dir.is_dir() else None, seed, timestamp)
    out: Dict[str, Any] = {'status': 'ok', 'seed': ctx.seed, 'timestamp': ctx.timestamp,
                           'warnings': builder.question_order_problems(validator, profile, ctx.extension_dir)}
    if not generate:
        out['steps'] = builder.plan_steps(ctx)
        return out

    # Generated objects are applied like a fix, so the user sees the same change preview and
    # the result is validated exactly as an upload would be.
    built = builder.generate(ctx)
    base = document if document is not None else {'objects': []}
    if built['operations']:
        shown = preview(profile, base, built['operations'], options)
        if shown['status'] != 'ok':
            return shown
    else:
        shown = {'changes': [], 'document': base, 'result': validate(profile, base, options)}
    result = shown['result']
    for i in builder.supply_as_stix(ctx, result.get('errors') or []):
        result['errors'][i]['supply_as_stix'] = True
    out.update(steps=built['steps'], links=built['links'], problems=built['problems'],
               changes=shown['changes'], document=shown['document'], result=result)
    return out
