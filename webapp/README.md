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
| `--schema FILE` | Template schema the profiles are checked against. Default: `schema.json` in the repository. |
| `--extensions DIR` | Folder of STIX extension definitions used by the STIX 2.1 check. Default: `extensions/` in the repository. |
| `--store-dir DIR` | Folder of `<STIX id>.json` files used when a profile sets `resolve_external`. Default: none. |
| `--max-depth N` | Levels of references followed when looking objects up in the store. Default: 1, as in the library. ATT&CK objects refer to MITRE's identity and marking definition, so 2 resolves those as well. |
| `--max-objects N` | Most objects (submission plus looked-up objects) analyzed per check. Default: no limit. |
| `--no-stix-validation` | Skip the STIX 2.1 specification check. |
| `--max-upload-mb N` | Largest request accepted, in MB. Default: 10. |
| `--samples DIR` / `--no-samples` | Folder of sample submissions offered in the GUI (default `examples/stix`), or none. |
| `--debug` | Run Flask's debugger and reloader. For local development only, with `--server flask`. |
| `--server flask\|waitress` | `flask` (default) is Flask's development server. `waitress` is a production WSGI server and is what the container uses. |
| `--threads N` | Worker threads for `--server waitress`. Default: 4. |

Every setting is a command line argument; the app reads no environment variables. The same
settings are keyword arguments of `create_app(...)`, for use with another WSGI server.

## Running in a container

The `Dockerfile` at the repository root builds an image (about 39 MB compressed) whose runtime is
Google's distroless Python image (`gcr.io/distroless/python3-debian13:nonroot`): no shell, no
package manager, running as a non-root user. It serves with waitress on port 8080. Three build
stages feed it, and only their reduced output is copied into the runtime image:

| Stage | Does | Copied into the image |
|---|---|---|
| `deps` (`python:3.13-slim`) | Installs the runtime dependencies (no pytest). | `/deps` |
| `data` (`python:3.13`, which has git) | Downloads MITRE ATT&CK enterprise, ICS and mobile bundles from [attack-stix-data](https://github.com/mitre-attack/attack-stix-data) and writes each object, unchanged, to its own `<STIX id>.json` file, the object store layout. Sparsely fetches `extension-definition-specifications` from [cti-stix-common-objects](https://github.com/oasis-open/cti-stix-common-objects) at a fixed commit and copies its `.json` files, unchanged and in their folders, leaving out the `examples` folders. Documents, icons, scripts, examples and the bulk bundles stay in this stage. Folders of the repository's `extensions/` replace downloaded folders with the same name. | `/app/cache` (31,796 files, about 50 MB, for ATT&CK 20.1), `/app/extensions` (51 files) |
| runtime (distroless) | | plus the validator, the web app, `schema.json`, the example profiles and samples |

The data stage is done by `docker/build_data.py` (tests in `docker/test_build_data.py`). Nothing in
the STIX content or schemas is changed. ATT&CK objects keep their `x_mitre_...` properties and
custom object types: the STIX check is permissive about custom content, as STIX 2.1 allows it. Some
downloaded schemas refer to the core STIX schemas with `http://` URLs; the validator serves those
from stix2-validator's bundled copies, like the `https://` ones, so the check never needs the
network. Known upstream problems: `stix-1x/stix1x-archive-file.json` is not valid JSON, and the PAP
schema has a broken internal `$ref` (`#/definitions/pap_white`), so objects using those fail the
STIX check until they are fixed upstream.

Build arguments: `ATTACK_VERSION` (default `20.1`; another release such as `19.2`, `latest`, or
`none` for an empty cache) and `EXTENSION_REF` (the cti-stix-common-objects commit). The build needs
network access to github.com and raw.githubusercontent.com; the running container needs none.

```bash
docker build -t stix-checker .
docker build --build-arg ATTACK_VERSION=19.2 -t stix-checker:attack-19.2 .
docker run --rm -p 8080:8080 stix-checker                     # example profiles
docker run --rm -p 8080:8080 -v "$PWD/my-profiles:/profiles:ro" stix-checker \
    --profiles /profiles --store-dir /app/cache --max-depth 2 --max-objects 5000 --no-samples
```

The image's entrypoint is `python3 -m webapp.app --server waitress --host 0.0.0.0 --port 8080`, and
its default arguments are `--profiles /app/examples/profiles --store-dir /app/cache`. Anything after
the image name replaces those defaults and is added to the entrypoint's arguments, so `--profiles`
(and `--store-dir`, to use the ATT&CK cache) must be given again, and a later `--port` or `--host`
overrides the entrypoint's. The cache is used only by profiles that set `resolve_external`. There is
no shell in the image, so a deployment that keeps settings in variables fills them in where it
starts the container, for example in Docker Compose (which substitutes `${...}` itself):

```yaml
services:
  checker:
    image: stix-checker
    ports: ["8080:8080"]
    volumes: ["./profiles:/profiles:ro"]
    command: ["--profiles", "/profiles", "--store-dir", "/app/cache", "--max-depth", "2",
              "--max-objects", "${MAX_OBJECTS:-5000}"]
```

or `args:` in a Kubernetes container spec. The image has a health check that calls `/api/profiles`.
Put it behind a TLS-terminating proxy before exposing it.

## Running on AWS Lambda

`lambda/build.sh` builds a Lambda deployment package (a .zip) of the same app, with the same ATT&CK
cache and extension schemas as the container. `lambda/lambda_function.py` is the entry point: it
serves the Flask app through [apig-wsgi](https://github.com/adamchainz/apig-wsgi), so the function
can sit behind a Lambda function URL, an API Gateway HTTP API or REST API, or an Application Load
Balancer.

```bash
bash lambda/build.sh                                   # dist/stix-checker-lambda.zip, x86_64
bash lambda/build.sh --arch arm64 --attack-version 20.1
bash lambda/build.sh --add ./my-profiles -- \
    --profiles my-profiles --store-dir cache --extensions extensions --max-upload-mb 6 --max-depth 2
```

The script needs bash, git, python3 with pip, and network access to github.com,
raw.githubusercontent.com and PyPI. It runs on Linux, macOS, or Windows under Git Bash or WSL. The
runtime's dependencies are downloaded as wheels for the Lambda platform, so the build machine's
Python version and OS do not matter. It then runs `docker/build_data.py`, the same code as the
container's data stage, to write `cache/` and `extensions/` into the package. Tests are left out:
the repository's own test suites and the `test`/`tests` packages and benchmarks that dependencies ship.
Options:

| Option | Default | |
|---|---|---|
| `--attack-version` | `latest` | ATT&CK release for the cache, such as `20.1`, or `none` for an empty cache |
| `--extension-ref` | `main` | cti-stix-common-objects commit or branch for the extension schemas |
| `--arch` | `x86_64` | `x86_64` or `arm64`; must match the function's architecture |
| `--python` | `3.13` | the function's Python runtime version |
| `--add PATH` | | copy a file or folder (such as your own profiles) into the package root; repeatable |
| `--out`, `--work` | `dist/stix-checker-lambda.zip`, `build/lambda` | output zip and build folder |

The app still reads no environment variables. Its settings are the arguments after `--`, the same
ones `python -m webapp.app` takes. They are saved in the package as `lambda_args.json` and parsed at
cold start, so a bad setting fails the cold start with the usual message in the function's log.
Relative paths are relative to the package root. Without arguments after `--`, the settings are
`--profiles examples/profiles --store-dir cache --extensions extensions --max-upload-mb 6`. If you
give your own, repeat `--store-dir cache --extensions extensions` to use the cache and schemas.
`--host`, `--port`, `--server`, `--threads` and `--debug` have no effect on Lambda. To change a
setting, rebuild and upload the package.

With ATT&CK 20.1 the package is about 34 MB zipped and 66 MB unzipped, under Lambda's 50 MB direct
upload and 250 MB unzipped limits. The script reports both sizes. It stops if the package is over
250 MB unzipped, and tells you to upload through S3 if it is over 50 MB zipped.

Function settings:

- Runtime `python3.13` (or the `--python` you built for), handler `lambda_function.handler` (the console default `lambda_function.lambda_handler` also works), and
  the architecture you built for. Both must match: the compiled dependencies (such as rpds-py) only
  load on the Python version and architecture they were downloaded for. The build saves them in
  `lambda_build.json`, and the function refuses to start on any other runtime with a message that
  says so, instead of `No module named 'rpds.rpds'`. For a `python3.14` function, build with
  `--python 3.14`; for arm64, `--arch arm64`.
- Memory of about 1024 MB and a timeout of about 30 seconds. A cold start took about 2.5 seconds in
  testing. Large submissions with deep resolution need more of both.
- Lambda limits request and response payloads to 6 MB, which is why the default `--max-upload-mb`
  is 6. A function URL or API Gateway in front of the function is the HTTP endpoint. API Gateway has
  its own 29 second default timeout.

Example AWS CLI commands (the role needs only the basic Lambda execution policy):

```bash
aws lambda create-function --function-name stix-checker \
    --runtime python3.13 --architectures x86_64 --handler lambda_function.handler \
    --memory-size 1024 --timeout 30 --role arn:aws:iam::<account>:role/<lambda-role> \
    --zip-file fileb://dist/stix-checker-lambda.zip
aws lambda create-function-url-config --function-name stix-checker --auth-type AWS_IAM
aws lambda update-function-code --function-name stix-checker \
    --zip-file fileb://dist/stix-checker-lambda.zip          # after a rebuild
```

To put API Gateway in front instead, import one of these OpenAPI definitions, after replacing
`REGION`, `ACCOUNT_ID` and `stix-checker` with your region, account and function name:

- `lambda/openapi-http-api.json`: an HTTP API whose `$default` route sends every path and method to
  the function (payload format 2.0). Give it a `$default` stage with auto-deploy.
- `lambda/openapi-rest-api.json`: a REST API with `ANY /` and `ANY /{proxy+}` (Lambda proxy
  integration) and binary media types `*/*`, so the diagram's images arrive intact.

Either way, API Gateway needs permission to invoke the function (`aws lambda add-permission
--principal apigateway.amazonaws.com --action lambda:InvokeFunction ...`), and the app must be
served from the root of the URL: the `$default` stage, or a custom domain mapped to the stage. The
pages link to `/static/...` and `/api/...`, so a stage name in the path (`/prod/...`) breaks them.
Without the permission, or if the function fails or times out, API Gateway answers with a bare
"Internal Server Error"; the app's own errors are JSON.

`--auth-type NONE` makes the URL public, which also needs a resource policy allowing
`lambda:InvokeFunctionUrl`. Put authentication in front of it before you use it for real
submissions.

## Using it

1. Choose a profile. **Download profile** next to the list saves its JSON file, as it is in the
   profiles folder.
2. Paste a submission (TAXII envelope, STIX bundle or list of objects), upload a file, or load one of
   the samples in `examples/stix`.
3. Press **Check submission**.

The result is a pass, or a card per problem. STIX ids in the text link to the object list on the
right, where every object an error is about is highlighted. Each fix button opens a preview that
lists every object that would be added, changed or removed (with a diff), and re-checks the changed
submission so you can see what problems would remain. **Apply** makes the change (it can be undone),
**Download changed file** saves it. Any object can also be edited by hand.

Above the problems, a **diagram** draws the submission as a node-link graph: objects are nodes with
their STIX type icon, relationships and embedded references (for example an incident's impact_refs,
a sighting's sighting_of_ref) are arrows. Objects an error is about get a red ring, and
relationships an error is about are drawn red. Clicking a node or relationship shows it in the
object list. Reports' `object_refs` are hidden by default because a report usually lists
everything; a checkbox shows them. The diagram is redrawn after every check and every applied fix.

## Building a submission from questions

A profile with a `question_order` can also be built from answers instead of checked. When such a
profile is chosen, **Build a submission from questions** opens a wizard. After a check, **Answer
remaining questions** opens the same wizard for the submission in the box.

`question_order` lists `{"id", "type"}` pairs. Each pair names an id_map rule: the first rule of that
type whose `ids` holds the id, the same first-match-wins order the validator uses. Each becomes one
step of the wizard, in the listed order, with the rule's `description` shown as help.

An entry can also have a `name` for the step (for example "Impacted Organization" instead of the
rule name) and `subquestions`, each `{"property_path", "name", "details"}`, that word the questions:
the field at `property_path` is shown as `name` with `details` as its help (the STIX description
stays one click away), and those fields are asked first, in that order. A value asked inside a list
of objects is named `<path>.<name>`, for example `external_references.external_id` for a CAGE code.
The same wording is used when an uploaded object is matched to that rule. A subquestion can also
name a property that neither STIX nor the rule requires, such as `description`, an impact's
`start_time` or `extensions.confidentiality-ext.record_count`: it is asked as an optional question,
marked "(optional)". An optional question starts empty (no default, not even for timestamps), and
when it is left unanswered the property is left out of the object; it is never written as null. A
subquestion for a property no schema defines is reported as a profile warning and not shown.

- **What is asked.** What STIX or the profile requires, plus the optional questions the entry's
  subquestions name: STIX-required properties (read from the
  STIX 2.1 schemas bundled with stix2-validator, and the extension schemas for types an extension
  defines, such as impact), the rule's `property_rules`, and the required fields of its
  `required_extensions`. A single allowed value is filled in without asking (for example an impact's
  `impact_category` and its `<category>-ext` fields follow from the rule). `type`, `id`,
  `spec_version`, `created` and `modified` are generated, and references are left to the linker.
  A property that uses an open vocabulary (STIX 2.1's, from stix2-validator, or one an extension
  schema defines, such as the incident `investigation_status`) offers its values in an optional
  dropdown with autocomplete; any other value can still be typed.
  A timestamp (such as `published`, `start_time`, `end_time` or `due_date`) can be typed as a STIX
  timestamp, picked with the browser's date and time picker (in local time, stored as UTC), or set
  with **Now**. When the object has a fidelity for it (an impact's, event's or task's
  `start_time_fidelity` and `end_time_fidelity`), the fidelity is a dropdown that defaults to `day`,
  and the picker asks only for that precision: a date for `day`, a month for `month`, a year for
  `year`, and a time to the hour, minute or second otherwise. The value is trimmed to match (for
  `day`, `2026-12-01T00:00:00Z`). Day, month and year are calendar dates in UTC; finer times are
  picked in local time and stored in UTC. A fidelity is only written when its timestamp is.
- **Scales.** A subquestion with a `scale_name` turns a number (such as `confidence`,
  `criticality` or `availability_impact`) into a choice of that scale's entries in the profile's
  `scale_mappings` (`stixschema.scaled_field`): a select box of the entry names, with no number to
  type. Choosing an entry stores its `default_value`; a value already in an upload shows as the entry
  whose `min_value`–`max_value` range holds it. An entry whose `default_value`, `min_value` and
  `max_value` are all null (such as "Not Specified") leaves the property out of the STIX; for a
  property STIX requires it is shown but cannot be chosen. A scale on a field that is not a number,
  and ranges that overlap within a scale, are profile warnings.
- **How many.** Each step starts with the rule's `min_count` objects. Rules with `min_count` 0 start
  empty behind **Add more**, and **Add another** stops at the rule's `max_count`. The type's own
  limits in `object_limits` apply across every step of that type, counting objects already in an
  upload: **Add more** and **Add another** stop when the type's `max_count` is reached, and the last
  step of a type cannot be left until the type's `min_count` is met (for example a second impact
  that may come from any impact step). Generate also drops answers beyond a type's `max_count` and
  says so. A `question_order` entry is answered once unless it has `"multiple": true`, so its step
  holds one object at most and has no **Add another**. When an entry answered once points to a rule
  whose `min_count` is more than one, the profile gets a warning, and the rest must be supplied in an
  upload.
- **Who you are and the marking.** When the profile requires `created_by_ref` (an embedded reference
  rule that is not optional, or a property rule), the wizard opens with **Who are you?**. The answer
  is an identity matching the rule the reference targets, and that step is moved to the front. When
  it requires `object_marking_refs`, the next step is the marking (TLP). Every object the wizard
  creates gets both; any object can be marked as not created by you.
- **Linking.** Relationship rules are applied first (every pair for `full` coverage, the fewest
  relationships that satisfy `covered`, nothing for `partial`), then embedded references (including
  paths through extensions), then references STIX requires that no rule fills, such as a report's
  `object_refs` or a sighting's `sighting_of_ref`. A link with one possible target is made without
  asking. A real choice becomes a link question on the review, with a default picked; questions with
  the same choices can be set all at once, and after changing one the rest of its group can follow.
- **Uploaded content.** Objects the upload already has count toward each rule, so only the
  remainder is asked. An uploaded object that matches no rule of its type gets a **which rule is this
  meant to match?** step. Choosing a rule asks for what the object is missing first, then shows the
  rule's other questions with the values the object already has, which can be changed too.
  Each step lists the uploaded objects that already answer it, folded away. Opening one shows the
  step's questions filled in with the object's values, and they can be changed like any other answer.
  Only the answers that were changed are written back (`answers.edits`), so the object keeps
  everything else it has. Clearing an optional answer removes the property. A required answer cannot
  be cleared. **Undo my changes** puts the object back as it was uploaded.
- **Where it stops.** The wizard ends when the listed questions are answered. Rules that are not in
  `question_order` are never asked, because some profiles expect that content as plain STIX. Errors
  for them are listed on the review under **Supply as STIX**.
- **When it builds.** Only when **Check submission** is pressed on the review. Typing, **Next**,
  **Back** and **Add another** never ask the server to build; the diagram stays empty until the
  first check. Link choices on the review (including "Set all to" and "Use this for the remaining")
  take effect at the next check. If answers change after a check, the review says the result is out
  of date and **Use this submission** and **Download** stay off until it is checked again. (Choosing
  which rule an uploaded object is meant to match still asks the server for the updated questions.)
- **Review.** Every change is shown before it is used: the new objects, each changed uploaded object
  with a diff (and a new `modified` timestamp), the check result and the diagram. **Use this
  submission** puts it in the submission box and checks it; **Download** saves it.

Generated ids stay the same for the same answers during one wizard session (the browser keeps a
seed), so link answers stay attached to the right objects. SCO ids are the deterministic UUIDv5 ids
STIX defines, computed with the `stix2` library.

The API is stateless: the browser sends every answer each time.

- `POST /api/build/plan` with `{profile, document?, answers?, seed?, timestamp?}` returns the steps.
  A slot step lists its `fields` (`path`, `kind`, `options`, `default`, `help`, ...) and the current
  `instances`.
- `POST /api/build/generate` with the same body also returns `links` (link questions), `problems`
  (answers that could not be used), `changes`, the new `document` and its validation `result`, with
  `supply_as_stix: true` on errors for rules that are not asked.

`answers` is `{"instances": {step key: [{field path: value}, ...]}, "marking": "green",
"rule_choice": {stix id: rule name}, "fixes": {stix id: {field path: value}}, "links": {question
key: id or [ids]}}`. Problems with `question_order` (an entry that names no rule, or a pair listed
twice) are shown with the profile as warnings; those entries are skipped.

Static files are linked with their modification time (`?v=...`), so a browser loads the updated
wizard after a new version is deployed instead of a cached copy.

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
| `service.py` | Validation, fix preview and the guided builder's requests, independent of Flask. |
| `builder.py` | The guided builder: steps from `question_order`, objects from answers, and the linker. |
| `stixschema.py` | The properties STIX (and extension schemas) require of each type, as wizard fields. |
| `guidance.py` | One guidance builder per error type. |
| `explain.py` | Why an object fails a property rule, and values that would make it pass. |
| `introspect.py` | Thin adapter over the validator's rule matching helpers (see below). |
| `fixes.py` | Applies fix operations and describes the changes. |
| `documents.py` | Envelope, bundle and list handling. |
| `templates/`, `static/` | The GUI: plain HTML, CSS and JavaScript, no build step. |
| `static/diagram.js` | Draws the diagrams with the OASIS visualizer and marks objects that have problems. |
| `static/builder.js` | The guided builder wizard. |
| `static/stix2viz/` | Third-party, unmodified: see "Diagram credits" below. |
| `static/stix2viz-define.js` | Lets the unmodified `stix2viz.js` (an AMD module) load from a plain `<script>` tag. |

Outside `webapp/`, `lambda/lambda_function.py` is the AWS Lambda entry point and `lambda/build.sh` builds its package.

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
  says what is needed and the object can be edited by hand. The guided builder asks for it instead.
- The builder asks only required fields; question text comes from the rule `description` and the
  `question_order` names and subquestions.
  Optional properties are added afterwards by editing the objects. A field whose value is a nested
  object that no rule describes (for example an impact's `impacted_entity_counts`) is not asked.
- The type of an extension-defined object (impact, event, task) is taken from its extension
  schema's title, the convention the incident extension schemas follow.

## Tests

```bash
python -m pytest webapp
```

The tests run every case in `examples/cases` that needs no cache folder through the service: accept
cases must pass, reject cases must report the expected error types with guidance, every offered fix
must preview cleanly, and for 23 of them a single suggested fix must make the submission pass. They
also cover the fix operations and the HTTP API, including the profile folder.

`test_builder.py` covers the guided builder: for every example profile, accepting the defaults (and
typing a value where there is none) builds a submission that passes; link answers, the author and
marking steps, partial uploads and "supply as STIX" errors are covered too. `test_wizard_ui.py` runs
the wizard in a real browser with Playwright (from scratch and from an upload); it is skipped when
Playwright or a browser is not installed.

`python -m pytest lambda` checks the Lambda entry point with function URL and REST API events. It
needs `pip install -r lambda/requirements.txt` and is skipped without it.

## Diagram credits

The diagram uses the OASIS STIX visualizer,
[oasis-open/cti-stix-visualization](https://github.com/oasis-open/cti-stix-visualization)
(commit `ac8d5ba`, April 2025), copyright (c) 2016 OASIS Open, under the BSD 3-Clause license. Its
`stix2viz.js`, its STIX type icons and its bundled build of
[vis-network](https://visjs.github.io/vis-network/) (copyright Almende B.V. and visjs contributors,
dual licensed Apache-2.0 or MIT, notice kept at the top of `vis-network.min.js`) are copied unchanged
into `static/stix2viz/`, with the OASIS license in `static/stix2viz/LICENSE`. The app only passes it
a configuration (icon folder, impact labels, optional report edges) and colors the nodes and edges
that have problems.
