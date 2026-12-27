"""Flask front end for the validator.

Run from the repository root:

    pip install -r webapp/requirements.txt
    python -m webapp.app --profiles examples/profiles          # http://127.0.0.1:5000

Options: --profiles DIR (required), --host, --port, --schema FILE, --extensions DIR,
--store-dir DIR, --max-depth N, --max-objects N, --no-stix-validation, --max-upload-mb N, --samples DIR,
--no-samples, --debug, --server flask|waitress, --threads N. See webapp/README.md. The app reads no environment variables: a container
passes its settings as these arguments (for example `--port "$PORT"` in its start command).

Routes:
    GET  /                      the GUI
    GET  /api/profiles          the profiles found in the profile folder, by name
    GET  /api/profiles/<name>/file  download one profile file as it is on disk
    POST /api/validate          {"profile": name, "document"} -> validation result with guidance
    POST /api/preview           {"profile": name, "document", "operations"} -> changes, new
                                document and its validation result
    POST /api/build/plan        {"profile": name, "document"?, "answers"} -> the guided builder's
                                questions (steps), see builder.py
    POST /api/build/generate    same body -> the steps plus the objects built from the answers,
                                shown as a fix preview with its validation result
    GET  /api/examples          sample submissions from examples/stix
    GET  /api/examples/file     ?name=<file> returns one sample submission

"document" may be JSON text or parsed JSON. The service keeps no per-user state: the browser holds
the current submission and sends it with every request.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from flask import Flask, abort, jsonify, render_template, request, send_file, url_for

from . import service
from .profiles import ProfileLibrary

# Sample submissions offered in the GUI unless --samples or --no-samples says otherwise.
SAMPLES_DIR = service.REPO_ROOT / 'examples' / 'stix'
DEFAULT_MAX_UPLOAD_MB = 10


def create_app(profile_dir: str | Path, max_objects: Optional[int] = None, stix_validation: bool = True,
               store_dir: Optional[str | Path] = None, samples_dir: Optional[str | Path] = SAMPLES_DIR,
               schema_path: Optional[str | Path] = None, extension_dir: Optional[str | Path] = None,
               max_upload_bytes: int = DEFAULT_MAX_UPLOAD_MB * 1024 * 1024, max_depth: int = 1) -> Flask:
    """Build the app from explicit settings (it reads no environment variables). Profiles are
    read from profile_dir once, here. Raises ValueError for a setting that cannot work."""
    if store_dir is not None and not Path(store_dir).is_dir():
        raise ValueError(f"Store folder not found: {store_dir}")
    if schema_path is not None and not Path(schema_path).is_file():
        raise ValueError(f"Template schema file not found: {schema_path}")
    if extension_dir is not None and not Path(extension_dir).is_dir():
        raise ValueError(f"Extension folder not found: {extension_dir}")
    if samples_dir is not None and samples_dir is not SAMPLES_DIR and not Path(samples_dir).is_dir():
        raise ValueError(f"Samples folder not found: {samples_dir}")
    if max_upload_bytes <= 0:
        raise ValueError("The upload limit must be more than 0.")
    if max_objects is not None and max_objects < 1:
        raise ValueError("--max-objects must be 1 or more.")
    if max_depth < 0:
        raise ValueError("--max-depth must be 0 or more.")
    samples_dir = Path(samples_dir) if samples_dir is not None else None
    validator_options = {
        'max_objects': max_objects, 'max_depth': max_depth, 'stix_validation': stix_validation,
        'store_dir': str(store_dir) if store_dir is not None else None,
        'schema_path': str(schema_path) if schema_path is not None else None,
        'extension_dir': str(extension_dir) if extension_dir is not None else None,
    }
    library = ProfileLibrary(profile_dir, validator_options)

    app = Flask(__name__)

    @app.context_processor
    def asset_urls():
        """Give templates an asset(filename) function that returns a cache-busting static URL."""
        # static URLs carry the file's modification time, so a browser never keeps running an old
        # copy of the wizard's scripts after the app is updated
        def asset(filename: str) -> str:
            """The URL of a static file, with ?v=<modification time> appended."""
            try:
                version = int((Path(app.static_folder) / filename).stat().st_mtime)
            except OSError:
                version = 0
            return url_for('static', filename=filename, v=version)
        return {'asset': asset}
    app.config['MAX_CONTENT_LENGTH'] = max_upload_bytes
    app.config['PROFILES'] = library  # main() reads it to print the loaded profiles
    app.json.sort_keys = False  # keep keys in the order the service built them (e.g. the guidance)

    def body() -> Dict[str, Any]:
        """The request's JSON body, which must be an object; otherwise answers 400."""
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            abort(400, description="Send a JSON object.")
        return data

    def chosen_profile(data: Dict[str, Any]):
        """The Profile named by data["profile"]; answers 400 if there is no such profile or it is
        not valid. Requests name a profile; they never send profile content."""
        profile = library.get(data.get('profile'))
        if profile is None:
            abort(400, description="Choose one of the listed profiles.")
        if not profile.valid:
            abort(400, description=f"Profile '{profile.name}' is not valid: " + " ".join(profile.errors))
        return profile

    @app.get('/')
    def index():
        """The single-page GUI (templates/index.html); everything else is fetched by static/app.js."""
        return render_template('index.html')

    @app.get('/api/profiles')
    def api_profiles():
        """The profile folder and every profile's summary, valid or not (see Profile.summary)."""
        return jsonify({'folder': str(library.folder), 'profiles': library.list()})

    @app.get('/api/profiles/<name>/file')
    def api_profile_file(name):
        """The profile's file exactly as it is in the folder, as a download."""
        profile = library.get(name)
        if profile is None or not profile.path.is_file():
            abort(404, description="No such profile.")
        return send_file(profile.path, mimetype='application/json', as_attachment=True,
                         download_name=profile.path.name, max_age=0)

    @app.post('/api/validate')
    def api_validate():
        """Check the submitted document against the chosen profile (see service.validate)."""
        data = body()
        profile = chosen_profile(data)
        result = service.validate(profile.template, data.get('document'), validator_options)
        result['profile'] = profile.label
        return jsonify(result)

    @app.post('/api/preview')
    def api_preview():
        """Apply a fix's operations to the document and re-check it (see service.preview).
        Answers 400 when the fix cannot be applied or the document cannot be read."""
        data = body()
        profile = chosen_profile(data)
        result = service.preview(profile.template, data.get('document'), data.get('operations'), validator_options)
        if isinstance(result.get('result'), dict):
            result['result']['profile'] = profile.label
        return jsonify(result), (400 if result['status'] in ('fix_error', 'input_error') else 200)

    def build_request(generate: bool):
        """Shared body of the two /api/build routes: check the request, then call service.build.

        generate False only plans the questions; True also builds the objects. "seed" and
        "timestamp" from the request are passed back in every response, so the browser can send
        them again and get the same generated ids and times on each call.
        """
        data = body()
        profile = chosen_profile(data)
        if not profile.has_questions:
            abort(400, description=f"Profile '{profile.name}' has no question_order, so it cannot be built from questions.")
        answers = data.get('answers')
        answers = {} if answers is None else answers
        if not isinstance(answers, dict):
            abort(400, description="answers must be a JSON object.")
        result = service.build(profile.template, data.get('document'), answers, validator_options,
                               seed=data.get('seed'), timestamp=data.get('timestamp'), generate=generate)
        if isinstance(result.get('result'), dict):
            result['result']['profile'] = profile.label
        result['profile'] = profile.label
        return jsonify(result), (200 if result['status'] == 'ok' else 400)

    @app.post('/api/build/plan')
    def api_build_plan():
        """The guided builder's questions for the profile, given the answers so far."""
        return build_request(False)

    @app.post('/api/build/generate')
    def api_build_generate():
        """Build the submission from the answers and return it as a previewed, validated change."""
        return build_request(True)

    @app.get('/api/examples')
    def api_examples():
        """File names of the sample submissions ([] when samples are off)."""
        if samples_dir is None or not samples_dir.is_dir():
            return jsonify([])
        return jsonify(sorted(p.name for p in samples_dir.glob('*.json')))

    @app.get('/api/examples/file')
    def api_example_file():
        """One sample submission, by file name (?name=...)."""
        name = request.args.get('name', '')
        # a plain *.json file name only, so the request cannot reach outside the samples folder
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
        """Answer request errors with JSON the GUI can show, instead of Flask's HTML pages."""
        return jsonify({'status': 'request_error', 'messages': [getattr(err, 'description', str(err))]}), err.code

    return app


def build_parser() -> argparse.ArgumentParser:
    """The command line arguments. The AWS Lambda entry point (lambda/lambda_function.py) parses
    the same arguments, saved in its package at build time, so both deployments share one set of
    settings."""
    parser = argparse.ArgumentParser(prog='python -m webapp.app',
                                     description='Web service that checks STIX submissions against TAXII template profiles.')
    parser.add_argument('--profiles', required=True,
                        help='folder of profile (template) JSON files; each is offered by its name, or its file name if it has none')
    parser.add_argument('--host', default='127.0.0.1', help='address to listen on (default 127.0.0.1)')
    parser.add_argument('--port', type=int, default=5000, help='port to listen on (default 5000)')
    parser.add_argument('--schema', default=None,
                        help=f'template schema file (default {service.DEFAULT_SCHEMA_PATH.name} in the repository)')
    parser.add_argument('--extensions', default=None,
                        help='folder of STIX extension definitions used by the STIX 2.1 check '
                             '(default the repository extensions folder)')
    parser.add_argument('--store-dir', default=None,
                        help='folder of <STIX id>.json files used for profiles with resolve_external')
    parser.add_argument('--max-depth', type=int, default=1,
                        help='levels of references to follow when looking objects up in the store (default 1, as the library)')
    parser.add_argument('--max-objects', type=int, default=None,
                        help='most objects (submission plus looked-up objects) to analyze per check')
    parser.add_argument('--no-stix-validation', action='store_true',
                        help='skip the STIX 2.1 specification check')
    parser.add_argument('--max-upload-mb', type=float, default=DEFAULT_MAX_UPLOAD_MB,
                        help=f'largest request body accepted, in MB (default {DEFAULT_MAX_UPLOAD_MB})')
    samples = parser.add_mutually_exclusive_group()
    samples.add_argument('--samples', default=None,
                         help='folder of sample submissions offered in the GUI (default examples/stix)')
    samples.add_argument('--no-samples', action='store_true', help='offer no sample submissions')
    parser.add_argument('--debug', action='store_true',
                        help="run Flask's debugger and reloader (local development only; flask server)")
    parser.add_argument('--server', choices=('flask', 'waitress'), default='flask',
                        help="'flask' is Flask's development server (default); 'waitress' is a production "
                             "WSGI server (pip install waitress), used by the container image")
    parser.add_argument('--threads', type=int, default=4, help='worker threads for --server waitress (default 4)')
    return parser


def app_from_args(args: argparse.Namespace) -> Flask:
    """create_app with the settings parsed by build_parser. Raises ValueError like create_app."""
    return create_app(args.profiles, max_objects=args.max_objects,
                      stix_validation=not args.no_stix_validation, store_dir=args.store_dir,
                      samples_dir=None if args.no_samples else (args.samples or SAMPLES_DIR),
                      schema_path=args.schema, extension_dir=args.extensions,
                      max_upload_bytes=int(args.max_upload_mb * 1024 * 1024), max_depth=args.max_depth)


def main(argv: Optional[List[str]] = None) -> int:
    """Command line entry point: parse arguments, load the profiles, print which loaded, and
    serve with Flask's development server or waitress. Returns the process exit code (2 for a
    bad setting)."""
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.server == 'waitress' and args.debug:
        parser.error('--debug works only with --server flask')
    if args.threads < 1:
        parser.error('--threads must be 1 or more')

    try:
        app = app_from_args(args)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    library: ProfileLibrary = app.config['PROFILES']
    print(f"Loaded {len(library.profiles)} profile(s) from {library.folder}:")
    for p in library.profiles.values():
        shown = p.name if p.label == p.name else f"{p.label} ({p.path.name})"
        print(f"  {'ok     ' if p.valid else 'INVALID'} {shown}" + ("" if p.valid else f": {' '.join(p.errors)}"))
    if not service.STIX_TYPES_PATH.is_file():
        print(f"note: {service.STIX_TYPES_PATH.name} not found, so question types are not checked (see validator/README.md)")
    if args.server == 'waitress':
        try:
            from waitress import serve
        except ImportError:
            print("error: --server waitress needs the waitress package (pip install waitress)", file=sys.stderr)
            return 2
        print(f"Serving with waitress on http://{args.host}:{args.port} ({args.threads} threads)", flush=True)
        serve(app, host=args.host, port=args.port, threads=args.threads)
        return 0
    app.run(host=args.host, port=args.port, debug=args.debug)
    return 0


if __name__ == '__main__':
    sys.exit(main())
