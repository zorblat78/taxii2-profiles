"""Prepare the container's reference data (see ../Dockerfile). STIX content is copied unchanged.

- Downloads the MITRE ATT&CK bundles and writes each object to <cache>/<STIX id>.json.
- Copies the extension schemas (*.json outside "examples" folders) from a checkout of
  cti-stix-common-objects/extension-definition-specifications, then the local extensions folder,
  whose top-level folders replace downloaded ones of the same name.
"""

import argparse
import json
import shutil
import urllib.request
from pathlib import Path

ATTACK_URL = 'https://raw.githubusercontent.com/mitre-attack/attack-stix-data/master/{0}-attack/{0}-attack{1}.json'


def download_attack(version, cache):
    cache.mkdir(parents=True, exist_ok=True)
    if version == 'none':
        return
    suffix = '' if version == 'latest' else f'-{version}'
    for domain in ('enterprise', 'ics', 'mobile'):
        url = ATTACK_URL.format(domain, suffix)
        print('downloading', url, flush=True)
        with urllib.request.urlopen(url, timeout=300) as resp:
            bundle = json.load(resp)
        for obj in bundle['objects']:
            # objects shared by several domains are the same; the last one written wins
            (cache / f"{obj['id']}.json").write_text(json.dumps(obj, indent=2, ensure_ascii=False) + '\n',
                                                     encoding='utf-8')
    print(len(list(cache.glob('*.json'))), 'objects in', cache)


def copy_extensions(specs, local, out):
    replaced = {p.name for p in local.iterdir() if p.is_dir()}
    for path in specs.rglob('*.json'):
        rel = path.relative_to(specs)
        if rel.parts[0] in replaced or 'examples' in rel.parts:
            continue
        (out / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, out / rel)
    for path in local.rglob('*.json'):
        rel = path.relative_to(local)
        (out / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, out / rel)
    print(len(list(out.rglob('*.json'))), 'extension schemas in', out)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--attack-version', required=True, help="for example 20.1, 'latest' or 'none'")
    parser.add_argument('--cache', required=True, type=Path, help='output folder for <STIX id>.json files')
    parser.add_argument('--specs', required=True, type=Path, help='extension-definition-specifications folder')
    parser.add_argument('--local', required=True, type=Path, help="the repository's extensions folder")
    parser.add_argument('--extensions', required=True, type=Path, help='output folder for extension schemas')
    args = parser.parse_args()
    download_attack(args.attack_version, args.cache)
    copy_extensions(args.specs, args.local, args.extensions)
