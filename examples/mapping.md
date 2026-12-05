The following map the expected test results for the original profiles against STIX inputs.
These are checked by validator/test_validator.py. Feature-by-feature cases live in examples/cases
and are listed in examples/README.md.

basic_incident_schema.json:
    incident_ransom_no_report.json: reject (missing report)
    incident_ransom_report.json: accepted (its report lists every other object)
    incident_ransom_report.json with objects left out of the report: reject (missing_embedded)
    observed_data_report: reject (missing incident, identity and impact)

sighting.json:
    observed_data_report: accepted
