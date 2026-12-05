"""
Test script for the validator test harness and profile-driven STIX validation.
"""

import json
import subprocess
import sys
from pathlib import Path

from validator.STIXTemplateValidator import STIXTemplateValidator
from validator.ProfileValidationError import ProfileValidationError

ROOT_DIR = Path(__file__).resolve().parent.parent

SCHEMA_PATH = ROOT_DIR / 'schema.json'
PROFILES_DIR = ROOT_DIR / 'examples' / 'profiles'
STIX_DIR = ROOT_DIR / 'examples' / 'stix'


def load_json(path: Path):
    with open(path, 'r', encoding='utf-8') as fh:
        return json.load(fh)


def validate_stix_document(validator: STIXTemplateValidator, document_path: Path) -> tuple[bool, list]:
    stix_document = load_json(document_path)
    errors = validator.validate_stix_document(stix_document)
    return (len(errors) == 0, errors)


def _get_validator(profile_name: str):
    """Initialize validator with specified profile."""
    schema = load_json(SCHEMA_PATH)
    profile_path = PROFILES_DIR / profile_name
    profile_data = load_json(profile_path)
    return STIXTemplateValidator(schema, profile_data)


# Tests for basic_incident_schema.json

def test_basic_incident_schema_incident_ransom_no_report():
    """Test basic_incident_schema against incident_ransom_no_report.json - should be rejected."""
    validator = _get_validator('basic_incident_schema.json')
    document_path = STIX_DIR / 'incident_ransom_no_report.json'
    
    actual_valid, actual_errors = validate_stix_document(validator, document_path)
    
    assert actual_valid is False, (
        f'Expected incident_ransom_no_report.json to be rejected by basic_incident_schema.json '
        f'but it was accepted. Errors: {actual_errors}'
    )
    errors_dicts = [e.to_dict() for e in actual_errors]
    assert any(d['error_type'] == 'missing_type' and d['obj_type'] == 'report' for d in errors_dicts), errors_dicts


def test_basic_incident_schema_incident_ransom_report():
    """Test basic_incident_schema against incident_ransom_report.json - should be accepted."""
    validator = _get_validator('basic_incident_schema.json')
    document_path = STIX_DIR / 'incident_ransom_report.json'
    
    actual_valid, actual_errors = validate_stix_document(validator, document_path)
    
    assert ProfileValidationError.to_string_list(actual_errors) == [], (
        f'Expected incident_ransom_report.json to be accepted by basic_incident_schema.json '
        f'but got rejected. Errors: {actual_errors}'
    )


def test_basic_incident_schema_report_must_list_every_object():
    """The report's object_refs must list every other object, relationships included."""
    validator = _get_validator('basic_incident_schema.json')
    doc = load_json(STIX_DIR / 'incident_ransom_report.json')
    report = next(o for o in doc['objects'] if o['type'] == 'report')
    left_out = [r for r in report['object_refs'] if r.startswith(('relationship--', 'task--'))][:2]
    report['object_refs'] = [r for r in report['object_refs'] if r not in left_out]

    errors = validator.validate_stix_document(doc)

    assert [(e.error_type, e.rule_name, e.stix_id) for e in errors] == [
        ('missing_embedded', 'report lists every object', report['id'])]
    assert sorted(errors[0].missing_values) == sorted(left_out)


def test_basic_incident_schema_observed_data_report():
    """Test basic_incident_schema against observed_data_report.json - should be rejected."""
    validator = _get_validator('basic_incident_schema.json')
    document_path = STIX_DIR / 'observed_data_report.json'
    
    actual_valid, actual_errors = validate_stix_document(validator, document_path)
    
    assert actual_valid is False, (
        f'Expected observed_data_report.json to be rejected by basic_incident_schema.json '
        f'but it was accepted.'
    )
    errors_dicts = [e.to_dict() for e in actual_errors]
    assert any(d['error_type'] == 'missing_type' and d['obj_type'] == 'incident' for d in errors_dicts), errors_dicts
    assert any(d['error_type'] == 'missing_type' and d['obj_type'] == 'identity' for d in errors_dicts), errors_dicts
    assert any(d['error_type'] == 'missing_type' and d['obj_type'] == 'impact' for d in errors_dicts), errors_dicts


# Tests for basic_incident_schema_no_report.json

def test_basic_incident_schema_no_report_incident_ransom_no_report():
    """Test basic_incident_schema_no_report against incident_ransom_no_report.json - should be accepted."""
    validator = _get_validator('basic_incident_schema_no_report.json')
    document_path = STIX_DIR / 'incident_ransom_no_report.json'
    
    actual_valid, actual_errors = validate_stix_document(validator, document_path)
    
    assert actual_valid is True, (
        f'Expected incident_ransom_no_report.json to be accepted by basic_incident_schema_no_report.json '
        f'but got rejected. Errors: {actual_errors}'
    )


def test_basic_incident_schema_no_report_incident_ransom_report():
    """Test basic_incident_schema_no_report against incident_ransom_report.json - should be rejected."""
    validator = _get_validator('basic_incident_schema_no_report.json')
    document_path = STIX_DIR / 'incident_ransom_report.json'
    
    actual_valid, actual_errors = validate_stix_document(validator, document_path)
    
    assert actual_valid is False, (
        f'Expected incident_ransom_report.json to be rejected by basic_incident_schema_no_report.json '
        f'but got accepted. Errors: {actual_errors}'
    )
    errors_dicts = [e.to_dict() for e in actual_errors]
    assert any(d['error_type'] == 'forbidden_type' and d['obj_type'] == 'report' for d in errors_dicts), errors_dicts


def test_basic_incident_schema_no_report_observed_data_report():
    """Test basic_incident_schema_no_report against observed_data_report.json - should be rejected."""
    validator = _get_validator('basic_incident_schema_no_report.json')
    document_path = STIX_DIR / 'observed_data_report.json'
    
    actual_valid, actual_errors = validate_stix_document(validator, document_path)
    
    assert actual_valid is False, (
        f'Expected observed_data_report.json to be rejected by basic_incident_schema_no_report.json '
        f'but it was accepted.'
    )
    errors_dicts = [e.to_dict() for e in actual_errors]
    assert any(d['error_type'] == 'forbidden_type' and d['obj_type'] == 'report' for d in errors_dicts), errors_dicts
    assert any(d['error_type'] == 'missing_type' and d['obj_type'] == 'incident' for d in errors_dicts), errors_dicts

def test_basic_incident_schema_no_report_observed_data_report_messages():
    """Test basic_incident_schema_no_report against observed_data_report.json - exact error messages."""
    validator = _get_validator('basic_incident_schema_no_report.json')
    document_path = STIX_DIR / 'observed_data_report.json'
    
    actual_valid, actual_errors = validate_stix_document(validator, document_path)
    expected_errors = [
        "Object type 'report' has more instances than allowed by max_count (1 > 0).",
        "Missing required object type 'incident' with at least 1 instance(s); found 0.",
        "Missing required object type 'identity' with at least 1 instance(s); found 0.",
        "Missing required object type 'impact' with at least 2 instance(s); found 0."
    ]
    actual_errors = ProfileValidationError.to_string_list(actual_errors)
    
    assert(actual_errors == expected_errors), ("Errors did not match expected for test sighting vs report")

def test_sightings_vs_sighting():
    """Test sighting schema against observed_data_report.json - should be accepted."""
    validator = _get_validator('sighting.json')
    document_path = STIX_DIR / 'observed_data_report.json'
    
    actual_valid, actual_errors = validate_stix_document(validator, document_path)
    expected_errors = set([])
    actual_errors = set(ProfileValidationError.to_string_list(actual_errors))
    
    assert(actual_errors == expected_errors), (
        f'Expected errors did not match actual when testing the sighting profile against observed_data_report. '
        f"Unexpected Errors: {actual_errors - expected_errors}, Missing Errors: {expected_errors - actual_errors}"
    )

# CLI tests

CLI_PATH = ROOT_DIR / 'validator' / 'helpers' / 'validate.py'


def _run_cli(*args):
    return subprocess.run([sys.executable, str(CLI_PATH), *args], capture_output=True, text=True,
                          encoding='utf-8', cwd=ROOT_DIR, env={**__import__('os').environ, 'PYTHONIOENCODING': 'utf-8'})


def test_cli_valid_template_and_document():
    result = _run_cli('-s', 'schema.json', '-t', 'examples/profiles/basic_incident_schema.json',
                      '-d', 'examples/stix/incident_ransom_report.json')
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'Template is VALID' in result.stdout
    assert 'STIX document is VALID' in result.stdout


def test_cli_invalid_template():
    result = _run_cli('-s', 'schema.json', '-t', 'examples/cases/T6_type_min_below_rule_mins/profile.json')
    assert result.returncode == 1
    assert 'Template is INVALID' in result.stdout
    assert 'sum of the min_counts' in result.stdout


def test_cli_rejected_document_verbose():
    result = _run_cli('-s', 'schema.json', '-t', 'examples/profiles/basic_incident_schema.json',
                      '-d', 'examples/stix/observed_data_report.json', '-v')
    assert result.returncode == 1
    assert 'STIX document is INVALID' in result.stdout
    assert '"error_type": "missing_type"' in result.stdout


def test_cli_json_output():
    result = _run_cli('-s', 'schema.json', '-t', 'examples/profiles/sighting.json',
                      '-d', 'examples/stix/observed_data_report.json', '--json')
    assert result.returncode == 0, result.stdout + result.stderr
    data = json.loads(result.stdout)
    assert data['template_valid'] is True and data['document_valid'] is True


def test_cli_max_objects_rejects_large_document():
    result = _run_cli('-s', 'schema.json', '-t', 'examples/profiles/sighting.json',
                      '-d', 'examples/stix/observed_data_report.json', '--max-objects', '5')
    assert result.returncode == 1
    assert 'max_objects' in result.stdout


def test_cli_limits_accept_valid_values():
    result = _run_cli('-s', 'schema.json', '-t', 'examples/profiles/sighting.json',
                      '-d', 'examples/stix/observed_data_report.json', '--max-objects', '100', '--max-depth', '0')
    assert result.returncode == 0, result.stdout + result.stderr


def test_cli_rejects_bad_limit_values():
    for args in (('--max-objects', '0'), ('--max-objects', 'abc'), ('--max-depth', '-1')):
        result = _run_cli('-s', 'schema.json', '-t', 'examples/profiles/sighting.json', *args)
        assert result.returncode == 2, (args, result.stderr)


def test_cli_store_dir_resolves_from_cache_folder():
    case = 'examples/cases/U_resolve_external_matrix'
    base = ('-s', 'schema.json', '-t', f'{case}/profile_resolve-true_behavior-unset.json', '-d', f'{case}/resolvable_within_limit.json')
    without = _run_cli(*base)
    assert without.returncode == 1, without.stdout + without.stderr
    with_cache = _run_cli(*base, '--store-dir', f'{case}/cache')
    assert with_cache.returncode == 0, with_cache.stdout + with_cache.stderr


def test_cli_store_dir_must_exist():
    result = _run_cli('-s', 'schema.json', '-t', 'examples/profiles/sighting.json', '--store-dir', 'no/such/folder')
    assert result.returncode == 2
    assert 'folder not found' in result.stderr


def test_cli_extensions_catch_bad_extension_value():
    case = 'examples/cases/S1_stix_spec_validation'
    base = ('-s', 'schema.json', '-t', f'{case}/profile.json', '-d', f'{case}/bad_extension_value.json')
    assert _run_cli(*base).returncode == 0  # without the extension schemas the bad value is not seen
    result = _run_cli(*base, '--extensions', 'extensions')
    assert result.returncode == 1
    assert 'is not valid STIX 2.1' in result.stdout and 'determination' in result.stdout
    assert _run_cli(*base, '--extensions', 'extensions', '--no-stix-validation').returncode == 0


def test_cli_original_examples_pass_with_extensions():
    result = _run_cli('-s', 'schema.json', '-t', 'examples/profiles/basic_incident_schema.json',
                      '-d', 'examples/stix/incident_ransom_report.json', '--extensions', 'extensions')
    assert result.returncode == 0, result.stdout + result.stderr


def test_cli_extensions_must_exist():
    result = _run_cli('-s', 'schema.json', '-t', 'examples/profiles/sighting.json', '--extensions', 'no/such/folder')
    assert result.returncode == 2
