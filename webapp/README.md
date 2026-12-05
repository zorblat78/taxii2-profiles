# STIX submission checker (example web app)

A small web service that uses the validator library in `validator/` to check STIX submissions against
TAXII template profiles. It shows whether a submission passes and, when it does not, explains each
problem and offers fixes that can be previewed, applied and downloaded.

It is an example of building on the library: it imports `validator` and does not change it.

## Running it

From the repository root:

```bash
pip install -r webapp/requirements.txt
python -m webapp.app --profiles examples/profiles
```

Then open http://127.0.0.1:5000.

| Option | Meaning |
|---|---|
| `--profiles DIR` | Required. Folder of profile (template) files. Every `*.json` file is a profile, offered in the GUI by its `name` if it has one, otherwise by its file name without `.json`. When a profile is selected its `description`, if any, is shown under the list. Two profiles with the same name are told apart by file name. Profiles are read and checked once at startup; one that fails is listed as not valid (with the reason) and cannot be chosen. Restart the service to pick up changes. |
| `--host`, `--port` | Where to listen. Default `127.0.0.1:5000`. |
| `--max-objects N` | Most objects (submission plus looked-up objects) analyzed per check. Default: no limit. |
| `--store-dir DIR` | Folder of `<STIX id>.json` files used when a profile sets `resolve_external`. |
| `--no-stix-validation` | Skip the STIX 2.1 specification check. |

STIX extension schemas are read from `extensions/` and the template schema from `schema.json`.
Uploads are limited to 10 MB (`MAX_UPLOAD_BYTES` environment variable). The built-in Flask server is
for local use; put it behind a production WSGI server (for example waitress or gunicorn with
`webapp.app:create_app(...)`) before exposing it.

## Using it

1. Choose a profile.
2. Paste a submission (TAXII envelope, STIX bundle or list of objects), upload a file, or load one of
   the samples in `examples/stix`.
3. Press **Check submission**.

The result is a pass, or a card per problem. STIX ids in the text link to the object list on the
right, where every object an error is about is highlighted. Each fix button opens a preview that
lists every object that would be added, changed or removed (with a diff), and re-checks the changed
submission so you can see what problems would remain. **Apply** makes the change (it can be undone),
**Download changed file** saves it. Any object can also be edited by hand.

## Guidance per error type

| Error | What the user is told | Fixes offered |
|---|---|---|
| Profile errors | The profile's own problems. Profiles are checked at startup, so a bad profile shows as not valid in the list. | none |
| `missing_type` | How many objects of the type are missing, and what each of the type's rules needs. | none (new content is needed) |
| `forbidden_type` | The type is not allowed, or the type or a rule has too many objects. | Remove the object, or choose which objects to remove. |
| `no_match` | What the rule requires, and for each object of that type why it does not match. Objects that match no rule are listed first; objects already claimed by an earlier rule are flagged (first match wins). | Per-object property changes (enum values, string list values, references, list entries), combined into one fix when there are several. |
| `unmatched_object` | Why the object fails each rule of its type. Rules that are short of objects (`no_match`) come first, since matching one fixes both errors. | Changes to match a rule, or remove the object. |
| `forbidden_relationship` | The relationship and why it is not allowed (wrong source/target, no matching rule, or too many per object). | Remove it, or point it at an allowed source/target. For `source_max`/`target_max`, choose which to remove. |
| `missing_relationship` | Which relationships are missing. An existing relationship that nearly matches (wrong `relationship_type` or property) is pointed out. A profile whose earlier non-passthrough rule takes every such relationship is reported as a profile conflict. | Add the relationship(s), with enum property values the rule needs filled in, or correct the existing relationship. |
| `unresolved_reference` | The referenced object is not in the submission; include it. | Remove the reference (or the relationship/sighting that needs it). |
| `object_limit_exceeded` | Reduce the size of the submission or the references to outside objects; the objects that would be looked up are counted by type. | none |
| `invalid_stix` | The object and the STIX problem. Checking stops at this step, so more problems may follow. | Remove it, edit it by hand, or pick an allowed value when the problem is a value outside a list. |
| `missing_embedded` | The missing references, and the objects they could be added to. | Add the references to a chosen object, set the missing property, or remove an unreferenced object. |
| `forbidden_embedded` | The references that are not allowed and the allowed targets. | Remove the disallowed references, or point a single reference at an allowed target. |

## How fixes work

A fix is a list of operations (`remove_object`, `remove_ref`, `add_ref`, `set_property`,
`delete_property`, `add_object`, `replace_object`), applied by `webapp/fixes.py` to a copy of the
submission. Removing an object also removes what would dangle: relationships and sightings that
point at it, its id in every `_refs` list and any other `_ref` that holds it. Every such follow-on
change is listed in the preview. Changed objects that have a `modified` timestamp get a new one, as
STIX 2.1 requires for a new version. The envelope or bundle around the objects is kept.

## Code layout

| File | Purpose |
|---|---|
| `app.py` | Flask routes and the command line. |
| `profiles.py` | Reads and checks the profile folder. |
| `service.py` | Validation and fix preview, independent of Flask. |
| `guidance.py` | One guidance builder per error type. |
| `explain.py` | Why an object fails a property rule, and values that would make it pass. |
| `introspect.py` | Thin adapter over the validator's rule matching helpers (see below). |
| `fixes.py` | Applies fix operations and describes the changes. |
| `documents.py` | Envelope, bundle and list handling. |
| `templates/`, `static/` | The GUI: plain HTML, CSS and JavaScript, no build step. |

## What the app uses from the library

Besides `validate_stix_document`, the guidance uses the rule matches that call records in
`validator.last_matches` (so nothing is matched twice), the validator's public helpers
(`property_rule_holds`, `relationship_matches_rule`, `types_for_rule_ids`) and the
details carried by errors (`no_match` `candidates` with their failing checks, `unmatched_object` `closest_rules`, `related_errors`, `forbidden_type` `objects` / `matched`,
`source_max` / `target_max` `relationships`, covered `missing_embedded` `sources`). See
`validator/README.md`. The app re-implements no rule logic, so its suggestions follow whatever the
validator enforces.

## Limitations

- Suggestions look at the objects in the submission. Objects the validator resolves from a store
  (`resolve_external`) are validated but not offered as candidates.
- Fixes never invent content: where new data is needed (a new object, an external id), the guidance
  says what is needed and the object can be edited by hand.

## Tests

```bash
python -m pytest webapp
```

The tests run every case in `examples/cases` that needs no cache folder through the service: accept
cases must pass, reject cases must report the expected error types with guidance, every offered fix
must preview cleanly, and for 23 of them a single suggested fix must make the submission pass. They
also cover the fix operations and the HTTP API, including the profile folder.
