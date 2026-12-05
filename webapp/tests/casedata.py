import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

CASES_DIR = REPO_ROOT / 'examples' / 'cases'


def load_json(path):
    with open(path, 'r', encoding='utf-8') as fh:
        return json.load(fh)


def case_runs(result=None):
    """(case name, profile, document, options, run) for every case run that needs no cache folder."""
    out = []
    for case_dir in sorted(p for p in CASES_DIR.iterdir() if p.is_dir()):
        expected = load_json(case_dir / 'expected.json')
        for run in expected['runs']:
            if not run.get('document') or run.get('cache') or expected.get('cache'):
                continue
            if result and run['result'] != result:
                continue
            options = {k: v for k, v in run.get('options', {}).items() if k in ('stix_validation', 'max_objects')}
            if set(run.get('options', {})) - set(options):
                continue
            out.append((case_dir.name, case_dir / (run.get('profile') or expected['profile']),
                        case_dir / run['document'], options, run))
    return out
