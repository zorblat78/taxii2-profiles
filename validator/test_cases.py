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
from validator.ObjectStore import ObjectStore, LocalFolderObjectStore, ChainedObjectStore

ROOT_DIR = Path(__file__).resolve().parent.parent
SCHEMA_PATH = ROOT_DIR / 'schema.json'
CASES_DIR = ROOT_DIR / 'examples' / 'cases'


def load_json(path: Path):
    with open(path, 'r', encoding='utf-8') as fh:
        return json.load(fh)


class RecordingObjectStore(ObjectStore):
    """Wraps the validator's own store and records every lookup."""

    def __init__(self, inner: ObjectStore):
        self.inner = inner
        self.calls: List[str] = []

    def get(self, stix_id: str):
        self.calls.append(stix_id)
        return self.inner.get(stix_id)


class DictObjectStore(ObjectStore):
    """Test-only store backed by a list of objects. Records every lookup."""

    def __init__(self, objects: Optional[List[Dict[str, Any]]] = None):
        self.objects = {o['id']: o for o in (objects or [])}
        self.calls: List[str] = []

    def get(self, stix_id: str):
        self.calls.append(stix_id)
        return self.objects.get(stix_id)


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
            STIXTemplateValidator(schema, template, local_store_dir=cache_dir)
        if 'contains' in run:
            assert run['contains'] in str(exc_info.value), str(exc_info.value)
        return

    # The cache folder is passed the same way a caller would pass it; the resulting store is then
    # wrapped so the test can see whether it was queried.
    validator = STIXTemplateValidator(schema, template, local_store_dir=cache_dir, **run.get('options', {}))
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
    template = {"resolve_external": True, "object_limits": {"incident": {"min_count": 1}}}
    template.update(template_extra)
    return STIXTemplateValidator(load_json(SCHEMA_PATH), template, object_store=store, max_depth=max_depth)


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
    validator = STIXTemplateValidator(load_json(SCHEMA_PATH), {"resolve_external": True})
    envelope = [INC, _rel("relationship--00000000-0000-4000-8000-0000000000e6", INC["id"], ID_X)]
    errors = validator.validate_stix_document(envelope)
    assert [e.details.get('reason') for e in errors] == ['unresolved_ref']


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
    assert len(store.calls) == 4  # 2 envelope objects + 3 resolved = 5, the 4th lookup trips the limit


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
