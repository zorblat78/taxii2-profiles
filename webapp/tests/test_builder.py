"""The guided builder: planning questions from question_order, building and linking objects, and
answering the rest of an uploaded submission."""

import copy
import json
import shutil

import pytest

from webapp import builder, service
from webapp.app import create_app

PROFILES = service.REPO_ROOT / 'examples' / 'profiles'
STIX = service.REPO_ROOT / 'examples' / 'stix'
TS = '2026-12-05T00:00:00.000Z'

# a profile that requires created_by_ref and object_marking_refs; its author rule is listed last
ATTRIBUTED = {
    "name": "Attributed report",
    "allow_additional": False,
    "object_limits": {
        "identity": {"min_count": 1, "id_map": [{
            "name": "author", "description": "The organization sending this report.", "ids": ["author"],
            "min_count": 1, "max_count": 1,
            "property_rules": {"identity_class": {"rule_type": "enum", "values": ["organization", "individual"]}}}]},
        "attack-pattern": {"min_count": 1, "id_map": [{"name": "ttp", "ids": ["ttp"], "min_count": 1, "max_count": None}]},
        "report": {"min_count": 1, "id_map": [{"name": "report", "ids": ["report"], "min_count": 1, "max_count": 1}]},
        "marking-definition": {"min_count": 1, "id_map": [{"name": "marking", "ids": ["marking"], "min_count": 1, "max_count": 1}]},
    },
    "embedded_references": [
        {"id": "report", "property_path": "created_by_ref", "rule_type": "single", "coverage": "partial",
         "optional": False, "target_ids": ["author"]},
        {"id": "report", "property_path": "object_marking_refs", "rule_type": "list", "coverage": "full",
         "optional": False, "target_ids": ["marking"]},
    ],
    "question_order": [{"id": "ttp", "type": "attack-pattern"}, {"id": "report", "type": "report"},
                       {"id": "author", "type": "identity"}],
}


def load(path):
    return json.loads(path.read_text(encoding='utf-8'))


def profile(name):
    return load(PROFILES / f'{name}.json')


def fill(steps, overrides=None):
    """Answers that accept every default and type a value into every other field."""
    overrides = overrides or {}
    instances = {}
    for step in steps:
        if step['kind'] != 'slot':
            continue
        filled = []
        for n, values in enumerate(step['instances']):
            values = dict(values)
            for f in step['fields']:
                if values.get(f['path']) not in (None, '', []):
                    continue
                if f['kind'] == 'enum':
                    values[f['path']] = f['options'][0]
                elif f['kind'] in ('integer', 'number'):
                    values[f['path']] = f.get('minimum', 1)
                elif f['kind'] == 'objects':
                    values[f['path']] = [{'external_id': f'0AB{n}'} for _ in f['items']]
                elif f['kind'] in ('list', 'multi'):
                    values[f['path']] = ['example']
                elif f['name'] == 'value':
                    values[f['path']] = f'person{n}@example.com'
                else:
                    values[f['path']] = f"{step['type']} {f['name']} {n}"
            values.update(overrides.get(step['key'], {}))
            filled.append(values)
        instances[step['key']] = filled
    return instances


def plan(template, document=None, answers=None):
    result = service.build(template, document, answers or {}, seed='test', timestamp=TS, generate=False)
    assert result['status'] == 'ok', result
    return result


def generate(template, document=None, answers=None):
    result = service.build(template, document, answers or {}, seed='test', timestamp=TS)
    assert result['status'] == 'ok', result
    return result


def build_with_defaults(template, document=None, answers=None):
    answers = dict(answers or {})
    steps = plan(template, document, answers)['steps']
    answers['instances'] = fill(steps)
    return generate(template, document, answers)


# --------------------------------------------------------------------------- planning

def test_steps_follow_question_order_with_rule_descriptions():
    steps = plan(profile('basic_incident_schema'))['steps']
    assert [s['key'] for s in steps] == [
        'incident:incident-1', 'identity:impacted-entity', 'impact:impact-confidentiality',
        'impact:impact-availability', 'impact:impact-other', 'report:report-1']
    assert steps[0]['help'] == 'The incident itself, with the incident core extension filled in.'


def test_only_required_fields_are_asked():
    steps = {s['key']: s for s in plan(profile('basic_incident_schema'))['steps']}
    ext = 'extensions.extension-definition--ef765651-680c-498d-9894-99799f2fa126.'
    assert [f['path'] for f in steps['incident:incident-1']['fields']] == [
        'name', ext + 'determination', ext + 'investigation_status']
    # STIX requires name; the profile requires a CAGE code external reference
    identity = {f['path']: f for f in steps['identity:impacted-entity']['fields']}
    assert set(identity) == {'name', 'external_references'}
    assert identity['external_references']['items'] == [
        {'fixed': {'source_name': 'cage_code'}, 'fields': [
            {'name': 'external_id', 'kind': 'text', 'help': 'The cage_code id.'}]}]
    # the impact category is fixed by the rule, so only its category extension is asked
    assert [f['path'] for f in steps['impact:impact-availability']['fields']] == [
        'extensions.availability-ext.availability_impact']
    # published is a timestamp and defaults to the build time
    assert steps['report:report-1']['instances'][0]['published'] == TS


def test_open_vocabularies_are_suggested_not_enforced():
    from webapp import stixschema
    ext_dir = str(service.DEFAULT_EXTENSION_DIR)
    # a STIX 2.1 vocabulary, named in the description
    identity_class = stixschema.property_schema('identity', 'identity_class', ext_dir)
    assert identity_class['kind'] == 'text' and 'organization' in identity_class['suggestions']
    report_types = stixschema.property_schema('report', 'report_types', ext_dir)
    assert report_types['kind'] == 'list' and 'threat-report' in report_types['suggestions']
    # vocabularies an extension schema defines for itself
    status = next(f for f in stixschema.extension_fields(ext_dir, 'extension-definition--ef765651-680c-498d-9894-99799f2fa126')
                  if f['name'] == 'investigation_status')
    assert status['kind'] == 'text' and status['suggestions'] == ['closed', 'new', 'open']
    physical = {f['name']: f for f in stixschema.sub_extension_fields(ext_dir, 'impact', 'physical-ext')}
    assert physical['asset_type']['kind'] == 'text' and 'buildings' in physical['asset_type']['suggestions']
    assert physical['impact_type']['kind'] == 'enum'  # a closed list stays a choice


def test_optional_rules_start_empty_behind_add_more():
    steps = {s['key']: s for s in plan(profile('basic_incident_schema'))['steps']}
    other = steps['impact:impact-other']
    assert other['optional'] is True and other['need'] == 0 and other['instances'] == []
    assert steps['identity:impacted-entity']['need'] == 1


def test_question_order_problems_are_warnings():
    template = copy.deepcopy(profile('sighting'))
    template['question_order'] += [{'id': 'nope', 'type': 'attack-pattern'}, {'id': 'attack', 'type': 'attack-pattern'}]
    result = plan(template)
    assert result['warnings'] == [
        "question_order entry 7 (attack-pattern 'nope') names no id_map rule; it is skipped.",
        "question_order entry 8 (attack-pattern 'attack') is listed twice; it is asked once."]
    assert [s['key'] for s in result['steps']].count('attack-pattern:attack') == 1


def test_first_matching_rule_wins_for_an_id_shared_by_rules():
    # report-contents is on every rule of impact; the entry names the first of them
    template = copy.deepcopy(profile('basic_incident_schema'))
    template['question_order'] = [{'id': 'report-contents', 'type': 'impact'}]
    steps = plan(template)['steps']
    assert steps[0]['rule_name'] == 'confidentiality impact'


def test_a_profile_without_question_order_cannot_be_built():
    template = profile('basic_incident_schema')
    del template['question_order']
    result = service.build(template, None, {}, generate=False)
    assert result['status'] == 'profile_error'


# --------------------------------------------------------------------------- generating

@pytest.mark.parametrize('name', ['basic_incident_schema', 'basic_incident_schema_no_report', 'sighting'])
def test_default_answers_build_a_passing_submission(name):
    result = build_with_defaults(profile(name))
    assert result['problems'] == []
    assert result['result']['status'] == 'pass', [e['guidance']['headline'] for e in result['result']['errors']]
    assert all(c['kind'] == 'added' for c in result['changes'])


def test_links_follow_the_rules():
    result = build_with_defaults(profile('basic_incident_schema'))
    objects = result['document']['objects']
    by_type = {}
    for o in objects:
        by_type.setdefault(o['type'], []).append(o)
    incident, identity, report = by_type['incident'][0], by_type['identity'][0], by_type['report'][0]
    rel = by_type['relationship'][0]
    assert (rel['relationship_type'], rel['source_ref'], rel['target_ref']) == ('impacts', incident['id'], identity['id'])
    ext = incident['extensions']['extension-definition--ef765651-680c-498d-9894-99799f2fa126']
    assert sorted(ext['impact_refs']) == sorted(o['id'] for o in by_type['impact'])
    assert sorted(report['object_refs']) == sorted(o['id'] for o in objects if o['type'] != 'report')
    impact = next(o for o in by_type['impact'] if o['impact_category'] == 'availability')
    assert impact['extensions']['extension-definition--7cc33dd6-f6a1-489b-98ea-522d351d71b9'] == {'extension_type': 'new-sdo'}
    assert result['links'] == []  # every link had one possible target


def test_ids_are_stable_for_the_same_seed_and_scos_are_deterministic():
    first = build_with_defaults(profile('sighting'))['document']['objects']
    second = build_with_defaults(profile('sighting'))['document']['objects']
    assert [o['id'] for o in first] == [o['id'] for o in second]
    import stix2
    email = next(o for o in first if o['type'] == 'email-addr')
    assert email['id'] == stix2.EmailAddress(value=email['value']).id  # the UUIDv5 STIX defines
    sdo = next(o for o in first if o['type'] == 'attack-pattern')
    assert sdo['id'][len('attack-pattern--'):][14] == '4'  # a UUIDv4-form id


def test_link_questions_have_defaults_and_answers_are_used():
    template = profile('sighting')
    steps = plan(template)['steps']
    answers = {'instances': fill(steps)}
    attack = answers['instances']['attack-pattern:attack']
    attack.append(dict(attack[0], name='second attack'))
    sightings = answers['instances']['sighting:sighting']
    sightings.append(dict(sightings[0]))
    result = generate(template, None, answers)
    questions = {q['key']: q for q in result['links'] if q['group'] == 'sighting sighting_of_ref'}
    assert len(questions) == 2
    defaults = [q['value'] for q in questions.values()]
    assert len(set(defaults)) == 2  # each sighting starts on a different attack pattern
    assert result['result']['status'] == 'pass'

    # answer both with the first attack pattern: the second is then sighted by nobody
    answers['links'] = {key: defaults[0] for key in questions}
    result = generate(template, None, answers)
    sighted = {o['sighting_of_ref'] for o in result['document']['objects'] if o['type'] == 'sighting'}
    assert sighted == {defaults[0]}
    assert result['result']['status'] == 'fail'


def test_bad_answers_are_reported():
    template = profile('basic_incident_schema')
    steps = plan(template)['steps']
    answers = {'instances': fill(steps, {'impact:impact-availability': {
        'extensions.availability-ext.availability_impact': 'lots'}})}
    result = generate(template, None, answers)
    assert result['problems'] == ["availability impact #1: 'lots' is not a valid integer for availability impact."]


# --------------------------------------------------------------------------- who you are and markings

def test_author_and_marking_are_asked_first_and_applied():
    steps = plan(ATTRIBUTED)['steps']
    assert [s['key'] for s in steps] == ['identity:author', 'marking', 'attack-pattern:ttp', 'report:report']
    assert steps[0]['title'] == 'Who are you?' and steps[0]['max'] == 1
    assert [f['path'] for f in steps[0]['fields']] == ['name', 'identity_class']
    assert steps[2]['attribution'] is True

    answers = {'marking': 'amber', 'instances': fill(steps)}
    answers['instances']['attack-pattern:ttp'].append({'name': 'not mine', '_attribution': 'none'})
    result = generate(ATTRIBUTED, None, answers)
    assert result['result']['status'] == 'pass', [e['guidance']['headline'] for e in result['result']['errors']]
    objects = result['document']['objects']
    author = next(o for o in objects if o['type'] == 'identity')
    amber = 'marking-definition--f88d31f6-486f-44da-b317-01333bde0b82'
    assert objects[0]['id'] == amber
    for o in objects[1:]:
        assert o['object_marking_refs'] == [amber]
        if o.get('name') == 'not mine':
            assert 'created_by_ref' not in o
        else:
            assert o['created_by_ref'] == author['id']


# --------------------------------------------------------------------------- starting from a submission

def test_an_upload_only_asks_for_what_is_missing():
    template = profile('basic_incident_schema')
    document = load(STIX / 'incident_ransom_no_report.json')
    steps = plan(template, document)['steps']
    need = {s['key']: s['need'] for s in steps}
    assert need == {'incident:incident-1': 0, 'identity:impacted-entity': 0, 'impact:impact-confidentiality': 0,
                    'impact:impact-availability': 0, 'impact:impact-other': 0, 'report:report-1': 1}
    assert steps[0]['existing'][0]['id'].startswith('incident--')

    result = build_with_defaults(template, document)
    assert result['result']['status'] == 'pass'
    kinds = {c['kind'] for c in result['changes']}
    assert kinds == {'added'}  # uploaded objects are untouched; only the report is new
    assert len(result['changes']) == 1


def test_an_uploaded_object_matching_no_rule_can_be_matched_to_one():
    template = profile('basic_incident_schema')
    document = load(STIX / 'incident_ransom_report.json')
    identity = next(o for o in document['objects'] if o['type'] == 'identity')
    del identity['external_references']

    steps = plan(template, document)['steps']
    assert steps[0]['kind'] == 'fix' and steps[0]['id'] == identity['id']
    assert [o['value'] for o in steps[0]['options']] == ['CAGE Identity']
    assert next(s for s in steps if s['key'] == 'identity:impacted-entity')['need'] == 1

    answers = {'rule_choice': {identity['id']: 'CAGE Identity'}}
    steps = plan(template, document, answers)['steps']
    assert [f['path'] for f in steps[0]['fields']] == ['external_references']
    assert next(s for s in steps if s['key'] == 'identity:impacted-entity')['need'] == 0

    answers['fixes'] = {identity['id']: {'external_references': [{'external_id': '0FAKE'}]}}
    result = generate(template, document, answers)
    assert result['result']['status'] == 'pass'
    [change] = result['changes']
    assert change['kind'] == 'modified' and change['id'] == identity['id']
    assert any('modified timestamp' in n for n in change['notes'])
    after = next(o for o in result['document']['objects'] if o['id'] == identity['id'])
    assert after['external_references'] == [{'source_name': 'cage_code', 'external_id': '0FAKE'}]


def test_errors_for_unlisted_rules_are_supplied_as_stix():
    template = copy.deepcopy(profile('basic_incident_schema'))
    template['question_order'] = [e for e in template['question_order'] if e['type'] != 'report']
    result = build_with_defaults(template)
    errors = result['result']['errors']
    assert errors and all(e.get('supply_as_stix') for e in errors if e['error_type'] in ('no_match', 'missing_type'))
    assert any(e['obj_type'] == 'report' and e.get('supply_as_stix') for e in errors)


# --------------------------------------------------------------------------- the web API

@pytest.fixture
def client(tmp_path):
    for p in PROFILES.glob('*.json'):
        shutil.copy(p, tmp_path / p.name)
    (tmp_path / 'attributed.json').write_text(json.dumps(ATTRIBUTED), encoding='utf-8')
    (tmp_path / 'plain.json').write_text('{"object_limits": {"incident": {"min_count": 1}}}', encoding='utf-8')
    bad = profile('sighting')
    bad['question_order'].append({'id': 'nope', 'type': 'report'})
    (tmp_path / 'bad_order.json').write_text(json.dumps(bad), encoding='utf-8')
    return create_app(tmp_path).test_client()


def test_profiles_say_whether_they_have_questions(client):
    profiles = {p['name']: p for p in client.get('/api/profiles').get_json()['profiles']}
    assert profiles['sighting']['has_questions'] is True and profiles['sighting']['warnings'] == []
    assert profiles['plain']['has_questions'] is False
    assert profiles['bad_order']['valid'] is True
    assert profiles['bad_order']['warnings'] == ["question_order entry 7 (report 'nope') names no id_map rule; it is skipped."]


def test_plan_and_generate_endpoints(client):
    res = client.post('/api/build/plan', json={'profile': 'attributed', 'seed': 'x', 'timestamp': TS})
    assert res.status_code == 200
    data = res.get_json()
    assert data['status'] == 'ok' and data['seed'] == 'x' and data['steps'][0]['title'] == 'Who are you?'

    answers = {'instances': fill(data['steps']), 'marking': 'red'}
    res = client.post('/api/build/generate', json={'profile': 'attributed', 'answers': answers, 'seed': 'x', 'timestamp': TS})
    data = res.get_json()
    assert res.status_code == 200 and data['result']['status'] == 'pass'
    assert data['result']['profile'] == 'Attributed report'
    assert data['document']['objects'][0]['name'] == 'TLP:RED'


def test_build_endpoints_refuse_profiles_without_questions(client):
    res = client.post('/api/build/plan', json={'profile': 'plain'})
    assert res.status_code == 400
    assert 'question_order' in res.get_json()['messages'][0]
    res = client.post('/api/build/generate', json={'profile': 'sighting', 'answers': []})
    assert res.status_code == 400


def test_generate_from_an_uploaded_submission(client):
    doc = (STIX / 'incident_ransom_no_report.json').read_text(encoding='utf-8')
    res = client.post('/api/build/plan', json={'profile': 'basic_incident_schema', 'document': doc, 'seed': 's'})
    steps = res.get_json()['steps']
    answers = {'instances': fill(steps)}
    data = client.post('/api/build/generate', json={'profile': 'basic_incident_schema', 'document': doc,
                                                    'answers': answers, 'seed': 's'}).get_json()
    assert data['result']['status'] == 'pass'
    assert [c['kind'] for c in data['changes']] == ['added']

    bad = client.post('/api/build/plan', json={'profile': 'basic_incident_schema', 'document': '{'}).get_json()
    assert bad['status'] == 'input_error'
