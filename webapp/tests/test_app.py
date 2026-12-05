import json
import shutil

import pytest

from webapp import service
from webapp.app import create_app, main

PROFILES = service.REPO_ROOT / 'examples' / 'profiles'


@pytest.fixture
def profile_dir(tmp_path):
    for p in PROFILES.glob('*.json'):
        shutil.copy(p, tmp_path / p.name)
    (tmp_path / 'broken.json').write_text('{"object_limits": {"relationship": {}}}', encoding='utf-8')
    (tmp_path / 'not_json.json').write_text('{', encoding='utf-8')
    (tmp_path / 'notes.txt').write_text('ignored', encoding='utf-8')
    (tmp_path / 'plain.json').write_text('{"object_limits": {"incident": {"min_count": 1}}}', encoding='utf-8')
    (tmp_path / 'twin.json').write_text('{"name": "Sightings of attack patterns", "object_limits": {}}', encoding='utf-8')
    return tmp_path


@pytest.fixture
def client(profile_dir):
    return create_app(profile_dir).test_client()


def sample(name):
    return (service.REPO_ROOT / 'examples' / 'stix' / name).read_text(encoding='utf-8')


def test_profiles_are_listed_by_file_name(client):
    data = client.get('/api/profiles').get_json()
    by_name = {p['name']: p for p in data['profiles']}
    assert set(by_name) == {'basic_incident_schema', 'basic_incident_schema_no_report', 'sighting', 'broken',
                            'not_json', 'plain', 'twin'}
    assert by_name['sighting']['valid'] is True
    assert by_name['broken']['valid'] is False and by_name['broken']['errors']
    assert by_name['not_json']['valid'] is False


def test_profiles_show_name_and_description(client):
    by_name = {p['name']: p for p in client.get('/api/profiles').get_json()['profiles']}
    incident = by_name['basic_incident_schema']
    assert incident['label'] == 'Ransomware incident with report'
    assert incident['description'].startswith('One incident')
    assert by_name['plain']['label'] == 'plain' and by_name['plain']['description'] is None
    # two profiles with the same name are told apart by file name
    assert by_name['sighting']['label'] == 'Sightings of attack patterns (sighting.json)'
    assert by_name['twin']['label'] == 'Sightings of attack patterns (twin.json)'


def test_validate_by_profile_name(client):
    ok = client.post('/api/validate', json={'profile': 'basic_incident_schema',
                                            'document': sample('incident_ransom_report.json')}).get_json()
    assert ok['status'] == 'pass' and ok['profile'] == 'Ransomware incident with report'
    bad = client.post('/api/validate', json={'profile': 'basic_incident_schema_no_report',
                                             'document': sample('incident_ransom_report.json')}).get_json()
    assert bad['status'] == 'fail'
    assert bad['errors'][0]['error_type'] == 'forbidden_type'


def test_unknown_or_invalid_profile_is_refused(client):
    for name in ('nope', 'broken', None):
        res = client.post('/api/validate', json={'profile': name, 'document': '[]'})
        assert res.status_code == 400 and res.get_json()['status'] == 'request_error'


def test_preview_then_download_shape(client):
    doc = sample('incident_ransom_report.json')
    bad = client.post('/api/validate', json={'profile': 'basic_incident_schema_no_report', 'document': doc}).get_json()
    fix = bad['errors'][0]['guidance']['fixes'][0]
    res = client.post('/api/preview', json={'profile': 'basic_incident_schema_no_report', 'document': doc,
                                            'operations': fix['operations']})
    data = res.get_json()
    assert res.status_code == 200 and data['status'] == 'ok'
    assert data['result']['status'] == 'pass'
    # the report goes, and so does the relationship that pointed at it
    assert sorted(c['label'].split()[0] for c in data['changes']) == ['relationship', 'report']
    assert all(c['kind'] == 'removed' for c in data['changes'])
    assert set(data['document']) == set(json.loads(doc))  # same envelope keys as the upload

    res = client.post('/api/preview', json={'profile': 'sighting', 'document': doc,
                                            'operations': [{'op': 'remove_object', 'id': 'x--y'}]})
    assert res.status_code == 400 and res.get_json()['status'] == 'fix_error'


def test_samples_and_page(client):
    assert 'incident_ransom_report.json' in client.get('/api/examples').get_json()
    assert client.get('/api/examples/file?name=incident_ransom_report.json').status_code == 200
    for bad in ('../profiles/sighting.json', '..\\x.json', 'missing.json', 'README.md'):
        assert client.get('/api/examples/file', query_string={'name': bad}).status_code == 404
    page = client.get('/')
    assert page.status_code == 200 and b'id="profile"' in page.data


def test_bad_request_body(client):
    assert client.post('/api/validate', data='nope', content_type='text/plain').status_code == 400


def test_startup_arguments(tmp_path, capsys):
    assert main(['--profiles', str(tmp_path / 'missing')]) == 2
    assert 'Profile folder not found' in capsys.readouterr().err
    with pytest.raises(ValueError):
        create_app(tmp_path, store_dir=tmp_path / 'missing')
