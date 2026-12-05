# STIX extension schemas

Extension schemas used for STIX 2.1 specification validation (`--extensions extensions` on the
command line, `extension_dir=` in the library). stix2-validator finds a schema by its file name,
`<extension-definition id>.json`, anywhere under the folder it is given. Folders whose path
contains "examples" are skipped by stix2-validator, so this folder must not live under
`examples/`.

| Folder | Source | Covers |
|---|---|---|
| `incident-ef7/` | [oasis-open/cti-stix-common-objects](https://github.com/oasis-open/cti-stix-common-objects/tree/main/extension-definition-specifications/incident-ef7), commit `248eaa31b9ffdf114fde8039518facdc384636ef`, copied unchanged | the incident core extension (`extension-definition--ef765651-…`) and the event, impact and task extensions it uses |

The schemas refer to the core STIX schemas and to each other by `raw.githubusercontent.com`
URL. The validator resolves those URLs from local files (the core schemas bundled with
stix2-validator, and the files in this folder), so validation does not need network access.

To add another extension, copy its folder from the same repository (or any folder holding
`<extension-definition id>.json` schemas) next to `incident-ef7/`.

The container image (see `../Dockerfile` and `../webapp/README.md`) does not use only this folder:
its build downloads every extension schema in cti-stix-common-objects'
`extension-definition-specifications` and merges them with this folder, where this folder's files
win.
