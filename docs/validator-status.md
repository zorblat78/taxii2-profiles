# STIX Template Validator: implementation status

Updated 2026-12-05. This describes the code as committed after the validator plan (`validator-plan.md`) and Jeff's follow-up requests were implemented.

**How to check it.** From the repo root, run `python -m pytest validator`. All 338 tests pass:
- 21 in `validator/test_validator.py`: the original profile and envelope tests, plus the CLI tests.
- 302 in `validator/test_cases.py`: 222 case runs across the 63 folders in `examples/cases`, plus 80 unit and example checks for resolution, batched lookups, limits, the local folder store, the STIX id format and STIX spec validation.
- 15 in `validator/test_public_api.py`: `matches`, the rule matching helpers, the ids and rule failures in error details, the error links, and the template `name` and `description`.

Legend: **Done** means it works as described and has at least one test. **Open** means it is not built yet.

## Summary

| Area | Status |
|---|---|
| Template schema validation (README step 1) | Done |
| Object set building and external resolution | Done (placeholder and local folder stores), TAXII store open |
| Unresolved references (`unresolved_object_behavior`) | Done |
| Resolution limits (`max_depth`, `max_objects`) | Done |
| Object limits by type (steps 2 and 3) | Done |
| ID map rules and `id_required` (step 4) | Done |
| Property rules (all five types) | Done |
| Relationship rules (step 5) | Done |
| Embedded / referenced object rules (step 6) | Done |
| Structured error reporting | Done |
| CLI | Done |
| Library API and READMEs | Done |
| STIX spec validation (stix2-validator) with extension schemas | Done |

## Validation pipeline

`validate_stix_document` runs these steps in order. It accepts a TAXII envelope, a bundle or a plain list of objects (case `V1_input_shapes`).

| Step | What it does | Cases |
|---|---|---|
| 0. Object limit | An envelope with more than `max_objects` objects is rejected with a single `object_limit_exceeded` error before anything else runs. | D2 |
| 0b. STIX spec | Every envelope object is checked with stix2-validator against the STIX 2.1 schemas and MUST rules, and, with an extension folder (`--extensions` / `extension_dir`), against the schemas of the extensions it uses. It also checks that an `impact`'s `impact_category` matches its category extension (`<category>-ext` present, and no other defined category extension). Problems raise `invalid_stix` and stop validation. Resolved objects are checked the same way after step 2. Schema `$ref`s to raw.githubusercontent.com resolve from local files (bundled core schemas and the extension folder), so no network is needed. The incident extension suite is in `extensions/incident-ef7`, copied unchanged from oasis-open/cti-stix-common-objects. | S1, P2 |
| 1. Template | The template is validated against `schema.json` when the validator is built. The checks are: type `min_count` is at least the sum of its rule `min_count`s, a rule `max_count` is not above its type's `max_count`, `relationship` is not used as an `object_limits` key, and unknown keys are rejected. A bad template raises `jsonschema.ValidationError`. | T1–T9 |
| 2. Object set | Every `_ref` and `_refs` value is collected, at any depth and inside extensions, from envelope objects. This covers `object_refs`, `created_by_ref`, `object_marking_refs`, `sighting_of_ref` and the rest, not only relationship `source_ref` / `target_ref`. A value counts as a reference only if it is a whole STIX id: lowercase type segments separated by single hyphens (digits allowed after the first letter, for `ipv4-addr` and `x509-certificate`), then `--`, then a UUID (`is_stix_id` in `validator/ObjectStore.py`, shared with the folder store). When `resolve_external` is true, ids that are not in the envelope are looked up in the object store one level at a time: every unknown id at a level is gathered first, into a set of ids per STIX type (`Dict[str, Set[str]]`, so ids are deduplicated and counted per type), and fetched in one `get_many` call, so nothing waits on a lookup per id. Each id is asked for at most once. This repeats up to `max_depth` levels and has cycle protection. Before each lookup, the batch size (the most it can return) is added to the objects already collected; if that would pass `max_objects`, the document is rejected without calling the store. Resolved objects are validated and counted like envelope objects. | U2, D1, D3, D4 |
| 3. Unresolved references | Handled by the top-level `unresolved_object_behavior`. Unset means everything must be in the envelope or resolvable. `forbidden` rejects any unresolved reference. `allowed` accepts it if no type or relationship rule requires the object. `counted` accepts it and counts it toward limits. Rejections raise `unresolved_reference`. | U matrix (72 runs) |
| 4. Type limits | Covers `allow_additional`, type `max_count` (one error per type, not one per extra object) and type `min_count`. Relationships are exempt. | L1–L5 |
| 5. ID map rules | Rules are checked in order and the first match wins. The step covers rule `min_count` / `max_count` (`min_count` defaults to 1, as in the schema), `required_extensions` and property rules. `id_required` rejects objects that match no rule (`unmatched_object`). | R1–R5 |
| 6. Property rules | Five rule types: `enum`; `string_array` (`elements`, `required`, `allow_additional`); `referenced_type` (exact type match, `value` or `values`); `reference_list` (`required_matches`, `allow_additional`); and `object_array` (`object_rules`, `allow_additional`). A missing property fails the rule. | P1–P6 |
| 7. Relationship rules | Covers `relationship_type`, explicit or rule-based `source_ids` / `target_ids`, and `full` / `covered` / `partial` coverage for each source and target. It also covers `allow_passthrough`, `source_additional` / `target_additional`, `source_max` / `target_max`, `allow_additional_relationships`, relationship property rules, and assigning rule ids from fallback rules. | X1–X12 |
| 8. Embedded references | `list` and `single` rule types, `full` / `covered` / `partial` coverage, `optional`, `allow_additional`, paths through extensions, and relationship ids as targets. | E1–E11 |

## Object stores (`validator/ObjectStore.py`)

| Store | Status | Notes |
|---|---|---|
| `ObjectStore` interface | Done | `get(stix_id) -> dict or None`, and `get_many(ids) -> {id: object}`, which the validator calls once per level. The default `get_many` calls `get` for each id; a remote store overrides it to fetch in bulk or in parallel. |
| `NullObjectStore` | Done | This is the default. It resolves nothing, so `resolve_external` can be switched on and off and every unresolved behaviour can be tested. |
| `LocalFolderObjectStore` | Done | Reads `<folder>/<STIX id>.json`, where the file holds the object, or a bundle, envelope or list that contains it. Only well-formed `type--UUID` ids are looked up, so a reference cannot read outside the folder. A missing file, bad JSON or a mismatched id counts as not found. Used by `local_store_dir=` and CLI `--store-dir`. The case tests resolve through each case's `cache/` folder. |
| `ChainedObjectStore` | Done | Tries stores in order, sending each store one batch of the ids the earlier stores did not have. It is used automatically when both `local_store_dir` and `object_store` are passed, with the folder first. |
| TAXII-backed store | **Open** | It should take TAXII client arguments (server, API root, collection, credentials) and implement `get_many` as one request per level (TAXII 2.1 `match[id]` with a comma-separated list, paged), or as parallel requests. |
| Cache write-back | **Open** | Objects fetched from TAXII should be written to the local folder so later runs find them there. |

## Resolution limits

| Setting | Default | Notes |
|---|---|---|
| `max_depth` / `--max-depth N` | 1 | The number of reference levels that are resolved when `resolve_external` is true. 0 resolves nothing. Must be a whole number of 0 or more. |
| `max_objects` / `--max-objects N` | no limit | The most objects, envelope plus resolved, that are analyzed. Must be 1 or more. Exceeding it raises `object_limit_exceeded`, and `details.stage` is `envelope` or `resolution`. At the resolution stage the check runs before each lookup, counting every id in the batch, so a lookup that could pass the limit is never made; `details` lists `pending_refs`, `pending_by_type` (unique ids per STIX type), `requested`, `analyzed` and `level`. |

Invalid values raise `ValueError` in the library and exit with code 2 on the CLI. The same applies to a `--store-dir` folder that does not exist.

## CLI (`validator/helpers/validate.py`)

Done. The options are `-s`, `-t`, `-d`, `-v` (structured details for each error), `--json`, `--max-depth`, `--max-objects` and `--store-dir`. The output uses ✓ / ✗ markers and falls back to ASCII on consoles that cannot show them. Exit codes: 0 pass, 1 validation failure, 2 bad arguments. Template errors are reported on their own, without a misleading "VALID" line.

## Error reporting (`validator/ProfileValidationError.py`)

Done. The error types are `missing_type`, `forbidden_type`, `extra_matches`, `no_match`, `unmatched_object`, `object_limit_exceeded`, `unresolved_reference`, `missing_relationship`, `extra_relationships`, `forbidden_relationship`, `missing_embedded` and `forbidden_embedded`. `to_dict()` and equality include `missing_references` and `additional_values`. The `forbodden_relationship` typo and the mutable default arguments are fixed.

Errors carry the ids a tool needs to suggest a fix: `no_match` has `details.candidates` (each other object of the type, with the rule that claimed it and the checks of this rule it fails), `unmatched_object` has `details.closest_rules` (each rule for the type with the checks it fails), `extra_matches` lists every counted object in `stix_ids`, `extra_relationships` lists every counted relationship in `additional_values`, and a `covered` `missing_embedded` has `details.sources`. Errors name rules, not copies of them, and carry each rule's unique `rule_key` (`identity 2`), so a tool looks rule details up by key. A final pass before errors are returned fills in `related_errors` (positions of the other returned errors that involve any of the same objects), so an `unmatched_object` and the `no_match` it could satisfy point at each other. Messages are unchanged.

## Public helpers and template labels

Done. `validate_stix_document` keeps the rule matches it worked out in `validator.matches`, so tools need no second matching run. `match_rules(document)` reports which rule each object matches (steps 4 and 5, without validating or resolving), and `property_rule_holds`, `relationship_matches_rule` and `types_for_rule_ids` expose single checks. Templates may carry an optional `name` and `description` (schema and `validator.name` / `validator.description`); they do not affect validation (case T10). The example profiles have both. The example web app in `webapp/` uses all of these.

## Examples and tests

- `examples/profiles` and `examples/stix` hold the original three profiles and three envelopes. The identities in both incident envelopes have a `cage_code` external reference, because the "Impacted Organizations" `object_array` rule is now enforced.
- Every `impact`, `event` and `task` object in the examples declares its extension definition from the incident extension suite, and every `impact` also carries its category extension (for example `availability-ext`). A test scans all example files for this, so the spec check validates them against the extension schemas.
- `examples/cases/<id>/` holds one feature per folder: a profile, the documents, an `expected.json` that lists runs and expected results, and a `cache/` folder where objects need to resolve. `examples/README.md` explains the format and lists every case. `examples/mapping.md` maps the original examples to cases.
- `validator/test_cases.py` turns every run into a pytest test, so adding a case folder adds tests without code changes.

## Choices made while implementing (easy to change)

- Unresolved references raise their own error type, `unresolved_reference`, which names the referring object and the property path.
- An `id_map` rule without `min_count` defaults to 1, matching the schema. The old code used 0.
- A rule `max_count` of `null` under a bounded type is allowed, because the type limit still applies.
- `referenced_type` accepts `value` (one type) or `values` (several).
- `source_additional` / `target_additional` only reject a relationship that no rule matches, so a later fallback rule can still accept it.
- STIX spec validation uses `stix2-validator` 3.3.2 (it now installs cleanly). It is on by default; `--no-stix-validation` / `stix_validation=False` turns it off. Its warnings (for example open-vocabulary values) are not reported, only errors.
- The supported Python version is 3.9+, and the dependencies are in `validator/requirements.txt` (`jsonschema`, `stix2-validator`, `pytest`).

## Still open

1. **TAXII-backed object store**, sitting behind the local cache folder in a `ChainedObjectStore`, with a bulk `get_many`. It should get CLI options for the server, API root, collection and credentials.
2. **Cache write-back**, so objects fetched over TAXII are saved to the local folder as `<STIX id>.json`.
3. **Spec validation speed.** stix2-validator rebuilds its schema validators for every object, so spec validation is the slowest step (roughly a few milliseconds per object). Caching validators per type would need changes in stix2-validator or a wrapper around its internals.

The pre-implementation review from 2026-12-04, with its line-by-line findings, is in the history of this file. Every item it marked Missing, Partial or Broken has been addressed, and each one has a case in `examples/cases`.
