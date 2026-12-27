"""Write a JSON file of every STIX object type, its properties and what each one holds.

    python validator/QuestionTypes.py --extensions extensions --output stix_types.json

The validator takes the file as its stix_types input and looks up the property each profile question
names. Types come from the STIX 2.1 schemas bundled with stix2-validator, and from the
extension-definition--*.json schemas in the extension folder. Each property is listed under the
dotted path a question uses for it:

    "identity": {"name": {"type": "string"},
                 "sectors": {"type": "open-vocab", "is_list": true, "values": ["agriculture", ...]},
                 "external_references": {"type": "object", "is_list": true},
                 "external_references.external_id": {"type": "string"}}

type is boolean, integer, float, string, timestamp, binary, hex, identifier, enum, open-vocab or
object. To adjust the result, put the changes in stix_type_overrides.json next to this script, in
the same layout: a property there replaces the generated one, and null removes it.
"""

import argparse
import json
import re
from pathlib import Path

import stix2validator
from stix2validator.v21 import enums

CORE = Path(stix2validator.__file__).parent / 'schemas-2.1' / 'schemas'
OVERRIDES = Path(__file__).with_name('stix_type_overrides.json')
DATA_TYPES = ('timestamp', 'binary', 'hex', 'identifier')  # common/<name>.json


def load(folder):
    """Every JSON schema under folder, by file name. Files that are not valid JSON are left out."""
    schemas = {}
    for path in sorted(Path(folder).rglob('*.json')):
        try:
            schemas[path.name] = json.loads(path.read_text(encoding='utf-8'))
        except ValueError as exc:
            print(f'skipped {path}: {exc}')
    return schemas


def expand(schema, root, schemas, name='', depth=0):
    """The schema and every schema it is made of ($ref, allOf, anyOf, oneOf), each with the file it
    is in and the name of the reference that led to it."""
    yield schema, root, name
    if '$ref' in schema and depth < 10:
        file, _, pointer = schema['$ref'].partition('#')
        target = root = schemas.get(file.rsplit('/', 1)[-1], {}) if file else root
        for key in pointer.strip('/').split('/') if pointer.strip('/') else ():
            target = target.get(key, {})
        yield from expand(target, root, schemas, (pointer or file).rsplit('/', 1)[-1].replace('.json', ''), depth + 1)
    for part in schema.get('allOf', []) + schema.get('anyOf', []) + schema.get('oneOf', []):
        yield from expand(part, root, schemas, name, depth)


def describe(parts, vocabulary=None):
    """What a property holds: {"type": ..., "values": [...]}, or None if its schemas do not say."""
    found = {name for _, _, name in parts}
    for name in DATA_TYPES:
        if name in found:
            return {'type': name}
    kinds = {schema['type'] for schema, _, _ in parts if isinstance(schema.get('type'), str)}
    for kind, stix_type in (('boolean', 'boolean'), ('integer', 'integer'), ('number', 'float'), ('object', 'object')):
        if kind in kinds:
            return {'type': stix_type}
    values = next((s['enum'] if 'enum' in s else [s['const']] for s, _, _ in parts if 'enum' in s or 'const' in s), None)
    vocabulary = vocabulary or next((name for name in found if name.endswith('-ov')), None)
    if vocabulary:
        root = parts[0][1]
        local = [part.get('definitions', {}).get(vocabulary, {}).get('enum') for part in [root] + root.get('allOf', [])]
        values = values or next(filter(None, local), None) or getattr(enums, vocabulary.upper().replace('-', '_'), None)
        return {'type': 'open-vocab', **({'values': list(values)} if values else {})}
    if values:
        return {'type': 'enum', 'values': values}
    return {'type': 'string'} if 'string' in kinds else None


def properties(parts, schemas, prefix='', depth=0):
    """{dotted path: description} for every property the schemas declare, nested ones included."""
    declared = {}
    for schema, root, _ in parts:
        exact = {k[1:-1]: v for k, v in schema.get('patternProperties', {}).items() if re.fullmatch(r'\^[\w-]+\$', k)}
        for name, child in {**exact, **schema.get('properties', {})}.items():
            if isinstance(child, dict):
                declared.setdefault(name, []).extend(expand(child, root, schemas))
    result = {}
    for name, child in declared.items():
        items = [part for s, root, _ in child if isinstance(s.get('items'), dict)
                 for part in expand(s['items'], root, schemas)]
        # an open vocabulary is named in the description: "Open Vocab - identity-class-ov"
        named = re.search(r'[a-z0-9-]+-ov\b', ' '.join(str(s.get('description', '')) for s, _, _ in child + items).lower())
        entry = describe(items or child, named and named.group())
        if entry:
            result[prefix + name] = {**entry, 'is_list': True} if items else entry
        if depth < 5:
            result.update(properties(items or child, schemas, f'{prefix}{name}.', depth + 1))
    return result


def build(extension_dir=None, overrides=None):
    """{object type: {dotted path: description}} for the core types and the folder's extensions."""
    core = load(CORE)
    extensions = load(extension_dir) if extension_dir else {}
    schemas = {**extensions, **core}
    names = [p.name for folder in ('sdos', 'sros', 'observables') for p in sorted((CORE / folder).glob('*.json'))]
    types = {}
    for name in names + [n for n in extensions if n.startswith('extension-definition--')]:
        found = properties(list(expand(schemas[name], schemas[name], schemas)), schemas)
        # an extension of an existing type refers to that type's schema, so it is listed with it;
        # one that defines a type is titled with it ("Impact")
        obj_type = found.get('type', {}).get('values', [schemas[name].get('title', name).lower().replace(' ', '-')])[0]
        types.setdefault(obj_type, {}).update(found)
    for obj_type, changes in (overrides or {}).items():
        types[obj_type] = {k: v for k, v in {**types.get(obj_type, {}), **changes}.items() if v is not None}
    return types


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--extensions', help='folder of extension schemas')
    parser.add_argument('--output', required=True, help='the JSON file to write')
    args = parser.parse_args()
    overrides = json.loads(OVERRIDES.read_text(encoding='utf-8')) if OVERRIDES.is_file() else {}
    types = build(args.extensions, overrides)
    Path(args.output).write_text(json.dumps(types, indent=1, sort_keys=True) + '\n', encoding='utf-8')
    print(f'{len(types)} object types in {args.output}')
