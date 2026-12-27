#!/usr/bin/env python3
"""STIX Template Validator CLI.

This CLI is a thin wrapper around STIXTemplateValidator.
Run it from the project root: python validator/helpers/validate.py -s schema.json -t <template> [-d <document>]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# Setup path for imports
SCRIPT_DIR = Path(__file__).resolve().parent  # validator/helpers/
VALIDATOR_DIR = SCRIPT_DIR.parent  # validator/
PROJECT_ROOT = VALIDATOR_DIR.parent  # project root

if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from jsonschema import ValidationError  # noqa: E402
from validator.STIXTemplateValidator import STIXTemplateValidator, DEFAULT_MAX_DEPTH  # noqa: E402

OK = "✓"
FAIL = "✗"


def _print(text: str = "") -> None:
    """Print, falling back to ASCII markers on consoles that cannot show them."""
    try:
        print(text)
    except UnicodeEncodeError:
        print(text.replace(OK, "OK").replace(FAIL, "X"))


def _load(path: str, label: str):
    try:
        with open(path, 'rt', encoding='utf-8') as fh:
            return json.load(fh)
    except Exception as exc:
        _print(f"{FAIL} Failed to load {label} file '{path}': {exc}")
        return None


def _non_negative_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"must be a whole number, got '{value}'")
    if number < 0:
        raise argparse.ArgumentTypeError(f"must be 0 or more, got {number}")
    return number


def _positive_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"must be a whole number, got '{value}'")
    if number < 1:
        raise argparse.ArgumentTypeError(f"must be 1 or more, got {number}")
    return number


def _existing_dir(value: str) -> str:
    if not Path(value).is_dir():
        raise argparse.ArgumentTypeError(f"folder not found: '{value}'")
    return value


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description='Validate TAXII template schemas and STIX documents',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog='''
Examples (from the project root):
  python validator/helpers/validate.py -s schema.json -t examples/profiles/basic_incident_schema.json
  python validator/helpers/validate.py -s schema.json -t examples/profiles/basic_incident_schema.json -d examples/stix/incident_ransom_report.json
  python validator/helpers/validate.py -s schema.json -t <template> -d <document> --store-dir <cache folder> --max-depth 2
  python validator/helpers/validate.py -s schema.json -t examples/profiles/basic_incident_schema.json -d examples/stix/incident_ransom_report.json --extensions extensions
        '''
    )
    parser.add_argument('-s', '--schema', required=True, help='Path to the TAXII Template Schema JSON file')
    parser.add_argument('-t', '--template', required=True, help='Path to the template JSON file to validate')
    parser.add_argument('-d', '--document', help='Path to the STIX document (TAXII envelope, bundle or object list) to validate')
    parser.add_argument('-v', '--verbose', action='store_true', help='Show structured details for each error')
    parser.add_argument('--json', action='store_true', help='Print the result as JSON instead of text')
    parser.add_argument('--max-depth', type=_non_negative_int, default=DEFAULT_MAX_DEPTH, metavar='N',
                        help='Levels of references to resolve when the template sets resolve_external '
                             f'(default {DEFAULT_MAX_DEPTH}; 0 resolves nothing). Keep this small to limit resource use.')
    parser.add_argument('--max-objects', type=_positive_int, default=None, metavar='N',
                        help='Most objects (envelope plus resolved) to analyze; larger documents are rejected (default: no limit)')
    parser.add_argument('--store-dir', type=_existing_dir, default=None, metavar='DIR',
                        help='Folder of <STIX id>.json files used to resolve referenced objects that are not in '
                             'the document, when the template sets resolve_external (default: none)')
    parser.add_argument('--extensions', type=_existing_dir, default=None, metavar='DIR',
                        help='Folder of STIX extension schemas named <extension-definition id>.json (for example '
                             'extensions/incident-ef7). Objects using these extensions are also checked against them.')
    parser.add_argument('--stix-types', default=None, metavar='FILE',
                        help='JSON file written by validator/QuestionTypes.py; the type and is_list of the template\'s '
                             'questions are checked against it (default: not checked)')
    parser.add_argument('--no-stix-validation', action='store_true',
                        help='Skip STIX 2.1 specification validation (stix2-validator); only the template rules run')
    args = parser.parse_args(argv)

    schema_data = _load(args.schema, "schema")
    template_data = _load(args.template, "template")
    if schema_data is None or template_data is None:
        return 1

    result = {"template": args.template, "template_valid": False, "template_errors": [],
              "document": args.document, "document_valid": None, "document_errors": []}

    try:
        validator = STIXTemplateValidator(schema_data, template_data,
                                          max_depth=args.max_depth, max_objects=args.max_objects,
                                          local_store_dir=args.store_dir,
                                          stix_validation=not args.no_stix_validation,
                                          extension_dir=args.extensions, stix_types=args.stix_types)
        result["template_valid"] = True
    except ValidationError as exc:
        result["template_errors"] = [line for line in str(exc.message).splitlines()[1:] if line] or [str(exc.message)]
    except Exception as exc:
        result["template_errors"] = [str(exc)]

    if result["template_valid"] and args.document:
        document_data = _load(args.document, "STIX document")
        if document_data is None:
            return 1
        errors = validator.validate_stix_document(document_data)
        result["document_valid"] = not errors
        result["document_errors"] = [e.to_dict() for e in errors]

    passed = result["template_valid"] and result["document_valid"] is not False

    if args.json:
        print(json.dumps(result, indent=2))
        return 0 if passed else 1

    _print("=" * 70)
    _print(f"Template: {args.template}")
    if result["template_valid"]:
        _print(f"{OK} Template is VALID")
    else:
        _print(f"{FAIL} Template is INVALID")
        for idx, err in enumerate(result["template_errors"], 1):
            _print(f"  {idx}. {err}")

    if args.document and result["template_valid"]:
        _print("-" * 70)
        _print(f"STIX document: {args.document}")
        if result["document_valid"]:
            _print(f"{OK} STIX document is VALID")
        else:
            _print(f"{FAIL} STIX document is INVALID")
            for idx, err in enumerate(result["document_errors"], 1):
                _print(f"  {idx}. {err['message']}")
                if args.verbose:
                    details = {k: v for k, v in err.items() if k != 'message' and v not in (None, [], {}, "")}
                    _print(f"     {json.dumps(details)}")

    _print("=" * 70)
    _print(f"{OK} All validations passed" if passed else f"{FAIL} Validation failed")
    return 0 if passed else 1


if __name__ == '__main__':
    sys.exit(main())
