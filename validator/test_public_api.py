"""Tests for the public helpers tools can build on (last_matches, match_rules, property_rule_holds,
relationship_matches_rule, types_for_rule_ids), the candidate ids added to error details, and the
optional template name and description."""

import json
from pathlib import Path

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
    orgs = result['ids_by_rule_name']['identity']['organizations']
    assert len(orgs) == 2
    assert result['ids_by_rule_name']['identity']['anyone else'] == []
    assert result['ids_by_rule_id']['org'] == orgs
    assert all(result['rule_of_object'][i] == 'organizations' for i in orgs)
    assert result['unmatched']['identity'] == []


def test_match_rules_reports_unmatched_objects():
    validator, doc = case('R5_id_required', 'reject_person.json')
    result = validator.match_rules(doc)
    assert result['unmatched']['identity'] == ['identity--5d92a0dc-41e6-587b-8305-159e68aea1ce']
    assert 'identity--5d92a0dc-41e6-587b-8305-159e68aea1ce' not in result['rule_of_object']


def test_match_rules_relationships_and_passthrough():
    validator, doc = case('X7_passthrough_false', 'reject.json')
    result = validator.match_rules(doc)
    first, second = [r['name'] for r in validator.relationship_rules]
    assert len(result['relationships_by_rule'][first]) == 1
    assert result['relationships_by_rule'][second] == []
    for rule_id in validator.relationship_rules[0].get('ids', []):
        assert result['ids_by_rule_id'][rule_id] == result['relationships_by_rule'][first]


def test_match_rules_agrees_with_validation_on_examples():
    """Every no_match error lines up with an empty or short rule in match_rules."""
    validator = STIXTemplateValidator(load_json(SCHEMA_PATH), load_json(PROFILES_DIR / 'basic_incident_schema.json'),
                                      extension_dir=ROOT_DIR / 'extensions')
    doc = load_json(ROOT_DIR / 'examples' / 'stix' / 'incident_ransom_report.json')
    assert validator.validate_stix_document(doc) == []
    result = validator.match_rules(doc)
    for obj_type, rules in validator.object_property_map.items():
        for rule in rules:
            assert len(result['ids_by_rule_name'][obj_type][rule['name']]) >= rule.get('min_count', 1)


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
    err = only(validator.validate_stix_document(doc), 'forbidden_type')
    assert sorted(err.details['objects']) == sorted(o['id'] for o in doc['objects'] if o['type'] == 'incident')

    validator, doc = case('R3_rule_max_count', 'reject_two.json')
    err = only(validator.validate_stix_document(doc), 'forbidden_type')
    assert len(err.details['matched']) == 2 and all(i.startswith('impact--') for i in err.details['matched'])


def test_source_max_lists_relationships():
    validator, doc = case('X11_source_and_target_max', 'reject_source_max.json')
    err = only(validator.validate_stix_document(doc), 'forbidden_relationship')
    rels = [o for o in doc['objects'] if o['type'] == 'relationship' and o['source_ref'] == err.stix_id]
    assert sorted(err.details['relationships']) == sorted(r['id'] for r in rels)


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
            if validator.last_matches is None:
                assert errors and all(e.error_type in ('invalid_stix', 'object_limit_exceeded', 'forbidden_type',
                                                       'missing_type', 'unresolved_reference') for e in errors), \
                    f"{case_dir.name}/{doc_path.name}"
                continue
            assert validator.last_matches == validator.match_rules(doc), f"{case_dir.name}/{doc_path.name}"
            checked += 1
    assert checked > 50


def test_last_matches_reset_on_early_stop():
    validator, doc = case('T9_minimal_schema', 'accept.json') if (CASES_DIR / 'T9_minimal_schema').exists() \
        else case('P1_enum', 'accept.json')
    assert validator.validate_stix_document(doc) == []
    assert validator.last_matches is not None
    validator.validate_stix_document([{'type': 'indicator', 'id': 'not-an-id'}])
    assert validator.last_matches is None



def test_no_match_candidates_explain_failures():
    validator, doc = case('R1_first_match_wins', 'reject_two_orgs.json')
    doc = _two_individuals(doc)
    err = only(validator.validate_stix_document(doc), 'no_match')
    assert err.details['candidates']
    rule = next(r for r in validator.object_property_map['identity'] if r['name'] == err.rule_name)
    by_id = {o['id']: o for o in doc.get('objects', doc) if isinstance(o, dict)}
    rule_of = validator.last_matches['rule_of_object']
    for c in err.details['candidates']:
        assert set(c) == {'id', 'matched_rule', 'missing_extensions', 'failed_properties'}
        assert c['matched_rule'] == rule_of.get(c['id'])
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
                assert 'related_ids' in e.details and 'related_errors' in e.details
                if e.stix_id:
                    assert e.details['related_ids'][0] == e.stix_id
                for j in e.details['related_errors']:
                    assert j != i and i in errors[j].details['related_errors']
                    assert set(e.details['related_ids']) & set(errors[j].details['related_ids'])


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
