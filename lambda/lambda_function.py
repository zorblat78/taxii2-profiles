"""AWS Lambda entry point for the STIX submission checker (webapp/).

Handler: lambda_function.handler. It serves the same Flask app as the container, through apig-wsgi,
to a Lambda function URL, an API Gateway HTTP API or REST API, or an Application Load Balancer.

The app reads no environment variables. Its settings are the command line arguments of
``python -m webapp.app``, given to lambda/build.sh after ``--`` and saved in the package as
lambda_args.json. Relative paths in them are relative to the package root (/var/task), where the
build puts examples/profiles, cache/ (the ATT&CK objects) and extensions/. --host, --port, --server,
--threads and --debug have no effect here.

Profiles are read once per execution environment (at a cold start), as when the container starts.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Callable, List

from apig_wsgi import make_lambda_handler

from webapp.app import app_from_args, build_parser

ROOT = Path(__file__).resolve().parent
ARGS_FILE = ROOT / 'lambda_args.json'


def make_handler(argv: List[str], root: Path = ROOT) -> Callable:
    """A Lambda handler for the app built from these webapp.app arguments."""
    os.chdir(root)  # relative paths in the arguments are relative to the package root
    args = build_parser().parse_args(argv)
    app = app_from_args(args)
    return make_lambda_handler(app, binary_support=True)


def _saved_args() -> List[str]:
    if not ARGS_FILE.is_file():
        raise RuntimeError(f"{ARGS_FILE.name} is missing: build the package with lambda/build.sh")
    argv = json.loads(ARGS_FILE.read_text(encoding='utf-8'))
    if not isinstance(argv, list) or not all(isinstance(a, str) for a in argv):
        raise RuntimeError(f"{ARGS_FILE.name} must be a JSON list of strings")
    return argv


# built at import time, so a bad setting fails the cold start with a clear message
handler = make_handler(_saved_args()) if ARGS_FILE.is_file() else None
