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
from typing import Any, Dict, Iterable, Optional, Union


# A STIX identifier: <object type>--<UUID>.
# The object type is lowercase segments separated by single hyphens. It starts with a letter, and
# segments may contain digits so that types such as ipv4-addr and x509-certificate are accepted.
# The UUID is the RFC 4122 8-4-4-4-12 hex form (hex digits in either case, as RFC 4122 allows).
STIX_ID_PATTERN = re.compile(
    r'[a-z][a-z0-9]*(?:-[a-z0-9]+)*'
    r'--'
    r'[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}'
)


def is_stix_id(value: Any) -> bool:
    """True if value is a string that is exactly a STIX identifier (see STIX_ID_PATTERN)."""
    return isinstance(value, str) and STIX_ID_PATTERN.fullmatch(value) is not None


class ObjectStore:
    """Interface for anything that can look up STIX objects by id.

    The validator always calls ``get_many`` with every id it needs at one level of the reference
    graph, so a remote store (such as TAXII) can fetch them in a single request, or in parallel,
    instead of one HTTP call per id. Subclasses must implement ``get``; overriding ``get_many``
    is optional and only needed for bulk or concurrent fetching.
    """

    def get(self, stix_id: str) -> Optional[Dict[str, Any]]:
        """Return the STIX object with this id, or None if it cannot be found."""
        raise NotImplementedError

    def get_many(self, stix_ids: Iterable[str]) -> Dict[str, Dict[str, Any]]:
        """Return {id: object} for every id that can be found. Ids that cannot be found are left out.

        The default calls ``get`` once per id.
        """
        found: Dict[str, Dict[str, Any]] = {}
        for stix_id in stix_ids:
            obj = self.get(stix_id)
            if obj is not None:
                found[stix_id] = obj
        return found


class NullObjectStore(ObjectStore):
    """Placeholder store that never resolves anything."""

    def get(self, stix_id: str) -> Optional[Dict[str, Any]]:
        return None

    def get_many(self, stix_ids: Iterable[str]) -> Dict[str, Dict[str, Any]]:
        return {}


class LocalFolderObjectStore(ObjectStore):
    """Store backed by a folder of JSON files, one per object, named ``<STIX id>.json``.

    For example ``identity--4cc03dce-515f-55ac-bb52-e7e5e93259bb.json``. A file may hold the
    object itself, or a bundle, TAXII envelope or list that contains an object with that id.

    Only ids that pass ``is_stix_id`` (``<type>--<UUID>``) are looked up, so an id can never
    name a file outside the folder. A missing file, a file that is not valid JSON or a file
    without an object of that id is treated as "not found".
    """

    def __init__(self, folder: Union[str, Path]):
        self.folder = Path(folder)
        if not self.folder.is_dir():
            raise ValueError(f"Local object store folder not found: {self.folder}")

    def get(self, stix_id: str) -> Optional[Dict[str, Any]]:
        if not is_stix_id(stix_id):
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

    def get_many(self, stix_ids: Iterable[str]) -> Dict[str, Dict[str, Any]]:
        """Ask each store, in order, for the ids the earlier stores did not have (one batch per store)."""
        remaining = list(dict.fromkeys(stix_ids))
        found: Dict[str, Dict[str, Any]] = {}
        for store in self.stores:
            if not remaining:
                break
            batch = store.get_many(remaining)
            found.update({k: v for k, v in batch.items() if k in remaining and v is not None})
            remaining = [i for i in remaining if i not in found]
        return found
