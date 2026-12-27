"""
Case-driven tests for the STIX Template Validator.

Every folder under examples/cases holds an expected.json describing one or more runs:

    {
      "description": "...",
      "profile": "profile.json",          # default template for every run (optional)
      "cache": "cache",                   # folder of <STIX id>.json files the validator can resolve (optional)
      "runs": [
        {"document": "accept.json", "result": "accept"},
        {"document": "reject.json", "result": "reject",
         "errors": [{"error_type": "no_match", "rule_name": "subject"}],   # each must match some actual error
         "exact_error_count": 1,                                          # optional
         "profile": "other_profile.json",                                 # optional per-run template
         "store_called": true,                                            # optional: was the object store queried?
         "store_batches": [["id-a", "id-b"], ["id-c"]],                   # optional: ids in each lookup, in order (order inside a batch ignored)
         "cache": "other_cache",                                          # optional per-run cache folder
         "options": {"max_depth": 2, "max_objects": 10}},                 # optional validator arguments
        {"document": null, "result": "template_error", "contains": "text in the error"}
      ]
    }

Expected errors are matched as subsets of ProfileValidationError.to_dict(): every listed key must
be equal, except "details", where every listed detail key must be equal.
"""

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest
from jsonschema import ValidationError

from validator.STIXTemplateValidator import STIXTemplateValidator
from validator.SpecValidator import SpecValidator, impact_category_problems
from validator.ObjectStore import ObjectStore, LocalFolderObjectStore, ChainedObjectStore, is_stix_id

ROOT_DIR = Path(__file__).resolve().parent.parent
SCHEMA_PATH = ROOT_DIR / 'schema.json'
CASES_DIR = ROOT_DIR / 'examples' / 'cases'
EXTENSIONS_DIR = ROOT_DIR / 'extensions'


def load_json(path: Path):
    with open(path, 'r', encoding='utf-8') as fh:
        return json.load(fh)


class RecordingObjectStore(ObjectStore):
    """Wraps the validator's own store and records every lookup and every batch."""

    def __init__(self, inner: ObjectStore):
        self.inner = inner
        self.calls: List[str] = []
        self.batches: List[List[str]] = []

    def get(self, stix_id: str):
        self.calls.append(stix_id)
        return self.inner.get(stix_id)

    def get_many(self, stix_ids):
        stix_ids = list(stix_ids)
        self.batches.append(stix_ids)
        self.calls.extend(stix_ids)
        return self.inner.get_many(stix_ids)


class DictObjectStore(ObjectStore):
    """Test-only store backed by a list of objects. Records every lookup and every batch."""

    def __init__(self, objects: Optional[List[Dict[str, Any]]] = None):
        self.objects = {o['id']: o for o in (objects or [])}
        self.calls: List[str] = []
        self.batches: List[List[str]] = []

    def get(self, stix_id: str):
        self.calls.append(stix_id)
        return self.objects.get(stix_id)

    def get_many(self, stix_ids):
        stix_ids = list(stix_ids)
        self.batches.append(stix_ids)
        self.calls.extend(stix_ids)
        return {i: self.objects[i] for i in stix_ids if i in self.objects}


class BulkOnlyStore(DictObjectStore):
    """A store that can only fetch in bulk, like a TAXII store using match[id]. get() must not be used."""

    def get(self, stix_id: str):
        raise AssertionError("the validator should only use get_many()")


def _collect_runs():
    params = []
    for case_dir in sorted(p for p in CASES_DIR.iterdir() if p.is_dir()):
        expected = load_json(case_dir / 'expected.json')
        for idx, run in enumerate(expected['runs']):
            options = ",".join(f"{k}={v}" for k, v in sorted(run.get('options', {}).items()))
            label = "::".join(p for p in (case_dir.name, run.get('profile'), run.get('document') or 'template', options) if p)
            params.append(pytest.param(case_dir, expected, run, id=label))
    return params


def _error_matches(expected: Dict[str, Any], actual: Dict[str, Any]) -> bool:
    for key, value in expected.items():
        if key == 'details':
            for d_key, d_value in value.items():
                if actual['details'].get(d_key) != d_value:
                    return False
        elif actual.get(key) != value:
            return False
    return True


@pytest.mark.parametrize('case_dir,expected,run', _collect_runs())
def test_case(case_dir: Path, expected: Dict[str, Any], run: Dict[str, Any]):
    schema = load_json(SCHEMA_PATH)
    template = load_json(case_dir / (run.get('profile') or expected['profile']))
    cache = run.get('cache', expected.get('cache'))
    cache_dir = case_dir / cache if cache else None

    if run['result'] == 'template_error':
        with pytest.raises(ValidationError) as exc_info:
            STIXTemplateValidator(schema, template, local_store_dir=cache_dir, extension_dir=EXTENSIONS_DIR)
        if 'contains' in run:
            assert run['contains'] in str(exc_info.value), str(exc_info.value)
        return

    # The cache folder is passed the same way a caller would pass it; the resulting store is then
    # wrapped so the test can see whether it was queried.
    # Every run is also checked against the STIX 2.1 specification, with the extension schemas in
    # extensions/ (for example the incident extension). A run can turn this off with
    # "options": {"stix_validation": false} to test a template rule on deliberately invalid STIX.
    options = dict(run.get('options', {}))
    options.setdefault('extension_dir', EXTENSIONS_DIR)
    validator = STIXTemplateValidator(schema, template, local_store_dir=cache_dir, **options)
    if cache_dir is not None:
        assert isinstance(validator.object_store, LocalFolderObjectStore)
    store = validator.object_store = RecordingObjectStore(validator.object_store)
    document = load_json(case_dir / run['document'])
    errors = [e.to_dict() for e in validator.validate_stix_document(document)]
    messages = [e['message'] for e in errors]

    if run['result'] == 'accept':
        assert errors == [], f"{expected['description']}\nExpected accept, got:\n" + "\n".join(messages)
    else:
        assert errors, f"{expected['description']}\nExpected reject, but the document was accepted."
        for exp_err in run.get('errors', []):
            assert any(_error_matches(exp_err, a) for a in errors), (
                f"{expected['description']}\nExpected an error matching {exp_err}\nActual errors:\n" + "\n".join(messages))
        if 'exact_error_count' in run:
            assert len(errors) == run['exact_error_count'], "Unexpected error count:\n" + "\n".join(messages)

    if 'store_called' in run:
        assert bool(store.calls) == run['store_called'], f"Object store calls: {store.calls}"
    if 'store_batches' in run:
        actual = [sorted(b) for b in store.batches]
        assert actual == [sorted(b) for b in run['store_batches']], f"Object store batches: {store.batches}"


# ---------------------------------------------------------------------------
# Resolution unit tests (recursion, cycles, depth) that need a scripted store
# ---------------------------------------------------------------------------

def _rel(rel_id: str, src: str, tgt: str) -> Dict[str, Any]:
    return {"type": "relationship", "spec_version": "2.1", "id": rel_id, "relationship_type": "related-to",
            "source_ref": src, "target_ref": tgt, "created": "2026-01-01T00:00:00Z", "modified": "2026-01-01T00:00:00Z"}


def _ident(stix_id: str) -> Dict[str, Any]:
    return {"type": "identity", "spec_version": "2.1", "id": stix_id, "name": stix_id,
            "created": "2026-01-01T00:00:00Z", "modified": "2026-01-01T00:00:00Z"}


INC = {"type": "incident", "spec_version": "2.1", "id": "incident--00000000-0000-4000-8000-000000000001", "name": "i",
       "created": "2026-01-01T00:00:00Z", "modified": "2026-01-01T00:00:00Z"}
REL_A = "relationship--00000000-0000-4000-8000-00000000000a"
REL_B = "relationship--00000000-0000-4000-8000-00000000000b"
ID_X = "identity--00000000-0000-4000-8000-0000000000aa"
ID_Y = "identity--00000000-0000-4000-8000-0000000000bb"


def _validator(store, max_depth=5, **template_extra):
    # These tests exercise resolution mechanics with minimal synthetic objects (for example a
    # relationship that targets another relationship), so STIX spec validation is turned off.
    template = {"resolve_external": True, "object_limits": {"incident": {"min_count": 1}}}
    template.update(template_extra)
    return STIXTemplateValidator(load_json(SCHEMA_PATH), template, object_store=store, max_depth=max_depth,
                                 stix_validation=False)


def test_resolution_is_recursive():
    # envelope: incident -> REL_A (in store); REL_A: ID_X -> ID_Y (both in store)
    store = DictObjectStore([_rel(REL_A, ID_X, ID_Y), _ident(ID_X), _ident(ID_Y)])
    validator = _validator(store)
    envelope = [INC, _rel("relationship--00000000-0000-4000-8000-0000000000e1", INC["id"], REL_A)]
    all_objects, resolved, unresolved = validator._build_object_set(envelope)
    assert resolved == {REL_A, ID_X, ID_Y}
    assert unresolved == {}
    assert validator.validate_stix_document(envelope) == []


def test_resolution_stops_on_cycles_and_queries_each_id_once():
    store = DictObjectStore([_rel(REL_A, INC["id"], REL_B), _rel(REL_B, REL_A, INC["id"])])
    validator = _validator(store)
    envelope = [INC, _rel("relationship--00000000-0000-4000-8000-0000000000e2", INC["id"], REL_A),
                _rel("relationship--00000000-0000-4000-8000-0000000000e3", INC["id"], REL_A)]
    _, resolved, unresolved = validator._build_object_set(envelope)
    assert resolved == {REL_A, REL_B}
    assert unresolved == {}
    assert sorted(store.calls) == sorted([REL_A, REL_B])


def test_resolution_respects_max_depth():
    store = DictObjectStore([_rel(REL_A, ID_X, ID_Y), _ident(ID_X), _ident(ID_Y)])
    validator = STIXTemplateValidator(load_json(SCHEMA_PATH), {"resolve_external": True}, object_store=store, max_depth=1)
    envelope = [INC, _rel("relationship--00000000-0000-4000-8000-0000000000e4", INC["id"], REL_A)]
    _, resolved, unresolved = validator._build_object_set(envelope)
    assert resolved == {REL_A}
    assert set(unresolved) == {ID_X, ID_Y}
    assert unresolved[ID_X][0]['path'] == 'source_ref'


def test_resolve_external_off_never_queries_store():
    store = DictObjectStore([_ident(ID_X)])
    validator = _validator(store, resolve_external=False, unresolved_object_behavior="allowed")
    envelope = [INC, _rel("relationship--00000000-0000-4000-8000-0000000000e5", INC["id"], ID_X)]
    assert validator.validate_stix_document(envelope) == []
    assert store.calls == []


def test_default_store_is_placeholder():
    validator = STIXTemplateValidator(load_json(SCHEMA_PATH), {"resolve_external": True}, stix_validation=False)
    envelope = [INC, _rel("relationship--00000000-0000-4000-8000-0000000000e6", INC["id"], ID_X)]
    errors = validator.validate_stix_document(envelope)
    assert [(e.error_type, e.paths, e.additional_values) for e in errors] == [('unresolved_reference', ['target_ref'], [ID_X])]


def test_default_max_depth_is_one():
    store = DictObjectStore([_rel(REL_A, ID_X, ID_Y), _ident(ID_X), _ident(ID_Y)])
    validator = STIXTemplateValidator(load_json(SCHEMA_PATH), {"resolve_external": True}, object_store=store)
    assert validator.max_depth == 1
    envelope = [INC, _rel("relationship--00000000-0000-4000-8000-0000000000e7", INC["id"], REL_A)]
    _, resolved, unresolved = validator._build_object_set(envelope)
    assert resolved == {REL_A}
    assert set(unresolved) == {ID_X, ID_Y}


def test_max_depth_zero_resolves_nothing():
    store = DictObjectStore([_ident(ID_X)])
    validator = _validator(store, max_depth=0)
    envelope = [INC, _rel("relationship--00000000-0000-4000-8000-0000000000e8", INC["id"], ID_X)]
    _, resolved, unresolved = validator._build_object_set(envelope)
    assert resolved == set() and set(unresolved) == {ID_X}
    assert store.calls == []


@pytest.mark.parametrize("bad", [-1, 1.5, "2", None, True])
def test_invalid_max_depth_rejected(bad):
    with pytest.raises(ValueError):
        STIXTemplateValidator(load_json(SCHEMA_PATH), {}, max_depth=bad)


@pytest.mark.parametrize("bad", [0, -3, 2.0, "5", True])
def test_invalid_max_objects_rejected(bad):
    with pytest.raises(ValueError):
        STIXTemplateValidator(load_json(SCHEMA_PATH), {}, max_objects=bad)


def test_max_objects_stops_resolution_early():
    # a long chain in the store: the limit stops lookups once it is reached
    chain = [_ident(f"identity--00000000-0000-4000-8000-{i:012d}") for i in range(20)]
    for i in range(19):
        chain[i]["created_by_ref"] = chain[i + 1]["id"]
    store = DictObjectStore(chain)
    validator = _validator(store, max_depth=50)
    validator.max_objects = 5
    envelope = [INC, dict(_ident("identity--00000000-0000-4000-8000-0000000000ff"), created_by_ref=chain[0]["id"])]
    errors = validator.validate_stix_document(envelope)
    assert [e.error_type for e in errors] == ['object_limit_exceeded']
    # one lookup per level: 2 envelope objects + 3 resolved = 5; the 4th lookup could make 6, so it is never made
    assert store.batches == [[chain[i]["id"]] for i in range(3)]
    assert errors[0].details['pending_refs'] == [chain[3]["id"]]


# ---------------------------------------------------------------------------
# Local folder store
# ---------------------------------------------------------------------------

def _write(folder: Path, name: str, data) -> None:
    (folder / name).write_text(json.dumps(data) if not isinstance(data, str) else data, encoding='utf-8')


def test_local_store_reads_object_file(tmp_path):
    _write(tmp_path, f"{ID_X}.json", _ident(ID_X))
    store = LocalFolderObjectStore(tmp_path)
    assert store.get(ID_X)["id"] == ID_X
    assert store.get(ID_Y) is None


def test_local_store_reads_bundle_and_list_files(tmp_path):
    _write(tmp_path, f"{ID_X}.json", {"type": "bundle", "id": "bundle--00000000-0000-4000-8000-000000000099",
                                      "objects": [_ident(ID_Y), _ident(ID_X)]})
    _write(tmp_path, f"{ID_Y}.json", [_ident(ID_Y)])
    store = LocalFolderObjectStore(tmp_path)
    assert store.get(ID_X)["id"] == ID_X
    assert store.get(ID_Y)["id"] == ID_Y


def test_local_store_ignores_bad_files(tmp_path):
    _write(tmp_path, f"{ID_X}.json", "{not json")
    _write(tmp_path, f"{ID_Y}.json", _ident(ID_X))  # file name and object id do not match
    store = LocalFolderObjectStore(tmp_path)
    assert store.get(ID_X) is None
    assert store.get(ID_Y) is None


@pytest.mark.parametrize("bad_id", ["../secret", "identity--../../x", "identity--not-a-uuid", "", None,
                                    "identity--00000000-0000-4000-8000-0000000000aa/../x"])
def test_local_store_only_looks_up_stix_ids(tmp_path, bad_id):
    (tmp_path / "sub").mkdir()
    _write(tmp_path, "secret.json", _ident(ID_X))
    store = LocalFolderObjectStore(tmp_path / "sub")
    assert store.get(bad_id) is None


def test_local_store_dir_must_exist(tmp_path):
    with pytest.raises(ValueError):
        STIXTemplateValidator(load_json(SCHEMA_PATH), {}, local_store_dir=tmp_path / "missing")


def test_local_store_dir_resolves_references(tmp_path):
    _write(tmp_path, f"{ID_X}.json", _ident(ID_X))
    validator = STIXTemplateValidator(load_json(SCHEMA_PATH), {"resolve_external": True}, local_store_dir=tmp_path)
    envelope = [INC, _rel("relationship--00000000-0000-4000-8000-0000000000e9", INC["id"], ID_X)]
    _, resolved, unresolved = validator._build_object_set(envelope)
    assert resolved == {ID_X} and unresolved == {}


def test_local_store_dir_is_checked_before_object_store(tmp_path):
    local = dict(_ident(ID_X), name="from folder")
    _write(tmp_path, f"{ID_X}.json", local)
    other = DictObjectStore([dict(_ident(ID_X), name="from store"), _ident(ID_Y)])
    validator = STIXTemplateValidator(load_json(SCHEMA_PATH), {"resolve_external": True},
                                      object_store=other, local_store_dir=tmp_path)
    assert isinstance(validator.object_store, ChainedObjectStore)
    assert validator.object_store.get(ID_X)["name"] == "from folder"
    assert validator.object_store.get(ID_Y)["id"] == ID_Y
    assert other.calls == [ID_Y]


# ---------------------------------------------------------------------------
# Batched lookups
# ---------------------------------------------------------------------------

ID_Z = "identity--00000000-0000-4000-8000-0000000000cc"


def test_one_lookup_per_level():
    store = BulkOnlyStore([_ident(ID_X), _ident(ID_Y), _ident(ID_Z)])
    validator = _validator(store, max_depth=1)
    envelope = [INC] + [_rel(f"relationship--00000000-0000-4000-8000-0000000001{i:02d}", INC["id"], ref)
                        for i, ref in enumerate([ID_X, ID_Y, ID_Z, ID_X])]
    _, resolved, unresolved = validator._build_object_set(envelope)
    assert resolved == {ID_X, ID_Y, ID_Z} and unresolved == {}
    assert len(store.batches) == 1
    assert sorted(store.batches[0]) == sorted([ID_X, ID_Y, ID_Z])  # ID_X referenced twice, asked for once


def test_next_level_is_one_more_lookup():
    # level 1: REL_A and REL_B; level 2: the four identities they point at, in one lookup
    ids = [f"identity--00000000-0000-4000-8000-0000000002{i:02d}" for i in range(4)]
    store = BulkOnlyStore([_rel(REL_A, ids[0], ids[1]), _rel(REL_B, ids[2], ids[3])] + [_ident(i) for i in ids])
    validator = _validator(store, max_depth=2)
    envelope = [INC, _rel("relationship--00000000-0000-4000-8000-0000000000f1", INC["id"], REL_A),
                _rel("relationship--00000000-0000-4000-8000-0000000000f2", INC["id"], REL_B)]
    _, resolved, unresolved = validator._build_object_set(envelope)
    assert resolved == {REL_A, REL_B, *ids} and unresolved == {}
    assert [sorted(b) for b in store.batches] == [sorted([REL_A, REL_B]), sorted(ids)]


def test_missing_ids_are_asked_for_once():
    store = BulkOnlyStore([_ident(ID_X)])
    validator = _validator(store, max_depth=3)
    envelope = [INC, _rel("relationship--00000000-0000-4000-8000-0000000000f3", INC["id"], ID_X),
                _rel("relationship--00000000-0000-4000-8000-0000000000f4", INC["id"], ID_Y),
                _rel("relationship--00000000-0000-4000-8000-0000000000f5", ID_Y, INC["id"])]
    _, resolved, unresolved = validator._build_object_set(envelope)
    assert resolved == {ID_X}
    assert set(unresolved) == {ID_Y} and len(unresolved[ID_Y]) == 2
    assert [sorted(b) for b in store.batches] == [sorted([ID_X, ID_Y])]


def test_default_get_many_uses_get():
    class GetOnly(ObjectStore):
        def __init__(self):
            self.asked = []

        def get(self, stix_id):
            self.asked.append(stix_id)
            return _ident(stix_id) if stix_id == ID_X else None

    store = GetOnly()
    assert store.get_many([ID_X, ID_Y]) == {ID_X: _ident(ID_X)}
    assert store.asked == [ID_X, ID_Y]


def test_chained_get_many_passes_only_missing_ids_on(tmp_path):
    _write(tmp_path, f"{ID_X}.json", _ident(ID_X))
    second = BulkOnlyStore([_ident(ID_Y)])
    chained = ChainedObjectStore(LocalFolderObjectStore(tmp_path), second)
    found = chained.get_many([ID_X, ID_Y, ID_Z])
    assert set(found) == {ID_X, ID_Y}
    assert second.batches == [[ID_Y, ID_Z]]


def test_limit_checked_before_lookup_using_batch_size():
    # 1 envelope object + 3 ids in the batch = 4 > 3: aborted without calling the store,
    # even though only one of the ids exists
    store = BulkOnlyStore([_ident(ID_X)])
    validator = _validator(store, max_depth=1)
    validator.max_objects = 3
    envelope = [dict(INC, object_refs=[ID_X, ID_Y, ID_Z])]
    errors = validator.validate_stix_document(envelope)
    assert [e.error_type for e in errors] == ['object_limit_exceeded']
    assert errors[0].details['requested'] == 3 and errors[0].details['analyzed'] == 1
    assert errors[0].details['pending_refs'] == sorted([ID_X, ID_Y, ID_Z])
    assert errors[0].details['pending_by_type'] == {'identity': 3}
    assert "lookup was not made" in errors[0].message
    assert store.batches == []


def test_limit_exactly_reached_by_batch_is_allowed():
    store = BulkOnlyStore([_ident(ID_X), _ident(ID_Y), _ident(ID_Z)])
    validator = _validator(store, max_depth=1)
    validator.max_objects = 4
    envelope = [dict(INC, object_refs=[ID_X, ID_Y, ID_Z])]
    assert validator.validate_stix_document(envelope) == []
    assert len(store.batches) == 1


def test_pending_counts_unique_ids_per_type():
    # the same ids are referenced several times from different properties; each is counted once per type
    store = BulkOnlyStore([])
    validator = _validator(store, max_depth=1)
    validator.max_objects = 3
    report = {"type": "report", "spec_version": "2.1", "id": "report--00000000-0000-4000-8000-000000000301",
              "name": "r", "published": "2026-01-01T00:00:00Z", "created_by_ref": ID_X,
              "object_refs": [ID_X, ID_Y, REL_A, ID_X, REL_A],
              "created": "2026-01-01T00:00:00Z", "modified": "2026-01-01T00:00:00Z"}
    errors = validator.validate_stix_document([INC, report])
    assert [e.error_type for e in errors] == ['object_limit_exceeded']
    assert errors[0].details['pending_by_type'] == {'identity': 2, 'relationship': 1}
    assert errors[0].details['requested'] == 3
    assert store.batches == []


# ---------------------------------------------------------------------------
# STIX id format
# ---------------------------------------------------------------------------

UUID = "4cc03dce-515f-55ac-bb52-e7e5e93259bb"


@pytest.mark.parametrize("value", [
    f"identity--{UUID}",
    f"attack-pattern--{UUID}",
    f"marking-definition--{UUID}",
    f"x-acme-custom-object--{UUID}",
    f"ipv4-addr--{UUID}",
    f"x509-certificate--{UUID}",
    f"identity--{UUID.upper()}",
])
def test_valid_stix_ids(value):
    assert is_stix_id(value)


@pytest.mark.parametrize("value", [
    f"Identity--{UUID}",                 # uppercase type
    f"attack_pattern--{UUID}",           # underscore
    f"attack--pattern--{UUID}",          # double hyphen inside the type
    f"-identity--{UUID}",                # leading hyphen
    f"identity---{UUID}",                # trailing hyphen on the type
    f"4identity--{UUID}",                # starts with a digit
    f"--{UUID}",                         # no type
    f"identity-{UUID}",                  # single separator
    "identity--not-a-uuid-at-all-0000000000000",
    f"identity--{UUID[:-1]}",            # UUID too short
    f"identity--{UUID}0",                # UUID too long
    f"identity--{UUID.replace('-', '')}",  # UUID without hyphens
    f"identity--{UUID[:-1]}g",           # non-hex character
    f"identity--{UUID}\n",               # trailing newline
    f" identity--{UUID}",                # leading space
    f"identity--{UUID}/../x",
    "", None, 5, ["identity--" + UUID],
])
def test_invalid_stix_ids(value):
    assert not is_stix_id(value)


def test_invalid_ids_are_not_collected_as_references():
    obj = {"type": "report", "id": f"report--{UUID}", "created_by_ref": f"Identity--{UUID}",
           "object_refs": [f"identity--{UUID}", "attack--pattern--" + UUID, "not an id"]}
    assert STIXTemplateValidator._references_to_resolve(obj) == [("object_refs", f"identity--{UUID}")]


# ---------------------------------------------------------------------------
# STIX spec validation
# ---------------------------------------------------------------------------

def test_extension_dir_must_exist(tmp_path):
    with pytest.raises(ValueError):
        STIXTemplateValidator(load_json(SCHEMA_PATH), {}, extension_dir=tmp_path / "missing")


def test_spec_validation_is_offline(monkeypatch):
    # schema $refs to raw.githubusercontent.com must resolve from local files, never the network
    import requests
    import stix2validator.validator as s2v

    def no_network(*args, **kwargs):
        raise AssertionError(f"network access attempted: {args}")

    monkeypatch.setattr(requests, "get", no_network)
    monkeypatch.setattr(s2v.requests, "get", no_network)
    monkeypatch.setattr(s2v, "_HTTP_SCHEMAS", {})
    monkeypatch.setattr(s2v, "_FILE_SCHEMAS", {})
    monkeypatch.setattr(s2v, "_PATCHED_SCHEMAS", {})
    document = load_json(CASES_DIR / "S1_stix_spec_validation" / "bad_extension_value.json")
    violations = SpecValidator(EXTENSIONS_DIR).validate_objects(document["objects"])
    assert len(violations) == 1 and "determination" in violations[0].message
    assert SpecValidator(EXTENSIONS_DIR).validate_objects(
        load_json(ROOT_DIR / "examples" / "stix" / "incident_ransom_report.json")["objects"]) == []


def test_spec_validation_resolves_http_core_schema_urls_locally(tmp_path, monkeypatch):
    # an extension schema that refers to the core schemas with http:// still validates offline
    import requests
    import stix2validator.validator as s2v

    def no_network(*args, **kwargs):
        raise AssertionError(f"network access attempted: {args}")

    monkeypatch.setattr(requests, "get", no_network)
    monkeypatch.setattr(s2v.requests, "get", no_network)
    monkeypatch.setattr(s2v, "_HTTP_SCHEMAS", {})
    monkeypatch.setattr(s2v, "_FILE_SCHEMAS", {})
    monkeypatch.setattr(s2v, "_PATCHED_SCHEMAS", {})
    ext_id = "extension-definition--" + UUID
    core = "http://raw.githubusercontent.com/oasis-open/cti-stix2-json-schemas/stix2.1/schemas/"
    (tmp_path / f"{ext_id}.json").write_text(json.dumps({
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "allOf": [{"$ref": core + "common/core.json"},
                  {"properties": {"x_level": {"type": "integer"}}, "required": ["x_level"]}]}), encoding="utf-8")
    obj = {"type": "x-thing", "spec_version": "2.1", "id": "x-thing--" + UUID,
           "created": "2026-01-01T00:00:00.000Z", "modified": "2026-01-01T00:00:00.000Z",
           "extensions": {ext_id: {"extension_type": "new-sdo"}}, "x_level": 2, "x_other": "kept"}
    assert SpecValidator(tmp_path).validate_object(obj) == []
    bad = dict(obj, x_level="high")
    assert len(SpecValidator(tmp_path).validate_object(bad)) == 1


def test_spec_validation_reports_unprocessable_objects():
    violations = SpecValidator().validate_object({"id": "identity--" + UUID})
    assert len(violations) == 1


def test_spec_validation_off_skips_checks():
    validator = STIXTemplateValidator(load_json(SCHEMA_PATH), {}, stix_validation=False)
    assert validator.spec_validator is None
    assert validator.validate_stix_document([{"type": "identity", "id": "identity--" + UUID}]) == []


# ---------------------------------------------------------------------------
# Example hygiene: objects from the incident extension suite declare their extensions
# ---------------------------------------------------------------------------

NEW_SDO_EXTENSIONS = {
    "impact": "extension-definition--7cc33dd6-f6a1-489b-98ea-522d351d71b9",
    "event": "extension-definition--4ca6de00-5b0d-45ef-a1dc-ea7279ea910e",
    "task": "extension-definition--2074a052-8be4-4932-849e-f5e7798e0030",
}


# documents that break the rule on purpose, to show that the spec check rejects them
DELIBERATELY_INVALID = {
    "examples/cases/S1_stix_spec_validation/impact_category_mismatch.json",
    "examples/cases/S1_stix_spec_validation/impact_category_extension_missing.json",
}


def _example_objects():
    for path in sorted((ROOT_DIR / "examples").rglob("*.json")):
        if path.name == "expected.json" or path.name.startswith("profile"):
            continue
        if path.relative_to(ROOT_DIR).as_posix() in DELIBERATELY_INVALID:
            continue
        data = load_json(path)
        objects = data.get("objects") if isinstance(data, dict) and "objects" in data else data
        if isinstance(objects, dict):
            objects = [objects]
        for obj in objects if isinstance(objects, list) else []:
            if isinstance(obj, dict) and obj.get("type") in NEW_SDO_EXTENSIONS:
                yield path.relative_to(ROOT_DIR), obj


def test_examples_declare_extension_definitions():
    problems = []
    for path, obj in _example_objects():
        extensions = obj.get("extensions") or {}
        if NEW_SDO_EXTENSIONS[obj["type"]] not in extensions:
            problems.append(f"{path}: {obj.get('id')} does not declare {NEW_SDO_EXTENSIONS[obj['type']]}")
        category = obj.get("impact_category")
        if obj["type"] == "impact" and category and f"{category}-ext" not in extensions:
            problems.append(f"{path}: {obj.get('id')} has impact_category '{category}' but no '{category}-ext' extension")
    assert not problems, "\n".join(problems)



@pytest.mark.parametrize("category,extensions,count", [
    ("availability", {"availability-ext": {}}, 0),
    (None, {}, 0),                                            # no category and no category extension
    ("monetary", {"monetary-ext": {}}, 0),                    # a category outside the defined set, with its extension
    ("availability", {}, 1),                                  # category without its extension
    ("availability", {"integrity-ext": {}}, 2),               # wrong extension (and the right one missing)
    ("availability", {"availability-ext": {}, "integrity-ext": {}}, 1),  # an extra defined category extension
    (None, {"availability-ext": {}}, 1),                      # category extension without impact_category
])
def test_impact_category_must_match_extension(category, extensions, count):
    impact = {"type": "impact", "id": "impact--" + UUID, "extensions": dict(extensions)}
    if category is not None:
        impact["impact_category"] = category
    assert len(impact_category_problems(impact)) == count


def test_impact_category_check_ignores_other_types():
    assert impact_category_problems({"type": "incident", "impact_category": "availability"}) == []
