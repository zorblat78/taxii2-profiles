# Examples

There are two kinds of examples.

- `profiles/` and `stix/` hold realistic templates and envelopes (a ransomware incident and a set of sightings). `mapping.md` lists which envelope each profile should accept, and `validator/test_validator.py` checks them. Both profiles also have a `question_order` and rule `description`s for the web app's guided builder. The incident profile ("Incident Report") requires a confidentiality impact on PII (a dotted `property_rules` key, `extensions.confidentiality-ext.information_type`) and an availability impact; other confidentiality impacts, external, integrity, economic, physical and traceability impacts, events and tasks are optional, and its subquestions also ask the optional properties of each object; its `scale_mappings` give `confidence`, `criticality` and `availability_impact` named levels (see "Scales in the Incident Report profile" below); the sighting profile's report has a catch-all id_map rule so it can be listed there.
- `cases/` holds small, focused cases, one folder per feature. Each folder has a template (`profile.json`, or several `profile_*.json`), the envelopes to check, and an `expected.json` that says whether each envelope should be accepted or rejected and which errors are expected. `validator/test_cases.py` runs every folder automatically, so adding a folder adds tests.

Case ids match the rows in `docs/validator-plan.md`: T template loading, L type limits, R id_map rules, P property rules, X relationship rules, U `resolve_external` and `unresolved_object_behavior`, D resolution depth and object limits, E embedded references, V input shapes.

## expected.json format

```json
{
  "description": "What the case shows",
  "profile": "profile.json",
  "cache": "cache",
  "runs": [
    {"document": "accept.json", "result": "accept"},
    {"document": "reject.json", "result": "reject",
     "errors": [{"error_type": "no_match", "rule_name": "subject"}],
     "exact_error_count": 1},
    {"document": null, "result": "template_error", "contains": "text in the error"}
  ]
}
```

- `errors` entries are matched as subsets of `ProfileValidationError.to_dict()`; inside `details` only the listed keys are compared.
- A run can name its own `profile` and pass validator arguments in `options` (for example `{"max_depth": 2, "max_objects": 10}`). Every run is checked against the STIX 2.1 specification with the extension schemas in `extensions/`; `{"stix_validation": false}` turns that off for a run that tests a template rule on deliberately invalid STIX, and `{"extension_dir": null}` runs without the extension schemas. `cache` names a folder of `<STIX id>.json` files that the validator can resolve from (passed as `local_store_dir`, the same as `--store-dir` on the command line); a run can name its own `cache`. `store_called` checks whether the store was queried, and `store_batches` lists the ids asked for in each lookup, one list per lookup (order inside a lookup is ignored).

Example objects of the types defined by the incident extension suite (`impact`, `event`, `task`) always declare their extension definition in `extensions` (with `extension_type: new-sdo`), and every `impact` with an `impact_category` also carries the matching category extension (for example `availability-ext`). `test_examples_declare_extension_definitions` in `validator/test_cases.py` checks every example file for this.

## Cases

| Case | Runs | Description |
|---|---|---|
| `D1_resolve_max_depth` | 3 | max_depth limits how many levels of references are resolved (default 1). The envelope holds only a report that references an incident in the store; that incident's created_by_ref points at an identity also in the store. Depth 1 resolves the incident but not its author, depth 2 resolves both, depth 0 resolves nothing. |
| `D2_max_objects_envelope` | 3 | max_objects caps how many objects are analyzed. An envelope with more objects is rejected before any rule runs. The default is no limit. |
| `D3_max_objects_resolution` | 3 | Resolved objects count toward max_objects. Before each lookup the validator checks whether the objects already collected plus every id in the batch (the most the lookup could return) would pass the limit; if so it rejects the document without calling the store. |
| `D4_batched_lookups` | 5 | Lookups are batched one level at a time. The report references two incidents and its author (the author twice); all three are fetched in one lookup. Both incidents name the same author, which is fetched once in a second lookup. An id that is not in the cache is part of the same first batch and ends up unresolved. With max_objects set, a batch is only requested if every id in it could fit: the check counts ids asked for, not ids that turn out to exist. |
| `E10_path_through_extension` | 2 | property_paths entries can go through extensions, as in basic_incident_schema. |
| `E11_relationship_targets` | 2 | Embedded rules can target relationship ids assigned by relationship_rules. |
| `E12_multiple_property_paths` | 4 | property_paths with several paths: coverage uses the union of references across them, so every file must be a malware analysis's sample_ref or in its analysis_sco_refs, or both (recursive analysis). |
| `E1_list_covered` | 2 | list + covered: every target must be referenced by at least one source object. |
| `E2_list_full` | 2 | list + full: every source object must reference every target. |
| `E3_list_partial` | 2 | list + partial: a subset is fine, but with allow_additional false every value must be a target. |
| `E4_single_covered` | 2 | single + covered: every attack pattern must be the sighting_of_ref of some sighting. |
| `E5_single_full` | 2 | single + full: reports missing targets instead of crashing. |
| `E6_single_forbidden` | 2 | single with allow_additional false: a reference outside the targets is reported whole. |
| `E7_optional_true` | 1 | optional true: objects without the field are skipped. |
| `E8_optional_false` | 2 | optional false: every object missing the field is reported, not just the first. |
| `E9_allow_additional_true` | 1 | With allow_additional true, values outside the targets are fine. |
| `L1_allow_additional_false` | 2 | With allow_additional false, types not in object_limits are rejected. |
| `L2_allow_additional_true` | 1 | With allow_additional true, unlisted types are fine. |
| `L3_type_max_count` | 2 | Type max_count is enforced and reported once with the final count. |
| `L4_type_min_count` | 2 | Type min_count is enforced. |
| `L5_relationships_ignore_type_limits` | 1 | Relationships are not subject to allow_additional or object_limits. |
| `P1_enum` | 3 | enum: the property must be one of the values; a missing property never matches. |
| `P2_string_array` | 6 | string_array: required elements must be present, extra values rejected when allow_additional is false. A non-string role is also invalid STIX, so that run turns stix_validation off; a second run shows it rejected as invalid_stix. |
| `P2b_string_array_allow_additional` | 2 | string_array with allow_additional true accepts extra values. |
| `P3_referenced_type` | 3 | referenced_type: the _ref must point at the given type; a missing property never matches. |
| `P3b_referenced_type_exact` | 1 | referenced_type compares the whole type, not a substring ('ident' does not match 'identity'). values lists several types. |
| `P4_reference_list` | 2 | reference_list: every ref must be an allowed type unless allow_additional; a missing property never matches. |
| `P4b_reference_list_required_matches` | 2 | reference_list with allow_additional true needs at least required_matches allowed refs. |
| `P5_object_array` | 4 | object_array: each object rule must be met by some element (the CAGE identity rule from basic_incident_schema). |
| `P5b_object_array_no_additional` | 2 | object_array with allow_additional false rejects elements that match no object rule. |
| `P6_object_array_multi_property` | 2 | object_array elements must meet every property rule in an object rule. |
| `R1_first_match_wins` | 2 | Objects are assigned to the first rule they match only. |
| `R2_rule_min_count` | 2 | A rule's min_count is enforced. |
| `R3_rule_max_count` | 2 | A rule's max_count is enforced. |
| `R4_required_extensions` | 2 | Objects missing a required extension do not match the rule. |
| `R5_id_required` | 2 | With id_required, every object of the type must match some rule. |
| `S1_stix_spec_validation` | 11 | Every object is checked against the STIX 2.1 specification with stix2-validator before any template rule runs (on by default). Objects using the incident extension are also checked against extensions/incident-ef7. A bad extension value (in the incident extension, or in an impact's category extension such as availability-ext) is caught only when the extension folder is given; stix_validation false skips the check. Resolved objects are checked too. An impact's impact_category must match its category extension; a mismatch or a missing category extension is rejected as invalid_stix. |
| `T1_unknown_top_level_key` | 1 | Unknown top-level keys are rejected by the schema. |
| `T2_rule_missing_name` | 1 | Every id_map rule needs a name. |
| `T3_unknown_property_rule_type` | 1 | Property rules must use a known rule_type. |
| `T4_property_rule_extra_key` | 1 | Property rules may not carry unknown keys. |
| `T5_relationship_in_object_limits` | 1 | relationship cannot be an object_limits key; use relationship_rules. |
| `T6_type_min_below_rule_mins` | 1 | A type's min_count cannot be lower than the sum of its rules' min_counts. |
| `T7_rule_max_above_type_max` | 1 | A rule's max_count cannot exceed its type's max_count, for any rule (not only the last). |
| `T8_unresolved_behavior_unknown_value` | 1 | unresolved_object_behavior must be forbidden, allowed or counted. |
| `T9_valid_template` | 1 | A minimal valid template loads and accepts a matching envelope. |
| `T10_name_and_description` | 3 | A template may carry an optional name and description. They label the template and do not affect validation; name must be a non-empty string. |
| `U2_any_ref_property` | 18 | Every _ref and _refs property is collected for resolution, at any depth: object_refs, created_by_ref, object_marking_refs, refs inside extensions and embedded refs such as sighting_of_ref, not only relationship source_ref and target_ref. The test store can resolve the 'store attack' attack pattern only. |
| `U_resolve_external_matrix` | 72 | Every combination of resolve_external (unset, false, true) and unresolved_object_behavior (unset, forbidden, allowed, counted) against the same six envelopes. The cache folder (cache/) can resolve the 'store victim' identity but not the 'external victim'. Identity is limited to 1..2 objects so counting resolved and unresolved objects is visible. |
| `V1_input_shapes` | 5 | TAXII 2.1 envelopes, STIX bundles and plain object lists all validate the same way. |
| `X10_target_additional_false` | 2 | target_additional false: an impacts relationship from an incident to a non-victim is rejected. |
| `X10b_target_additional_true` | 1 | target_additional true allows it. |
| `X11_source_and_target_max` | 3 | source_max and target_max limit matching relationships per object. |
| `X12_relationship_property_rules` | 2 | property_rules apply to relationships too. |
| `X1_relationship_type` | 2 | relationship_type is part of the rule; a related-to relationship does not satisfy an impacts rule. |
| `X2_source_full` | 2 | source_coverage full: every incident must impact every victim. |
| `X3_source_covered` | 2 | source_coverage covered: every incident needs at least one matching relationship. |
| `X4_partial` | 1 | partial coverage on both sides requires nothing. |
| `X5_target_full` | 2 | target_coverage full: every victim must be impacted by every incident. |
| `X5b_target_covered` | 2 | target_coverage covered: every victim needs at least one matching relationship. |
| `X6_fallback_rule_assigns_ids` | 2 | A fallback rule (null source and target ids) assigns its ids, so embedded rules can target those relationships. |
| `X7_passthrough_false` | 1 | Without allow_passthrough, a relationship matched by one rule is not seen by later rules. |
| `X8_passthrough_true` | 1 | With allow_passthrough, the same relationship also counts for later rules. |
| `X9_allow_additional_relationships_false` | 2 | With allow_additional_relationships false, relationships matching no rule are rejected. |

## Scales in the Incident Report profile

| Scale | Used for | Based on | Numbers |
|---|---|---|---|
| `Admiralty Credibility` | `confidence` of the incident and the report | CISA, [Automated Indicator Sharing (AIS) Scoring Framework Used for Indicator Enrichment](https://www.cisa.gov/sites/default/files/publications/AIS%20Scoring%20Framework%20Used%20for%20Indicator%20Enrichment%20V1.0_508.pdf), v1.0, Table 4 | Official: the default values and ranges are CISA's (Improbable 10, 0–19 through Confirmed 90, 80–100); the profile names the second level "Doubtful" where CISA says "Doubtfully True". |
| `CISA NCISS priority` | `criticality` of the incident and of every impact | The priority levels of CISA's National Cyber Incident Scoring System, worded as in the [Federal Incident Notification Guidelines](https://www.cisa.gov/incident-notification-guidelines) (Baseline Negligible/White and Minor/Blue, Low/Green, Medium/Yellow, High/Orange, Severe/Red, Emergency/Black) | Not official: NCISS scores 0–100, but CISA does not publish the score bands for each level, so the ranges and default values here are this profile's own. |
| `US-CERT functional impact` | `availability_impact` | The US-CERT functional impact categories (definitions as in CISA's [Federal Incident Notification Guidelines](https://www.cisa.gov/incident-notification-guidelines)), with the STIX value and range table supplied for this project: Not Specified (no value: the property is left out, so it cannot be chosen for `availability_impact`, which STIX requires), No Impact 0 (0), No Impact to Services 5 (1–9), Minimal Impact to Non-Critical Services 15 (10–19), Minimal Impact to Critical Services 30 (20–39), Significant Impact to Non-Critical Services 50 (40–59), Denial of Non-Critical Services 65 (60–69), Significant Impact to Critical Services 75 (70–79), Denial of Critical Services / Loss of Control 90 (80–100). | As given in that table. |
