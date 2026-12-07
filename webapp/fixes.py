"""Apply suggested fixes to a STIX submission and describe exactly what changed.

A fix is a list of operations. Applying never changes the input: it returns a new document and a
change list that the GUI shows as a preview before the user accepts it.

Operations (every ``id`` is a STIX id in the document):

- ``{"op": "remove_object", "id": ...}``
- ``{"op": "remove_ref", "id": ..., "path": ..., "value": ...}``  drop one reference from a
  ``_refs`` list, or delete a single ``_ref`` property that holds that value
- ``{"op": "add_ref", "id": ..., "path": ..., "value": ...}``  append to a ``_refs`` list (created
  if missing)
- ``{"op": "set_property", "id": ..., "path": ..., "value": ...}``
- ``{"op": "delete_property", "id": ..., "path": ...}``
- ``{"op": "add_object", "object": {...}}``
- ``{"op": "replace_object", "id": ..., "object": {...}}``

Paths are dotted, like an ``embedded_references`` ``property_paths`` entry, and may go through extensions.

Removing an object also removes what would otherwise dangle: relationships and sightings that
point at it, its id in every ``_refs`` list, and any other ``_ref`` property that holds it. Those
follow-on changes are listed in the preview.

Any object that is changed (not added or removed) and has a ``modified`` timestamp gets a new one,
as STIX 2.1 requires for a new version of an object.
"""

from __future__ import annotations

import copy
import difflib
import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from .documents import get_objects, with_objects, describe

# Every operation name apply_operations understands; anything else is rejected with FixError.
OPS = {'remove_object', 'remove_ref', 'add_ref', 'set_property', 'delete_property', 'add_object', 'replace_object'}
# References an object cannot exist without: removing what a relationship's source_ref or
# target_ref, or a sighting's sighting_of_ref, points at removes that object too.
CASCADE_REF_KEYS = {'source_ref', 'target_ref', 'sighting_of_ref'}


class FixError(ValueError):
    """An operation cannot be applied to this document."""


def stix_now() -> str:
    """The current UTC time as a STIX timestamp with milliseconds, e.g. '2026-01-31T12:00:00.000Z'."""
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%f')[:-3] + 'Z'


def _split(path: str) -> List[str]:
    """Split a dotted property path into its parts; FixError if the path is missing or empty."""
    if not isinstance(path, str) or not path:
        raise FixError("an operation is missing its property path")
    return path.split('.')


def _parent(obj: Dict[str, Any], path: str, create: bool) -> Tuple[Dict[str, Any], str]:
    """Walk a dotted path down to the dict that holds its last part.

    Returns (that dict, last key), so the caller can read, set or delete the property. With
    create=True, missing (or non-dict) intermediate levels are created as empty dicts, as needed
    when setting a property inside an extension that is not there yet; with create=False a
    missing level raises FixError.
    """
    parts = _split(path)
    current = obj
    for part in parts[:-1]:
        if part not in current or not isinstance(current[part], dict):
            if not create:
                raise FixError(f"{obj.get('id')} has no property '{path}'")
            current[part] = {}
        current = current[part]
    return current, parts[-1]


def _strip_refs(value: Any, target: str, path: str, notes: List[str]) -> Any:
    """Remove target from every _ref/_refs below value. Returns the cleaned value."""
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            key_path = f"{path}.{key}" if path else key
            if key.endswith('_refs') and isinstance(item, list) and target in item:
                kept = [v for v in item if v != target]
                if kept:
                    out[key] = kept
                    notes.append(f"removed {target} from {key_path}")
                else:
                    notes.append(f"removed {key_path} (its only value was {target})")
                continue
            if key.endswith('_ref') and item == target:
                notes.append(f"removed {key_path} (it pointed at {target})")
                continue
            out[key] = _strip_refs(item, target, key_path, notes)
        return out
    if isinstance(value, list):
        return [_strip_refs(v, target, path, notes) for v in value]
    return value


def apply_operations(document: Any, operations: List[Dict[str, Any]]) -> Tuple[Any, List[Dict[str, Any]]]:
    """Return (new_document, changes). Each change is
    {kind: removed|modified|added, id, notes: [...], before, after, diff}."""
    if not isinstance(operations, list) or not operations:
        raise FixError("no operations given")

    # Work on deep copies so the caller's document is never changed. `current` is the working
    # set (id -> object); `order` keeps the original order, with added objects at the end.
    original = {o.get('id'): o for o in get_objects(document)}
    objects = [copy.deepcopy(o) for o in get_objects(document)]
    order = [o.get('id') for o in objects]
    current: Dict[str, Dict[str, Any]] = {o.get('id'): o for o in objects}
    notes: Dict[str, List[str]] = {}
    removed: Dict[str, str] = {}   # id -> why
    added: List[str] = []
    explicit_change: set = set()

    def need(obj_id: str) -> Dict[str, Any]:
        """The working copy of an object the operation names; FixError if it is not (or no longer) there."""
        if obj_id not in current:
            raise FixError(f"object {obj_id} is not in the submission")
        return current[obj_id]

    def remove(obj_id: str, why: str) -> None:
        """Remove an object and everything that would dangle without it.

        Works through a queue: relationships and sightings that point at a removed object are
        queued for removal in turn (with a note saying why), and every other object has the
        id stripped from its _ref/_refs properties. Notes for the preview are collected in
        `removed` and `notes`.
        """
        pending = [(obj_id, why)]
        while pending:
            rid, reason = pending.pop(0)
            if rid not in current:
                continue
            del current[rid]
            removed[rid] = reason
            for other_id, other in list(current.items()):
                if other.get('type') == 'relationship' and rid in (other.get('source_ref'), other.get('target_ref')):
                    pending.append((other_id, f"it pointed at removed object {rid}"))
                    continue
                if other.get('type') == 'sighting' and other.get('sighting_of_ref') == rid:
                    pending.append((other_id, f"it was a sighting of removed object {rid}"))
                    continue
                these: List[str] = []
                cleaned = _strip_refs(other, rid, '', these)
                if these:
                    current[other_id] = cleaned
                    notes.setdefault(other_id, []).extend(these)

    for op in operations:
        if not isinstance(op, dict) or op.get('op') not in OPS:
            raise FixError(f"unknown operation {op!r}")
        kind = op['op']
        if kind == 'remove_object':
            need(op.get('id'))
            remove(op['id'], 'removed as requested')
        elif kind == 'add_object':
            new = op.get('object')
            if not isinstance(new, dict) or not isinstance(new.get('id'), str):
                raise FixError("add_object needs an object with an id")
            if new['id'] in current:
                raise FixError(f"object {new['id']} is already in the submission")
            current[new['id']] = copy.deepcopy(new)
            order.append(new['id'])
            added.append(new['id'])
        elif kind == 'replace_object':
            need(op.get('id'))
            new = op.get('object')
            if not isinstance(new, dict):
                raise FixError("replace_object needs an object")
            if new.get('id') != op['id']:
                raise FixError("replace_object cannot change an object's id")
            current[op['id']] = copy.deepcopy(new)
            notes.setdefault(op['id'], []).append('replaced with the edited object')
            explicit_change.add(op['id'])
        else:
            obj = need(op.get('id'))
            path = op.get('path')
            if kind == 'set_property':
                parent, key = _parent(obj, path, create=True)
                old = parent.get(key, None)
                parent[key] = copy.deepcopy(op.get('value'))
                notes.setdefault(obj['id'], []).append(
                    f"set {path} to {json.dumps(op.get('value'))}" + ("" if old is None else f" (was {json.dumps(old)})"))
            elif kind == 'delete_property':
                parent, key = _parent(obj, path, create=False)
                if key not in parent:
                    raise FixError(f"{obj['id']} has no property '{path}'")
                del parent[key]
                notes.setdefault(obj['id'], []).append(f"deleted {path}")
            elif kind == 'add_ref':
                parent, key = _parent(obj, path, create=True)
                lst = parent.setdefault(key, [])
                if not isinstance(lst, list):
                    raise FixError(f"{obj['id']} {path} is not a list")
                if op.get('value') not in lst:
                    lst.append(op.get('value'))
                    notes.setdefault(obj['id'], []).append(f"added {op.get('value')} to {path}")
            elif kind == 'remove_ref':
                parent, key = _parent(obj, path, create=False)
                value = parent.get(key)
                target = op.get('value')
                if isinstance(value, list) and target in value:
                    kept = [v for v in value if v != target]
                    if kept:
                        parent[key] = kept
                        notes.setdefault(obj['id'], []).append(f"removed {target} from {path}")
                    else:
                        del parent[key]
                        notes.setdefault(obj['id'], []).append(f"removed {path} (its only value was {target})")
                elif value == target:
                    del parent[key]
                    notes.setdefault(obj['id'], []).append(f"removed {path} (it pointed at {target})")
                else:
                    raise FixError(f"{obj['id']} {path} does not hold {target}")
            explicit_change.add(obj['id'])

    # Build the result in the original order and describe every change for the preview.
    # A changed object whose `modified` is older than now gets a new `modified` timestamp.
    timestamp = stix_now()
    changes: List[Dict[str, Any]] = []
    new_objects: List[Dict[str, Any]] = []
    for obj_id in order:
        if obj_id in removed:
            before = original.get(obj_id)
            changes.append({'kind': 'removed', 'id': obj_id, 'label': describe(before or {'id': obj_id}),
                            'notes': [removed[obj_id]], 'before': before, 'after': None,
                            'diff': _diff(before, None)})
            continue
        if obj_id not in current:
            continue
        obj = current[obj_id]
        if obj_id in added:
            changes.append({'kind': 'added', 'id': obj_id, 'label': describe(obj), 'notes': ['new object'],
                            'before': None, 'after': obj, 'diff': _diff(None, obj)})
        elif obj != original.get(obj_id):
            if isinstance(obj.get('modified'), str) and obj['modified'] < timestamp:
                obj['modified'] = timestamp
                notes.setdefault(obj_id, []).append('updated its modified timestamp (a changed object is a new STIX version)')
            changes.append({'kind': 'modified', 'id': obj_id, 'label': describe(obj), 'notes': notes.get(obj_id, []),
                            'before': original.get(obj_id), 'after': obj, 'diff': _diff(original.get(obj_id), obj)})
        new_objects.append(obj)

    return with_objects(document, new_objects), changes


def _diff(before: Optional[Dict[str, Any]], after: Optional[Dict[str, Any]]) -> str:
    """A unified diff of two objects' pretty-printed JSON, shown in the fix preview.
    None stands for "no object" (an added or removed object)."""
    a = json.dumps(before, indent=2, ensure_ascii=False).splitlines() if before is not None else []
    b = json.dumps(after, indent=2, ensure_ascii=False).splitlines() if after is not None else []
    return '\n'.join(difflib.unified_diff(a, b, 'before', 'after', lineterm='', n=3))
