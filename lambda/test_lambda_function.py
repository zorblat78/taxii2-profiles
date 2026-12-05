"""Tests for the Lambda entry point: the Flask app answers Lambda events through apig-wsgi.

Run with ``python -m pytest lambda``. Skipped when apig-wsgi is not installed
(``pip install -r lambda/requirements.txt``).
"""

import base64
import json
import os
import sys
from pathlib import Path

import pytest

pytest.importorskip('apig_wsgi')

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(REPO))

import lambda_function  # noqa: E402

ARGS = ['--profiles', 'examples/profiles', '--max-upload-mb', '6']


@pytest.fixture(scope='module')
def handler():
    cwd = os.getcwd()
    try:
        yield lambda_function.make_handler(ARGS, root=REPO)
    finally:
        os.chdir(cwd)


def http_v2(method, path, body=None, content_type='application/json'):
    """A Lambda function URL / HTTP API (payload format 2.0) event."""
    headers = {'host': 'example.lambda-url.us-east-1.on.aws'}
    if body is not None:
        headers['content-type'] = content_type
    return {
        'version': '2.0', 'routeKey': '$default', 'rawPath': path, 'rawQueryString': '',
        'headers': headers,
        'requestContext': {'http': {'method': method, 'path': path, 'protocol': 'HTTP/1.1',
                                    'sourceIp': '192.0.2.1', 'userAgent': 'pytest'},
                           'stage': '$default'},
        'body': body, 'isBase64Encoded': False,
    }


def rest_v1(method, path):
    """An API Gateway REST API (payload format 1.0) event."""
    return {
        'version': '1.0', 'httpMethod': method, 'path': path, 'resource': '/{proxy+}',
        'headers': {'Host': 'example.execute-api.us-east-1.amazonaws.com'},
        'multiValueHeaders': {'Host': ['example.execute-api.us-east-1.amazonaws.com']},
        'queryStringParameters': None, 'multiValueQueryStringParameters': None,
        'requestContext': {'identity': {'sourceIp': '192.0.2.1'}, 'stage': 'prod'},
        'body': None, 'isBase64Encoded': False,
    }


def body_of(response):
    body = response['body']
    return base64.b64decode(body) if response.get('isBase64Encoded') else body.encode('utf-8')


def test_index_page(handler):
    response = handler(http_v2('GET', '/'), None)
    assert response['statusCode'] == 200
    assert b'<html' in body_of(response).lower()


def test_profiles_listed(handler):
    response = handler(http_v2('GET', '/api/profiles'), None)
    assert response['statusCode'] == 200
    names = {p['name'] for p in json.loads(body_of(response))['profiles']}
    assert {'basic_incident_schema', 'sighting'} <= names


def test_validate_post(handler):
    profile = json.loads(handler(http_v2('GET', '/api/profiles'), None)['body'])['profiles'][0]
    payload = json.dumps({'profile': profile['name'],
                          'document': {'type': 'bundle', 'id': 'bundle--' + '0' * 8 + '-0000-4000-8000-' + '0' * 12,
                                       'objects': []}})
    response = handler(http_v2('POST', '/api/validate', payload), None)
    assert response['statusCode'] == 200
    result = json.loads(body_of(response))
    assert result['status'] == 'fail'  # an empty bundle has none of the required objects
    assert result['summary'].get('missing_type')


def test_rest_api_event(handler):
    response = handler(rest_v1('GET', '/api/profiles'), None)
    assert response['statusCode'] == 200


def test_saved_args_rejects_bad_file(tmp_path, monkeypatch):
    bad = tmp_path / 'lambda_args.json'
    bad.write_text('{"profiles": "x"}', encoding='utf-8')
    monkeypatch.setattr(lambda_function, 'ARGS_FILE', bad)
    with pytest.raises(RuntimeError, match='list of strings'):
        lambda_function._saved_args()
