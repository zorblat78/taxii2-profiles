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
        {"id": "report", "property_paths": ["created_by_ref"], "coverage": "partial",
         "optional": False, "target_ids": ["author"]},
        {"id": "report", "property_paths": ["object_marking_refs"], "coverage": "full",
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
                elif f['kind'] == 'scale':
                    values[f['path']] = next(e['default_value'] for e in f['scale'] if e['default_value'] is not None)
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
        'incident:incident-1', 'identity:impacted-entity', 'impact:impact-confidentiality-pii', 'impact:impact-confidentiality-other', 'impact:impact-availability',
        'impact:impact-external', 'impact:impact-integrity', 'impact:impact-economic', 'impact:impact-physical',
        'impact:impact-traceability',
        'event:events', 'task:tasks', 'report:report-1']
    assert steps[0]['help'] == 'The incident itself, with the incident core extension filled in.'
    assert [s['title'] for s in steps] == [
        'Incident', 'Impacted Organization', 'Personal Information (PII) Impact',
        'Other Information Confidentiality Impacts', 'Availability Impact', 'External Impact', 'Integrity Impact',
        'Economic Impact', 'Physical Impact', 'Traceability Impact', 'Events', 'Tasks', 'Report']


def test_question_names_and_subquestions_replace_stix_names():
    steps = {s['key']: s for s in plan(profile('basic_incident_schema'))['steps']}
    org = steps['identity:impacted-entity']
    assert org['title'] == org['name'] == 'Impacted Organization'
    name, cage = org['fields'][:2]
    assert (name['path'], name['label']) == ('name', 'Organization Name')
    assert name['help'] == 'The name of the organization that this incident impacted.'
    assert name['stix_help'] == 'The name of this Identity.'  # still available
    # a subquestion for a value inside a list of objects names the whole field
    assert cage['label'] == 'CAGE Code' and cage['items'][0]['fields'][0]['inline'] is True
    # fields are asked in the order the subquestions list them
    report = steps['report:report-1']
    assert [f['label'] for f in report['fields']] == ['Report Title', 'Publication Date', 'Description', 'Report Types', 'Confidence']


def test_subquestions_also_word_the_questions_about_uploaded_objects():
    document = load(STIX / 'incident_ransom_report.json')
    identity = next(o for o in document['objects'] if o['type'] == 'identity')
    del identity['external_references']
    steps = plan(profile('basic_incident_schema'), document, {'rule_choice': {identity['id']: 'identity 1'}})['steps']
    assert steps[0]['needed'] == ['external_references']
    assert next(f['label'] for f in steps[0]['fields'] if f['path'] == 'external_references') == 'CAGE Code'


def test_a_subquestion_for_a_field_that_is_not_asked_is_a_warning():
    template = copy.deepcopy(profile('sighting'))
    template['question_order'][0]['subquestions'].append(
        {'property_path': 'no_such_property', 'name': 'Nothing', 'type': 'text_short', 'details': 'No schema defines it.'})
    assert plan(template)['warnings'] == [
        "question_order entry 1 (attack-pattern 'attack'): subquestion 'Nothing' is for no_such_property, which the "
        "wizard does not ask; it is not shown."]


def test_required_fields_and_optional_questions():
    steps = {s['key']: s for s in plan(profile('basic_incident_schema'))['steps']}
    ext = 'extensions.extension-definition--ef765651-680c-498d-9894-99799f2fa126.'
    incident = steps['incident:incident-1']['fields']
    assert [f['path'] for f in incident if f['required']] == ['name', ext + 'determination', ext + 'investigation_status']
    # a subquestion for a property neither STIX nor the rule requires is asked as optional
    assert [f['path'] for f in incident if not f['required']] == [
        'confidence', 'description', ext + 'incident_types', ext + 'detection_methods', ext + 'criticality', ext + 'recoverability']
    assert all('default' not in f for f in incident if not f['required'])
    # STIX requires name; the profile requires a CAGE code external reference
    identity = {f['path']: f for f in steps['identity:impacted-entity']['fields'] if f['required']}
    assert set(identity) == {'name', 'external_references'}
    [item] = identity['external_references']['items']
    assert item['fixed'] == {'source_name': 'cage_code'}
    assert [(f['name'], f['kind']) for f in item['fields']] == [('external_id', 'text')]
    # the impact category is fixed by the rule, so only its category extension is asked
    assert [f['path'] for f in steps['impact:impact-availability']['fields'] if f['required']] == [
        'extensions.availability-ext.availability_impact']
    # the PII rule fixes the type of information, so it is not asked
    pii = [f['path'] for f in steps['impact:impact-confidentiality-pii']['fields']]
    assert 'extensions.confidentiality-ext.information_type' not in pii
    assert 'extensions.confidentiality-ext.loss_type' in pii and 'extensions.confidentiality-ext.record_count' in pii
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
    for key in ('impact:impact-confidentiality-other', 'impact:impact-external', 'impact:impact-integrity',
                'impact:impact-economic', 'impact:impact-physical', 'impact:impact-traceability', 'event:events',
                'task:tasks'):
        assert steps[key]['optional'] is True and steps[key]['need'] == 0 and steps[key]['instances'] == []
    assert steps['impact:impact-confidentiality-pii']['need'] == 1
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
    assert steps[0]['rule_name'] == 'PII confidentiality impact'


def test_a_profile_without_question_order_cannot_be_built():
    template = profile('basic_incident_schema')
    del template['question_order']
    result = service.build(template, None, {}, generate=False)
    assert result['status'] == 'profile_error'


# --------------------------------------------------------------------------- generating

@pytest.mark.parametrize('name', ['basic_incident_schema', 'sighting'])
def test_default_answers_build_a_passing_submission(name):
    result = build_with_defaults(profile(name))
    assert result['problems'] == []
    assert result['result']['status'] == 'pass', [e['guidance']['headline'] for e in result['result']['errors']]
    assert all(c['kind'] == 'added' for c in result['changes'])



def test_a_rule_with_several_property_paths_is_met_through_any_of_them():
    # every file must be a malware analysis's sample_ref or one of its analysis_sco_refs
    template = load(service.REPO_ROOT / 'examples' / 'cases' / 'E12_multiple_property_paths' / 'profile.json')
    template['question_order'] = [{'id': 'analysis', 'type': 'malware-analysis'}, {'id': 'file', 'type': 'file'}]
    result = build_with_defaults(template)
    assert result['result']['status'] == 'pass', [e['guidance']['headline'] for e in result['result']['errors']]
    objects = result['document']['objects']
    files = {o['id'] for o in objects if o['type'] == 'file'}
    referenced = set()
    for o in objects:
        if o['type'] == 'malware-analysis':
            referenced.update([o['sample_ref']] if 'sample_ref' in o else [])
            referenced.update(o.get('analysis_sco_refs', []))
    assert files and files <= referenced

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
    impact = next(o for o in by_type['impact'] if o['impact_category'] == 'confidentiality')
    assert impact['extensions']['extension-definition--7cc33dd6-f6a1-489b-98ea-522d351d71b9'] == {'extension_type': 'new-sdo'}
    assert result['links'] == []  # every link had one possible target


def test_partial_references_leave_uploaded_notes_alone():
    # the malware report's notes must reference something, not everything
    document = load(STIX / 'malware_analysis.json')
    result = generate(profile('malware_report'), document)
    assert result['links'] == [] and result['changes'] == []
    assert result['result']['status'] == 'pass'


def test_partial_references_are_asked_for_when_a_note_has_none():
    template = profile('malware_report')
    template['question_order'] = [{'id': 'note', 'type': 'note', 'multiple': True}]
    document = load(STIX / 'malware_analysis.json')
    answers = {'instances': {'note:note': [{'content': 'A new note'}]}}
    result = generate(template, document, answers)
    question, = result['links']
    assert question['multi'] and question['value'] == [question['options'][0]['value']]

    def new_note(result):
        return next(o for o in result['document']['objects'] if o.get('content') == 'A new note')

    assert new_note(result)['object_refs'] == question['value']
    chosen = [o['value'] for o in question['options'] if o['value'].startswith('file--')][:2]
    answers['links'] = {question['key']: chosen}
    assert new_note(generate(template, document, answers))['object_refs'] == chosen
    # choosing nothing does not bring back every object
    answers['links'] = {question['key']: []}
    result = generate(template, document, answers)
    assert len(result['links']) == 1 and not new_note(result).get('object_refs')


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
    answers = {'instances': fill(steps, {'impact:impact-confidentiality-pii': {
        'extensions.confidentiality-ext.record_count': 'lots'}})}
    result = generate(template, None, answers)
    assert result['problems'] == ["PII confidentiality impact #1: 'lots' is not a valid integer for record count."]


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
    assert need == {'incident:incident-1': 0, 'identity:impacted-entity': 0, 'impact:impact-confidentiality-pii': 0,
                    'impact:impact-confidentiality-other': 0, 'impact:impact-availability': 0,
                    'impact:impact-external': 0, 'impact:impact-integrity': 0, 'impact:impact-economic': 0,
                    'impact:impact-physical': 0, 'impact:impact-traceability': 0, 'event:events': 0,
                    'task:tasks': 0, 'report:report-1': 1}
    assert steps[0]['existing'][0]['id'].startswith('incident--')

    result = build_with_defaults(template, document)
    assert result['result']['status'] == 'pass'
    kinds = {c['kind'] for c in result['changes']}
    assert kinds == {'added'}  # uploaded objects are untouched; only the report is new
    assert len(result['changes']) == 1


def test_impact_rules_sharing_a_name_keep_their_own_uploaded_objects():
    template = profile('basic_incident_schema')
    document = load(STIX / 'incident_ransom_no_report.json')
    expected = {s['key']: (s['need'], [e['id'] for e in s['existing']]) for s in plan(template, document)['steps']}
    for rule in template['object_limits']['impact']['id_map']:
        rule['name'] = 'same name'
    assert {s['key']: (s['need'], [e['id'] for e in s['existing']]) for s in plan(template, document)['steps']} == expected


def test_an_uploaded_object_matching_no_rule_can_be_matched_to_one():
    template = profile('basic_incident_schema')
    document = load(STIX / 'incident_ransom_report.json')
    identity = next(o for o in document['objects'] if o['type'] == 'identity')
    del identity['external_references']

    steps = plan(template, document)['steps']
    assert steps[0]['kind'] == 'fix' and steps[0]['id'] == identity['id']
    assert [(o['value'], o['label']) for o in steps[0]['options']] == [('identity 1', 'Impacted Organizations')]
    assert next(s for s in steps if s['key'] == 'identity:impacted-entity')['need'] == 1

    answers = {'rule_choice': {identity['id']: 'identity 1'}}
    steps = plan(template, document, answers)['steps']
    # every question of the rule, with the values the object already has; only the missing ones are needed
    assert steps[0]['needed'] == ['external_references']
    assert steps[0]['values']['name'] == identity['name']
    assert 'external_references' in [f['path'] for f in steps[0]['fields']]
    assert next(s for s in steps if s['key'] == 'identity:impacted-entity')['need'] == 0

    answers['fixes'] = {identity['id']: {'external_references': [{'external_id': '0FAKE'}]}}
    result = generate(template, document, answers)
    assert result['result']['status'] == 'pass'
    [change] = result['changes']
    assert change['kind'] == 'modified' and change['id'] == identity['id']
    assert any('modified timestamp' in n for n in change['notes'])
    after = next(o for o in result['document']['objects'] if o['id'] == identity['id'])
    assert after['external_references'] == [{'source_name': 'cage_code', 'external_id': '0FAKE'}]
    assert after['name'] == identity['name']

    # an answer it already had can be changed too
    answers['fixes'][identity['id']]['name'] = 'Renamed Company'
    after = next(o for o in generate(template, document, answers)['document']['objects'] if o['id'] == identity['id'])
    assert after['name'] == 'Renamed Company'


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


def test_a_time_fidelity_defaults_to_day_and_goes_only_with_its_time():
    template = profile('basic_incident_schema')
    steps = plan(template)['steps']
    event = next(s for s in steps if s['key'] == 'event:events')
    fields = {f['path']: f for f in event['fields']}
    assert fields['start_time_fidelity']['kind'] == 'enum' and fields['start_time_fidelity']['default'] == 'day'
    assert fields['start_time_fidelity']['pair'] == 'start_time'
    answers = {'instances': fill(steps)}
    answers['instances']['event:events'] = [
        {'status': 'occurred', 'name': 'with a start time', 'start_time': '2026-12-01T00:00:00Z'},
        {'status': 'occurred', 'name': 'no times', 'start_time_fidelity': 'hour'}]
    result = generate(template, None, answers)
    events = {o['name']: o for o in result['document']['objects'] if o['type'] == 'event'}
    assert events['with a start time']['start_time_fidelity'] == 'day'
    assert 'end_time_fidelity' not in events['with a start time']
    assert not any(k.endswith('_fidelity') for k in events['no times'])
    assert result['result']['status'] == 'pass'


def test_a_scale_names_the_values_of_a_number():
    template = profile('basic_incident_schema')
    steps = {s['key']: s for s in plan(template)['steps']}
    fields = {f['path']: f for f in steps['incident:incident-1']['fields']}
    confidence = fields['confidence']
    # a scale_name makes the number a choice of the scale's entries
    assert (confidence['kind'], confidence['value_kind'], confidence['scale_name']) == ('scale', 'integer', 'Admiralty Credibility')
    assert not confidence['required'] and 'minimum' not in confidence and 'default' not in confidence
    assert [e['name'] for e in confidence['scale']] == [
        'Improbable', 'Doubtful', 'Possibly True', 'Probably True', 'Confirmed']
    assert confidence['scale'][4] == template['scale_mappings']['Admiralty Credibility'][4]
    availability = {f['path']: f for f in steps['impact:impact-availability']['fields']}
    scale = availability['extensions.availability-ext.availability_impact']['scale']
    assert [scale[0]['name'], scale[0]['default_value']] == ['Not Specified', None]
    assert scale[1]['name'] == 'No Impact'
    assert 'scale' not in fields['name']


def test_scale_problems_are_profile_warnings():
    template = copy.deepcopy(profile('basic_incident_schema'))
    template['scale_mappings']['Admiralty Credibility'][1]['min_value'] = 15
    warnings = plan(template)['warnings']
    assert any(w.startswith("Scale 'Admiralty Credibility': 'Doubtful' (15 to 39) overlaps 'Improbable'") for w in warnings)


def test_a_scale_on_a_property_that_is_not_a_number_is_a_profile_error(tmp_path, monkeypatch):
    types = tmp_path / 'stix_types.json'
    types.write_text('{"incident": {"name": {"type": "string"}}}', encoding='utf-8')
    monkeypatch.setattr(service, 'STIX_TYPES_PATH', types)
    template = copy.deepcopy(profile('basic_incident_schema'))
    template['question_order'][0]['subquestions'][0].update(type='scale', scale_name='Admiralty Credibility')  # the name
    result = service.build(template, None, {}, seed='test', timestamp=TS, generate=False)
    assert result['status'] == 'profile_error'
    assert "subquestion 'Incident Name' has type 'scale', but name permits only" in ' '.join(result['messages'])


def test_object_type_limits_cap_the_answers():
    template = copy.deepcopy(profile('basic_incident_schema'))
    template['object_limits']['impact']['max_count'] = 2
    template['object_limits']['event']['max_count'] = 1
    steps = plan(template)['steps']
    by_key = {s['key']: s for s in steps}
    assert (by_key['event:events']['type_max'], by_key['event:events']['type_existing']) == (1, 0)
    assert by_key['impact:impact-external']['type_min'] == 1
    answers = {'instances': fill(steps)}
    impact = {'extensions.external-ext.impact_type': 'public-safety'}
    answers['instances']['impact:impact-external'] = [impact, impact]  # 3 impacts where the type allows 2
    answers['instances']['event:events'] = [{'status': 'occurred'}, {'status': 'ongoing'}]
    result = generate(template, None, answers)
    assert result['problems'] == [
        'The profile allows at most 2 impact objects, so 1 answer for External Impact was not used.',
        'The profile allows at most 1 event object, so 1 answer for Events was not used.']
    types = [o['type'] for o in result['document']['objects']]
    assert types.count('event') == 1 and types.count('impact') == 2


def test_an_entry_is_answered_once_unless_multiple():
    template = profile('basic_incident_schema')
    steps = {s['key']: s for s in plan(template)['steps']}
    assert steps['report:report-1']['max'] == 1  # "multiple": false
    assert steps['impact:impact-availability']['max'] == 1
    assert steps['event:events']['max'] is None  # "multiple": true
    loose = copy.deepcopy(template)
    for e in loose['question_order']:
        e.pop('multiple', None)  # false by default
    assert {s['max'] for s in plan(loose)['steps'] if s['kind'] == 'slot'} == {1}
    # a rule needing more objects than a single answer gives is a warning
    external = next(r for r in loose['object_limits']['impact']['id_map'] if r['name'] == 'external impact')
    external['min_count'] = 2
    loose['object_limits']['impact']['min_count'] = 3
    assert any("is answered once (multiple is not true), but its rule 'external impact' needs 2" in w
               for w in plan(loose)['warnings'])


def test_a_scaled_answer_is_stored_as_its_number():
    template = profile('basic_incident_schema')
    steps = plan(template)['steps']
    answers = {'instances': fill(steps)}
    answers['instances']['incident:incident-1'][0]['confidence'] = 70  # "Probably True"
    answers['instances']['impact:impact-availability'] = [
        {'extensions.availability-ext.availability_impact': 90}]
    result = generate(template, None, answers)
    incident = next(o for o in result['document']['objects'] if o['type'] == 'incident')
    impact = next(o for o in result['document']['objects'] if o.get('impact_category') == 'availability')
    assert incident['confidence'] == 70
    assert impact['extensions']['availability-ext']['availability_impact'] == 90


def test_uploaded_objects_carry_their_answers_and_can_be_changed():
    template = profile('basic_incident_schema')
    document = load(STIX / 'incident_ransom_no_report.json')
    steps = {s['key']: s for s in plan(template, document)['steps']}
    incident = steps['incident:incident-1']['existing'][0]
    assert incident['values']['name'] == 'Sample ransomware incident'
    entity = steps['identity:impacted-entity']['existing'][0]
    assert entity['values']['external_references'] == [{'external_id': '0FAKE'}]
    availability = steps['impact:impact-availability']['existing'][0]
    assert availability['values']['extensions.availability-ext.availability_impact'] == 70

    answers = {'edits': {
        incident['id']: {'name': 'Renamed incident', 'description': '',  # an optional answer cleared
                         'confidence': 90},
        entity['id']: {'external_references': [{'external_id': '0NEW1'}]},
    }}
    answers['instances'] = fill(plan(template, document, answers)['steps'])
    result = generate(template, document, answers)
    assert result['result']['status'] == 'pass'
    objects = {o['id']: o for o in result['document']['objects']}
    changed = objects[incident['id']]
    assert changed['name'] == 'Renamed incident' and changed['confidence'] == 90
    assert 'description' not in changed
    assert changed['modified'] != next(o for o in document['objects'] if o['id'] == incident['id'])['modified']
    refs = objects[entity['id']]['external_references']
    assert [r['external_id'] for r in refs if 'external_id' in r] == ['0NEW1']
    assert {c['id'] for c in result['changes'] if c['kind'] == 'modified'} == {incident['id'], entity['id']}
    # the plan shows the changes, so going back to the step keeps them
    again = {s['key']: s for s in plan(template, document, answers)['steps']}
    assert again['incident:incident-1']['existing'][0]['values']['name'] == 'Renamed incident'


def test_a_required_answer_of_an_uploaded_object_is_not_cleared():
    template = profile('basic_incident_schema')
    document = load(STIX / 'incident_ransom_no_report.json')
    incident = plan(template, document)['steps'][0]['existing'][0]
    answers = {'edits': {incident['id']: {'name': ''}}}
    answers['instances'] = fill(plan(template, document, answers)['steps'])
    result = generate(template, document, answers)
    assert any('required, so it was not cleared' in p for p in result['problems'])
    assert not any(c['kind'] == 'modified' for c in result['changes'])


@pytest.mark.parametrize('coverage', ['full', 'covered', 'partial'])
def test_references_are_never_filled_with_objects_the_rule_refuses(coverage):
    """object_refs is required by STIX, but only organizations may be listed there."""
    template = {
        'name': 'Refs', 'allow_additional': True,
        'object_limits': {
            'report': {'min_count': 1, 'id_map': [{'name': 'report', 'ids': ['report'], 'min_count': 1, 'max_count': 1}]},
            'identity': {'min_count': 0, 'id_map': [{
                'name': 'victim', 'ids': ['victim'], 'min_count': 0, 'max_count': None,
                'property_rules': {'identity_class': {'rule_type': 'enum', 'values': ['organization']}}}]}},
        'embedded_references': [{'id': 'report', 'property_paths': ['object_refs'], 'coverage': coverage,
                                 'optional': False, 'target_ids': ['victim']}],
        'question_order': [{'id': 'report', 'type': 'report'}],
    }

    def identity(number, identity_class):
        return {'type': 'identity', 'spec_version': '2.1', 'id': f'identity--00000000-0000-4000-8000-{number:012d}',
                'created': TS, 'modified': TS, 'name': identity_class, 'identity_class': identity_class}
    refused, accepted = identity(1, 'individual'), identity(2, 'organization')

    def refs(result):
        return next(o for o in result['document']['objects'] if o['type'] == 'report').get('object_refs')

    result = build_with_defaults(template, {'objects': [refused]})
    assert not refs(result) and result['links'] == []
    assert any('needs object_refs, but no object in the submission' in p for p in result['problems'])

    result = build_with_defaults(template, {'objects': [refused, accepted]})
    assert refs(result) == [accepted['id']] and result['problems'] == []
    assert result['result']['status'] == 'pass'
