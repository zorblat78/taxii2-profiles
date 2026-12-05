# Implementation update (2026-12-05)

The plan in `validator-plan.md` has been implemented. The status tables below describe the code before this update. All 249 tests pass (`python -m pytest validator`): 17 in `test_validator.py` (original profiles plus CLI) and 232 in `test_cases.py` (202 case runs across 60 folders in `examples/cases`, plus resolution, limit and local store unit tests).

**Done:** every item in Phases 0 to 5, the `examples/cases` layout and the case-driven harness, plus Jeff's follow-ups:
- `resolve_external` and `unresolved_object_behavior` at the top level, with an object-set builder that runs before the type stage, so resolved and `counted` objects count toward limits.
- References are collected from every `_ref` and `_refs` property at any depth (including extensions), not only `source_ref` / `target_ref`. Resolved objects are scanned recursively up to `max_depth` levels, with cycle protection.
- `ObjectStore` interface with the `NullObjectStore` placeholder as the default. Case tests resolve through cache folders (see below); unit tests also use a dict-backed store that records calls.
- `U_resolve_external_matrix`: all 12 combinations of `resolve_external` (unset, false, true) and `unresolved_object_behavior` (unset, forbidden, allowed, counted) against six envelopes (72 runs). `U2_any_ref_property` covers refs outside relationships.

**Resolution limits (Jeff, 2026-12-05):**
- `max_depth` (validator argument and CLI `--max-depth`, default 1) caps how many levels of references are resolved when `resolve_external` is true. 0 resolves nothing. Invalid values raise `ValueError` (library) or exit with code 2 (CLI).
- `max_objects` (validator argument and CLI `--max-objects`, default no limit, positive integers only) caps how many objects are analyzed. An envelope over the limit is rejected before any rule runs, and resolution stops as soon as one more resolved object would pass it. Both raise the new `object_limit_exceeded` error.
- Cases `D1_resolve_max_depth`, `D2_max_objects_envelope` and `D3_max_objects_resolution`, plus unit and CLI tests. 235 tests pass in total.

**Local cache folder (Jeff, 2026-12-05):**
- `LocalFolderObjectStore` reads `<STIX id>.json` files from a folder. A file can hold the object itself, or a bundle, envelope or list that contains it. Only well-formed STIX ids are looked up, so an id can never point outside the folder. Missing, unreadable or mismatched files count as not found.
- `STIXTemplateValidator(..., local_store_dir=...)` and CLI `--store-dir DIR` use it. If an `object_store` is also passed, the folder is checked first (`ChainedObjectStore`). A folder that does not exist raises `ValueError` (library) or exits with code 2 (CLI).
- The case harness now resolves through cache folders: the four resolution cases (`U_resolve_external_matrix`, `U2_any_ref_property`, `D1_resolve_max_depth`, `D3_max_objects_resolution`) keep their objects in `cache/<STIX id>.json` instead of `store.json`, and pass the folder with `local_store_dir`, the same way a caller would. Unit and CLI tests cover the store directly. 249 tests pass in total.

**Choices made while implementing (easy to change):**
- Unresolved references raise a new error type, `unresolved_reference`, naming the referring object and the property path.
- An `id_map` rule with no `min_count` now defaults to 1, matching the schema default (the code used 0). All existing profiles set it explicitly.
- A rule `max_count` of `null` under a bounded type is allowed (the type limit still applies); only an integer above the type's `max_count` is an error.
- `referenced_type` accepts `value` (one type) or `values` (several).
- `source_additional` / `target_additional` only reject a relationship that no rule matches, so a later fallback rule can still accept it.
- `stix2validator` was imported but never called, and it needs a package (`cpe`) that failed to build here. I removed the import. STIX spec validation is not part of the validator.
- Existing examples changed: the identity in `incident_ransom_report.json` and `incident_ransom_no_report.json` now has a `cage_code` external reference. `object_array` rules are now enforced, and without it the "CAGE Identity" rule correctly fails.

**Still open:**
- TAXII-backed store, to sit behind the local cache folder in a `ChainedObjectStore`, and writing fetched objects back to the cache.
- `validator/temp.json` is unused scratch data and can be deleted.

---

# STIX Template Validator: implementation status

Reviewed 2026-12-04 against commit "Working through initial relationship testing logic" on `main`.

**How this was checked.** I read `validator/README.md`, `schema.json`, every file under `validator/` and `examples/`, then ran the existing suite and a set of probe scripts that change one thing at a time in the example envelopes. The existing suite passes (8 of 8, Python 3.11, with `stix2validator` stubbed because it is imported but never used). The probes are what surfaced most of the gaps below: several features look implemented but never actually reject anything.

Legend: **Done** works as described and has a test. **Partial** some of it works, or it works but is untested. **Missing** no code. **Broken** code exists but gives wrong results.

## Summary

| Area | Status |
|---|---|
| Template schema validation (step 1) | Partial |
| Object limits by type (steps 2 and 3) | Mostly done, needs tests |
| ID map rules (step 4) | Partial, `id_required` missing |
| Property rules used by ID and relationship rules | Partial, two of five broken |
| Relationship rules (step 5) | Broken, most options unimplemented |
| Embedded / referenced object rules (step 6) | Partial, `single` crashes |
| Structured error reporting | Mostly done |
| CLI | Partial, README out of date |
| Library API | Works, but README describes a different API |
| `resolve_external` | Missing: read but ignored; planned as a recursive object-set builder with a placeholder store first, TAXII and local cache stores later |

## 1. Template schema validation (README step 1)

| Task | Status | Evidence |
|---|---|---|
| Validate template against `schema.json` | Done | `_load_template` runs `Draft202012Validator` (`STIXTemplateValidator.py:69-75`). |
| Type `min_count` >= sum of rule `min_count`s | Done | `STIXTemplateValidator.py:83-97`. No example or test. |
| Rule `max_count` <= type `max_count` | Broken | The check at line 93 sits outside the `for id_rule` loop, so only the last rule is checked, and it treats a rule `max_count` of `null` as 0. Probe: a rule with `max_count: 5` under a type with `max_count: 1` loads without error. |
| Schema keyword correctness | Broken | The property rule definitions use `allowAdditionalProperties`, which is not a JSON Schema keyword, so extra keys are never rejected. `embedded_references.target_ids` uses `minContains` instead of `minItems`. `relationship_type` has a default of the string `"null"`. |
| Reject `relationship` as an `object_limits` key | Done | `patternProperties` `^(?!relationship).+` plus `additionalProperties: false`. No test. |
| `validate_template_schema()` reloads cleanly | Partial | It calls `_load_template` again without resetting `object_property_map`, so rules from an earlier template can linger. |

## 2. Object limits by type (README steps 2 and 3)

| Task | Status | Evidence |
|---|---|---|
| Read `object_limits` and `allow_additional` | Done | `STIXTemplateValidator.py:77-81`. |
| 3a. `allow_additional: false` rejects unlisted types | Done, untested | `_load_objects_by_type` lines 147-155. No example has an unlisted type: every type in the example envelopes is listed in both incident profiles. |
| 3b. Type `max_count` | Done | Lines 159-169. Only `max_count: 0` is tested (report in the no-report profile). When exceeded by more than one, it emits one error per extra object (probe returned "2 > 1" and "3 > 1" separately). |
| 3c. Type `min_count` | Done | Lines 171-182. Tested by `observed_data_report` against both incident profiles. |
| Relationships exempt from type limits | Done | Lines 147 and 161. |

## 3. ID map rules (README step 4)

| Task | Status | Evidence |
|---|---|---|
| Rules processed in order, first match wins | Done, untested | `_load_objects_by_id` pops each matched object (lines 194-219). No example has an object that could match two rules. |
| 4b. Rule `max_count` | Done, untested | Lines 230-237. |
| 4c. Rule `min_count` | Done, untested in isolation | Lines 222-229. Only fires indirectly today. |
| `required_extensions` | Done | Line 199. Exercised by the incident rule, but no reject case. |
| 4d. `id_required` | **Missing** | `id_required` is in the schema but never read in the code. Probe: setting `id_required: true` on `report` (which has no `id_map`) still accepts. |
| Stage gating | Done | ID matching and relationships only run if the type stage had no errors (line 127). |

## 4. Property rules (used by ID rules and relationship rules)

| Rule type | Status | Evidence |
|---|---|---|
| `enum` | Done | Line 275-276. Missing property fails (compares `""`). |
| `string_array` | Partial | Only checks every item is a string (line 278). Ignores `elements`, `elements[].required` and `allow_additional`. A missing property passes. |
| `referenced_type` | Broken | Uses substring matching (`ref_id in value`), so `"id"` matches `"identity"`. A missing property passes because `""` is in every string. |
| `reference_list` | Partial | Missing property fails and every ref must be in `values`. Ignores `allow_additional` and `required_matches`. |
| `object_array` | **Broken** | The code reads `property_rule["property_rules"]`, but the schema and both profiles use `object_rules`. The inner rules are never applied, so this always matches. Probe: an identity whose only external reference is `duns` still matches the "CAGE Identity" rule. The example identity has no `external_references` at all and still matches. `allow_additional` is ignored. |

## 5. Relationship rules (README step 5)

| Task | Status | Evidence |
|---|---|---|
| Relationships pulled out and indexed by source/target | Done | Lines 121-124. |
| Resolve `source_ids` / `target_ids` to objects | **Broken** | `_convert_ids` (lines 313-321) adds to `all_obj_ids` instead of `converted_ids` and returns the empty set. Any rule with explicit ids checks nothing. Probe: deleting the incident `impacts` identity relationship from `incident_ransom_report.json` is still accepted, although the rule says `source_coverage: full`. |
| `relationship_type` filter | **Missing** | The rule field is never read; only `property_rules` are checked. Probe: changing the relationship to `related-to` is still accepted. |
| `full` coverage | Broken | `dict.fromkeys(source_refs, set(target_refs))` shares one set across every key, so one relationship clears the requirement for all sources. Probe: two observed-data objects each linked to a different SCO pass a `full` rule. |
| `covered` coverage | Partial | Logic is right but unreachable for explicit ids because of `_convert_ids`. |
| `partial` coverage | Done | Nothing tracked, which is the intent. |
| Assign rule `ids` to matched relationships | Partial | Only happens in the explicit-id branch (lines 371-373). The null/null fallback rule never assigns its ids. |
| `allow_passthrough` | **Missing** | Not read. Matched relationships are never removed, so every rule sees every relationship (always passthrough). |
| `allow_additional_relationships` | **Missing** | Not read. The `forbidden_relationship` error type is defined but never raised. |
| `source_additional` / `target_additional` | **Missing** | Not read. |
| `source_max` / `target_max` | **Missing** | Not read. |
| Error detail | Partial | One error per missing id, but each carries the whole `missing_sources` dict rather than its own entry. |
| Unresolved references (`resolve_external` + `unresolved_object_behavior`) | **Missing** | Jeff decided on a top-level `unresolved_object_behavior` setting next to `resolve_external`; unset means everything must be present or resolvable. Neither is in the code; see Phase 3 of the plan. The leftover `report--44ad... -> incident` relationship was removed from `incident_ransom_no_report.json`. |

## 6. Embedded / referenced object rules (README step 6)

The README calls these `referenced_objects`; the schema and code call them `embedded_references`.

| Task | Status | Evidence |
|---|---|---|
| Rules processed in order, path lookup through nested keys | Done | `_get_referenced_field`; the incident profile uses a path through an extension. |
| `list` + `covered` | Done, untested | Probe: removing an SCO from `object_refs` is rejected correctly. |
| `list` + `full` | Done | Exercised by the incident profiles. Failure is reported as `forbidden_embedded` with no values, rather than as missing values. |
| `partial` | Done, untested | |
| `single` rule type | **Broken** | With `coverage: full` it crashes (`UnboundLocalError: item`, line 503). With a forbidden value it iterates the string, so the error lists characters (`-, 1, 2, ... t, y`). |
| `optional` | Partial | A missing required field `break`s out of the loop, so later objects under the same rule are never checked. |
| `allow_additional` | Done, untested | |
| Coverage error object | Broken | Uses the leftover `obj` from the loop (wrong type and no id) and prints it to stdout (`print(obj)` at line 472). |
| Targets that are relationship ids | Untested | The README says relationship ids are available to step 6. No example. |

## 7. Error reporting

| Task | Status | Evidence |
|---|---|---|
| Structured errors with type, rule, id, path, details | Done | `ProfileValidationError`. |
| Human readable messages | Done | `message` property. Messages say `'None'` when no id is set. |
| Serialization and equality | Partial | `to_dict()` and `__eq__` omit `missing_values` and `additional_values`. Mutable default arguments for both lists. |
| Error type list | Partial | Contains the typo `forbodden_relationship`; `forbidden_relationship` is never raised. |

## 8. CLI and library (README Usage)

| Task | Status | Evidence |
|---|---|---|
| CLI location | Mismatch | README says `python validate.py`; the script is `validator/helpers/validate.py`. |
| `-s`, `-t`, `-d` | Done | |
| `-v, --verbose` | **Missing** | Not defined, so argparse errors if it is passed. |
| Template validation output | Partial | Errors surface only as "Failed to initialize validator"; the "Template schema is VALID" line is printed unconditionally after that. |
| ✓ / ✗ markers, error paths, expected values | Missing | Plain text only. |
| Exit codes 0 / 1 | Done | |
| README examples paths | Wrong | `examples/basic_incident/...` does not exist; profiles live in `examples/profiles/`. |
| Library API in README | Wrong | README shows `from stix_validator import ...`, a one-argument constructor and `(is_valid, errors)` tuples from `validate_stix_document`. The real class needs `(schema, template)` and returns a list of `ProfileValidationError`. |
| STIX spec validation | Missing | `stix2validator` is imported but never called and is not in `requirements.txt`, so a clean install fails at import. |
| Python 3.7+ | Wrong | `List[...] | Dict[...]` in a signature needs 3.10+. |
| Repo hygiene | Partial | Root `README.md` is empty, `validator/temp.json` is scratch data, and `examples/README.md` describes a folder-per-schema layout that does not exist. |

## 9. Existing examples and tests

| Profile | Envelope | Expected | Test |
|---|---|---|---|
| basic_incident_schema | incident_ransom_no_report | reject (missing report) | yes |
| basic_incident_schema | incident_ransom_report | accept | yes |
| basic_incident_schema | observed_data_report | reject (missing types) | yes |
| basic_incident_schema_no_report | incident_ransom_no_report | accept | yes |
| basic_incident_schema_no_report | incident_ransom_report | reject (report max 0) | yes |
| basic_incident_schema_no_report | observed_data_report | reject | yes, twice (`test_sightings_vs_report` repeats it) |
| sighting | observed_data_report | accept | yes |

Every current reject case is decided in the type stage, so nothing today proves that ID rules, property rules, relationship rules or embedded rules can reject an envelope.
