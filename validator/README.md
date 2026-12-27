# STIX Template Validator

A Python tool for validating TAXII templates and the STIX content submitted against them.

## How a document is validated

0. **Object limit.** If `max_objects` is set and the envelope holds more objects than that, it is rejected (`object_limit_exceeded`) before anything else runs.
0b. **STIX 2.1 specification check** (on by default). Every envelope object is checked with the OASIS [stix2-validator](https://github.com/oasis-open/cti-stix-validator) against the STIX 2.1 schemas and its "MUST" rules. With an extension folder (`--extensions`), objects that use an extension are also checked against that extension's schema, for example the incident extension in `extensions/incident-ef7`. Any problem rejects the document (`invalid_stix`) before the template rules run. Objects resolved in step 2 are checked the same way. The check is permissive about custom content, as STIX 2.1 allows it: custom properties (`x_...`) and custom object types are accepted (stix2-validator's `strict`, `strict_types` and `strict_properties` are off). stix2-validator warnings (such as values outside an open vocabulary) are not reported. Schema references to the core STIX schemas, written with `https://` or `http://`, are served from stix2-validator's bundled copies, so the check needs no network. It also enforces one rule from the incident extension suite that stix2-validator cannot: an `impact`'s `impact_category` must match its category extension. If `impact_category` is set, the `<category>-ext` extension must be present, and any of the seven defined category extensions (`availability`, `confidentiality`, `economic`, `external`, `integrity`, `physical`, `traceability`) it carries must be the one its `impact_category` names.
1. **Template check.** The template is validated against `schema.json`, then checked for rules the schema cannot express (a type's `min_count` must cover its rules' `min_count`s, no rule `max_count` above its type's `max_count`, every `scale_name` a `question_order` subquestion uses is defined in `scale_mappings`, and each scale entry has `name`, `default_value`, `min_value` and `max_value` with `min_value <= default_value <= max_value`, or all three null for an answer such as "Not Specified" that leaves the property out, every `question_order` subquestion's `type` and `is_list` fit its STIX property (when `stix_types` is given), and so on).
2. **Build the object set.** Every `_ref` and `_refs` property of every object, at any depth (including inside extensions), is collected. Only values that are STIX ids are collected: the object type is lowercase segments separated by single hyphens (starting with a letter; digits are allowed so `ipv4-addr` and `x509-certificate` work), then `--`, then a UUID in 8-4-4-4-12 hex form. The whole value must match (`is_stix_id` in `validator/ObjectStore.py`). Ids not in the envelope are:
    - looked up in the object store when `resolve_external` is true. Lookups are batched: all unknown ids at one level are fetched together with one `get_many` call. Resolved objects are added to the set, are scanned for their own references (level by level, up to `max_depth` levels, default 1), and are validated and counted like envelope objects. Before each lookup, the validator adds the number of ids in the batch (the most the lookup can return) to the objects already collected. If that would pass `max_objects`, the document is rejected (`object_limit_exceeded`) without calling the store. The check counts ids asked for, not ids that turn out to exist.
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
    - A `property_rules` key names a top-level property, or, with dots, a path through nested objects like an `embedded_references` `property_paths` entry (for example `extensions.confidentiality-ext.information_type`). A property whose own name contains a dot is matched under that name first. A missing property never matches.
5. **Relationship rules** run in order.
    - A relationship matches when its `relationship_type` (if set) and `property_rules` match and its source and target belong to the rule's `source_ids` and `target_ids` (null means any).
    - Matched relationships are given the rule's `ids` and, unless `allow_passthrough` is true, are not seen by later rules.
    - `source_coverage` and `target_coverage`: `full` means every source relates to every target, `covered` means each has at least one relationship, and `partial` requires nothing.
    - `source_max` and `target_max` limit matching relationships per object.
    - A relationship that matches the rule's type and one side but not the other is rejected unless `source_additional` or `target_additional` allows it, or a later rule matches it.
    - With `allow_additional_relationships` false, relationships that match no rule are rejected.
6. **Embedded references** (`embedded_references`) run last, using ids from steps 4 and 5. Each rule reads every path in `property_paths` (a list of one or more dot separated paths, which may go through extensions) on objects with the rule's `id`, and an object's references are the union of the values at all of its paths. A rule usually has one path; several cover cases such as a malware analysis, where every file must be either its `sample_ref` or one of its `analysis_sco_refs` (or both, when one analysis's result is analysed again). The rule does not state a shape: a string is read as one reference and a list of strings as several, and any other value is rejected. `optional` controls whether the properties may be missing; an object is missing the reference only when none of its paths has a value.
    - Values outside `target_ids` are rejected unless `allow_additional` is true. The error names the path holding them.
    - `full` coverage: every object references every target, at any of its paths.
    - `covered` coverage: every target is referenced by some object, at any of its paths.
    - Errors about a rule with several paths list them all in `paths`.

If steps 2 or 3 produce errors, later steps are skipped.

Two template fields are for tools built on the validator and do not change validation: an id_map
rule's optional `description`, and the top-level `question_order`, a list of `{"id", "type"}` pairs
naming id_map rules (the first rule of that type whose `ids` holds the id) in the order a guided
builder should ask for them. The example web app uses both (see `webapp/README.md`). Embedded references are only checked when steps 1 to 5 found nothing.

### Property rules

All property rules fail when the property is missing.

| rule_type | Matches when |
|---|---|
| `enum` | the value is one of `values` |
| `string_array` | the value is a list of strings that contains every `required` element and, unless `allow_additional`, nothing outside `elements` |
| `referenced_type` | the id's type equals `value` or is one of `values` |
| `reference_list` | at least `required_matches` (default 1) ids have a type in `values` and, unless `allow_additional`, all of them do |
| `object_array` | every entry of `object_rules` is met by some element and, unless `allow_additional`, every element meets some entry |

### Question types

With `stix_types`, a `question_order` subquestion's `type` and `is_list` must fit its STIX property, or the template is
rejected. `stix_types` is a JSON file that lists every STIX object type, its properties, what each one holds, and its
enumeration or open vocabulary values. `validator/QuestionTypes.py` writes it from the STIX 2.1 schemas and an extension
folder:

```bash
python validator/QuestionTypes.py --extensions extensions --output stix_types.json
```

| Property holds (`type` in the file) | Permitted question `type` |
|---|---|
| `boolean`, `timestamp`, `binary`, `hex` | the type of the same name |
| `integer`, `float` | the type of the same name, or `scale` |
| `string` | `text_short`, `text_long` |
| `enum`, `open-vocab`, `identifier` | `text_short` |
| `object` | none; name a property inside it, such as `external_references.external_id` |

A property marked `"is_list": true` in the file needs `is_list` true; any other needs it false or left out. A `fixed`
question may be for any property but an object, and its value is not checked. Properties the file does not list, such as
custom ones, are not checked, and nothing is checked without the file.

The file is not in git: the container build writes it as `/app/stix_types.json`, and the web app reads `stix_types.json`
in the repository's root when it is there. Do not edit it, because the next build replaces it. Put changes in
`validator/stix_type_overrides.json` instead, which the script applies last. It has the same layout; a property in it
replaces the generated one, and `null` removes it:

```json
{"identity": {"x_region": {"type": "enum", "values": ["east", "west"]}, "roles": null}}
```

## Installation

Requires Python 3.9+.

```bash
pip install -r validator/requirements.txt
```

## Usage

### Command line

Run from the project root:

```bash
python validator/helpers/validate.py -s schema.json -t <template.json> [-d <stix_document.json>] [-v] [--json] [--max-depth N] [--max-objects N] [--store-dir DIR] [--extensions DIR] [--no-stix-validation]
```

- `-s, --schema` (required): path to the TAXII Template Schema
- `-t, --template` (required): path to the template to validate
- `-d, --document` (optional): path to a TAXII envelope, STIX bundle or list of objects to validate
- `-v, --verbose` (optional): print the structured fields of each error
- `--json` (optional): print the whole result as JSON
- `--max-depth N` (optional): levels of references to resolve when the template sets `resolve_external`. Default `1` (only references made by envelope objects); `0` resolves nothing. Keep it small to reduce the risk of resource exhaustion from deep reference chains.
- `--max-objects N` (optional): most objects (envelope plus resolved) to analyze. Larger documents are rejected, and a lookup that could take the total over the limit is never made. Must be 1 or more. Default: no limit.
- `--extensions DIR` (optional): a folder of STIX extension schemas named `<extension-definition id>.json`, such as `extensions` (which holds the incident extension). Objects that use one of these extensions are also checked against its schema. The folder must exist.
- `--stix-types FILE` (optional): the file `validator/QuestionTypes.py` writes, which the types of the template's questions are checked against (see [Question types](#question-types)). Default: not checked.
- `--no-stix-validation` (optional): skip the STIX 2.1 specification check and run only the template rules.
- `--store-dir DIR` (optional): a local cache folder of `<STIX id>.json` files used to resolve referenced objects that are not in the document, when the template sets `resolve_external`. The folder must exist. Default: none (nothing resolves).

Examples:

```bash
python validator/helpers/validate.py -s schema.json -t examples/profiles/basic_incident_schema.json
python validator/helpers/validate.py -s schema.json -t examples/profiles/basic_incident_schema.json -d examples/stix/incident_ransom_report.json
python validator/helpers/validate.py -s schema.json -t examples/profiles/basic_incident_schema.json -d examples/stix/incident_ransom_report.json --extensions extensions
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
    print(error.to_dict())  # error_type, obj_type, rule_name, rule_key, stix_ids, paths, missing_references, additional_values, details, related_errors
```

`validate_template_schema(template)` returns `(is_valid, [messages])` for a template path or dict without raising, and loads it if valid.

A template can carry an optional `name` (a non-empty string) and `description`. They label the template, for example in a list of profiles, and do not affect validation. The loaded values are `validator.name` and `validator.description` (`None` when absent).

### Rule matching helpers

Tools built on the validator, such as the example web app in `webapp/`, often need to know more than which rules failed. These methods use the same logic as `validate_stix_document` and do not change any result:

- `matches` is set by every `validate_stix_document` call to the rule matches that run worked out, as the `RuleMatches` object `match_rules` also returns, for all validated objects (including any resolved from the store). Read it after validating instead of matching again. It is `None` when validation stopped before rules were matched (object limits, invalid STIX, type limits, unresolved references).
- `match_rules(document)` reports which rule each object matches, exactly as steps 4 and 5 assign them (first match wins, relationship rules in order). It uses only the objects in the document (nothing is resolved) and rejects nothing. It leaves `matches` alone and returns a new `RuleMatches` with `ids_by_rule_id` (`{rule id: [STIX ids]}`, for `id_map` and relationship rule ids), `ids_by_rule` (`{type: {rule key: [STIX ids]}}`), `rules_of_object` (`{STIX id: [keys of every rule it matched]}`: at most one for an object, several for a relationship when a rule sets `allow_passthrough`), `relationships_by_rule` (`{rule key: [relationship ids]}`) and `unmatched` (`{type: [STIX ids that matched no rule]}`, for types that have `id_map` rules).
- `id_rule_failures(obj, rule)` returns `{missing_extensions, failed_properties}` for one object against one `id_map` rule (both empty when it matches).
- `property_rule_holds(obj, key, property_rule)` says whether one property rule holds for one object (a missing property never holds).
- `relationship_matches_rule(relationship, rule)` checks a relationship rule's `relationship_type` and property rules (not its source and target sets).
- `types_for_rule_ids(rule_ids)` returns the object types whose `id_map` rules assign those ids.

### Resolving external objects

`STIXTemplateValidator(schema, template, object_store=None, max_depth=1, max_objects=None, local_store_dir=None, stix_validation=True, extension_dir=None, stix_types=None)`. `stix_validation` and `extension_dir` work as `--no-stix-validation` and `--extensions` above; a missing `extension_dir` raises `ValueError`. `validator.SpecValidator` can also be used on its own: `SpecValidator(extension_dir).validate_objects(objects)` returns a list of problems. When the template sets `resolve_external` to true, ids that are not in the envelope are looked up in the object store one level at a time. The validator first gathers every unknown id referenced by the current level into a set per STIX type (so each id is counted once and the number of objects of each type is known before anything is fetched), then asks for all of them in a single `object_store.get_many(ids)` call, which returns `{id: object}` for the ids it found. The objects found form the next level. Nothing waits on a lookup per id, so a remote store can fetch a whole level in one bulk request (for example TAXII 2.1 `match[id]=a,b,c`) or in parallel. The default store is `NullObjectStore`, a placeholder that resolves nothing. `max_depth` and `max_objects` work as the CLI options above; invalid values raise `ValueError`.

`local_store_dir` (CLI `--store-dir`) points at a local cache folder. For each id the validator reads `<folder>/<STIX id>.json`, for example `identity--4cc03dce-515f-55ac-bb52-e7e5e93259bb.json`. The file can hold the object itself, or a bundle, envelope or list containing it. Only well-formed STIX ids (`<type>--<UUID>`) are looked up, so a reference can never read a file outside the folder. A missing file, invalid JSON or a file without an object of that id counts as not found. If you pass both `local_store_dir` and `object_store`, the folder is checked first and `object_store` is tried for the rest. A folder that does not exist raises `ValueError`.

The stores live in `validator/ObjectStore.py`: `ObjectStore` (interface), `NullObjectStore`, `LocalFolderObjectStore` and `ChainedObjectStore`. To plug in your own source, subclass `ObjectStore` and implement `get(stix_id)`. The default `get_many` calls `get` once per id; override it for bulk or concurrent fetching. `ChainedObjectStore.get_many` sends one batch to each store, holding only the ids the earlier stores did not have. A TAXII-backed store is planned (see `docs/validator-plan.md`).

## Error types

| error_type | Meaning |
|---|---|
| `missing_type` | a type is under its `min_count` |
| `forbidden_type` | an object's type is not listed in the profile and `allow_additional` is false |
| `extra_matches` | a type or an `id_map` rule is over its `max_count` (`rule_name` is the rule, or empty for the type's own limit; `stix_ids` lists every counted object) |
| `no_match` | an `id_map` rule is under its `min_count` (`details.candidates` has an entry per other object of the type: `id`, `matched_rule` (the rule that claimed it, or null), and the rule's checks it fails: `missing_extensions` and `failed_properties`, keys of the rule's `property_rules`) |
| `unmatched_object` | an object of an `id_required` type matched no rule (`details.closest_rules` lists every rule for the type, fewest failures first, each with `rule_name`, `rule_key`, `missing_extensions` and `failed_properties`) |
| `invalid_stix` | an object is not valid STIX 2.1 according to stix2-validator (`details.reason` holds its message; the object came from the object store if its id is not in the envelope) |
| `object_limit_exceeded` | the envelope is over `max_objects`, or the next lookup could take the total over it (the lookup is not made; `details` lists `pending_refs`, `pending_by_type` (unique ids per STIX type), `requested`, `analyzed` and `level`) |
| `unresolved_reference` | a `_ref` / `_refs` value is not in the envelope and could not be resolved or is not permitted (`paths` says where it is, `additional_values` holds the id) |
| `missing_relationship` | a relationship coverage requirement is not met |
| `extra_relationships` | an object has more relationships of a rule than its `source_max` or `target_max` (`stix_ids` is the object, `additional_values` lists every counted relationship, `details.side` is `source` or `target`) |
| `forbidden_relationship` | `source_additional` / `target_additional` or `allow_additional_relationships` was violated |
| `missing_embedded` | an embedded reference is missing or does not cover its targets (for `covered`, `details.sources` lists the objects that could reference them) |
| `forbidden_embedded` | an embedded reference holds a value that is not permitted, or has the wrong shape |

`stix_ids` lists the objects at fault: one for most errors, every counted object for `extra_matches`, and none when something is missing from the document as a whole (`missing_type`, `no_match`, a `covered` `missing_embedded`) or it is over `max_objects`. Objects that are only involved, or could be part of a fix, stay in `details`. `rule_name` always names a rule in the template; it is empty when a type limit or a profile-wide setting is behind the error.

Errors name the rules they refer to (`rule_name`, `matched_rule`, `closest_rules[].rule_name`) rather than copying them. Names are for display and can repeat, so every rule also has a unique internal key, `<type> <count>`, counting from 1 in template order: `identity 2`, `relationship 1`, `embedded reference 1`. Errors carry it as `rule_key` (also in `closest_rules[]`); look the rule up with `validator.rule_by_key[error.rule_key]`, and get a loaded rule's key with `validator.rule_key(rule)`. Before `validate_stix_document` returns, one final pass fills in `related_errors` on every error: the positions in the returned list of the other errors that involve any of the same objects. For example, an `unmatched_object` and a `no_match` whose candidates include that object point at each other, because fixing the object can clear both.

## Tests

```bash
python -m pytest validator
```

- `validator/test_validator.py` checks the original profiles in `examples/profiles` against `examples/stix` and the CLI.
- `validator/test_cases.py` runs every case folder in `examples/cases` (see `examples/README.md`) and unit tests for recursive resolution.
- `validator/test_public_api.py` covers `matches`, the rule matching helpers, `id_rule_failures`, the error links, the ids in error details and the template `name` / `description`.
