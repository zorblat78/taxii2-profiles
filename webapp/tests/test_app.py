from pathlib import Path
import json
import shutil

import pytest

from webapp import service
from webapp.app import create_app, main

PROFILES = service.REPO_ROOT / 'examples' / 'profiles'
NO_REPORT = Path(__file__).resolve().parent / 'data' / 'no_report.json'  # the incident profile without a report


@pytest.fixture
def profile_dir(tmp_path):
    for p in PROFILES.glob('*.json'):
        shutil.copy(p, tmp_path / p.name)
    shutil.copy(NO_REPORT, tmp_path / 'no_report.json')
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
    assert set(by_name) == {'basic_incident_schema', 'malware_report', 'no_report', 'sighting', 'broken',
                            'not_json', 'plain', 'twin'}
    assert by_name['sighting']['valid'] is True
    assert by_name['broken']['valid'] is False and by_name['broken']['errors']
    assert by_name['not_json']['valid'] is False


def test_a_profile_can_be_downloaded(client, profile_dir):
    res = client.get('/api/profiles/sighting/file')
    assert res.status_code == 200
    assert res.data == (profile_dir / 'sighting.json').read_bytes()
    assert 'attachment' in res.headers['Content-Disposition'] and 'sighting.json' in res.headers['Content-Disposition']
    assert client.get('/api/profiles/nope/file').status_code == 404
    assert client.get('/api/profiles/..%2Fsighting/file').status_code == 404


def test_profiles_show_name_and_description(client):
    by_name = {p['name']: p for p in client.get('/api/profiles').get_json()['profiles']}
    incident = by_name['basic_incident_schema']
    assert incident['label'] == 'Incident Report'
    assert incident['description'].startswith('One incident')
    assert by_name['plain']['label'] == 'plain' and by_name['plain']['description'] is None
    # two profiles with the same name are told apart by file name
    assert by_name['sighting']['label'] == 'Sightings of attack patterns (sighting.json)'
    assert by_name['twin']['label'] == 'Sightings of attack patterns (twin.json)'


def test_validate_by_profile_name(client):
    ok = client.post('/api/validate', json={'profile': 'basic_incident_schema',
                                            'document': sample('incident_ransom_report.json')}).get_json()
    assert ok['status'] == 'pass' and ok['profile'] == 'Incident Report'
    bad = client.post('/api/validate', json={'profile': 'no_report',
                                             'document': sample('incident_ransom_report.json')}).get_json()
    assert bad['status'] == 'fail'
    assert bad['errors'][0]['error_type'] == 'extra_matches'


def test_unknown_or_invalid_profile_is_refused(client):
    for name in ('nope', 'broken', None):
        res = client.post('/api/validate', json={'profile': name, 'document': '[]'})
        assert res.status_code == 400 and res.get_json()['status'] == 'request_error'


def test_preview_then_download_shape(client):
    doc = sample('incident_ransom_report.json')
    bad = client.post('/api/validate', json={'profile': 'no_report', 'document': doc}).get_json()
    fix = bad['errors'][0]['guidance']['fixes'][0]
    res = client.post('/api/preview', json={'profile': 'no_report', 'document': doc,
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


def test_diagram_assets_are_served(client):
    page = client.get('/').data.decode()
    assets = ['stix2viz/vis-network.min.js', 'stix2viz-define.js', 'stix2viz/stix2viz.js', 'hulls.js',
              'diagram.js']
    positions = [page.index('/static/' + a) for a in assets]
    assert positions == sorted(positions), 'scripts must load in this order'
    assert page.index('/static/diagram.js') < page.index('/static/app.js')
    assert 'id="diagram-hulls"' in page and 'id="wizard-diagram-hulls"' in page
    assert 'id="diagram"' in page and 'cti-stix-visualization' in page
    for path in assets + ['stix2viz/icons/stix2_incident_icon_tiny_round_v1.png',
                          'stix2viz/icons/stix2_impact_icon_tiny_round_v1.PNG',
                          'stix2viz/icons/stix2_custom_object_icon_tiny_round_v1.svg']:
        resp = client.get('/static/' + path)
        assert resp.status_code == 200, path
        resp.close()
    licence = (Path(__file__).resolve().parent.parent / 'static' / 'stix2viz' / 'LICENSE').read_text()
    assert 'OASIS Open' in licence


def test_bad_request_body(client):
    assert client.post('/api/validate', data='nope', content_type='text/plain').status_code == 400


def test_startup_arguments(tmp_path, capsys):
    assert main(['--profiles', str(tmp_path / 'missing')]) == 2
    assert 'Profile folder not found' in capsys.readouterr().err
    with pytest.raises(ValueError):
        create_app(tmp_path, store_dir=tmp_path / 'missing')


def test_settings_come_from_arguments_not_the_environment(profile_dir, monkeypatch):
    for name, value in {'MAX_OBJECTS': '1', 'MAX_UPLOAD_BYTES': '10', 'TEMPLATE_SCHEMA': '/missing.json',
                        'EXTENSION_DIR': '/missing', 'STORE_DIR': '/missing', 'FLASK_DEBUG': '1'}.items():
        monkeypatch.setenv(name, value)
    client = create_app(profile_dir).test_client()
    resp = client.post('/api/validate', json={'profile': 'basic_incident_schema',
                                              'document': sample('incident_ransom_report.json')})
    assert resp.status_code == 200 and resp.get_json()['status'] == 'pass'

    limited = create_app(profile_dir, max_objects=1, max_upload_bytes=2000).test_client()
    result = limited.post('/api/validate', json={'profile': 'sighting', 'document': '[]'}).get_json()
    assert result['status'] in ('fail', 'input_error')
    big = limited.post('/api/validate', json={'profile': 'sighting', 'document': sample('observed_data_report.json')})
    assert big.status_code == 413
    small = create_app(profile_dir, max_objects=1).test_client()
    result = small.post('/api/validate', json={'profile': 'sighting',
                                               'document': sample('observed_data_report.json')}).get_json()
    assert [e['error_type'] for e in result['errors']] == ['object_limit_exceeded']


def test_schema_extensions_and_samples_arguments(tmp_path):
    schema = json.loads((service.REPO_ROOT / 'schema.json').read_text(encoding='utf-8'))
    schema['properties']['name']['maxLength'] = 5
    (tmp_path / 'schema.json').write_text(json.dumps(schema), encoding='utf-8')
    profiles = tmp_path / 'profiles'
    profiles.mkdir()
    (profiles / 'short.json').write_text('{"name": "Short", "object_limits": {}}', encoding='utf-8')
    (profiles / 'long.json').write_text('{"name": "A long name", "object_limits": {}}', encoding='utf-8')
    samples = tmp_path / 'samples'
    samples.mkdir()
    (samples / 'one.json').write_text('[]', encoding='utf-8')

    client = create_app(profiles, schema_path=tmp_path / 'schema.json', extension_dir=service.REPO_ROOT / 'extensions',
                        samples_dir=samples).test_client()
    valid = {p['name']: p['valid'] for p in client.get('/api/profiles').get_json()['profiles']}
    assert valid == {'long': False, 'short': True}
    assert client.get('/api/examples').get_json() == ['one.json']
    assert create_app(profiles, samples_dir=None).test_client().get('/api/examples').get_json() == []


def test_command_line_arguments_reach_the_app(profile_dir, tmp_path, monkeypatch, capsys):
    seen = {}

    def fake_run(self, host=None, port=None, debug=None, **kwargs):
        seen.update(app=self, host=host, port=port, debug=debug)

    monkeypatch.setattr('flask.Flask.run', fake_run)
    store = tmp_path / 'store'
    store.mkdir()
    assert main(['--profiles', str(profile_dir), '--host', '0.0.0.0', '--port', '8080', '--debug',
                 '--max-upload-mb', '1', '--no-samples', '--store-dir', str(store),
                 '--schema', str(service.REPO_ROOT / 'schema.json'),
                 '--extensions', str(service.REPO_ROOT / 'extensions')]) == 0
    assert (seen['host'], seen['port'], seen['debug']) == ('0.0.0.0', 8080, True)
    assert seen['app'].config['MAX_CONTENT_LENGTH'] == 1024 * 1024
    assert seen['app'].test_client().get('/api/examples').get_json() == []
    assert seen['app'].config['PROFILES'].validator_options['store_dir'] == str(store)

    for args, message in [(['--schema', str(tmp_path / 'nope.json')], 'Template schema file not found'),
                          (['--extensions', str(tmp_path / 'nope')], 'Extension folder not found'),
                          (['--samples', str(tmp_path / 'nope')], 'Samples folder not found'),
                          (['--max-objects', '0'], '--max-objects must be 1 or more')]:
        assert main(['--profiles', str(profile_dir)] + args) == 2
        assert message in capsys.readouterr().err


def test_waitress_server_option(profile_dir, monkeypatch, capsys):
    import waitress
    seen = {}
    monkeypatch.setattr(waitress, 'serve', lambda app, host, port, threads: seen.update(host=host, port=port, threads=threads))
    assert main(['--profiles', str(profile_dir), '--server', 'waitress', '--host', '0.0.0.0', '--port', '8080',
                 '--threads', '8']) == 0
    assert seen == {'host': '0.0.0.0', 'port': 8080, 'threads': 8}
    for args in (['--server', 'waitress', '--debug'], ['--threads', '0']):
        with pytest.raises(SystemExit):
            main(['--profiles', str(profile_dir)] + args)


def test_dockerfile_uses_a_distroless_runtime_and_arguments_only():
    text = (service.REPO_ROOT / 'Dockerfile').read_text(encoding='utf-8')
    stages = [line.split()[1] for line in text.splitlines() if line.startswith('FROM ')]
    assert stages[-1].startswith('gcr.io/distroless/python3-'), stages
    assert 'USER nonroot' in text
    entry = next(line for line in text.splitlines() if line.startswith('ENTRYPOINT'))
    assert json.loads(entry[len('ENTRYPOINT'):].strip())[:3] == ['python3', '-m', 'webapp.app']


def test_max_depth_reaches_the_validator(profile_dir, capsys):
    app = create_app(profile_dir, max_depth=3)
    assert app.config['PROFILES'].validator_options['max_depth'] == 3
    assert service.build_validator({'object_limits': {}}, {'max_depth': 3}).max_depth == 3
    assert service.build_validator({'object_limits': {}}, {}).max_depth == 1
    assert main(['--profiles', str(profile_dir), '--max-depth', '-1']) == 2
    assert '--max-depth must be 0 or more' in capsys.readouterr().err
