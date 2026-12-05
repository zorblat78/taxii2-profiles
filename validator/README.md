# STIX Template Validator

A Python tool for validating TAXII templates and the STIX content submitted against them.

## How a document is validated

0. **Object limit.** If `max_objects` is set and the envelope holds more objects than that, it is rejected (`object_limit_exceeded`) before anything else runs.
1. **Template check.** The template is validated against `schema.json`, then checked for rules the schema cannot express (a type's `min_count` must cover its rules' `min_count`s, no rule `max_count` above its type's `max_count`, and so on).
2. **Build the object set.** Every `_ref` and `_refs` property of every object, at any depth (including inside extensions), is collected. Ids not in the envelope are:
    - looked up in the object store when `resolve_external` is true. Resolved objects are added to the set, are scanned for their own references (recursively, up to `max_depth` levels, default 1), and are validated and counted like envelope objects. If resolving one more object would push the total past `max_objects`, resolution stops and the document is rejected (`object_limit_exceeded`).
    - otherwise, or if the store cannot find them, handled by `unresolved_object_behavior`:
        - unset or `forbidden`: the envelope is rejected (`unresolved_reference`).
        - `allowed`: accepted as long as the object's type (from its id) is permitted by `allow_additional` and `max_count`. It never satisfies a coverage requirement.
        - `counted`: a placeholder with only a type and id is added. It counts toward type limits and can match `id_map` rules that have no `property_rules` or `required_extensions`.
3. **Object limits.** Objects are sorted by type.
    - With `allow_additional` false, any non-relationship type not in `object_limits` is rejected.
    - A type over its `max_count` or under its `min_count` is rejected.
4. **`id_map` rules.** For each type, rules run in order and an object is assigned the `ids` of the first rule it matches only.
    - A rule under its `min_count` or over its `max_count` is rejected.
    - With `id_required` true, any object of that type that matched no rule is rejected.
5. **Relationship rules** run in order.
    - A relationship matches when its `relationship_type` (if set) and `property_rules` match and its source and target belong to the rule's `source_ids` and `target_ids` (null means any).
    - Matched relationships are given the rule's `ids` and, unless `allow_passthrough` is true, are not seen by later rules.
    - `source_coverage` and `target_coverage`: `full` means every source relates to every target, `covered` means each has at least one relationship, and `partial` requires nothing.
    - `source_max` and `target_max` limit matching relationships per object.
    - A relationship that matches the rule's type and one side but not the other is rejected unless `source_additional` or `target_additional` allows it, or a later rule matches it.
    - With `allow_additional_relationships` false, relationships that match no rule are rejected.
6. **Embedded references** (`embedded_references`) run last, using ids from steps 4 and 5. Each rule reads `property_path` (dot separated, may go through extensions) on objects with the rule's `id`. The value must be a list or a single reference according to `rule_type`, and `optional` controls whether it may be missing.
    - Values outside `target_ids` are rejected unless `allow_additional` is true.
    - `full` coverage: every object references every target.
    - `covered` coverage: every target is referenced by some object.

If steps 2 or 3 produce errors, later steps are skipped. Embedded references are only checked when steps 1 to 5 found nothing.

### Property rules

All property rules fail when the property is missing.

| rule_type | Matches when |
|---|---|
| `enum` | the value is one of `values` |
| `string_array` | the value is a list of strings that contains every `required` element and, unless `allow_additional`, nothing outside `elements` |
| `referenced_type` | the id's type equals `value` or is one of `values` |
| `reference_list` | at least `required_matches` (default 1) ids have a type in `values` and, unless `allow_additional`, all of them do |
| `object_array` | every entry of `object_rules` is met by some element and, unless `allow_additional`, every element meets some entry |

## Installation

Requires Python 3.9+.

```bash
pip install -r validator/requirements.txt
```

## Usage

### Command line

Run from the project root:

```bash
python validator/helpers/validate.py -s schema.json -t <template.json> [-d <stix_document.json>] [-v] [--json] [--max-depth N] [--max-objects N] [--store-dir DIR]
```

- `-s, --schema` (required): path to the TAXII Template Schema
- `-t, --template` (required): path to the template to validate
- `-d, --document` (optional): path to a TAXII envelope, STIX bundle or list of objects to validate
- `-v, --verbose` (optional): print the structured fields of each error
- `--json` (optional): print the whole result as JSON
- `--max-depth N` (optional): levels of references to resolve when the template sets `resolve_external`. Default `1` (only references made by envelope objects); `0` resolves nothing. Keep it small to reduce the risk of resource exhaustion from deep reference chains.
- `--max-objects N` (optional): most objects (envelope plus resolved) to analyze; larger documents are rejected. Must be 1 or more. Default: no limit.
- `--store-dir DIR` (optional): a local cache folder of `<STIX id>.json` files used to resolve referenced objects that are not in the document, when the template sets `resolve_external`. The folder must exist. Default: none (nothing resolves).

Examples:

```bash
python validator/helpers/validate.py -s schema.json -t examples/profiles/basic_incident_schema.json
python validator/helpers/validate.py -s schema.json -t examples/profiles/basic_incident_schema.json -d examples/stix/incident_ransom_report.json
```

Output uses ✓ and ✗ markers and numbered error messages. Exit code `0` means everything passed and `1` means something failed.

### Python library

```python
import json
from validator import STIXTemplateValidator, ProfileValidationError

with open('examples/profiles/basic_incident_schema.json') as fh:
    template = json.load(fh)

# Raises jsonschema.ValidationError if the template is not valid
validator = STIXTemplateValidator('schema.json', template)

with open('examples/stix/incident_ransom_report.json') as fh:
    document = json.load(fh)

errors = validator.validate_stix_document(document)   # list of ProfileValidationError
if not errors:
    print("STIX document is valid")
for error in errors:
    print(error)            # readable message
    print(error.to_dict())  # error_type, obj_type, rule_name, stix_id, path, missing_values, additional_values, details
```

`validate_template_schema(template)` returns `(is_valid, [messages])` for a template path or dict without raising, and loads it if valid.

### Resolving external objects

`STIXTemplateValidator(schema, template, object_store=None, max_depth=1, max_objects=None, local_store_dir=None)`. When the template sets `resolve_external` to true, ids that are not in the envelope are passed to `object_store.get(stix_id)`, which returns the object or `None`. The default store is `NullObjectStore`, a placeholder that resolves nothing. `max_depth` and `max_objects` work as the CLI options above; invalid values raise `ValueError`.

`local_store_dir` (CLI `--store-dir`) points at a local cache folder. For each id the validator reads `<folder>/<STIX id>.json`, for example `identity--4cc03dce-515f-55ac-bb52-e7e5e93259bb.json`. The file can hold the object itself, or a bundle, envelope or list containing it. Only well-formed STIX ids (`<type>--<UUID>`) are looked up, so a reference can never read a file outside the folder. A missing file, invalid JSON or a file without an object of that id counts as not found. If you pass both `local_store_dir` and `object_store`, the folder is checked first and `object_store` is tried for the rest. A folder that does not exist raises `ValueError`.

The stores live in `validator/ObjectStore.py`: `ObjectStore` (interface), `NullObjectStore`, `LocalFolderObjectStore` and `ChainedObjectStore`. To plug in your own source, subclass `ObjectStore`. A TAXII-backed store is planned (see `docs/validator-plan.md`).

## Error types

| error_type | Meaning |
|---|---|
| `missing_type` | a type is under its `min_count` |
| `forbidden_type` | a type or rule is over its `max_count`, or a type is not allowed |
| `no_match` | an `id_map` rule is under its `min_count` |
| `unmatched_object` | an object of an `id_required` type matched no rule |
| `object_limit_exceeded` | the envelope, or the envelope plus resolved objects, is over `max_objects` |
| `unresolved_reference` | a `_ref` / `_refs` value is not in the envelope and could not be resolved or is not permitted |
| `missing_relationship` | a relationship coverage requirement is not met |
| `forbidden_relationship` | `source_max` / `target_max`, `source_additional` / `target_additional` or `allow_additional_relationships` was violated |
| `missing_embedded` | an embedded reference is missing or does not cover its targets |
| `forbidden_embedded` | an embedded reference holds a value that is not permitted, or has the wrong shape |

## Tests

```bash
python -m pytest validator
```

- `validator/test_validator.py` checks the original profiles in `examples/profiles` against `examples/stix` and the CLI.
- `validator/test_cases.py` runs every case folder in `examples/cases` (see `examples/README.md`) and unit tests for recursive resolution.
