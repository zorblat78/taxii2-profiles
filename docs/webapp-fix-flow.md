# How the web app picks fixes

These diagrams follow `webapp/service.py`, `webapp/guidance.py`, `webapp/explain.py`,
`webapp/fixes.py` and `webapp/static/app.js` as they are now.

The web app never changes a submission on its own while validating. For each validator error it
works out a set of ready-made fixes (lists of operations from `fixes.py`), ranks and caps them, and
shows them as buttons. A fix is applied only to a copy for a preview, which is re-validated, and the
user decides whether to keep it. The automatic part is the choice of which fixes to offer, which
values they use and in what order.

## 1. From validation to an applied fix

```mermaid
flowchart TD
    A(["POST /api/validate: profile + submission"]) --> B["service.validate: build validator,<br/>validate_stix_document"]
    B --> C{"Any errors?"}
    C -- no --> P[["status = pass"]]
    C -- yes --> D["guidance.build_guidance:<br/>one Context for the run, reusing<br/>last_matches and related_errors"]
    D --> E["For each error, in order"]
    E --> F{"Builder for this error_type<br/>in BUILDERS?"}
    F -- no --> G0["Plain block: headline = error message, no fixes"]
    F -- yes --> G["Run the builder: headline, lines,<br/>fixes and options, see diagram 2"]
    G -- "builder raised" --> G1["Plain block plus a line saying<br/>no guidance could be worked out"]
    G --> H["De-duplicate highlighted objects"]
    G0 --> H
    G1 --> H
    H --> E
    E -- "all done" --> R[["status = fail: errors with guidance,<br/>summary, stopped_early"]]

    R --> U["app.js shows a card per error,<br/>a button per fix, a group per option"]
    U --> V{"User clicks a fix button<br/>or edits an object by hand"}
    V --> W["POST /api/preview with the fix's operations"]
    W --> X["fixes.apply_operations on a copy:<br/>cascade removals, bump modified,<br/>list every change"]
    X -- FixError --> XE[["status = fix_error"]]
    X --> Y["Re-validate the new document"]
    Y --> Z["Preview dialog: changes, diff,<br/>new validation result"]
    Z --> ZA{"User choice"}
    ZA -- Apply --> ZB["Old text kept for undo, document replaced,<br/>preview's validation result shown"]
    ZA -- Download --> ZC["Save as name-fixed.json"]
    ZA -- Cancel --> ZD["Nothing changes"]
```

## 2. Which fixes each error type gets

```mermaid
flowchart LR
    E{"error_type"} --> MT["missing_type"]
    E --> FT["forbidden_type"]
    E --> NM["no_match"]
    E --> UO["unmatched_object"]
    E --> FR["forbidden_relationship"]
    E --> MR["missing_relationship"]
    E --> UR["unresolved_reference"]
    E --> OL["object_limit_exceeded"]
    E --> IS["invalid_stix"]
    E --> ME["missing_embedded"]
    E --> FE["forbidden_embedded"]

    MT --> MT1["No fixes. Lists each id_map rule<br/>with what it needs and how many it has"]
    FT --> FT1{"rule_name"}
    FT1 -- allow_additional --> FT2["Remove the object"]
    FT1 -- "max_count or an id_map rule" --> FT3["One Remove fix per<br/>counted object"]
    NM --> NM1["Options per candidate object,<br/>see diagram 3"]
    UO --> UO1["Options per rule, closest first,<br/>see diagram 3, plus Remove the object"]
    FR --> FR1{"reason"}
    FR1 -- "source_max / target_max" --> FR2["One Remove fix per relationship"]
    FR1 -- "source_additional / target_additional" --> FR3["Change its source or target to each<br/>allowed object, up to 8, plus Remove"]
    FR1 -- unmatched --> FR4["Lists the allowed relationship rules,<br/>plus Remove"]
    MR --> MR1["See diagram 4"]
    UR --> UR1{"Where is the reference?"}
    UR1 -- "source_ref, target_ref,<br/>sighting_of_ref" --> UR2["Remove the referring object"]
    UR1 -- "other _ref or _refs" --> UR3["Remove just that reference"]
    OL --> OL1["No fixes: split or trim the submission"]
    IS --> IS1{"stage"}
    IS1 -- resolution --> IS2["No fixes: include a corrected copy"]
    IS1 -- envelope --> IS3["If the reason is 'not one of [...]':<br/>Set the path to each allowed value.<br/>Edit by hand. Remove the object"]
    ME --> ME1["See diagram 5"]
    FE --> FE1["See diagram 5"]
```

Lists of fixes and options are capped at 8 (`MAX_OPTIONS`); property value candidates in
`explain.py` have their own cap (`MAX_CANDIDATES`).

## 3. Making an object match an id_map rule (no_match and unmatched_object)

```mermaid
flowchart TD
    A{"Error"} -- no_match --> B["Candidates = every other object of the type,<br/>with the rule's checks each one fails<br/>and which earlier rule claimed it"]
    A -- unmatched_object --> C["closest_rules = every rule of the type,<br/>sorted by fewest failing checks"]

    B --> D["For each candidate or rule:<br/>explain_failures"]
    C --> D
    D --> D1["Missing extension: explained, no fix"]
    D --> D2["Failed property: explain_property<br/>proposes values, see diagram 6"]
    D1 --> CF
    D2 --> CF{"Two or more problems<br/>and every one has a fix?"}
    CF -- yes --> CF1["Put a combined fix first:<br/>the first suggestion of each problem,<br/>'Apply all changes so X matches rule'"]
    CF -- no --> OPT["Option = the separate fixes"]
    CF1 --> OPT

    OPT --> RK{"Rank"}
    RK -- no_match --> RK1["1. objects that match no rule now<br/>2. objects not claimed by another rule<br/>3. objects an earlier rule already claimed,<br/>with a warning that moving it may leave<br/>that rule short; then fewest problems"]
    RK -- unmatched_object --> RK2["1. rules that are short of objects<br/>so one change fixes both errors<br/>2. the rest, closest first"]
    RK1 --> CAP["Keep the first 8 options"]
    RK2 --> CAP
    CAP --> N{"no_match and every candidate<br/>is claimed by an earlier rule?"}
    N -- yes --> N1["Add a line: adding a new object<br/>is the simplest fix"]
    N -- no --> DONE(["Options shown"])
    N1 --> DONE
```

## 4. Missing relationships

```mermaid
flowchart TD
    A["missing_relationship for an object on one side"] --> B["Relationship type = rule's relationship_type,<br/>or related-to if the rule allows any"]
    B --> C["Relationship property rules: an enum rule is<br/>filled with its first value; anything else is<br/>listed for the user to fill in"]
    C --> D{"coverage"}
    D -- "full, with missing partners" --> E["Partners = the missing objects.<br/>If more than one: 'Add all N relationships' fix"]
    D -- covered --> F["Partners = objects matching the other side's<br/>rule ids, or every non-relationship object<br/>if that side is 'any'"]
    E --> G["One 'Add relationship' fix per partner, up to 8,<br/>each a new relationship object"]
    F --> G
    G --> H["Look at existing relationships with this<br/>object on the same side that this rule did not match"]
    H --> I{"An earlier rule claimed it and it<br/>already meets this rule?"}
    I -- yes --> J["Explain the profile conflict:<br/>allow_passthrough is false.<br/>Drop all add-relationship fixes,<br/>since a new one would be claimed too"]
    I -- no --> K{"It fails this rule's<br/>type or property rules?"}
    K -- yes --> L["Option 'Or fix the existing relationship':<br/>set relationship_type, property fixes,<br/>combined fix first when possible"]
    K -- no --> M["Skip"]
```

## 5. Embedded references

```mermaid
flowchart TD
    A{"Error"} -- missing_embedded --> B{"Which case?"}
    A -- forbidden_embedded --> F{"Disallowed values<br/>or wrong shape?"}

    B -- "single rule, full coverage,<br/>more than one target" --> B1["Cannot be met: Remove fixes for<br/>the extra targets, and a note to ask<br/>the profile owner"]
    B -- "object misses some targets" --> B2["'Add the missing references' fix"]
    B -- "property is absent" --> B3{"Any targets in the submission?"}
    B3 -- no --> B4["Remove the object"]
    B3 -- "yes, *_refs path" --> B5["'Set path to all targets' if full coverage<br/>or several targets; unless full, also<br/>'Set path to [one target]' per target"]
    B3 -- "yes, *_ref path" --> B6["'Point path at target' per target"]
    B -- "covered: targets nobody references" --> B7{"path ends in _ref or _refs?"}
    B7 -- "_refs, with sources" --> B8["'Add to path of source' per source"]
    B7 -- _ref --> B9["'Point path of source at target'<br/>for sources whose path is empty"]
    B8 --> B10["Plus Remove fix per unreferenced target"]
    B9 --> B10

    F -- "disallowed values, *_ref path" --> F1["'Point path at target' per allowed<br/>target, plus Remove the object"]
    F -- "disallowed values, *_refs path" --> F2["'Remove the disallowed references'"]
    F -- "wrong shape, *_ref path" --> F3["'Set path to target' per target"]
    F -- "wrong shape, *_refs path" --> F4["'Set path to the allowed targets'"]
```

## 6. Choosing property values (explain_property)

```mermaid
flowchart TD
    A["Property rule fails on an object"] --> T{"rule_type"}
    T -- enum --> E1["One 'Set key to value' fix<br/>per allowed value"]
    T -- string_array --> S{"Missing or not a list?"}
    S -- yes --> S1["Set to the required elements,<br/>or the first known element if none are required"]
    S -- no --> S2["Keep valid strings, drop non-strings and<br/>disallowed values, add missing required ones"]
    T -- referenced_type --> R1["'Point key at X' for each object<br/>of an allowed type in the submission;<br/>none means add one first"]
    T -- reference_list --> L1["Keep allowed references, add the first<br/>unused objects of an allowed type until<br/>required_matches is reached"]
    L1 --> L2{"Enough objects available?"}
    L2 -- no --> L3["No fix: add more objects first"]
    L2 -- yes --> L4["One 'Change key to N references' fix"]
    T -- object_array --> O{"Missing or not a list?"}
    O -- yes --> O1["No fix, only an explanation"]
    O -- no --> O2["For an object rule nobody meets:<br/>an entry that fails only on enum values<br/>is fixed in place with each enum's first value"]
    O2 --> O3["Unless allow_additional: one fix that<br/>removes entries matching no object rule"]
```
