# How the STIX template validator works

These diagrams follow `validator/STIXTemplateValidator.py` as it is now (the `_validate` steps and the
helpers each step calls), checked against `validator/README.md` and `docs/validator-status.md`.
Step numbers match the comments in the code. Boxes with double sides are errors. What the web app suggests
for each one is in `docs/webapp-fix-flow.md`.

## 1. Overall flow

```mermaid
flowchart TD
    A(["STIXTemplateValidator(schema, template, ...)"]) --> T1{"Template valid against schema.json?"}
    T1 -- no --> TX[["raise ValidationError"]]
    T1 -- yes --> T2{"Semantic checks pass?<br/>type min_count covers rule min_counts,<br/>rule max_count not above type max_count,<br/>min not above max, scale_mappings sane,<br/>question types fit stix_types.json when given"}
    T2 -- no --> TX
    T2 -- yes --> T3["Load template: object_limits, id_map rules,<br/>relationship_rules, embedded_references.<br/>Give every rule a unique key such as identity 2,<br/>map rule id to object types"]

    T3 --> V(["validate_stix_document(payload)"])
    V --> N["Normalize input: TAXII envelope, bundle,<br/>list of objects or single object"]
    N --> S0{"Step 0: more objects than max_objects?"}
    S0 -- yes --> E0[["object_limit_exceeded<br/>stage = envelope"]]
    S0 -- no --> S0b{"Step 0b: STIX 2.1 spec check<br/>stix2-validator + extension schemas"}
    S0b -- ok --> S1["Step 1: build object set<br/>resolve _ref / _refs level by level"]
    S0b -- errors --> E0b[["invalid_stix"]]
    S1 -- "batch would pass max_objects" --> E1[["object_limit_exceeded<br/>stage = resolution"]]
    S1 --> S1b{"Step 1b: spec check on resolved objects"}
    S1b -- errors --> E1b[["invalid_stix"]]
    S1b -- ok --> S2["Step 2: apply unresolved_object_behavior<br/>may add placeholders, or errors:<br/>unresolved_reference"]
    S2 --> S3["Step 3: sort by type, check type limits,<br/>relationships set aside. Errors: forbidden_type,<br/>extra_matches (type limit), missing_type"]
    S3 --> G1{"Any errors from step 2 or 3?"}
    G1 -- no --> S4["Step 4: id_map rules per type,<br/>first match wins, id_required. Errors: no_match,<br/>extra_matches (rule limit), unmatched_object"]
    G1 -- yes --> L
    S4 --> S5["Step 5: relationship rules. Errors:<br/>missing_relationship, extra_relationships,<br/>forbidden_relationship"]
    S5 --> LM["Keep the RuleMatches that steps 4 and 5<br/>filled in as self.matches"]
    LM --> G2{"Any errors from step 4 or 5?"}
    G2 -- yes --> L
    G2 -- no --> S6["Step 6: embedded references. Errors:<br/>missing_embedded, forbidden_embedded"]
    S6 --> L["Link errors: fill in related_errors<br/>(list positions) on every error"]
    L --> R2(["return errors<br/>empty list = valid"])
    E0 --> L
    E0b --> L
    E1 --> L
    E1b --> L
```

Steps 0, 0b, 1 and 1b stop at the first failure. Steps 2 and 3 collect all their errors, then stop.
Steps 4 and 5 always both run. Step 6 runs only when nothing else failed.

Error linking runs on every return path, including the early ones, because
`validate_stix_document` calls `_link_errors` on whatever `_validate` returned. `matches` is
reset to None at the start of every call and is only filled once step 5 has run, so it stays None
whenever the run returned before step 4.

`match_rules(document)` runs only the matching in steps 4 and 5 on the objects in the document. It drops
the errors those steps find, returns its own `RuleMatches` and leaves `self.matches` alone. The web app's
wizard uses it, because its unfinished documents usually fail an earlier step.

## 2. Building the object set and unresolved references (steps 1 and 2)

```mermaid
flowchart TD
    A["level = envelope objects, depth = 0"] --> B["Collect every STIX id held in a property ending<br/>in _ref or _refs, at any depth, including extensions"]
    B --> C{"Any ids not already present?"}
    C -- no --> DONE["Object set complete"]
    C -- yes --> D{"resolve_external true<br/>and depth below max_depth?"}
    D -- no --> U["All pending ids become unresolved"]
    D -- yes --> E{"collected + batch size<br/>above max_objects?"}
    E -- yes --> X[["object_limit_exceeded"]]
    E -- no --> F["object_store.get_many(batch)<br/>local folder first, then chained store"]
    F --> G["Found objects join the set<br/>and form the next level"]
    F --> U
    G --> H["depth + 1"] --> B
    U --> DONE

    DONE --> UB{"unresolved_object_behavior"}
    UB -- "unset or forbidden" --> UF[["unresolved_reference<br/>one per referring property,<br/>additional_values = the missing id"]]
    UB -- counted --> UC["Add placeholder: type + id only<br/>counts toward limits"]
    UB -- allowed --> UA{"Type permitted by allow_additional<br/>and still within max_count?"}
    UA -- yes --> UOK["Accepted, but can only match<br/>relationship endpoints by type<br/>and never satisfies coverage"]
    UA -- no --> UT[["unresolved_reference<br/>one per referring property,<br/>additional_values = the missing id"]]
```

## 3. Object type limits (step 3)

```mermaid
flowchart TD
    A["For each object"] --> B{"allow_additional false and type not<br/>in object_limits and not relationship?"}
    B -- yes --> E1[["forbidden_type<br/>one per object, not counted below"]]
    B -- no --> C["Group by type, counting resolved objects<br/>and placeholders too"]
    C --> D{"For each type: is its count valid?<br/>relationships have no max_count check"}
    D -- "Count above type max_count" --> E2[["extra_matches, one per type<br/>rule_name empty: the type's own limit<br/>stix_ids = every object of the type"]]
    D -- "Count below type min_count" --> E3[["missing_type<br/>rule_name empty"]]
    D -- "Valid" --> R["Relationships moved aside for step 5"]
```

## 4. id_map rule matching, first match wins (step 4)

```mermaid
flowchart TD
    A["For each type in object_limits:<br/>remaining = all objects of that type"] --> B["Next id_map rule, in template order"]
    B --> C["For each object still in remaining:<br/>failures = id_rule_failures(obj, rule)"]
    C --> D{"Placeholder object?"}
    D -- yes --> D1["Every required_extension and<br/>every property rule counts as failed"]
    D -- no --> E["missing_extensions = required ones it lacks<br/>failed_properties = property rules that<br/>do not hold, see diagram 5"]
    D1 --> F{"Both lists empty?"}
    E --> F
    F -- yes --> M["Match: give object the rule's ids,<br/>record this rule as its owner, and add it<br/>to RuleMatches under the rule's unique key"]
    F -- no --> NM["Keep (object, failures) as unmatched"]
    M --> C
    NM --> C
    C -- "all checked" --> K{"Matched count vs rule limits"}
    K -- "below min_count, default 1" --> E4[["no_match: candidates = this rule's<br/>unmatched objects, reusing the failures above.<br/>Objects an earlier rule claimed are left out"]]
    K -- "above max_count" --> E5[["extra_matches<br/>rule_name = the rule<br/>stix_ids = every object it matched"]]
    K -- ok --> RM
    E4 --> RM
    E5 --> RM
    RM["remaining = unmatched objects only,<br/>so later rules never see matched ones"] --> B
    B -- "no more rules" --> MR["Fill each candidate's matched_rule:<br/>the later rule that claimed it, or None.<br/>List what is left in remaining as unmatched in RuleMatches"]
    MR --> IR{"id_required true and<br/>objects left in remaining?"}
    IR -- yes --> E6[["unmatched_object for each, with closest_rules:<br/>id_rule_failures against every rule of the type,<br/>sorted by fewest failures"]]
    IR -- no --> NEXT["Next type"]
    E6 --> NEXT
```

A placeholder (an unresolved object kept under `counted`) can only match a rule with no required
extensions and no property rules. Each object is checked once per rule it reaches, and a `no_match`
reuses those results instead of checking its candidates again. Because earlier rules' objects are
never candidates, a candidate's `matched_rule` can only name a later rule.

## 5. Property rules (used by id_map rules, relationship rules and object_array)

```mermaid
flowchart TD
    A["property_rule_holds(obj, key, rule)"] --> B{"key is a property of obj?"}
    B -- yes --> V["value = obj[key]"]
    B -- no --> C{"key has dots and the dotted path<br/>resolves through nested objects?"}
    C -- yes --> V
    C -- no --> F[["false: a missing property never matches"]]
    V --> T{"rule_type"}
    T -- enum --> P1["value is one of values"]
    T -- string_array --> P2["list of strings, has every required element,<br/>and unless allow_additional nothing outside elements"]
    T -- referenced_type --> P3["value is a STIX id whose type<br/>exactly equals value or is in values"]
    T -- reference_list --> P4["list of ids; at least required_matches, default 1,<br/>have an allowed type, and unless<br/>allow_additional all of them do"]
    T -- object_array --> P5["list of objects; every object_rule is met by<br/>some element, and unless allow_additional<br/>every element meets some object_rule"]
    T -- unknown --> F
    P5 -. "each object_rule checks its own<br/>property_rules recursively" .-> A
```

## 6. Relationship rules (step 5)

```mermaid
flowchart TD
    A["available = all relationships"] --> B["Next relationship rule, in template order"]
    B --> C["source_set / target_set = STIX ids that matched the<br/>rule's source_ids / target_ids in step 4 or in an<br/>earlier relationship rule; null means any object"]
    C --> D["For each relationship in available"]
    D --> E{"relationship_type matches if set,<br/>and property rules hold?"}
    E -- no --> D
    E -- yes --> F{"source in source_set?<br/>target in target_set?<br/>allowed unresolved ids match by type only"}
    F -- both --> M["Match"]
    F -- "source only" --> FA{"target_additional?"}
    F -- "target only" --> FB{"source_additional?"}
    FA -- no --> V1["Note violation: target_additional"]
    FB -- no --> V2["Note violation: source_additional"]
    FA -- yes --> D
    FB -- yes --> D
    V1 --> D
    V2 --> D
    F -- neither --> D
    M --> D
    D -- "all checked" --> G["Give matches the rule's ids and add them to<br/>RuleMatches under the rule's unique key.<br/>Unless allow_passthrough, remove them from available"]
    G --> H{"Coverage for each side"}
    H -- covered --> H1["every object on this side has<br/>at least one matching relationship"]
    H -- full --> H2["every object on this side relates<br/>to every object on the other side"]
    H -- partial --> H3["nothing required"]
    H1 -- gap --> E1[["missing_relationship"]]
    H2 -- gap --> E1
    G --> I{"More matches for one source than source_max,<br/>or for one target than target_max?"}
    I -- yes --> E2[["extra_relationships, one per object and side<br/>stix_ids = the object over its limit<br/>additional_values = every counted relationship<br/>details.side = source or target"]]
    G --> B
    B -- "no more rules" --> J["For each relationship no rule matched"]
    J --> K{"Has a noted additional violation?"}
    K -- yes --> E3[["forbidden_relationship<br/>rule_name = the rule it nearly fits<br/>reason = source_additional / target_additional"]]
    K -- no --> L{"allow_additional_relationships false?"}
    L -- yes --> E4[["forbidden_relationship<br/>rule_name empty, reason = unmatched"]]
    L -- no --> OK["Accepted"]
```

Relationships that touch an allowed unresolved object count as matches but never satisfy coverage.

## 7. Embedded references (step 6)

```mermaid
flowchart TD
    A["Next embedded_references rule"] --> B["targets = STIX ids that matched target_ids<br/>in step 4 or 5, relationships included"]
    B --> C["sources = non-placeholder objects<br/>that matched the rule's id"]
    C --> D["For each source: read every path in property_paths<br/>dotted, may go through extensions;<br/>its references are the union across paths"]
    D --> E{"Value present at any path?"}
    E -- no --> E0{"optional?"}
    E0 -- no --> X1[["missing_embedded<br/>paths = every path of the rule"]]
    X1 --> D
    E0 -- yes --> D
    E -- yes --> F{"One id string or a list of id strings?<br/>shape is inferred from the value"}
    F -- no --> X2[["forbidden_embedded<br/>no additional_values: the value<br/>cannot hold references"]]
    X2 --> H
    F -- yes --> G{"Values outside targets<br/>and allow_additional false?"}
    G -- yes --> X3[["forbidden_embedded<br/>additional_values = the disallowed ids"]]
    G -- no --> H
    X3 --> H{"coverage = full and this source<br/>misses some targets?"}
    H -- yes --> X4[["missing_embedded<br/>missing_references"]]
    H -- no --> D
    X4 --> D
    D -- "all sources done" --> I{"coverage = covered and some target<br/>referenced by no source?"}
    I -- yes --> X5[["missing_embedded<br/>one error listing unreferenced targets"]]
    I -- no --> A
    X5 --> A
```

## Error types by step

Every error about one rule carries the rule's display name (`rule_name`) and its unique key (`rule_key`).

| Step | Error types |
|---|---|
| Template load | `jsonschema.ValidationError` (raised, not returned) |
| 0, 1 | `object_limit_exceeded` |
| 0b, 1b | `invalid_stix` |
| 2 | `unresolved_reference` |
| 3 | `forbidden_type`, `extra_matches`, `missing_type` |
| 4 | `no_match`, `extra_matches`, `unmatched_object` |
| 5 | `missing_relationship`, `extra_relationships`, `forbidden_relationship` |
| 6 | `missing_embedded`, `forbidden_embedded` |
