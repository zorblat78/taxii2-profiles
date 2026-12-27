# Implementation update (2026-12-05)

The plan below has been implemented. All 318 tests pass (`python -m pytest validator`): 20 in `test_validator.py` (original profiles plus CLI) and 298 in `test_cases.py` (219 case runs across 62 folders in `examples/cases`, plus resolution, batching, limit, local store, STIX id format and spec validation unit tests).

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
- STIX spec validation: originally removed because `stix2-validator` would not install; it now installs and is turned on (see `validator-status.md`).
- Existing examples changed: the identity in `incident_ransom_report.json` and `incident_ransom_no_report.json` now has a `cage_code` external reference. `object_array` rules are now enforced, and without it the "CAGE Identity" rule correctly fails.

**Still open:**
- TAXII-backed store, to sit behind the local cache folder in a `ChainedObjectStore`, and writing fetched objects back to the cache.
- `validator/temp.json` is unused scratch data and can be deleted.

---

# STIX Template Validator: plan for gaps and examples

Companion to `validator-status.md`. Each phase lists the code work, then the example cases that prove it. The suggested order is to add a phase's examples first (they should fail), then fix the code until they pass.

## Decisions needed before Phase 3

1. **Relationships that point outside the envelope.** *Decided (Jeff, 2026-12-05):* a top-level `unresolved_object_behavior` setting next to `resolve_external`, with three options. Unset means everything must be in the envelope (or resolvable). See "Unresolved object behavior" under Phase 3. The leftover `report--44ad... -> incident` relationship has been removed from `incident_ransom_no_report.json` (all 8 tests still pass).
2. **`resolve_external: true`.** *Decided:* the validator should try to resolve referenced objects that are not in the envelope, and only fall back to `unresolved_object_behavior` for those it cannot find. Resolved objects count toward type limits, so resolution runs as an early aggregation step with a pluggable object store (placeholder first). See Phase 3.
3. **Missing properties in property rules.** Recommendation: a missing property never matches, for every rule type (today `string_array`, `referenced_type` and `object_array` match on a missing property).
4. **`referenced_type.value`.** It is a single string in the schema, but the description says "one of the listed". Recommendation: change it to `values: [..]` like `reference_list`.
5. **STIX spec validation.** Either call `stix2validator` before profile checks, or drop the import. Recommendation: make it optional behind a flag, since `stix2-validator` pulls in `cpe`, which failed to build here.
6. **Short-circuit vs collect.** README says processing "ends" on some failures; the code collects errors per stage. Recommendation: keep stage gating and document it.

## Phase 0: hygiene (small, no behaviour change)

- Add `stix2-validator` to `requirements.txt` or remove the import (decision 5).
- Change "Python 3.7+" to 3.10+, or use `Union[...]`.
- Remove `print(obj)` from `_validate_embedded_references`; delete or move `validator/temp.json`.
- Fix the `forbodden_relationship` typo; use `None` defaults for list arguments in `ProfileValidationError`; include `missing_references` and `additional_values` in `to_dict()` and `__eq__`.
- README sync: CLI path, real library API, `embedded_references` name for step 6, example paths. Fill the root `README.md`. Rewrite `examples/README.md` to match the new layout below.
- Rename the duplicate `test_sightings_vs_report`.

## Phase 1: template loading and schema

Code:
- Move the rule `max_count` check inside the `for id_rule` loop, and treat a rule `max_count` of `null` under a bounded type as an error.
- Reset `object_property_map` and the other caches at the start of `_load_template`.
- Schema: `allowAdditionalProperties` to `additionalProperties`, `minContains` to `minItems`, `relationship_type` default to `null`, tidy the coverage descriptions (both say "Partial means...").
- Add `unresolved_object_behavior` to the schema and load it with `resolve_external` (see Phase 3).

Examples (template-only, expect a load error):

| Case | Template change | Expected |
|---|---|---|
| T1 | Unknown top-level key | schema error |
| T2 | `id_map` rule without `name` | schema error |
| T3 | Property rule with unknown `rule_type` | schema error |
| T4 | Property rule with an extra key | schema error (after keyword fix) |
| T5 | `object_limits.relationship` | schema error |
| T6 | Type `min_count` 1, rule `min_count`s sum to 2 | semantic error |
| T7 | Rule `max_count` 5 under type `max_count` 1, not the last rule | semantic error |
| T8 | `resolve_external: true` | loads, using the placeholder store when none is supplied |
| T8b | `unresolved_object_behavior` with an unknown value | schema error |
| T9 | Valid template | loads |

## Phase 2: object limits, ID rules and property rules

Code:
- Implement `id_required`: after all rules run, any object left in the type list for a type with `id_required: true` is an error (new error type, for example `unmatched_object`, with the object id).
- Emit one `max_count` error per type, with the final count.
- `string_array`: honour `elements`, `elements[].required` and `allow_additional`.
- `referenced_type`: exact type match, missing property fails, list of values (decision 4).
- `reference_list`: honour `allow_additional` and `required_matches`.
- `object_array`: read `object_rules`; each element must match at least one rule unless `allow_additional`; at least one element must match each rule; missing property fails.
- Optionally record, per object, which rule rejected it, so `no_match` errors can name the closest rule.

Examples (small purpose-built envelopes, one profile per case folder):

| Case | Feature | Accept | Reject (expected error) |
|---|---|---|---|
| L1 | `allow_additional: false` | only listed types | add a `malware` object (`forbidden_type`) |
| L2 | `allow_additional: true` | unlisted `malware` present | none |
| L3 | type `max_count: 1` | 1 incident | 2 incidents (`extra_matches`, found 2) |
| L4 | type `min_count: 2` | 2 impacts | 1 impact (`missing_type`) |
| L5 | relationships ignore type limits | relationships with `allow_additional: false` | none |
| R1 | first match wins | object matching rules A and B lands in A | B's `min_count: 1` then fails (`no_match`) |
| R2 | rule `min_count` | 1 match | 0 matches (`no_match`) |
| R3 | rule `max_count: 1` | 1 match | 2 matches (`extra_matches`) |
| R4 | `required_extensions` | incident with extension | incident without it (`no_match`) |
| R5 | `id_required` | every identity matches a rule | one identity matches nothing (new error) |
| P1 | `enum` | `impact_category: availability` | `integrity`; property missing |
| P2 | `string_array` | required label present | required label missing; extra label with `allow_additional: false`; non-string item; property missing |
| P3 | `referenced_type` | `created_by_ref` is an identity | ref is an `infrastructure`; value `"id"` vs `identity` (substring); property missing |
| P4 | `reference_list` | all `object_refs` allowed types | one disallowed type; `allow_additional: true` with fewer than `required_matches`; property missing |
| P5 | `object_array` | identity with `cage_code` external ref | only `duns`; no `external_references`; extra element with `allow_additional: false` |
| P6 | nested `object_array` | `kill_chain_phases` with matching `kill_chain_name` and `phase_name` | one inner property wrong |

## Phase 3: relationship rules

Code (in `_validate_relationships`):
- Fix `_convert_ids` to build and return the resolved id set without touching `all_obj_ids`.
- Check `relationship_type` before `property_rules` (null matches anything).
- Build coverage maps with a dict comprehension so each key has its own set.
- Assign rule `ids` to matched relationships in both branches.
- Track consumed relationships: remove a match from later rules unless `allow_passthrough` is true.
- After all rules, any unconsumed relationship is `forbidden_relationship` when `allow_additional_relationships` is false.
- `source_additional` / `target_additional`: for a relationship whose source matches but target does not (or the reverse), error unless allowed.
- `source_max` / `target_max`: count matches per source and per target.
- One error per missing id, carrying only its own missing set.
- Implement `resolve_external` and `unresolved_object_behavior` (below) for relationships whose `source_ref` or `target_ref` is not in the envelope.

### Unresolved object behavior

New top-level property in `schema.json`, next to `resolve_external`:

```json
"unresolved_object_behavior": {
  "type": "string",
  "enum": ["forbidden", "allowed", "counted"],
  "description": "How to treat a reference to an object that is not in the envelope and, when resolve_external is true, could not be resolved. If unset, every referenced object must be present (or resolvable)."
}
```

**Resolution order for a referenced id that is not in the envelope:**

1. If `resolve_external` is true, look the id up in the object store. If it returns the object, treat it as present (step 3). If not, it is unresolved.
2. If `resolve_external` is false, it is unresolved straight away.
3. A resolved object is a real object: property rules and extensions can be checked on it, so it can match ID rules and satisfy coverage. *Decided (Jeff):* resolved objects count toward type `min_count`/`max_count` like envelope objects.
4. An unresolved object is handled by `unresolved_object_behavior`:

| Value | Behaviour for an unresolved object |
|---|---|
| unset (default) | Rejected. Everything must be in the envelope, or resolvable when `resolve_external` is true. |
| `forbidden` | Same as unset, stated explicitly. |
| `allowed` | Accepted only where it is not required and not forbidden by counts and type rules. It never satisfies coverage. Its type, read from the id prefix, must be permitted: not excluded by `allow_additional: false` and not over that type's `max_count`. It counts toward `source_max`/`target_max`. |
| `counted` | Treated as present for counts: it counts toward the type's `min_count`/`max_count` and can satisfy coverage when its id-prefix type carries one of the rule's ids. Property rules can't be checked, so it can only fill rules with no `property_rules` or `required_extensions`. |

**Building the object set (replaces the current direct load).** Because resolved objects count toward limits, resolution has to happen before the type stage:

1. Collect every id referenced by relationships (`source_ref`, `target_ref`) that is not in the envelope.
2. Pass them to a new `_build_object_set(envelope_objects, store)` function that returns the full object list plus a record of which ids were resolved and which stayed unresolved.
3. The function is recursive: each resolved object's own relationship refs go back through it, with a visited set to stop cycles and an optional depth limit.
4. `_load_objects_by_type` and everything after it run on that aggregated set, so resolved objects go through type limits, ID rules, relationships and embedded rules like any other object. Unresolved ids are handed to `unresolved_object_behavior`.

**Object store, now (placeholder).**
- Add a small store interface, for example `ObjectStore.get(stix_id) -> dict | None`, and a `NullObjectStore` that always returns `None`.
- `resolve_external: true` uses the store; `resolve_external: false` skips it entirely.
- With the placeholder nothing can resolve, so the point of this step is to prove the switch works: turning `resolve_external` on and off routes ids through the store, and every unresolved id produces the right error or behaviour for each `unresolved_object_behavior` value.

**Object store, later (full version).**
- A TAXII-backed store whose constructor takes the TAXII client arguments (server URL, API root, collection, credentials) and fetches objects by id.
- A generic local store / cache (for example a directory of JSON or an in-memory dict) checked before the TAXII store, with fetched objects written back to it.
- A chained store that tries each store in order, so callers can combine cache and TAXII.

**Implementation notes:**
- `counted` placeholders are added in the same aggregation step, so type counts already include them when the type stage runs.
- Endpoint matching: an unresolved endpoint matches by type only (null ids match anything; otherwise its prefix type must have an `id_map` rule that gives one of the rule's ids).
- New error detail `details.unresolved_ref` naming the id, so messages say which endpoint was missing.
- The same setting should apply to embedded references (for example `sighting_of_ref` pointing outside the envelope), so Phase 4 uses it too.

Examples (base: 2 incidents, 2 identities, 1 impact rule set):

| Case | Feature | Accept | Reject (expected error) |
|---|---|---|---|
| X1 | `relationship_type` | `impacts` | `related-to` (`missing_relationship`) |
| X2 | source `full` | both incidents impact both identities | one pair missing (`missing_relationship`, names the pair) |
| X3 | source `covered` | each incident has at least one | one incident has none |
| X4 | source `partial` | no relationships at all | none |
| X5 | target `full` and `covered` | mirror of X2 and X3 | mirror of X2 and X3 |
| X6 | null/null fallback assigns ids | embedded rule targeting the fallback id passes | fails if ids not assigned |
| X7 | `allow_passthrough` false | relationship satisfies rule 1 only | rule 2 requires it too (`missing_relationship`) |
| X8 | `allow_passthrough` true | same relationship satisfies rules 1 and 2 | none |
| X9 | `allow_additional_relationships: false` | every relationship matched by a rule | one unmatched `related-to` (`forbidden_relationship`) |
| X10 | `source_additional` / `target_additional` | allowed when true | incident to unlisted `malware` when false |
| X11 | `source_max: 1` | one `impacts` per incident | two (`forbidden_relationship`) |
| X12 | `property_rules` on relationships | `confidence` enum match | mismatch |
| X13 | default (unset), `resolve_external: false` | all endpoints in the envelope | relationship to an identity not in the envelope (`forbidden_relationship`, `unresolved_ref` set) |
| X14 | `forbidden`, `resolve_external: false` | same as X13 | same as X13 |
| X15 | `allowed`, not needed | rule is `partial`, unresolved target of an allowed type | none |
| X16 | `allowed`, needed for coverage | unresolved relationship plus an in-envelope one that satisfies `full` | only the unresolved relationship exists, so `full` is unmet (`missing_relationship`) |
| X17 | `allowed`, type rules | unresolved type listed and under its `max_count` | unresolved type has `max_count: 0`, or is unlisted with `allow_additional: false` |
| X18 | `counted` | unresolved identity counts toward identity `min_count: 1` and fills `full` coverage | pushes identity over `max_count: 1`; target rule has `property_rules`, so it can't be filled |
| X19 | `resolve_external: true`, placeholder store, unset behaviour | all endpoints in the envelope | relationship to an identity not in the envelope; store is queried and nothing resolves (`forbidden_relationship`, `unresolved_ref` set) |
| X20 | `resolve_external` on vs off, same envelope | both give the same result with the placeholder; a test double for the store records that it was called only when on | none |
| X21 | `resolve_external: true`, placeholder, `allowed` | unresolved relationship not required | unresolved relationship required for coverage |
| X22 | `resolve_external: true`, placeholder, `counted` | unresolved placeholder fills a count | placeholder exceeds `max_count` |
| X23 (later) | dict-backed test store | resolved identity matches the CAGE rule and counts toward identity `min_count` | resolved identity pushes identity over `max_count`; resolved identity lacks a CAGE code |
| X24 (later) | recursive resolution | resolved object's own relationship resolves a second object | cycle between two resolved objects terminates and reports once |

## Phase 4: embedded references

Code (in `_validate_embedded_references` and `_process_embedded_references`):
- `single`: add the field value itself (fixes the crash) and wrap it in a list for the forbidden-values report.
- Replace `break` on a missing required field with `continue`.
- Coverage error: no `obj` leak, set `obj_type` from the rule's source objects, list missing values.
- `full` failures report `missing_embedded` with the missing values instead of an empty `forbidden_embedded`.
- Treat a non-list field under `list` as its own error.

Examples (base: the sighting profile and `observed_data_report`):

| Case | Feature | Accept | Reject (expected error) |
|---|---|---|---|
| E1 | `list` + `covered` | every SCO referenced | one SCO unreferenced (`missing_embedded`) |
| E2 | `list` + `full` | incident lists every impact | one impact missing |
| E3 | `list` + `partial` | subset referenced | none |
| E4 | `single` + `covered` | each attack referenced by a sighting | one attack unreferenced |
| E5 | `single` + `full` | (needs a target set of size 1) | crash today, expect clean error |
| E6 | `single` forbidden | ref to an attack pattern | ref to an identity with `allow_additional: false` (values listed whole) |
| E7 | `optional: true` | field absent | none |
| E8 | `optional: false` | field present | first object missing the field and a later object also wrong (both reported) |
| E9 | `allow_additional: true` | extra ref outside targets | none |
| E10 | path through extension | incident extension `impact_refs` | wrong path |
| E11 | targets are relationship ids | report `object_refs` cover every `impacts` relationship | one relationship not referenced |

## Phase 5: envelope shapes, CLI and errors

Code:
- CLI: add `-v` (print rule matches), show template errors as a list, only print VALID when it is, add ✓ / ✗, and optionally `--json` output from `to_dict()`.
- Library: if keeping the README's convenience API, add a thin wrapper; otherwise update the README.

Examples:

| Case | Input | Expected |
|---|---|---|
| V1 | TAXII 2.1 envelope `{"more": false, "objects": [...]}` | same result as bundle |
| V2 | bare list of objects | same result |
| V3 | empty `objects` | reject when any `min_count` > 0 |
| C1 | CLI valid template and document | exit 0, ✓ lines |
| C2 | CLI invalid template | exit 1, schema errors listed |
| C3 | CLI rejected document | exit 1, numbered errors |

## Examples layout and test harness

Today there are three profiles and three envelopes cross-mapped in `mapping.md`, with hand-written tests. To scale to the roughly 60 cases above:

```
examples/
  profiles/            existing three profiles (keep)
  stix/                existing three envelopes (keep)
  mapping.md           keep, or generate from the manifests
  cases/
    L1_allow_additional_false/
      profile.json
      accept_listed_only.json
      reject_unlisted_malware.json
      expected.json    {"accept_listed_only.json": {"result": "accept"},
                        "reject_unlisted_malware.json": {"result": "reject",
                          "errors": [{"error_type": "forbidden_type", "obj_type": "malware"}]}}
    ...
```

- Name folders by the case ids above so a failure points straight to the status row.
- One parametrized pytest walks `examples/cases/*/expected.json` and asserts the result plus a subset match on each expected error's fields, which keeps tests stable when messages change.
- Template-only cases (T1 to T9) use `"result": "template_error"`.
- Cases that use `resolve_external` with resolvable objects add a `cache/` folder of `<STIX id>.json` files and set `"cache": "cache"` in `expected.json`. Without it they run against the placeholder.
- Build envelopes from a shared set of base objects (one incident, two identities, the five impacts, the sighting chain), copying just what each case needs, so every file stays short enough to read.
- Mark cases for unimplemented features `xfail` until their phase lands, so the suite stays green while showing what is left.

## Suggested order and size

| Phase | Work | Rough size |
|---|---|---|
| 0 | Hygiene and README | small |
| Harness | `cases/` layout and parametrized test | small |
| 1 | Template loading and schema | small |
| 2 | ID and property rules, `id_required` | medium |
| 3 | Relationship rules | large (most missing features live here) |
| 4 | Embedded references | medium |
| 5 | Envelope, CLI and errors | small |
