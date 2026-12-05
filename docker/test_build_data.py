"""Tests for build_data.py, which prepares the container's cache and extension schemas."""

import io
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import build_data  # noqa: E402

AP = {'type': 'attack-pattern', 'spec_version': '2.1', 'id': 'attack-pattern--00290ac5-551e-44aa-bbd8-c4b913488a6d',
      'name': 'Scheduled Task/Job', 'x_mitre_domains': ['mobile-attack'], 'x_mitre_version': '1.1'}
MITRE = {'type': 'identity', 'spec_version': '2.1', 'id': 'identity--c78cb6e5-0c4b-4611-8297-d1b8b55e40b5',
         'name': 'The MITRE Corporation'}


def test_attack_objects_are_written_one_per_file_unchanged(tmp_path, monkeypatch):
    urls = []

    def fake_urlopen(url, timeout):
        urls.append(url)
        return io.BytesIO(json.dumps({'type': 'bundle', 'id': 'bundle--x', 'objects': [AP, MITRE]}).encode())

    monkeypatch.setattr(build_data.urllib.request, 'urlopen', fake_urlopen)
    build_data.download_attack('20.1', tmp_path)
    assert [u.rsplit('/', 1)[-1] for u in urls] == ['enterprise-attack-20.1.json', 'ics-attack-20.1.json',
                                                   'mobile-attack-20.1.json']
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted([AP['id'] + '.json', MITRE['id'] + '.json'])
    assert json.loads((tmp_path / (AP['id'] + '.json')).read_text(encoding='utf-8')) == AP

    urls.clear()
    build_data.download_attack('latest', tmp_path)
    assert urls[0].endswith('/enterprise-attack/enterprise-attack.json')
    build_data.download_attack('none', tmp_path / 'empty')
    assert list((tmp_path / 'empty').iterdir()) == []


def test_extension_schemas_are_copied_without_examples(tmp_path):
    specs, local, out = tmp_path / 'specs', tmp_path / 'local', tmp_path / 'out'
    files = {
        specs / 'tlp' / 'extension-definition--1.json': 'tlp',
        specs / 'tlp' / 'examples' / 'tlp-red.json': 'example',
        specs / 'tlp' / 'Spec.docx': 'doc',
        specs / 'stix-1x' / 'helper.json': '{"not": "changed"',
        specs / 'incident' / 'nested' / 'extension-definition--2.json': 'upstream',
        local / 'incident' / 'extension-definition--2.json': 'local',
        local / 'README.md': 'readme',
    }
    for path, text in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
    build_data.copy_extensions(specs, local, out)
    copied = sorted(str(p.relative_to(out)).replace('\\', '/') for p in out.rglob('*') if p.is_file())
    assert copied == ['incident/extension-definition--2.json', 'stix-1x/helper.json', 'tlp/extension-definition--1.json']
    assert (out / 'incident' / 'extension-definition--2.json').read_text() == 'local'
    assert (out / 'stix-1x' / 'helper.json').read_text() == '{"not": "changed"'  # copied byte for byte
