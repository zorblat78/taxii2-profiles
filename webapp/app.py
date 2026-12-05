"""Flask front end for the validator.

Run from the repository root:

    pip install -r webapp/requirements.txt
    python -m webapp.app --profiles examples/profiles          # http://127.0.0.1:5000

Options: --profiles DIR (required), --host, --port, --max-objects N, --store-dir DIR,
--no-stix-validation. See webapp/README.md.

Routes:
    GET  /                      the GUI
    GET  /api/profiles          the profiles found in the profile folder, by name
    POST /api/validate          {"profile": name, "document"} -> validation result with guidance
    POST /api/preview           {"profile": name, "document", "operations"} -> changes, new
                                document and its validation result
    GET  /api/examples          sample submissions from examples/stix
    GET  /api/examples/file     ?name=<file> returns one sample submission

"document" may be JSON text or parsed JSON. The service keeps no per-user state: the browser holds
the current submission and sends it with every request.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from flask import Flask, abort, jsonify, render_template, request

from . import service
from .profiles import ProfileLibrary

SAMPLES_DIR = service.REPO_ROOT / 'examples' / 'stix'
MAX_UPLOAD_BYTES = int(os.environ.get('MAX_UPLOAD_BYTES', 10 * 1024 * 1024))


def create_app(profile_dir: str | Path, max_objects: Optional[int] = None, stix_validation: bool = True,
               store_dir: Optional[str | Path] = None, samples_dir: Optional[Path] = SAMPLES_DIR) -> Flask:
    """Build the app. Profiles are read from profile_dir once, here."""
    if store_dir is not None:
        if not Path(store_dir).is_dir():
            raise ValueError(f"Store folder not found: {store_dir}")
        service.STORE_DIR = str(store_dir)
    library = ProfileLibrary(profile_dir)
    validator_options = {'max_objects': max_objects, 'stix_validation': stix_validation}

    app = Flask(__name__)
    app.config['MAX_CONTENT_LENGTH'] = MAX_UPLOAD_BYTES
    app.config['PROFILES'] = library
    app.json.sort_keys = False

    def body() -> Dict[str, Any]:
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            abort(400, description="Send a JSON object.")
        return data

    def chosen_profile(data: Dict[str, Any]):
        profile = library.get(data.get('profile'))
        if profile is None:
            abort(400, description="Choose one of the listed profiles.")
        if not profile.valid:
            abort(400, description=f"Profile '{profile.name}' is not valid: " + " ".join(profile.errors))
        return profile

    @app.get('/')
    def index():
        return render_template('index.html')

    @app.get('/api/profiles')
    def api_profiles():
        return jsonify({'folder': str(library.folder), 'profiles': library.list()})

    @app.post('/api/validate')
    def api_validate():
        data = body()
        profile = chosen_profile(data)
        result = service.validate(profile.template, data.get('document'), validator_options)
        result['profile'] = profile.label
        return jsonify(result)

    @app.post('/api/preview')
    def api_preview():
        data = body()
        profile = chosen_profile(data)
        result = service.preview(profile.template, data.get('document'), data.get('operations'), validator_options)
        if isinstance(result.get('result'), dict):
            result['result']['profile'] = profile.label
        return jsonify(result), (400 if result['status'] in ('fix_error', 'input_error') else 200)

    @app.get('/api/examples')
    def api_examples():
        if samples_dir is None or not samples_dir.is_dir():
            return jsonify([])
        return jsonify(sorted(p.name for p in samples_dir.glob('*.json')))

    @app.get('/api/examples/file')
    def api_example_file():
        name = request.args.get('name', '')
        if samples_dir is None or '/' in name or '\\' in name or not name.endswith('.json'):
            abort(404)
        path = samples_dir / name
        if not path.is_file():
            abort(404)
        return app.response_class(path.read_text(encoding='utf-8'), mimetype='application/json')

    @app.errorhandler(400)
    @app.errorhandler(404)
    @app.errorhandler(413)
    def json_error(err):
        return jsonify({'status': 'request_error', 'messages': [getattr(err, 'description', str(err))]}), err.code

    return app


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog='python -m webapp.app',
                                     description='Web service that checks STIX submissions against TAXII template profiles.')
    parser.add_argument('--profiles', required=True,
                        help='folder of profile (template) JSON files; each is offered by its name, or its file name if it has none')
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=5000)
    parser.add_argument('--max-objects', type=int, default=None,
                        help='most objects (submission plus looked-up objects) to analyze per check')
    parser.add_argument('--store-dir', default=None,
                        help='folder of <STIX id>.json files used for profiles with resolve_external')
    parser.add_argument('--no-stix-validation', action='store_true',
                        help='skip the STIX 2.1 specification check')
    args = parser.parse_args(argv)

    try:
        app = create_app(args.profiles, max_objects=args.max_objects,
                         stix_validation=not args.no_stix_validation, store_dir=args.store_dir)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    library: ProfileLibrary = app.config['PROFILES']
    print(f"Loaded {len(library.profiles)} profile(s) from {library.folder}:")
    for p in library.profiles.values():
        shown = p.name if p.label == p.name else f"{p.label} ({p.path.name})"
        print(f"  {'ok     ' if p.valid else 'INVALID'} {shown}" + ("" if p.valid else f": {' '.join(p.errors)}"))
    app.run(host=args.host, port=args.port, debug=bool(os.environ.get('FLASK_DEBUG')))
    return 0


if __name__ == '__main__':
    sys.exit(main())
