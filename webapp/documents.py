"""Helpers for the shapes a STIX submission can take.

The validator accepts a TAXII envelope (``{"objects": [...]}``), a STIX bundle, a plain list of
objects or a single object. Fixes change the object list and must keep the outer shape, so the
downloaded file looks like the uploaded one.
"""

from __future__ import annotations

import copy
from typing import Any, Dict, List


def get_objects(document: Any) -> List[Dict[str, Any]]:
    """The objects in a document, in order. Non-dict entries are skipped."""
    if isinstance(document, list):
        items = document
    elif isinstance(document, dict):
        if 'objects' in document:
            items = document.get('objects') or []
        elif document.get('type') == 'bundle' or 'more' in document or 'next' in document:
            items = []  # an empty bundle or TAXII envelope that has no "objects" key
        else:
            items = [document]
    else:
        items = []
    return [o for o in items if isinstance(o, dict)]


def with_objects(document: Any, objects: List[Dict[str, Any]]) -> Any:
    """A copy of document with its object list replaced, keeping the envelope or bundle around it."""
    if isinstance(document, dict) and ('objects' in document or document.get('type') == 'bundle'
                                       or 'more' in document or 'next' in document):
        new_doc = copy.deepcopy({k: v for k, v in document.items() if k != 'objects'})
        new_doc['objects'] = objects
        # keep "objects" where it was in the original key order
        if 'objects' in document:
            ordered = {}
            for key in document:
                ordered[key] = new_doc[key]
            for key in new_doc:
                ordered.setdefault(key, new_doc[key])
            new_doc = ordered
        return new_doc
    if isinstance(document, dict) and len(objects) == 1:
        return objects[0]
    return objects


def index_by_id(objects: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Map each object's STIX id to the object. Objects without a string id are left out;
    with duplicate ids the last one wins."""
    return {o['id']: o for o in objects if isinstance(o.get('id'), str)}


def ref_type(ref: Any) -> str:
    """The STIX type part of an id ('identity' for 'identity--1234...'), or '' if ref is not an id."""
    if isinstance(ref, str) and '--' in ref:
        return ref.split('--', 1)[0]
    return ''


def get_path(obj: Any, path: str) -> Any:
    """Read a dotted property path (the same syntax as an embedded_references property_paths entry)."""
    current = obj
    for part in path.split('.'):
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    return current


def is_single_ref_path(path: str) -> bool:
    """Whether an embedded reference property holds one reference rather than a list.

    Profiles no longer state this (embedded_references has no rule_type), so it is inferred
    from the STIX naming convention, which extensions follow too: a property whose name ends
    in _ref holds one identifier, one ending in _refs holds a list."""
    return path.split('.')[-1].endswith('_ref')


def describe(obj: Dict[str, Any]) -> str:
    """A short human label for an object: its name if it has one, else its id."""
    name = obj.get('name') or obj.get('value') or obj.get('relationship_type')
    if obj.get('type') == 'relationship':
        return f"relationship {obj.get('source_ref')} --{obj.get('relationship_type')}--> {obj.get('target_ref')}"
    if name and isinstance(name, str):
        return f"{obj.get('type')} “{name}” ({obj.get('id')})"
    return str(obj.get('id'))
