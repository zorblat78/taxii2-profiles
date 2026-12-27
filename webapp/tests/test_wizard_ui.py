"""The guided builder in a real browser: build a submission from scratch, then answer the
remaining questions for an uploaded one. Skipped when Playwright or a browser is not installed."""

import json
import re
import shutil
import threading

import pytest

from webapp import service
from webapp.app import create_app

sync_api = pytest.importorskip('playwright.sync_api')
PROFILES = service.REPO_ROOT / 'examples' / 'profiles'
STIX = service.REPO_ROOT / 'examples' / 'stix'


@pytest.fixture(scope='module')
def base_url(tmp_path_factory):
    from werkzeug.serving import make_server
    folder = tmp_path_factory.mktemp('profiles')
    for p in PROFILES.glob('*.json'):
        shutil.copy(p, folder / p.name)
    # the incident profile with at most two impacts in all
    limited = json.loads((PROFILES / 'basic_incident_schema.json').read_text(encoding='utf-8'))
    limited['name'] = 'Limited impacts'
    limited['object_limits']['impact']['max_count'] = 2
    (folder / 'limited.json').write_text(json.dumps(limited), encoding='utf-8')
    server = make_server('127.0.0.1', 0, create_app(folder), threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f'http://127.0.0.1:{server.server_port}'
    server.shutdown()


@pytest.fixture(scope='module')
def browser():
    with sync_api.sync_playwright() as p:
        launched = None
        for kwargs in ({}, {'channel': 'chrome'}):
            try:
                launched = p.chromium.launch(**kwargs)
                break
            except Exception:  # noqa: BLE001 - no usable browser here
                continue
        if launched is None:
            pytest.skip('no browser for Playwright')
        yield launched
        launched.close()


@pytest.fixture
def page(browser, base_url):
    page = browser.new_page(viewport={'width': 1400, 'height': 1000}, timezone_id='America/New_York')
    errors = []
    page.on('pageerror', lambda e: errors.append(str(e)))
    page.goto(base_url)
    page.wait_for_function("document.querySelectorAll('#profile option').length > 1")
    yield page
    assert errors == []
    page.close()


def fill(page, path, value):
    page.fill(f'#wizard-step .field[data-path$="{path}"] input', value)


def test_build_from_scratch(page):
    page.select_option('#profile', 'basic_incident_schema')
    page.click('#build-new')
    page.wait_for_selector('#wizard:not([hidden]) fieldset.instance')

    page.click('#wizard-next')  # nothing filled in yet
    assert page.inner_text('#wizard-error') == 'Fill in the highlighted fields first.'
    assert page.locator('#wizard-step .field.missing').count() == 3

    builds = []
    page.on('request', lambda r: builds.append(r.url) if r.url.endswith('/api/build/generate') else None)
    fill(page, 'name', 'Ransomware at HQ')
    page.select_option('#wizard-step .field[data-path$="determination"] select', 'confirmed')
    # an open vocabulary offers its values in a dropdown, but any value can be typed
    options = page.locator('#wizard-step .field[data-path$="investigation_status"] datalist option')
    assert [o.get_attribute('value') for o in options.all()] == ['closed', 'new', 'open']
    fill(page, 'investigation_status', 'closed')
    page.wait_for_timeout(300)
    page.click('#wizard-next')
    fill(page, 'name', 'Fake Company')
    fill(page, 'external_references', '0FAKE')
    page.click('#wizard-next')
    # the PII rule fixes the type of information; questions STIX does not require are optional
    assert page.locator('#wizard-step .field[data-path$="information_type"]').count() == 0
    assert '(optional)' in page.inner_text('#wizard-step .field[data-path$="record_count"] label')
    page.select_option('#wizard-step .field[data-path$="loss_type"] select', 'suspected-loss')
    page.click('#wizard-next')
    assert 'This is optional' in page.inner_text('#wizard-step')  # other confidentiality impacts
    page.click('#wizard-next')
    page.click('text=Add more (optional)')  # the availability impact is optional
    availability = page.locator('#wizard-step .field[data-path$="availability_impact"]')
    # a number with a scale is a choice of the scale's entries, not a typed number
    assert availability.locator('input').count() == 0
    labels = availability.locator('select option').all_inner_texts()
    assert labels[:3] == ['Choose…', 'Not Specified (a value is required)', 'No Impact']
    # an answer with no value leaves the property out, which a required property cannot be
    assert availability.locator('select option', has_text='Not Specified').is_disabled()
    availability.locator('select').select_option(label='Denial of Critical Services / Loss of Control')
    assert 'critical system has been rendered unavailable' in availability.inner_text()
    page.click('#wizard-next')
    for _ in range(5):  # external, integrity, economic, physical, traceability
        assert 'This is optional' in page.inner_text('#wizard-step')
        page.click('#wizard-next')
    page.click('text=Add more (optional)')  # one event: its status (required) and name, nothing else
    page.select_option('#wizard-step .field[data-path="status"] select', 'occurred')
    fill(page, 'name', 'Files encrypted')
    # the time accuracy (fidelity) is a dropdown, day by default, and the picker asks only for that much
    start = page.locator('#wizard-step .field[data-path="start_time"]')
    fidelity = page.locator('#wizard-step .field[data-path="start_time_fidelity"] select')
    assert fidelity.input_value() == 'day'
    start.locator('input.picker[type=date]').fill('2026-12-01')
    assert start.locator('input[type=text]').input_value() == '2026-12-01T00:00:00Z'
    # to the second: picked in local time (the page runs in New York time) and stored as UTC
    fidelity.select_option('second')
    start.locator('input.picker[type=datetime-local]').fill('2026-12-01T10:30:15')
    assert start.locator('input[type=text]').input_value() == '2026-12-01T15:30:15Z'
    # a coarser accuracy trims the detail already given
    fidelity.select_option('month')
    assert start.locator('input[type=text]').input_value() == '2026-12-01T00:00:00Z'
    assert start.locator('input.picker[type=month]').input_value() == '2026-12'
    fidelity.select_option('year')
    start.locator('input.picker[type=number]').fill('2025')
    start.locator('input.picker[type=number]').dispatch_event('change')
    assert start.locator('input[type=text]').input_value() == '2025-01-01T00:00:00Z'
    fidelity.select_option('hour')
    start.locator('input.picker').fill('2026-12-01T10:30')
    assert start.locator('input[type=text]').input_value() == '2026-12-01T15:00:00Z'
    end = page.locator('#wizard-step .field[data-path="end_time"]')
    end.locator('button.now').click()
    assert re.match(r'^\d{4}-\d{2}-\d{2}T00:00:00Z$', end.locator('input[type=text]').input_value())
    assert end.locator('input.picker[type=date]').input_value() != ''
    page.click('#wizard-next')
    page.click('#wizard-next')  # no tasks
    fill(page, 'name', 'Ransomware report')
    page.click('#wizard-next')

    # nothing is built until Check submission is pressed on the review
    page.wait_for_timeout(300)
    assert builds == []
    assert 'Press Check submission' in page.inner_text('#wizard-step')
    assert 'appears here when you press Check submission' in page.inner_text('#wizard-diagram')
    with page.expect_request(lambda r: r.url.endswith('/api/build/generate')):
        page.click('#wizard-check')
    page.wait_for_selector('#wizard-step .after.pass')
    assert len(builds) == 1
    # a changed answer makes the shown result out of date until it is checked again
    page.click('#wizard-back')
    fill(page, 'name', 'Ransomware report, final')
    page.click('#wizard-next')
    assert 'changed since the last check' in page.inner_text('#wizard-step')
    assert page.locator('text=Use this submission').is_disabled()
    page.click('#wizard-check')
    page.wait_for_selector('#wizard-step .after.pass')
    assert 'changed since the last check' not in page.inner_text('#wizard-step')
    assert len(builds) == 2
    assert page.locator('#wizard-step .change').count() == 7
    page.click('text=Use this submission')
    page.wait_for_selector('#banner.pass')
    objects = json.loads(page.input_value('#document'))['objects']
    assert len(objects) == 7
    event = next(o for o in objects if o['type'] == 'event')
    # unanswered optional questions leave the property out, never null
    assert event['name'] == 'Files encrypted' and 'description' not in event and 'goal' not in event
    assert (event['start_time'], event['start_time_fidelity']) == ('2026-12-01T15:00:00Z', 'hour')
    assert event['end_time'].endswith('T00:00:00Z') and event['end_time_fidelity'] == 'day'
    assert None not in [v for o in objects for v in o.values()]
    available = next(o for o in objects if o.get('impact_category') == 'availability')
    assert available['extensions']['availability-ext']['availability_impact'] == 90


def test_answer_remaining_questions_for_an_upload(page):
    document = json.loads((STIX / 'incident_ransom_report.json').read_text(encoding='utf-8'))
    identity = next(o for o in document['objects'] if o['type'] == 'identity')
    del identity['external_references']
    page.select_option('#profile', 'basic_incident_schema')
    page.fill('#document', json.dumps(document))
    page.click('#check')
    page.wait_for_selector('#build-remaining')
    page.click('#build-remaining')
    page.wait_for_selector('#wizard:not([hidden]) #wizard-step select')
    assert 'meant to match' in page.inner_text('#wizard-step h3')

    page.select_option('#wizard-step select', label='Impacted Organizations')
    page.wait_for_selector('#wizard-step .field[data-path="external_references"]')
    # the rule's other questions show what the object already has
    assert page.input_value('#wizard-step .field[data-path="name"] input') == identity['name']
    fill(page, 'external_references', '0FAKE')
    page.click('#wizard-next')
    page.click('#wizard-progress li:last-child')
    page.click('#wizard-check')
    page.wait_for_selector('#wizard-step .after.pass')
    assert page.locator('#wizard-step .change.modified').count() == 1
    page.click('text=Use this submission')
    page.wait_for_selector('#banner.pass')


def test_object_type_limits_are_enforced(page):
    page.select_option('#profile', 'limited')
    page.click('#build-new')
    page.wait_for_selector('#wizard:not([hidden]) fieldset.instance')
    page.click('#wizard-progress li:nth-child(3)')  # the PII impact (steps 1 and 2 are empty)
    assert page.locator('#wizard-step h3').inner_text() == 'Incident'  # cannot skip unanswered steps
    fill(page, 'name', 'Incident')
    page.select_option('#wizard-step .field[data-path$="determination"] select', 'confirmed')
    fill(page, 'investigation_status', 'open')
    page.click('#wizard-next')
    fill(page, 'name', 'Org')
    fill(page, 'external_references', '0FAKE')
    page.click('#wizard-next')
    page.select_option('#wizard-step .field[data-path$="loss_type"] select', 'suspected-loss')
    page.click('#wizard-next')
    page.click('text=Add more (optional)')  # a second impact: the type's max_count of 2 is reached
    fill(page, 'information_type', 'financial')
    page.select_option('#wizard-step .field[data-path$="loss_type"] select', 'confirmed-loss')
    assert page.locator('#wizard-step button', has_text='Add another').count() == 0
    assert 'at most 2 impact objects' in page.inner_text('#wizard-step')
    page.click('#wizard-next')
    # later impact steps have no room left
    assert page.locator('#wizard-step button', has_text='Add more').count() == 0
    assert 'allows no more impact objects' in page.inner_text('#wizard-step')


def test_an_uploaded_object_can_be_opened_and_changed(page):
    document = (STIX / 'incident_ransom_no_report.json').read_text(encoding='utf-8')
    page.select_option('#profile', 'basic_incident_schema')
    page.fill('#document', document)
    page.click('#check')
    page.wait_for_selector('#build-remaining')
    page.click('#build-remaining')
    page.wait_for_selector('#wizard:not([hidden]) details.existing-object')
    details = page.locator('#wizard-step details.existing-object').first
    assert not details.locator('.field').first.is_visible()  # folded away until opened
    details.locator('> summary').click()
    name = details.locator('.field[data-path="name"] input')
    assert name.input_value() == 'Sample ransomware incident'
    name.fill('Renamed incident')
    assert '(changed)' in details.locator('> summary').inner_text()
    # it stays open and changed after moving away and back
    page.click('#wizard-next')
    page.click('#wizard-back')
    details = page.locator('#wizard-step details.existing-object').first
    assert details.locator('.field[data-path="name"] input').input_value() == 'Renamed incident'

    page.click('#wizard-progress li:last-child')
    page.click('#wizard-check')
    page.wait_for_selector('#wizard-step .after')
    assert page.locator('#wizard-step .change.modified').count() == 1
    assert 'Renamed incident' in page.inner_text('#wizard-step .change.modified')


def test_the_chosen_profile_can_be_downloaded(page):
    assert page.is_disabled('#profile-download')
    page.select_option('#profile', 'basic_incident_schema')
    with page.expect_download() as info:
        page.click('#profile-download')
    download = info.value
    assert download.suggested_filename == 'basic_incident_schema.json'
    assert json.loads(open(download.path(), encoding='utf-8').read())['name'] == 'Incident Report'
