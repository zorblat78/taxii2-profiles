"""The properties STIX requires of an object, read from the STIX 2.1 JSON schemas.

The guided builder asks only for what STIX or the profile requires. This module answers the STIX
half: for an object type it lists the required properties as fields, from the core schemas bundled
with stix2-validator and, for objects defined by an extension (such as impact, event and task from
the incident extension) or properties added by one, from the extension schemas in the extension
folder. Properties every object gets automatically (type, id, spec_version, created, modified) and
references (``*_ref`` and ``*_refs``, which the builder's linker fills) are reported with kind
``ref`` or left out, never asked as text.

A field is a dict:

    {"path": "extensions.availability-ext.availability_impact", "name": "availability_impact",
     "kind": "text" | "textarea" | "enum" | "multi" | "list" | "integer" | "number" | "boolean"
             | "timestamp" | "ref" | "refs" | "scale" (a number asked as a scale's entries),
     "options": [...],         # enum and multi: the allowed values
     "suggestions": [...],     # text and list: open vocabulary values, offered but not enforced
     "fixed": value,           # set without asking (an enum with one allowed value)
     "minimum": n, "maximum": n,
     "help": "...", "ref_types": [...]}
"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import stix2validator
from stix2validator.v21 import enums as _enums

# The STIX 2.1 JSON schemas that ship inside the stix2-validator package.
BUNDLED = Path(stix2validator.__file__).resolve().parent / 'schemas-2.1' / 'schemas'
# Properties the builder always sets itself, so they are never asked.
GENERATED = ('type', 'id', 'spec_version', 'created', 'modified')
# An open vocabulary name in a description, such as "identity-class-ov".
_OV = re.compile(r'\b([a-z0-9]+(?:-[a-z0-9]+)*-ov)\b', re.I)


@lru_cache(maxsize=None)
def _load(path: str) -> Dict[str, Any]:
    """A JSON schema file, read once per process (cached by path)."""
    with open(path, 'r', encoding='utf-8') as fh:
        return json.load(fh)


def core_schema(obj_type: str) -> Optional[Dict[str, Any]]:
    """The bundled STIX 2.1 schema of a core SDO, SRO or SCO type; None for other types."""
    for folder in ('sdos', 'sros', 'observables'):
        path = BUNDLED / folder / f'{obj_type}.json'
        if path.is_file():
            return _load(str(path))
    return None


def is_sco(obj_type: str) -> bool:
    """True for a STIX Cyber-observable type (one of the bundled observable schemas). SCOs have
    deterministic ids and no created_by_ref."""
    return (BUNDLED / 'observables' / f'{obj_type}.json').is_file()


def extension_schema(extension_dir: Optional[str], extension_id: str) -> Optional[Dict[str, Any]]:
    """The schema file named <extension_id>.json anywhere under extension_dir (the first one
    found), or None."""
    if not extension_dir:
        return None
    for path in Path(extension_dir).rglob(f'{extension_id}.json'):
        return _load(str(path))
    return None


@lru_cache(maxsize=None)
def _extension_types(extension_dir: str) -> Dict[str, str]:
    """Object type -> extension-definition id for the new object types the folder's schemas define.

    A new-object schema requires its own extension under ``extensions``; its type is taken from its
    title ("Impact" -> impact), the convention the published incident extension schemas follow."""
    found: Dict[str, str] = {}
    for path in sorted(Path(extension_dir).rglob('extension-definition--*.json')):
        try:
            schema = _load(str(path))
        except (OSError, ValueError):
            continue
        ext_id = path.stem
        for part in schema.get('allOf', []):
            ext_props = (part.get('properties') or {}).get('extensions') or {} if isinstance(part, dict) else {}
            if ext_id in (ext_props.get('properties') or {}) and isinstance(schema.get('title'), str):
                found.setdefault(schema['title'].strip().lower().replace(' ', '-'), ext_id)
    return found


def new_object_extension(extension_dir: Optional[str], obj_type: str) -> Optional[str]:
    """The extension-definition id that defines obj_type, when it is not a core STIX type."""
    if not extension_dir or core_schema(obj_type) is not None or not Path(extension_dir).is_dir():
        return None
    return _extension_types(str(Path(extension_dir).resolve())).get(obj_type)


def _resolve_local(node: Any, root: Dict[str, Any]) -> Any:
    """Follow '#/definitions/...' references inside one schema file."""
    seen = 0
    while isinstance(node, dict) and isinstance(node.get('$ref'), str) and node['$ref'].startswith('#/') and seen < 10:
        target: Any = root
        for part in node['$ref'][2:].split('/'):
            target = target.get(part, {}) if isinstance(target, dict) else {}
        merged = dict(target)
        merged.update({k: v for k, v in node.items() if k != '$ref'})
        node = merged
        seen += 1
    return node


def _refs_in(node: Any) -> List[str]:
    """Every $ref of a schema node and of its allOf/anyOf/oneOf parts (not nested properties)."""
    out: List[str] = []
    if isinstance(node, dict):
        if isinstance(node.get('$ref'), str):
            out.append(node['$ref'])
        for key in ('allOf', 'anyOf', 'oneOf'):
            for part in node.get(key, []) or []:
                out.extend(_refs_in(part))
    return out


def _vocabulary(description: str, root: Optional[Dict[str, Any]] = None, node: Any = None) -> List[str]:
    """Values of the open vocabulary a property uses, offered as suggestions (never enforced).

    The vocabulary is named in the description ("Open Vocab - identity-class-ov", "See
    information-type-ov") or by a reference to a schema definition ending in -ov. Its values come
    from stix2-validator's STIX 2.1 vocabularies, or from the schema's own definitions (the
    extension schemas define theirs there)."""
    names = [m.lower() for m in _OV.findall(description or '')]
    for ref in _refs_in(node) + _refs_in((node or {}).get('items') if isinstance(node, dict) else None):
        if ref.startswith('#/definitions/') and ref.endswith('-ov'):
            names.append(ref.rsplit('/', 1)[-1])
    for name in names:
        values = getattr(_enums, name.upper().replace('-', '_'), None)
        if isinstance(values, (list, tuple)) and values:
            return list(values)
        definition = ((root or {}).get('definitions') or {}).get(name)
        if isinstance(definition, dict) and isinstance(definition.get('enum'), list):
            return list(definition['enum'])
    return []


def _open_vocab_ref(node: Any) -> bool:
    """A property that points at an '-ov' definition is open: its enum is a suggestion list."""
    return any(r.startswith('#/definitions/') and r.endswith('-ov') for r in _refs_in(node))


def field_for(name: str, node: Any, root: Dict[str, Any], path: str) -> Dict[str, Any]:
    """Describe one property schema as a field.

    name: the property name; node: its schema; root: the schema file it is in (for local $refs);
    path: the dotted path the field is filed under. The kind is decided in this order:
    references, timestamps, constants and enums, booleans, numbers, lists of strings, other
    objects or arrays (kind 'json', never asked), and plain text.
    """
    raw = node
    open_vocab = _open_vocab_ref(node) or _open_vocab_ref((node or {}).get('items') if isinstance(node, dict) else None)
    node = _resolve_local(node, root) if isinstance(node, dict) else {}
    help_text = node.get('description', '') if isinstance(node, dict) else ''
    if open_vocab:
        node = {k: v for k, v in node.items() if k != 'enum'}
        if isinstance(node.get('items'), dict):
            node['items'] = {k: v for k, v in _resolve_local(node['items'], root).items() if k != 'enum'}
    vocab = _vocabulary(help_text, root, raw)
    field: Dict[str, Any] = {'path': path, 'name': name, 'help': help_text}
    refs = _refs_in(node)
    items = _resolve_local(node.get('items') or {}, root) if isinstance(node.get('items'), dict) else {}
    pattern = node.get('pattern') or (items.get('pattern') if isinstance(items, dict) else None)
    ref_types = re.findall(r'\^?([a-z0-9-]+)--', pattern) if isinstance(pattern, str) else []

    if name.endswith('_refs') or (node.get('type') == 'array' and any(r.endswith('identifier.json') for r in _refs_in(items))):
        field.update(kind='refs', ref_types=ref_types)
    elif name.endswith('_ref') or any(r.endswith('identifier.json') for r in refs):
        field.update(kind='ref', ref_types=ref_types)
    elif any(r.endswith('timestamp.json') for r in refs):
        field['kind'] = 'timestamp'
    elif 'const' in node:
        field.update(kind='enum', options=[node['const']], fixed=node['const'])
    elif isinstance(node.get('enum'), list):
        values = node['enum']
        if len(values) == 1:
            field.update(kind='enum', options=values, fixed=values[0])
        else:
            field.update(kind='enum', options=values)
    elif node.get('type') == 'boolean' or (not node and name.startswith('is_')):
        field['kind'] = 'boolean'
    elif node.get('type') in ('integer', 'number'):
        field['kind'] = node['type']
        for key in ('minimum', 'maximum'):
            if key in node:
                field[key] = node[key]
    elif node.get('type') == 'array' and isinstance(items, dict) and items.get('type', 'string') == 'string':
        if isinstance(items.get('enum'), list):
            field.update(kind='multi', options=items['enum'])
        else:
            field.update(kind='list', suggestions=vocab)
    elif node.get('type') in ('object', 'array') or (refs and 'type' not in node) or name == 'extensions':
        field['kind'] = 'json'
    else:
        field.update(kind='textarea' if name in ('description', 'content', 'opinion') else 'text')
        if vocab:
            field['suggestions'] = vocab
    return field


def _simple(fields: List[Dict[str, Any]]) -> bool:
    """True if every field can be asked as a plain value (none is raw JSON)."""
    return all(f['kind'] != 'json' for f in fields)


def _required_in(node: Dict[str, Any], root: Dict[str, Any], base: str, skip: Tuple[str, ...]) -> List[Dict[str, Any]]:
    """Required properties of an object schema node, following allOf and picking the simplest
    alternative of anyOf/oneOf (the one with the fewest fields that can be asked as plain values)."""
    node = _resolve_local(node, root)
    if not isinstance(node, dict):
        return []
    props: Dict[str, Any] = {}
    required: List[str] = []
    fields: List[Dict[str, Any]] = []

    def gather(n: Any) -> None:
        """Collect properties and required names from n and its allOf parts into props/required."""
        n = _resolve_local(n, root)
        if not isinstance(n, dict):
            return
        for part in n.get('allOf', []) or []:
            if isinstance(part, dict) and isinstance(part.get('$ref'), str) and not part['$ref'].startswith('#'):
                continue  # the core schemas: their properties are generated
            gather(part)
        props.update(n.get('properties') or {})
        for r in n.get('required', []) or []:
            if r not in required:
                required.append(r)

    gather(node)
    for name in required:
        if name in skip:
            continue
        fields.append(field_for(name, props.get(name, {}), root, f'{base}{name}'))

    for key in ('anyOf', 'oneOf'):
        options = []
        for alt in node.get(key, []) or []:
            alt = _resolve_local(alt, root)
            if not isinstance(alt, dict):
                continue
            names = [r for r in alt.get('required', []) or [] if r not in required and r not in skip]
            alt_fields = [field_for(n, props.get(n, {}), root, f'{base}{n}') for n in names]
            # an alternative that also pins property values applies only to those values
            constrained = bool(alt.get('properties'))
            options.append((constrained, alt_fields))
        if options:
            simple = [o for o in options if _simple(o[1])] or options
            # prefer alternatives that apply to any value, then references (the linker fills
            # them), then the fewest fields
            simple.sort(key=lambda o: (o[0], not all(f['kind'] in ('ref', 'refs') for f in o[1]) if o[1] else False,
                                       len(o[1])))
            fields.extend(simple[0][1])
    return fields


def object_fields(obj_type: str, extension_dir: Optional[str] = None) -> List[Dict[str, Any]]:
    """Required top-level properties of a STIX type (core types and extension-defined types)."""
    schema = core_schema(obj_type)
    if schema is not None:
        return _required_in(schema, schema, '', GENERATED)
    ext_id = new_object_extension(extension_dir, obj_type)
    schema = extension_schema(extension_dir, ext_id) if ext_id else None
    if schema is None:
        return []
    fields = [f for f in _required_in(schema, schema, '', GENERATED + ('extensions',))]
    return fields


def extension_fields(extension_dir: Optional[str], extension_id: str,
                     obj_type: Optional[str] = None) -> List[Dict[str, Any]]:
    """Required fields inside ``extensions.<extension_id>`` from that extension's schema."""
    schema = extension_schema(extension_dir, extension_id)
    if schema is None:
        return [{'path': f'extensions.{extension_id}.extension_type', 'name': 'extension_type', 'kind': 'enum',
                 'options': ['property-extension'], 'fixed': 'property-extension', 'help': ''}]
    node = _extension_node(schema, extension_id)
    return _required_in(node, schema, f'extensions.{extension_id}.', ())


def _extension_node(schema: Dict[str, Any], name: str) -> Dict[str, Any]:
    """The schema of extensions.<name> inside an object schema (looking in its allOf parts);
    {} if it declares none."""
    for part in [schema] + list(schema.get('allOf', []) or []):
        part = _resolve_local(part, schema)
        ext = ((part.get('properties') or {}).get('extensions') or {}) if isinstance(part, dict) else {}
        node = (ext.get('properties') or {}).get(name)
        if isinstance(node, dict):
            return node
    return {}


def sub_extension_fields(extension_dir: Optional[str], obj_type: str, name: str) -> Optional[List[Dict[str, Any]]]:
    """Required fields of a predefined sub-extension that an extension-defined type declares, such
    as ``availability-ext`` on impact. None when the type's schema does not define it."""
    ext_id = new_object_extension(extension_dir, obj_type)
    schema = extension_schema(extension_dir, ext_id) if ext_id else None
    if schema is None:
        return None
    node = _extension_node(schema, name)
    if not node:
        return None
    return _required_in(node, schema, f'extensions.{name}.', ())


def property_schema(obj_type: str, name: str, extension_dir: Optional[str] = None) -> Dict[str, Any]:
    """The field for one top-level property of a type, required or not (for profile rules that
    name a property STIX does not require)."""
    schema = core_schema(obj_type)
    if schema is None:
        ext_id = new_object_extension(extension_dir, obj_type)
        schema = extension_schema(extension_dir, ext_id) if ext_id else None
    if schema is not None:
        for part in [schema] + list(schema.get('allOf', []) or []):
            part = _resolve_local(part, schema)
            node = (part.get('properties') or {}).get(name) if isinstance(part, dict) else None
            if node is not None:
                return field_for(name, node, schema, name)
    return field_for(name, {}, {}, name)


def _properties_of(node: Any, root: Dict[str, Any]) -> Dict[str, Any]:
    """Every property an object schema node declares, through allOf, anyOf and oneOf (core schema
    references outside the file are not followed)."""
    props: Dict[str, Any] = {}
    node = _resolve_local(node, root)
    if not isinstance(node, dict):
        return props
    for key in ('allOf', 'anyOf', 'oneOf'):
        for part in node.get(key, []) or []:
            if isinstance(part, dict) and isinstance(part.get('$ref'), str) and not part['$ref'].startswith('#'):
                continue
            for name, sub in _properties_of(part, root).items():
                props.setdefault(name, sub)
    props.update(node.get('properties') or {})
    return props


def path_field(obj_type: str, path: str, extension_dir: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """The field for any property a question can name, required or not: a top-level property
    (``description``), or one inside an extension, by extension definition id
    (``extensions.extension-definition--....criticality``) or by the name of a predefined
    sub-extension of an extension-defined type (``extensions.confidentiality-ext.record_count``).
    None when no schema declares it."""
    parts = path.split('.')
    if len(parts) == 1:
        schema = core_schema(obj_type)
        if schema is None:
            ext_id = new_object_extension(extension_dir, obj_type)
            schema = extension_schema(extension_dir, ext_id) if ext_id else None
        if schema is None:
            return None
        node = _properties_of(schema, schema).get(parts[0])
        if node is None and not is_sco(obj_type):
            # the common properties every SDO and SRO has (confidence, labels, lang, ...)
            core = _load(str(BUNDLED / 'common' / 'core.json'))
            node = _properties_of(core, core).get(parts[0])
            if node is not None and parts[0] not in GENERATED:
                return field_for(parts[0], node, core, path)
            return None
        return field_for(parts[0], node, schema, path) if node is not None else None
    if len(parts) == 3 and parts[0] == 'extensions':
        ext, name = parts[1], parts[2]
        if ext.startswith('extension-definition--'):
            schema = extension_schema(extension_dir, ext)
        else:
            ext_id = new_object_extension(extension_dir, obj_type)
            schema = extension_schema(extension_dir, ext_id) if ext_id else None
        if schema is None:
            return None
        node = _properties_of(_extension_node(schema, ext), schema).get(name)
        return field_for(name, node, schema, path) if node is not None else None
    return None


def scaled_field(field: Dict[str, Any], subquestion: Optional[Dict[str, Any]],
                 scales: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """A numeric field whose subquestion names a ``scale_name`` is asked as a choice of that scale's
    entries (``scale_mappings``) instead of as a number: kind ``scale``, with the entries in
    ``scale`` and the number kind kept in ``value_kind``. Choosing an entry gives its
    ``default_value``; an entry whose values are null (such as "Not Specified") leaves the property
    out. Any other field, or a scale_name with no scale, is returned unchanged."""
    name = (subquestion or {}).get('scale_name')
    scale = (scales or {}).get(name) if name else None
    if not scale or field.get('kind') not in ('integer', 'number'):
        return field
    out = dict(field, kind='scale', value_kind=field['kind'], scale_name=name,
               scale=[dict(e) for e in scale if isinstance(e, dict)])
    for key in ('minimum', 'maximum', 'default'):  # the person picks an entry; no number is assumed
        out.pop(key, None)
    return out
