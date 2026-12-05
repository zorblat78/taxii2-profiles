"""The guided builder in a real browser: build a submission from scratch, then answer the
remaining questions for an uploaded one. Skipped when Playwright or a browser is not installed."""

import json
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
    page = browser.new_page(viewport={'width': 1400, 'height': 1000})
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
    assert builds == []  # typing does not rebuild the diagram
    with page.expect_request(lambda r: r.url.endswith('/api/build/generate')):
        page.click('#wizard-next')
    fill(page, 'name', 'Fake Company')
    fill(page, 'external_references', '0FAKE')
    page.click('#wizard-next')
    fill(page, 'information_type', 'pii')
    page.select_option('#wizard-step .field[data-path$="loss_type"] select', 'suspected-loss')
    page.click('#wizard-next')
    page.fill('#wizard-step .field[data-path$="availability_impact"] input', '70')
    page.click('#wizard-next')
    assert 'This is optional' in page.inner_text('#wizard-step')
    page.click('#wizard-next')
    fill(page, 'name', 'Ransomware report')
    page.click('#wizard-next')

    page.wait_for_selector('#wizard-step .after.pass')
    assert page.locator('#wizard-step .change').count() == 6
    page.click('text=Use this submission')
    page.wait_for_selector('#banner.pass')
    assert len(json.loads(page.input_value('#document'))['objects']) == 6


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

    page.select_option('#wizard-step select', 'CAGE Identity')
    page.wait_for_selector('#wizard-step .field[data-path="external_references"]')
    fill(page, 'external_references', '0FAKE')
    page.click('#wizard-next')
    page.click('#wizard-progress li:last-child')
    page.wait_for_selector('#wizard-step .after.pass')
    assert page.locator('#wizard-step .change.modified').count() == 1
    page.click('text=Use this submission')
    page.wait_for_selector('#banner.pass')
