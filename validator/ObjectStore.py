"""Object stores used to resolve references to objects that are not in the envelope.

Available stores:
  - NullObjectStore: placeholder that never finds anything (the default)
  - LocalFolderObjectStore: reads <STIX id>.json files from a local folder (a local cache)
  - ChainedObjectStore: tries several stores in order

Planned (see docs/validator-plan.md):
  - a TAXII-backed store that takes TAXII client arguments (server, API root, collection,
    credentials) and fetches objects by id, used behind the local cache
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, Optional, Union


class ObjectStore:
    """Interface for anything that can look up a STIX object by id."""

    def get(self, stix_id: str) -> Optional[Dict[str, Any]]:
        """Return the STIX object with this id, or None if it cannot be found."""
        raise NotImplementedError


class NullObjectStore(ObjectStore):
    """Placeholder store that never resolves anything."""

    def get(self, stix_id: str) -> Optional[Dict[str, Any]]:
        return None


class LocalFolderObjectStore(ObjectStore):
    """Store backed by a folder of JSON files, one per object, named ``<STIX id>.json``.

    For example ``identity--4cc03dce-515f-55ac-bb52-e7e5e93259bb.json``. A file may hold the
    object itself, or a bundle, TAXII envelope or list that contains an object with that id.

    Only ids that look like STIX ids (``<type>--<UUID>``) are looked up, so an id can never
    name a file outside the folder. A missing file, a file that is not valid JSON or a file
    without an object of that id is treated as "not found".
    """

    _ID_PATTERN = re.compile(r'^[a-z0-9][a-z0-9-]*--[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$')

    def __init__(self, folder: Union[str, Path]):
        self.folder = Path(folder)
        if not self.folder.is_dir():
            raise ValueError(f"Local object store folder not found: {self.folder}")

    def get(self, stix_id: str) -> Optional[Dict[str, Any]]:
        if not isinstance(stix_id, str) or not self._ID_PATTERN.match(stix_id):
            return None
        path = self.folder / f"{stix_id}.json"
        if not path.is_file():
            return None
        try:
            with open(path, 'r', encoding='utf-8') as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            return None
        return self._find(data, stix_id)

    @staticmethod
    def _find(data: Any, stix_id: str) -> Optional[Dict[str, Any]]:
        if isinstance(data, dict) and data.get('id') == stix_id and data.get('type') != 'bundle':
            return data
        if isinstance(data, dict):
            data = data.get('objects')
        if isinstance(data, list):
            for obj in data:
                if isinstance(obj, dict) and obj.get('id') == stix_id:
                    return obj
        return None


class ChainedObjectStore(ObjectStore):
    """Tries several stores in order and returns the first object found."""

    def __init__(self, *stores: ObjectStore):
        self.stores = list(stores)

    def get(self, stix_id: str) -> Optional[Dict[str, Any]]:
        for store in self.stores:
            obj = store.get(stix_id)
            if obj is not None:
                return obj
        return None
