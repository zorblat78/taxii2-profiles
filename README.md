# TAXII Templates

TAXII templates describe what a TAXII submission must contain: which STIX object types are allowed and how many, which objects must match which rules, which relationships must exist between them, and which references objects must hold.

- `schema.json` is the JSON Schema for templates.
- `validator/` is a Python library and CLI that checks a template against the schema and a STIX envelope against a template. See [validator/README.md](validator/README.md).
- `examples/` holds example templates, STIX envelopes and feature-by-feature test cases. See [examples/README.md](examples/README.md).
- `extensions/` holds STIX extension schemas used for spec validation (the incident extension suite). See [extensions/README.md](extensions/README.md).
- `docs/` holds the implementation status and plan for the validator.
- `webapp/` is an example web service built on the library: pick a profile, check a submission, get guidance and fixes, or build a submission by answering the questions a profile's `question_order` lists. See [webapp/README.md](webapp/README.md). The `Dockerfile` builds it into a distroless container image with a MITRE ATT&CK object cache and the OASIS extension schemas (`docker build -t stix-checker .`; build data scripts in `docker/`). `lambda/build.sh` builds the same app, cache and schemas into an AWS Lambda deployment package instead.

Quick start:

```bash
pip install -r validator/requirements.txt
python validator/helpers/validate.py -s schema.json -t examples/profiles/basic_incident_schema.json -d examples/stix/incident_ransom_report.json --extensions extensions
python -m pytest validator
```
