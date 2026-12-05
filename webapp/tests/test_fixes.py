import pytest

from webapp.fixes import apply_operations, FixError

T = "2023-01-01T00:00:00.000Z"
INC = "incident--6bf7cae1-56e1-5b51-823b-a01024bbce02"
IDN = "identity--4f8f0058-c9b5-507b-b2ac-b77403feac98"
REL = "relationship--68756c68-98a5-5d70-8052-423e198d3688"
REP = "report--9c4ea2fd-934b-5462-9769-b35d123ffab6"
SIG = "sighting--910414d1-7814-5a2d-b4f0-6dacfa07494a"


def envelope():
    return {"more": False, "objects": [
        {"type": "incident", "id": INC, "created": T, "modified": T, "name": "i", "created_by_ref": IDN},
        {"type": "identity", "id": IDN, "created": T, "modified": T, "name": "v"},
        {"type": "relationship", "id": REL, "created": T, "modified": T, "relationship_type": "impacts",
         "source_ref": INC, "target_ref": IDN},
        {"type": "sighting", "id": SIG, "created": T, "modified": T, "sighting_of_ref": IDN},
        {"type": "report", "id": REP, "created": T, "modified": T, "object_refs": [INC, IDN, REL, SIG]},
    ]}


def by_id(doc):
    return {o["id"]: o for o in doc["objects"]}


def test_remove_cascades_and_keeps_envelope_shape():
    original = envelope()
    doc, changes = apply_operations(original, [{"op": "remove_object", "id": IDN}])
    assert original == envelope(), "the input must not change"
    assert list(doc) == ["more", "objects"] and doc["more"] is False
    objs = by_id(doc)
    assert set(objs) == {INC, REP}
    assert "created_by_ref" not in objs[INC]
    assert objs[REP]["object_refs"] == [INC]
    kinds = {c["id"]: c["kind"] for c in changes}
    assert kinds == {IDN: "removed", REL: "removed", SIG: "removed", INC: "modified", REP: "modified"}
    assert objs[REP]["modified"] > T  # a changed object gets a new version timestamp
    assert any("pointed at removed object" in n for c in changes for n in c["notes"])


def test_refs_and_properties():
    doc, changes = apply_operations(envelope(), [
        {"op": "remove_ref", "id": REP, "path": "object_refs", "value": SIG},
        {"op": "add_ref", "id": INC, "path": "extensions.x.impact_refs", "value": IDN},
        {"op": "set_property", "id": REL, "path": "relationship_type", "value": "related-to"},
        {"op": "delete_property", "id": INC, "path": "created_by_ref"},
    ])
    objs = by_id(doc)
    assert SIG not in objs[REP]["object_refs"]
    assert objs[INC]["extensions"]["x"]["impact_refs"] == [IDN]
    assert objs[REL]["relationship_type"] == "related-to"
    assert "created_by_ref" not in objs[INC]
    assert all(c["diff"] for c in changes)


def test_add_and_replace():
    new = {"type": "relationship", "id": "relationship--11111111-1111-4111-8111-111111111111",
           "relationship_type": "x", "source_ref": INC, "target_ref": IDN}
    doc, changes = apply_operations(envelope(), [{"op": "add_object", "object": new}])
    assert doc["objects"][-1] == new and changes[0]["kind"] == "added"
    replaced = dict(envelope()["objects"][1], name="w")
    doc, _ = apply_operations(envelope(), [{"op": "replace_object", "id": IDN, "object": replaced}])
    assert by_id(doc)[IDN]["name"] == "w"


def test_list_and_bundle_shapes():
    objs = envelope()["objects"]
    doc, _ = apply_operations(objs, [{"op": "remove_object", "id": SIG}])
    assert isinstance(doc, list) and len(doc) == 4
    bundle = {"type": "bundle", "id": "bundle--11111111-1111-4111-8111-111111111111", "objects": objs}
    doc, _ = apply_operations(bundle, [{"op": "remove_object", "id": SIG}])
    assert doc["type"] == "bundle" and len(doc["objects"]) == 4


@pytest.mark.parametrize("ops", [
    [],
    [{"op": "explode"}],
    [{"op": "remove_object", "id": "identity--00000000-0000-4000-8000-000000000000"}],
    [{"op": "remove_ref", "id": REP, "path": "object_refs", "value": "nope"}],
    [{"op": "replace_object", "id": IDN, "object": {"id": INC}}],
    [{"op": "add_object", "object": {"id": IDN}}],
])
def test_bad_operations(ops):
    with pytest.raises(FixError):
        apply_operations(envelope(), ops)
