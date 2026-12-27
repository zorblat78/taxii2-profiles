"""Every example case run through the service: verdicts match the validator's expected results,
every error gets guidance, and every suggested fix can be previewed."""

import re

import pytest

from validator.ProfileValidationError import ProfileValidationError
from webapp import guidance, service
from .casedata import case_runs, load_json

REJECTS = case_runs('reject')
ACCEPTS = case_runs('accept')


def _ids(runs):
    return [f"{name}::{doc.name}" for name, _, doc, _, _ in runs]


def _all_fixes(result):
    for err in result['errors']:
        g = err['guidance']
        for fix in g['fixes']:
            yield err, fix
        for option in g['options']:
            for fix in option['fixes']:
                yield err, fix


@pytest.mark.parametrize('name,profile,document,options,run', ACCEPTS, ids=_ids(ACCEPTS))
def test_accept_cases_pass(name, profile, document, options, run):
    result = service.validate(load_json(profile), load_json(document), options)
    assert result['status'] == 'pass', result.get('errors')


@pytest.mark.parametrize('name,profile,document,options,run', REJECTS, ids=_ids(REJECTS))
def test_reject_cases_get_guidance_and_working_fixes(name, profile, document, options, run):
    prof, doc = load_json(profile), load_json(document)
    result = service.validate(prof, doc, options)
    assert result['status'] == 'fail'

    actual_types = {e['error_type'] for e in result['errors']}
    for expected in run.get('errors', []):
        assert expected['error_type'] in actual_types

    for err in result['errors']:
        g = err['guidance']
        assert g['headline'] and 'No guidance could be worked out' not in ' '.join(g['lines'])
        for key in ('lines', 'objects', 'fixes', 'options'):
            assert isinstance(g[key], list)

    for err, fix in _all_fixes(result):
        preview = service.preview(prof, doc, fix['operations'], options)
        assert preview['status'] == 'ok', (fix, preview)
        assert preview['changes'], fix
        assert preview['result']['status'] in ('pass', 'fail')


# One suggested fix is enough to make these submissions pass. The fix is picked by its label so
# the test reads as what a user would click.
ONE_CLICK = [
    ('E1_list_covered', 'reject_unreferenced_sco.json', 'Add to object_refs'),
    ('E2_list_full', 'reject_missing_impact.json', 'Add the 1 missing reference'),
    ('E3_list_partial', 'reject_non_target.json', 'Remove the 1 disallowed reference'),
    ('E6_single_forbidden', 'reject_wrong_target.json', 'Point sighting_of_ref at'),
    ('E10_path_through_extension', 'reject_missing_field.json', 'Set extensions.'),
    ('E11_relationship_targets', 'reject.json', 'Add to object_refs'),
    ('E12_multiple_property_paths', 'reject_unreferenced_file.json', 'Add to analysis_sco_refs'),
    ('E12_multiple_property_paths', 'reject_sample_missing.json', 'Point sample_ref'),
    ('L1_allow_additional_false', 'reject_unlisted_malware.json', 'Remove malware'),
    ('L3_type_max_count', 'reject_two.json', 'Remove incident'),
    ('P2_string_array', 'reject_missing_required.json', 'Change roles'),
    ('P4_reference_list', 'reject_disallowed_type.json', 'Change object_refs'),
    ('P5_object_array', 'reject_duns_only.json', 'Change external_references[0]'),
    ('P6_object_array_multi_property', 'reject_wrong_phase.json', 'Change kill_chain_phases[0]'),
    ('R3_rule_max_count', 'reject_two.json', 'Remove impact'),
    ('R5_id_required', 'reject_person.json', 'Set identity_class to "organization"'),
    ('R5_id_required', 'reject_person.json', 'Remove identity'),
    ('S1_stix_spec_validation', 'bad_extension_value.json', 'Set extensions.'),
    ('X1_relationship_type', 'reject_related_to.json', 'Change its relationship_type'),
    ('X1_relationship_type', 'reject_related_to.json', 'Add relationship'),
    ('X2_source_full', 'reject_missing_pair.json', 'Add relationship'),
    ('X9_allow_additional_relationships_false', 'reject_unmatched.json', 'Remove the relationship'),
    ('X10_target_additional_false', 'reject_other_target.json', 'Change its target'),
    ('X11_source_and_target_max', 'reject_source_max.json', 'Remove relationship'),
    ('X12_relationship_property_rules', 'reject_wrong_level.json', 'Set x_impact_level'),
]


@pytest.mark.parametrize('case,document,label', ONE_CLICK, ids=[f"{c}::{d}::{l}" for c, d, l in ONE_CLICK])
def test_suggested_fix_makes_submission_pass(case, document, label):
    name, profile, doc_path, options, _ = next(r for r in REJECTS if r[0] == case and r[2].name == document)
    prof, doc = load_json(profile), load_json(doc_path)
    result = service.validate(prof, doc, options)
    fix = next(f for _, f in _all_fixes(result) if f['label'].startswith(label))
    preview = service.preview(prof, doc, fix['operations'], options)
    assert preview['result']['status'] == 'pass', preview['result'].get('errors')


def _without_names(result):
    """What each error's guidance does, leaving out the text that shows rule names and the ids and
    times made up for new objects."""
    def ops(fixes):
        out = []
        for op in (o for f in fixes for o in f['operations']):
            op = dict(op)
            if op['op'] == 'add_object':
                op['object'] = {k: v for k, v in op['object'].items() if k not in ('id', 'created', 'modified')}
            out.append(op)
        return out
    return [(e['error_type'], e['rule_key'], e['stix_ids'], ops(e['guidance']['fixes']),
             [(o.get('id'), len(o['lines']), ops(o['fixes'])) for o in e['guidance']['options']],
             len(e['guidance']['lines'])) for e in result['errors']]


@pytest.mark.parametrize('name,profile,document,options,run', REJECTS, ids=_ids(REJECTS))
def test_guidance_is_the_same_when_every_rule_shares_a_name(name, profile, document, options, run):
    prof, doc = load_json(profile), load_json(document)
    expected = _without_names(service.validate(prof, doc, options))
    rules = [r for limits in prof.get('object_limits', {}).values() for r in limits.get('id_map', [])]
    for rule in rules + prof.get('relationship_rules', []) + prof.get('embedded_references', []):
        rule['name'] = 'same name'
    assert _without_names(service.validate(prof, doc, options)) == expected


def test_every_error_type_has_guidance_and_a_heading():
    """A new validator error type needs a guidance builder and a heading on the website."""
    types = ProfileValidationError.VALID_ERROR_TYPES
    assert set(guidance.BUILDERS) == types
    titles = (service.REPO_ROOT / 'webapp/static/app.js').read_text(encoding='utf-8').split('const ERROR_TITLES = {')[1].split('};')[0]
    assert set(re.findall(r'^  (\w+):', titles, re.M)) == types


def test_a_rule_called_max_count_is_not_taken_for_the_type_limit():
    _, profile, doc_path, options, _ = next(r for r in REJECTS if r[0] == 'R3_rule_max_count')
    prof = load_json(profile)
    rule = next(r for r in prof['object_limits']['impact']['id_map'] if r['name'] == 'availability')
    rule['name'] = 'max_count'
    err = _first(service.validate(prof, load_json(doc_path), options), 'extra_matches')
    assert 'match rule “max_count”' in err['guidance']['headline']
    assert len(err['guidance']['fixes']) == 2


def _first(result, error_type):
    return next(e for e in result['errors'] if e['error_type'] == error_type)


def test_no_match_and_unmatched_object_point_at_each_other():
    """Jeff's item 4: an object that matches no rule is offered as the way to satisfy a rule that is short."""
    profile = {"object_limits": {"identity": {"min_count": 1, "id_required": True, "id_map": [
        {"name": "organizations", "ids": ["org"], "min_count": 1, "max_count": None,
         "property_rules": {"identity_class": {"rule_type": "enum", "values": ["organization"]}}}]}}}
    doc = {"objects": [{"type": "identity", "spec_version": "2.1", "id": "identity--5d92a0dc-41e6-587b-8305-159e68aea1ce",
                        "created": "2023-01-01T00:00:00.000Z", "modified": "2023-01-01T00:00:00.000Z",
                        "name": "Person 1", "identity_class": "individual"}]}
    result = service.validate(profile, doc)
    no_match = _first(result, 'no_match')['guidance']
    assert no_match['options'][0]['id'] == "identity--5d92a0dc-41e6-587b-8305-159e68aea1ce"
    assert any('fixing it here clears both errors' in l for l in no_match['options'][0]['lines'])
    unmatched = _first(result, 'unmatched_object')['guidance']
    assert any('fixes both errors' in l for l in unmatched['options'][0]['lines'])
    fix = no_match['options'][0]['fixes'][0]
    assert service.preview(profile, doc, fix['operations'])['result']['status'] == 'pass'


def test_missing_type_lists_what_to_add():
    result = service.validate(load_json(service.REPO_ROOT / 'examples/profiles/basic_incident_schema.json'),
                              load_json(service.REPO_ROOT / 'examples/stix/observed_data_report.json'))
    impact = next(e for e in result['errors'] if e['error_type'] == 'missing_type' and e['obj_type'] == 'impact')
    g = impact['guidance']
    assert 'Add 1 more' in g['headline']
    assert any('PII confidentiality impact' in l for l in g['lines'])


def test_unresolved_reference_suggests_including_object_or_removing_reference():
    profile = {"object_limits": {"report": {"min_count": 1}}}
    doc = {"objects": [{"type": "report", "spec_version": "2.1", "id": "report--4c354ecc-9640-5ea9-881c-33857cdff6e6",
                        "created": "2023-01-01T00:00:00.000Z", "modified": "2023-01-01T00:00:00.000Z",
                        "name": "r", "published": "2023-01-01T00:00:00Z",
                        "object_refs": ["identity--4f8f0058-c9b5-507b-b2ac-b77403feac98",
                                        "report--4c354ecc-9640-5ea9-881c-33857cdff6e6"]}]}
    result = service.validate(profile, doc)
    err = _first(result, 'unresolved_reference')
    assert any('Include the identity object' in l for l in err['guidance']['lines'])
    preview = service.preview(profile, doc, err['guidance']['fixes'][0]['operations'])
    assert preview['result']['status'] == 'pass'


def test_unresolved_reference_says_when_the_type_rules_refuse_it():
    """A profile that accepts missing objects still refuses one its type rules do not permit."""
    doc = {"objects": [{"type": "report", "spec_version": "2.1", "id": "report--4c354ecc-9640-5ea9-881c-33857cdff6e6",
                        "created": "2023-01-01T00:00:00.000Z", "modified": "2023-01-01T00:00:00.000Z",
                        "name": "r", "published": "2023-01-01T00:00:00Z",
                        "object_refs": ["identity--4f8f0058-c9b5-507b-b2ac-b77403feac98"]}]}
    for behavior, refused in (('allowed', True), ('forbidden', False)):
        profile = {"object_limits": {"report": {"min_count": 1}}, "allow_additional": False,
                   "unresolved_object_behavior": behavior}
        err = _first(service.validate(profile, doc), 'unresolved_reference')
        assert err['additional_values'] == ["identity--4f8f0058-c9b5-507b-b2ac-b77403feac98"]
        assert err['details'] == {} and err['paths'] == ['object_refs']
        assert any('type rules' in l for l in err['guidance']['lines']) == refused


def test_invalid_stix_is_editable_and_object_limit_has_advice():
    case = next(r for r in REJECTS if r[0] == 'S1_stix_spec_validation' and r[2].name == 'missing_core_property.json')
    result = service.validate(load_json(case[1]), load_json(case[2]), case[3])
    assert result['stopped_early']
    assert _first(result, 'invalid_stix')['guidance']['editable'] == 'incident--b754abee-6de5-4b4e-8125-8dab1ca199fe'

    case = next(r for r in REJECTS if r[0] == 'D2_max_objects_envelope')
    result = service.validate(load_json(case[1]), load_json(case[2]), case[3])
    assert 'remove at least 1' in _first(result, 'object_limit_exceeded')['guidance']['headline']


def test_passthrough_conflict_is_reported_as_a_profile_problem():
    case = next(r for r in REJECTS if r[0] == 'X7_passthrough_false')
    result = service.validate(load_json(case[1]), load_json(case[2]), case[3])
    g = _first(result, 'missing_relationship')['guidance']
    assert any('allow_passthrough' in l for l in g['lines'])
    assert not g['fixes']


def test_profile_and_input_errors():
    bad_profile = service.validate({"object_limits": {"relationship": {}}}, {"objects": []})
    assert bad_profile['status'] == 'profile_error' and bad_profile['messages']
    assert service.validate({}, '{not json')['status'] == 'input_error'
    assert service.validate({}, '"a string"')['status'] == 'input_error'


def test_report_missing_objects_gets_a_working_fix():
    profile = load_json(service.REPO_ROOT / 'examples/profiles/basic_incident_schema.json')
    doc = load_json(service.REPO_ROOT / 'examples/stix/incident_ransom_report.json')
    report = next(o for o in doc['objects'] if o['type'] == 'report')
    report['object_refs'] = [r for r in report['object_refs'] if not r.startswith('identity--')]
    result = service.validate(profile, doc)
    err = next(e for e in result['errors'] if e['error_type'] == 'missing_embedded')
    fix = err['guidance']['fixes'][0]
    assert 'missing reference' in fix['label']
    assert service.preview(profile, doc, fix['operations'])['result']['status'] == 'pass'


def test_single_or_list_is_inferred_from_the_property_name():
    from webapp.documents import is_single_ref_path
    assert is_single_ref_path('sighting_of_ref')
    assert is_single_ref_path('created_by_ref')
    assert not is_single_ref_path('object_refs')
    assert not is_single_ref_path('extensions.extension-definition--ef765651-680c-498d-9894-99799f2fa126.impact_refs')


# --------------------------------------------------------------------------- links to allowed objects only

def _stix(obj_type, number, **properties):
    stamp = '2026-01-01T00:00:00.000Z'
    return {'type': obj_type, 'spec_version': '2.1', 'id': f'{obj_type}--00000000-0000-4000-8000-{number:012d}',
            'created': stamp, 'modified': stamp, **properties}


CAMPAIGN = _stix('campaign', 1, name='Campaign')
ALLOWED = _stix('identity', 2, name='Allowed', identity_class='organization')
NOT_ALLOWED = _stix('identity', 3, name='Not allowed', identity_class='individual')
MALWARE = _stix('malware', 4, name='Malware', is_family=False)


def _targets_profile(target_ids):
    """Every campaign must target an identity of class organization (or anything, for None)."""
    return {
        'name': 'Links', 'allow_additional': True,
        'object_limits': {
            'campaign': {'min_count': 1, 'id_map': [{'name': 'campaign', 'ids': ['campaign'], 'min_count': 1, 'max_count': None}]},
            'identity': {'min_count': 0, 'id_map': [{
                'name': 'victim', 'ids': ['victim'], 'min_count': 0, 'max_count': None,
                'property_rules': {'identity_class': {'rule_type': 'enum', 'values': ['organization']}}}]}},
        'relationship_rules': [{
            'name': 'targets', 'ids': ['targets'], 'relationship_type': 'targets', 'source_ids': ['campaign'],
            'target_ids': target_ids, 'source_coverage': 'covered', 'target_coverage': 'partial'}],
    }


def _missing_link(target_ids, *objects):
    result = service.validate(_targets_profile(target_ids), [CAMPAIGN, *objects])
    assert [e['error_type'] for e in result['errors']] == ['missing_relationship']
    return result['errors'][0]['guidance']


def _new_targets(g):
    return [op['object']['target_ref'] for f in g['fixes'] for op in f['operations'] if op['op'] == 'add_object']


def test_missing_relationship_never_links_to_an_object_the_rule_refuses():
    g = _missing_link(['victim'], NOT_ALLOWED, MALWARE)
    assert g['fixes'] == [] and g['options'] == []
    text = ' '.join(g['lines'])
    assert 'No object in the submission can be its target. Add one' in text
    assert 'accepts an identity where' in text and 'organization' in text


def test_missing_relationship_offers_only_accepted_objects_or_any_when_unrestricted():
    assert _new_targets(_missing_link(['victim'], ALLOWED, NOT_ALLOWED, MALWARE)) == [ALLOWED['id']]
    assert _new_targets(_missing_link(None, NOT_ALLOWED, MALWARE)) == [NOT_ALLOWED['id'], MALWARE['id']]


def test_an_existing_relationship_to_a_refused_object_is_not_offered_for_change():
    def related_to(target):
        return _stix('relationship', 5, relationship_type='related-to', source_ref=CAMPAIGN['id'], target_ref=target['id'])
    assert _missing_link(['victim'], ALLOWED, NOT_ALLOWED, related_to(NOT_ALLOWED))['options'] == []
    options = _missing_link(['victim'], ALLOWED, NOT_ALLOWED, related_to(ALLOWED))['options']
    assert [o['id'] for o in options] == [related_to(ALLOWED)['id']]
