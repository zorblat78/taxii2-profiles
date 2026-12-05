"""STIX 2.1 specification validation using the OASIS stix2-validator package.

It also checks one rule stix2-validator cannot express: an impact's impact_category must match
its category extension (see impact_category_problems).

`SpecValidator` checks each STIX object against the STIX 2.1 JSON schemas and the "MUST"
requirements that stix2-validator implements. If an extension folder is given, objects that use
an extension (for example the incident extension in extensions/incident-ef7) are also checked
against that extension's schema. stix2-validator finds extension schemas by file name, so the
folder must hold files named `<extension-definition id>.json` (in any sub-folder). Sub-folders
whose path contains "examples" are skipped by stix2-validator.

Offline schema lookup: the published extension schemas refer to the core STIX schemas and to
each other by https URL, and stix2-validator would download each of them on first use. To keep
validation offline and fast, this module points those URLs at local files: core STIX 2.1
schemas resolve to the copies bundled with stix2-validator, and extension schemas resolve to the
file of the same name in the extension folder. Any other URL is still fetched by stix2-validator.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from stix2validator import ValidationOptions, validate_instance
from stix2validator import validator as _s2v

CORE_SCHEMA_URL = "https://raw.githubusercontent.com/oasis-open/cti-stix2-json-schemas/stix2.1/schemas/"
# Some published extension schemas refer to the core schemas with http:// instead of https://.
CORE_SCHEMA_URLS = (CORE_SCHEMA_URL, "http://" + CORE_SCHEMA_URL[len("https://"):])
_BUNDLED_SCHEMAS = Path(_s2v.__file__).resolve().parent / "schemas-2.1" / "schemas"


def _local_schema_for(uri: str, schema_dir: Optional[str]) -> Optional[Path]:
    """Return a local file for a schema URL, or None to let stix2-validator fetch it."""
    if not uri.startswith(("http://", "https://")):
        return None
    for core in CORE_SCHEMA_URLS:
        if uri.startswith(core):
            local = _BUNDLED_SCHEMAS / uri[len(core):]
            if local.is_file():
                return local
    if schema_dir:
        name = uri.rsplit("/", 1)[-1]
        if name.endswith(".json"):
            found = _s2v.find_schema(schema_dir, name[:-len(".json")])
            if found:
                return Path(found).resolve()
    return None


def _install_offline_lookup() -> None:
    """Wrap stix2-validator's schema retrieval once so known URLs load from local files."""
    original = getattr(_s2v, "retrieve_from_filesystem", None)
    if original is None or getattr(original, "_taxii_templates_offline", False):
        return

    def retrieve(schema_path_uri: str, schema_dir: str):
        local = _local_schema_for(schema_path_uri, schema_dir)
        if local is not None:
            return original(local.as_uri(), schema_dir)
        return original(schema_path_uri, schema_dir)

    retrieve._taxii_templates_offline = True  # type: ignore[attr-defined]
    _s2v.retrieve_from_filesystem = retrieve


_install_offline_lookup()


# Impact category extensions defined by the incident extension suite (Incident Extension Suite,
# section 2.3.2). An impact that uses one of them MUST name it (without "-ext") in impact_category.
IMPACT_CATEGORY_EXTENSIONS = (
    "availability", "confidentiality", "economic", "external", "integrity", "physical", "traceability",
)


def impact_category_problems(obj: Dict[str, Any]) -> List[str]:
    """Check that an impact's impact_category matches its category extension.

    - If impact_category is set, the object must carry the "<impact_category>-ext" extension.
    - Any of the defined category extensions it carries must be the one named by impact_category.
    An impact with neither a category nor a category extension is fine.
    """
    if not isinstance(obj, dict) or obj.get("type") != "impact":
        return []
    extensions = obj.get("extensions")
    extensions = extensions if isinstance(extensions, dict) else {}
    category = obj.get("impact_category")
    problems = []
    if category is not None:
        if f"{category}-ext" not in extensions:
            problems.append(f"impact_category is '{category}' but the '{category}-ext' extension is missing")
    for name in IMPACT_CATEGORY_EXTENSIONS:
        if f"{name}-ext" in extensions and name != category:
            if category is None:
                problems.append(f"the '{name}-ext' extension is used but impact_category is not set (it must be '{name}')")
            else:
                problems.append(f"the '{name}-ext' extension does not match impact_category '{category}'")
    return problems


class SpecViolation:
    """One problem stix2-validator found in an object."""

    def __init__(self, stix_id: Optional[str], obj_type: str, message: str):
        self.stix_id = stix_id
        self.obj_type = obj_type
        self.message = message

    def __repr__(self) -> str:
        return f"SpecViolation({self.stix_id!r}, {self.message!r})"


class SpecValidator:
    """Checks STIX objects against the STIX 2.1 specification (and optional extension schemas)."""

    def __init__(self, extension_dir: Optional[Union[str, Path]] = None):
        self.extension_dir: Optional[str] = None
        if extension_dir is not None:
            path = Path(extension_dir)
            if not path.is_dir():
                raise ValueError(f"Extension schema folder not found: {path}")
            self.extension_dir = str(path.resolve())
        # Permissive: custom properties (x_...) and custom object types are allowed, as STIX 2.1
        # allows them, so content such as MITRE ATT&CK (x_mitre_...) loads as published.
        self.options = ValidationOptions(version="2.1", schema_dir=self.extension_dir, silent=True,
                                         strict=False, strict_types=False, strict_properties=False)

    def validate_object(self, obj: Dict[str, Any]) -> List[SpecViolation]:
        stix_id = obj.get("id") if isinstance(obj, dict) else None
        obj_type = obj.get("type", "") if isinstance(obj, dict) else ""
        try:
            result = validate_instance(obj, self.options)
        except Exception as exc:  # stix2-validator raises for objects it cannot process at all
            return [SpecViolation(stix_id, obj_type, str(exc))]
        extra = [SpecViolation(stix_id, obj_type, m) for m in impact_category_problems(obj)]
        if result.is_valid:
            return extra
        prefix = f"{stix_id}: " if stix_id else ""
        messages = []
        for error in result.errors:
            message = getattr(error, "message", str(error))
            if prefix and message.startswith(prefix):
                message = message[len(prefix):]
            if message not in messages:  # core and extension schemas can report the same problem
                messages.append(message)
        return [SpecViolation(stix_id, obj_type, m) for m in messages or ["invalid STIX object"]] + extra

    def validate_objects(self, objects: List[Dict[str, Any]]) -> List[SpecViolation]:
        violations: List[SpecViolation] = []
        for obj in objects:
            violations.extend(self.validate_object(obj))
        return violations


__all__ = ["SpecValidator", "SpecViolation", "CORE_SCHEMA_URL", "IMPACT_CATEGORY_EXTENSIONS", "impact_category_problems"]
