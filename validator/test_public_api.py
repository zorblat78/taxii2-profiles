"""Tests for the public helpers tools can build on (matches, match_rules, property_rule_holds,
relationship_matches_rule, types_for_rule_ids), the candidate ids added to error details, and the
optional template name and description."""

import json
from pathlib import Path

import pytest
from jsonschema import ValidationError

from validator.QuestionTypes import is_list_property, permitted_question_types
from validator.STIXTemplateValidator import STIXTemplateValidator

ROOT_DIR = Path(__file__).resolve().parent.parent
SCHEMA_PATH = ROOT_DIR / 'schema.json'
CASES_DIR = ROOT_DIR / 'examples' / 'cases'
PROFILES_DIR = ROOT_DIR / 'examples' / 'profiles'


def load_json(path):
    with open(path, 'r', encoding='utf-8') as fh:
        return json.load(fh)


def case(name, document, profile='profile.json', **options):
    options.setdefault('extension_dir', ROOT_DIR / 'extensions')
    validator = STIXTemplateValidator(load_json(SCHEMA_PATH), load_json(CASES_DIR / name / profile), **options)
    return validator, load_json(CASES_DIR / name / document)


def only(errors, error_type):
    found = [e for e in errors if e.error_type == error_type]
    assert len(found) == 1, [e.to_dict() for e in errors]
    return found[0]


def test_match_rules_first_match_wins():
    validator, doc = case('R1_first_match_wins', 'reject_two_orgs.json')
    result = validator.match_rules(doc)
    orgs = result.ids_by_rule['identity']['identity 1']
    assert len(orgs) == 2
    assert result.ids_by_rule['identity']['identity 2'] == []
    assert result.ids_by_rule_id['org'] == orgs
    assert all(result.rules_of_object[i] == ['identity 1'] for i in orgs)
    assert result.unmatched['identity'] == []


def test_match_rules_reports_unmatched_objects():
    validator, doc = case('R5_id_required', 'reject_person.json')
    result = validator.match_rules(doc)
    assert result.unmatched['identity'] == ['identity--5d92a0dc-41e6-587b-8305-159e68aea1ce']
    assert 'identity--5d92a0dc-41e6-587b-8305-159e68aea1ce' not in result.rules_of_object


def test_match_rules_relationships_and_passthrough():
    validator, doc = case('X7_passthrough_false', 'reject.json')
    result = validator.match_rules(doc)
    first, second = [validator.rule_key(r) for r in validator.relationship_rules]
    assert (first, second) == ('relationship 1', 'relationship 2')
    assert len(result.relationships_by_rule[first]) == 1
    assert result.relationships_by_rule[second] == []
    for rule_id in validator.relationship_rules[0].get('ids', []):
        assert result.ids_by_rule_id[rule_id] == result.relationships_by_rule[first]


def test_match_rules_agrees_with_validation_on_examples():
    """Every no_match error lines up with an empty or short rule in match_rules."""
    validator = STIXTemplateValidator(load_json(SCHEMA_PATH), load_json(PROFILES_DIR / 'basic_incident_schema.json'),
                                      extension_dir=ROOT_DIR / 'extensions')
    doc = load_json(ROOT_DIR / 'examples' / 'stix' / 'incident_ransom_report.json')
    assert validator.validate_stix_document(doc) == []
    result = validator.match_rules(doc)
    for obj_type, rules in validator.object_property_map.items():
        for rule in rules:
            assert len(result.ids_by_rule[obj_type][validator.rule_key(rule)]) >= rule.get('min_count', 1)


def test_property_and_relationship_helpers():
    validator, _ = case('P1_enum', 'accept.json')
    rule = {"rule_type": "enum", "values": ["availability"]}
    assert validator.property_rule_holds({"impact_category": "availability"}, 'impact_category', rule)
    assert not validator.property_rule_holds({"impact_category": "integrity"}, 'impact_category', rule)
    assert not validator.property_rule_holds({}, 'impact_category', rule)

    validator, _ = case('X12_relationship_property_rules', 'accept.json')
    rel_rule = validator.relationship_rules[0]
    rel = {"type": "relationship", "relationship_type": "impacts", "x_impact_level": "high"}
    assert validator.relationship_matches_rule(rel, rel_rule)
    assert not validator.relationship_matches_rule(dict(rel, x_impact_level="low"), rel_rule)
    assert not validator.relationship_matches_rule(dict(rel, relationship_type="related-to"), rel_rule)
    assert validator.types_for_rule_ids(rel_rule['source_ids']) == {'incident'}
    assert validator.types_for_rule_ids(None) == set()


def _two_individuals(doc):
    for o in doc['objects']:
        o['identity_class'] = 'individual'
    return doc


def test_no_match_lists_candidates():
    # objects an earlier rule claimed are not candidates: rules are ordered most specific first
    validator, doc = case('R1_first_match_wins', 'reject_two_orgs.json')
    err = only(validator.validate_stix_document(doc), 'no_match')
    assert err.rule_name == 'anyone else' and err.details['candidates'] == []

    # objects no earlier rule claimed are; matched_rule names the later rule that claims them
    validator, doc = case('R1_first_match_wins', 'reject_two_orgs.json')
    doc = _two_individuals(doc)
    err = only(validator.validate_stix_document(doc), 'no_match')
    assert err.rule_name == 'organizations'
    assert sorted(c['id'] for c in err.details['candidates']) == sorted(o['id'] for o in doc['objects'])
    assert all(c['matched_rule'] == 'anyone else' for c in err.details['candidates'])


def test_max_count_errors_list_objects():
    validator, doc = case('L3_type_max_count', 'reject_two.json')
    err = only(validator.validate_stix_document(doc), 'extra_matches')
    assert sorted(err.stix_ids) == sorted(o['id'] for o in doc['objects'] if o['type'] == 'incident')
    assert err.rule_name == ''  # the type's own limit, no rule behind it
    assert err.message == "Object type 'incident' has more instances than allowed by max_count (2 > 1)."

    validator, doc = case('R3_rule_max_count', 'reject_two.json')
    err = only(validator.validate_stix_document(doc), 'extra_matches')
    assert len(err.stix_ids) == 2 and all(i.startswith('impact--') for i in err.stix_ids)
    assert err.message == "Rule 'availability' for object type 'impact' matched more instances than allowed by max_count (2 > 1)."


def test_forbidden_type_names_the_object():
    validator, doc = case('L1_allow_additional_false', 'reject_unlisted_malware.json')
    err = only(validator.validate_stix_document(doc), 'forbidden_type')
    malware = next(o['id'] for o in doc['objects'] if o['type'] == 'malware')
    assert err.stix_ids == [malware] and err.rule_name == ''
    assert err.message == f"Object type 'malware' is forbidden by the profile; found {malware}."


def test_extra_relationships_lists_every_counted_relationship():
    for side in ('source', 'target'):
        validator, doc = case('X11_source_and_target_max', f'reject_{side}_max.json')
        err = only(validator.validate_stix_document(doc), 'extra_relationships')
        rels = [o for o in doc['objects'] if o['type'] == 'relationship' and o[f'{side}_ref'] == err.stix_ids[0]]
        assert sorted(err.additional_values) == sorted(r['id'] for r in rels)
        assert err.details == {'side': side, 'max': 1, 'found': 2}
        assert err.message == (f"STIX object '{err.stix_ids[0]}' has more relationships than allowed by {side}_max "
                               f"for rule '{err.rule_name}' (2 > 1).")


def test_covered_missing_embedded_lists_sources():
    validator, doc = case('E1_list_covered', 'reject_unreferenced_sco.json')
    err = only(validator.validate_stix_document(doc), 'missing_embedded')
    assert sorted(err.details['sources']) == sorted(o['id'] for o in doc['objects'] if o['type'] == 'observed-data')


def test_template_name_and_description():
    validator, _ = case('T10_name_and_description', 'accept.json')
    assert validator.name == 'Minimal incident'
    assert validator.description.startswith('Accepts any submission')
    validator, _ = case('T9_valid_template', 'accept.json')
    assert validator.name is None and validator.description is None
    for path in PROFILES_DIR.glob('*.json'):
        template = load_json(path)
        assert template.get('name') and template.get('description'), path.name



def test_validation_records_matches():
    """validate_stix_document keeps the matches it worked out, and they are what match_rules
    reports for the same document (cases without resolve_external, so the object sets agree)."""
    checked = 0
    for case_dir in sorted(p for p in CASES_DIR.iterdir() if (p / 'profile.json').exists()):
        profile = load_json(case_dir / 'profile.json')
        if profile.get('resolve_external'):
            continue
        for doc_path in sorted(case_dir.glob('*.json')):
            if doc_path.name.startswith('profile') or doc_path.name == 'expected.json':
                continue
            try:
                validator = STIXTemplateValidator(load_json(SCHEMA_PATH), profile, extension_dir=ROOT_DIR / 'extensions')
            except Exception:
                continue
            doc = load_json(doc_path)
            errors = validator.validate_stix_document(doc)
            if validator.matches is None:
                assert errors and all(e.error_type in ('invalid_stix', 'object_limit_exceeded', 'forbidden_type', 'extra_matches',
                                                       'missing_type', 'unresolved_reference') for e in errors), \
                    f"{case_dir.name}/{doc_path.name}"
                continue
            assert validator.matches == validator.match_rules(doc), f"{case_dir.name}/{doc_path.name}"
            checked += 1
    assert checked > 50


def test_matches_reset_on_early_stop():
    validator, doc = case('T9_minimal_schema', 'accept.json') if (CASES_DIR / 'T9_minimal_schema').exists() \
        else case('P1_enum', 'accept.json')
    assert validator.validate_stix_document(doc) == []
    assert validator.matches is not None
    validator.validate_stix_document([{'type': 'indicator', 'id': 'not-an-id'}])
    assert validator.matches is None



def test_match_rules_leaves_the_validation_matches_alone():
    validator, doc = case('P1_enum', 'accept.json')
    assert validator.validate_stix_document(doc) == []
    kept = validator.matches
    assert kept.rules_of_object
    assert validator.match_rules([]) != kept
    assert validator.matches is kept
    validator.validate_stix_document(doc)
    assert validator.matches is not kept and validator.matches == kept


def test_passthrough_relationship_lists_every_rule_it_matched():
    """With allow_passthrough a relationship goes on to later rules, so it can match several."""
    profile = load_json(CASES_DIR / 'X7_passthrough_false' / 'profile.json')
    profile['relationship_rules'][0]['allow_passthrough'] = True
    validator = STIXTemplateValidator(load_json(SCHEMA_PATH), profile, extension_dir=ROOT_DIR / 'extensions')
    result = validator.match_rules(load_json(CASES_DIR / 'X7_passthrough_false' / 'reject.json'))
    [rel_id] = result.relationships_by_rule['relationship 1']
    assert result.relationships_by_rule['relationship 2'] == [rel_id]
    assert result.rules_of_object[rel_id] == ['relationship 1', 'relationship 2']


def test_rules_sharing_a_name_keep_their_own_matches():
    profile = load_json(CASES_DIR / 'R1_first_match_wins' / 'profile.json')
    for rule in profile['object_limits']['identity']['id_map']:
        rule['name'] = 'same name'
    validator = STIXTemplateValidator(load_json(SCHEMA_PATH), profile, extension_dir=ROOT_DIR / 'extensions')
    doc = load_json(CASES_DIR / 'R1_first_match_wins' / 'reject_two_orgs.json')
    err = only(validator.validate_stix_document(doc), 'no_match')
    by_rule = validator.matches.ids_by_rule['identity']
    assert [len(by_rule[k]) for k in ('identity 1', 'identity 2')] == [2, 0]
    # the error shows the name and carries the key of the rule that is really short
    assert (err.rule_name, err.rule_key) == ('same name', 'identity 2')
    assert err.to_dict()['rule_key'] == 'identity 2' and 'identity 2' not in err.message
    assert validator.rule_by_key[err.rule_key] is profile['object_limits']['identity']['id_map'][1]


def test_no_match_candidates_explain_failures():
    validator, doc = case('R1_first_match_wins', 'reject_two_orgs.json')
    doc = _two_individuals(doc)
    err = only(validator.validate_stix_document(doc), 'no_match')
    assert err.details['candidates']
    rule = next(r for r in validator.object_property_map['identity'] if r['name'] == err.rule_name)
    by_id = {o['id']: o for o in doc.get('objects', doc) if isinstance(o, dict)}
    rule_of = validator.matches.rules_of_object
    for c in err.details['candidates']:
        assert set(c) == {'id', 'matched_rule', 'missing_extensions', 'failed_properties'}
        owner = rule_of.get(c['id'])
        assert c['matched_rule'] == (validator.rule_by_key[owner[0]]['name'] if owner else None)
        obj = by_id[c['id']]
        for key, prule in rule.get('property_rules', {}).items():
            assert (key in c['failed_properties']) != validator.property_rule_holds(obj, key, prule)


def test_unmatched_object_lists_closest_rules():
    validator, doc = case('R5_id_required', 'reject_person.json')
    errors = validator.validate_stix_document(doc)
    err = only(errors, 'unmatched_object')
    names = [r['name'] for r in validator.object_property_map[err.obj_type]]
    closest = err.details['closest_rules']
    assert sorted(c['rule_name'] for c in closest) == sorted(names)
    assert all(validator.rule_by_key[c['rule_key']]['name'] == c['rule_name'] for c in closest)
    sizes = [len(c['failed_properties']) + len(c['missing_extensions']) for c in closest]
    assert sizes == sorted(sizes) and all(s > 0 for s in sizes)


def test_final_pass_links_errors():
    """Every error lists the ids it involves, and errors sharing an id point at each other."""
    for case_dir in sorted(p for p in CASES_DIR.iterdir() if (p / 'profile.json').exists()):
        try:
            validator = STIXTemplateValidator(load_json(SCHEMA_PATH), load_json(case_dir / 'profile.json'),
                                              extension_dir=ROOT_DIR / 'extensions',
                                              local_store_dir=case_dir / 'store' if (case_dir / 'store').exists() else None)
        except Exception:
            continue
        for doc_path in sorted(case_dir.glob('*.json')):
            if doc_path.name.startswith('profile') or doc_path.name == 'expected.json':
                continue
            errors = validator.validate_stix_document(load_json(doc_path))
            for i, e in enumerate(errors):
                assert not {'related_ids', 'related_errors'} & set(e.details) and e.to_dict()['related_errors'] == e.related_errors
                for j in e.related_errors:
                    assert j != i and i in errors[j].related_errors
                    assert set(validator._error_ids(e)) & set(validator._error_ids(errors[j]))


def test_property_rule_keys_can_be_dotted_paths():
    validator, _ = case('P1_enum', 'accept.json')
    rule = {"rule_type": "enum", "values": ["pii"]}
    key = 'extensions.confidentiality-ext.information_type'
    impact = {"impact_category": "confidentiality",
              "extensions": {"confidentiality-ext": {"information_type": "pii", "loss_type": "confirmed-loss"}}}
    assert validator.property_rule_holds(impact, key, rule)
    other = json.loads(json.dumps(impact))
    other['extensions']['confidentiality-ext']['information_type'] = 'financial'
    assert not validator.property_rule_holds(other, key, rule)
    assert not validator.property_rule_holds({"extensions": {}}, key, rule)
    assert not validator.property_rule_holds({"extensions": {"confidentiality-ext": "pii"}}, key, rule)
    # a property whose own name has a dot is matched under that name first
    assert validator.property_rule_holds({key: "pii"}, key, rule)


def test_incident_report_requires_a_pii_confidentiality_impact():
    validator = STIXTemplateValidator(load_json(SCHEMA_PATH), load_json(PROFILES_DIR / 'basic_incident_schema.json'),
                                      extension_dir=ROOT_DIR / 'extensions')
    doc = load_json(ROOT_DIR / 'examples' / 'stix' / 'incident_ransom_report.json')
    assert validator.validate_stix_document(doc) == []
    pii = next(o for o in doc['objects'] if o.get('impact_category') == 'confidentiality')
    pii['extensions']['confidentiality-ext']['information_type'] = 'financial'
    errors = [e.to_dict() for e in validator.validate_stix_document(doc)]
    assert any(e['error_type'] == 'no_match' and e['rule_name'] == 'PII confidentiality impact' for e in errors), errors


def test_a_scale_name_must_be_defined_in_scale_mappings():
    import copy
    import pytest
    from jsonschema import ValidationError
    template = load_json(PROFILES_DIR / 'basic_incident_schema.json')
    STIXTemplateValidator(load_json(SCHEMA_PATH), template)  # every scale it uses is defined

    missing = copy.deepcopy(template)
    del missing['scale_mappings']['Admiralty Credibility']
    with pytest.raises(ValidationError) as err:
        STIXTemplateValidator(load_json(SCHEMA_PATH), missing)
    assert ("question_order entry 1 (incident 'incident-1'): subquestion 'Confidence' uses scale "
            "'Admiralty Credibility', which scale_mappings does not define.") in str(err.value)

    backwards = copy.deepcopy(template)
    backwards['scale_mappings']['Admiralty Credibility'][0].update(default_value=25)
    partial = copy.deepcopy(template)
    partial['scale_mappings']['US-CERT functional impact'][0].update(max_value=5)  # "Not Specified" with a max
    incomplete = copy.deepcopy(template)
    del incomplete['scale_mappings']['US-CERT functional impact'][1]['max_value']
    for broken, text in ((backwards, "Scale 'Admiralty Credibility' entry 1 ('Improbable') must have min_value <= "
                                     "default_value <= max_value; it has 0, 25 and 19."),
                         (partial, "Scale 'US-CERT functional impact' entry 1 ('Not Specified') must have all of "
                                   "min_value, default_value and max_value null"),
                         (incomplete, "Scale 'US-CERT functional impact' entry 2 ('No Impact') is missing max_value.")):
        with pytest.raises(ValidationError) as err:
            STIXTemplateValidator(load_json(SCHEMA_PATH), broken)
        assert text in str(err.value)


# -- question types ------------------------------------------------------------------------

INCIDENT_EXT = 'extensions.extension-definition--ef765651-680c-498d-9894-99799f2fa126'


@pytest.mark.parametrize('obj_type, path, types', [
    ('identity', 'name', {'text_short', 'text_long'}),
    ('identity', 'identity_class', {'text_short'}),  # open vocabulary
    ('incident', 'created_by_ref', {'text_short'}),  # identifier
    ('incident', 'confidence', {'integer', 'scale'}),  # from the common properties
    ('location', 'latitude', {'float', 'scale'}),
    ('malware', 'is_family', {'boolean'}),
    ('report', 'published', {'timestamp'}),
    ('artifact', 'payload_bin', {'binary'}),
    ('file', 'magic_number_hex', {'hex'}),
    ('file', 'hashes', set()),  # a dictionary
    # a list permits what its elements do
    ('identity', 'roles', {'text_short', 'text_long'}),
    ('identity', 'sectors', {'text_short'}),  # a list of open vocabulary values
    ('report', 'object_refs', {'text_short'}),
    ('identity', 'external_references', set()),
    ('identity', 'external_references.external_id', {'text_short', 'text_long'}),
    # extensions: a property extension, a type an extension defines, its predefined extensions, a core one
    ('incident', INCIDENT_EXT + '.determination', {'text_short'}),
    ('incident', INCIDENT_EXT + '.criticality', {'integer', 'scale'}),
    ('event', 'start_time', {'timestamp'}),
    ('impact', 'extensions.economic-ext.min_amount', {'float', 'scale'}),
    ('file', 'extensions.pdf-ext.is_optimized', {'boolean'}),
    # no schema says
    ('identity', 'x_custom', None),
    ('x-custom-type', 'name', None),
])
def test_question_types_a_property_permits(obj_type, path, types):
    assert permitted_question_types(obj_type, path, str(ROOT_DIR / 'extensions')) == types


def _question_errors(question, obj_type='identity', extension_dir=ROOT_DIR / 'extensions'):
    """The errors for a template that asks one question, [] if it is valid."""
    template = {"object_limits": {obj_type: {"min_count": 1, "id_map": [{"name": "r", "ids": ["r"]}]}},
                "scale_mappings": {"S": [{"name": "All", "min_value": 0, "default_value": 50, "max_value": 100}]},
                "question_order": [{"id": "r", "type": obj_type,
                                    "subquestions": [{"name": "Q", "details": "d", **question}]}]}
    try:
        STIXTemplateValidator(load_json(SCHEMA_PATH), template, extension_dir=extension_dir)
    except ValidationError as err:
        return err.message.splitlines()[1:]
    return []


def test_a_question_type_must_fit_its_property():
    where = "question_order entry 1 (identity 'r'): subquestion 'Q' "
    assert _question_errors({'property_path': 'name', 'type': 'text_long'}) == []
    assert _question_errors({'property_path': 'name', 'type': 'integer'}) == [
        where + "has type 'integer', but name permits only: text_long, text_short."]
    assert _question_errors({'property_path': 'identity_class', 'type': 'text_long'}) == [
        where + "has type 'text_long', but identity_class permits only: text_short."]
    assert _question_errors({'property_path': 'external_references', 'type': 'text_short'}) == [
        where + "is for external_references, which holds an object; no question type can fill it in."]


def test_a_scale_question_needs_a_number():
    assert _question_errors({'property_path': 'confidence', 'type': 'scale', 'scale_name': 'S'}) == []
    assert "has type 'scale', but name permits only" in _question_errors(
        {'property_path': 'name', 'type': 'scale', 'scale_name': 'S'})[0]


@pytest.mark.parametrize('obj_type, path, value, fits', [
    ('identity', 'identity_class', 'organization', True),
    ('identity', 'identity_class', 5, False),
    ('identity', 'confidence', 50, True),
    ('identity', 'confidence', 50.5, False),
    ('identity', 'confidence', 'high', False),
    ('location', 'latitude', 50, True),
    ('malware', 'is_family', 'true', False),
    ('malware', 'is_family', True, True),
    ('malware', 'is_family', False, True),
    ('malware', 'is_family', 1, False),
    ('identity', 'confidence', True, False),
    ('identity', 'name', True, False),
    ('identity', 'external_references', 'x', False),
    ('identity', 'x_custom', 5, True),
])
def test_a_fixed_question_needs_a_value_the_property_can_hold(obj_type, path, value, fits):
    errors = _question_errors({'property_path': path, 'type': 'fixed', 'default_value': value}, obj_type)
    assert (errors == []) == fits, errors


def test_extension_questions_are_not_checked_without_the_extension_schema():
    question = {'property_path': INCIDENT_EXT + '.determination', 'type': 'integer'}
    assert len(_question_errors(question, 'incident')) == 1
    assert _question_errors(question, 'incident', extension_dir=None) == []


def test_every_question_must_have_a_type():
    assert any("'type' is a required property" in e for e in _question_errors({'property_path': 'name'}))
    assert _question_errors({'property_path': 'name', 'type': None}) != []


@pytest.mark.parametrize('obj_type, path, is_list', [
    ('identity', 'sectors', True),
    ('report', 'object_refs', True),
    ('incident', INCIDENT_EXT + '.incident_types', True),
    ('event', 'event_types', True),
    ('identity', 'name', False),
    ('incident', INCIDENT_EXT + '.determination', False),
    ('identity', 'external_references.external_id', False),  # one value inside each element
])
def test_is_list_must_agree_with_the_property(obj_type, path, is_list):
    assert is_list_property(obj_type, path, str(ROOT_DIR / 'extensions')) == is_list
    question = {'property_path': path, 'type': 'text_short'}
    assert (_question_errors({**question, 'is_list': True}, obj_type) == []) == is_list
    # left out means false, so a list has to say it is one
    assert (_question_errors({**question, 'is_list': False}, obj_type) == []) == (not is_list)
    assert (_question_errors(question, obj_type) == []) == (not is_list)


def test_is_list_errors_say_what_to_change():
    where = "question_order entry 1 (identity 'r'): subquestion 'Q' "
    assert _question_errors({'property_path': 'sectors', 'type': 'text_short'}) == [
        where + "is for sectors, which holds a list; it needs is_list set to true."]
    assert _question_errors({'property_path': 'name', 'type': 'text_short', 'is_list': True}) == [
        where + "has is_list set to true, but name holds a single value."]


def test_a_fixed_list_question_gives_one_element():
    question = {'property_path': 'sectors', 'type': 'fixed', 'is_list': True}
    assert _question_errors({**question, 'default_value': 'defense'}) == []
    assert _question_errors({**question, 'default_value': 5}) != []


def test_is_list_is_not_checked_for_a_property_no_schema_declares():
    for is_list in (True, False):
        assert _question_errors({'property_path': 'x_custom', 'type': 'text_short', 'is_list': is_list}) == []


# -- embedded references infer their shape -------------------------------------------------

def test_embedded_rule_without_rule_type_is_a_valid_template():
    profile = load_json(CASES_DIR / 'E1_list_covered' / 'profile.json')
    assert all('rule_type' not in r for r in profile['embedded_references'])
    STIXTemplateValidator(load_json(SCHEMA_PATH), profile, extension_dir=ROOT_DIR / 'extensions')


def test_embedded_rule_with_rule_type_is_rejected_by_the_schema():
    profile = load_json(CASES_DIR / 'E1_list_covered' / 'profile.json')
    profile['embedded_references'][0]['rule_type'] = 'list'
    try:
        STIXTemplateValidator(load_json(SCHEMA_PATH), profile, extension_dir=ROOT_DIR / 'extensions')
    except Exception as exc:  # the template fails schema validation
        assert 'rule_type' in str(exc)
    else:
        raise AssertionError('rule_type should no longer be allowed on embedded_references')


def _embedded_errors(name, document, path, value):
    validator, doc = case(name, document, stix_validation=False)
    for obj in doc['objects']:
        if path in obj:
            obj[path] = value(obj[path])
    return validator.validate_stix_document(doc)


def test_single_reference_value_is_read_as_one_reference():
    # sighting_of_ref holds a string: the target is matched without any stated rule type
    validator, doc = case('E6_single_forbidden', 'accept.json')
    assert validator.validate_stix_document(doc) == []
    errors = _embedded_errors('E6_single_forbidden', 'reject_wrong_target.json', 'sighting_of_ref', lambda v: v)
    assert only(errors, 'forbidden_embedded').additional_values == ['identity--4f8f0058-c9b5-507b-b2ac-b77403feac98']


def test_list_value_is_read_as_a_list_of_references():
    validator, doc = case('E2_list_full', 'accept.json')
    assert validator.validate_stix_document(doc) == []


def test_either_shape_is_accepted_without_a_type_mismatch_error():
    # The shape is inferred from the value, so a list on a *_ref path (or a string on a
    # *_refs path) is matched by its ids rather than reported as the wrong type.
    errors = _embedded_errors('E6_single_forbidden', 'accept.json', 'sighting_of_ref', lambda v: [v])
    assert [e for e in errors if e.error_type in ('forbidden_embedded', 'missing_embedded')] == []
    errors = _embedded_errors('E1_list_covered', 'accept.json', 'object_refs', lambda v: v[0])
    assert [e for e in errors if e.error_type in ('forbidden_embedded', 'missing_embedded')] == []


def test_a_value_that_cannot_hold_references_is_reported():
    for bad in ({'id': 'x'}, 7, ['ok--ref', 7]):
        errors = _embedded_errors('E6_single_forbidden', 'accept.json', 'sighting_of_ref', lambda v, b=bad: b)
        e = only(errors, 'forbidden_embedded')
        assert e.details == {} and e.additional_values == [] and 'must be a string or list of strings' in e.message


# -- embedded references with several property_paths ---------------------------------------

def _malware_case(document, **changes):
    profile = load_json(CASES_DIR / 'E12_multiple_property_paths' / 'profile.json')
    profile['embedded_references'][0].update(changes)
    validator = STIXTemplateValidator(load_json(SCHEMA_PATH), profile, extension_dir=ROOT_DIR / 'extensions')
    return validator, load_json(CASES_DIR / 'E12_multiple_property_paths' / document)


def test_property_paths_must_be_a_non_empty_list():
    for bad in ([], 'sample_ref'):
        try:
            _malware_case('accept_recursive.json', property_paths=bad)
        except Exception:
            continue
        raise AssertionError(f'property_paths {bad!r} should be rejected by the schema')


def test_disallowed_values_name_the_path_that_holds_them():
    # the C2 domain is in analysis_sco_refs but is not a file target
    validator, doc = _malware_case('accept_recursive.json', allow_additional=False)
    e = only(validator.validate_stix_document(doc), 'forbidden_embedded')
    assert e.paths == ['analysis_sco_refs']
    assert e.additional_values == [o['id'] for o in doc['objects'] if o['type'] == 'domain-name']


def test_full_coverage_counts_references_at_every_path():
    # one analysis: dropper.exe as its sample and payload.dll as its result covers both files
    validator, doc = _malware_case('accept_single_analysis.json', coverage='full')
    assert validator.validate_stix_document(doc) == []
    # with only one of the paths, the other file is missing
    validator, doc = _malware_case('accept_single_analysis.json', coverage='full', property_paths=['sample_ref'])
    e = only(validator.validate_stix_document(doc), 'missing_embedded')
    assert e.paths == ['sample_ref'] and e.details == {}
    assert e.missing_references == [o['id'] for o in doc['objects'] if o.get('name') == 'payload.dll']


def test_an_object_is_missing_the_reference_only_when_every_path_is_empty():
    validator, doc = _malware_case('accept_single_analysis.json', optional=False)
    assert validator.validate_stix_document(doc) == []
    analysis = next(o for o in doc['objects'] if o['type'] == 'malware-analysis')
    del analysis['sample_ref']
    del analysis['analysis_sco_refs']
    analysis['result'] = 'malicious'
    errors = [e for e in validator.validate_stix_document(doc) if e.stix_ids == [analysis['id']]]
    e = only(errors, 'missing_embedded')
    assert e.paths == ['sample_ref', 'analysis_sco_refs']
    assert "none of the embedded fields" in e.message
