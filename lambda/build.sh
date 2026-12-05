#!/usr/bin/env bash
# Build an AWS Lambda deployment package (.zip) of the STIX submission checker (webapp/).
#
#   lambda/build.sh [options] [-- webapp.app arguments...]
#
# Options:
#   --attack-version V   MITRE ATT&CK release for the object cache: latest (default), a release
#                        such as 20.1, or none for an empty cache
#   --extension-ref REF  commit or branch of oasis-open/cti-stix-common-objects to take extension
#                        schemas from (default main)
#   --arch A             x86_64 (default) or arm64, the function's architecture
#   --python V           the function's Python runtime version (default 3.13)
#   --out FILE           the zip to write (default dist/stix-checker-lambda.zip)
#   --work DIR           build folder (default build/lambda); emptied first
#   --add PATH           copy this file or folder into the package root, for example your own
#                        profile folder (then give -- --profiles <its name> ...); repeatable
#
# Arguments after -- are the app's settings, the same as `python -m webapp.app` takes, saved in the
# package as lambda_args.json (the app reads no environment variables). Without any, the defaults
# below are used. Relative paths are relative to the package root.
#
# Needs bash, git, and python3 with pip (any 3.9+; the runtime's dependencies are downloaded as
# wheels for the Lambda platform, so the build machine's Python and OS do not matter).
set -euo pipefail

ATTACK_VERSION=latest
EXTENSION_REF=main
ARCH=x86_64
PYTHON_VERSION=3.13
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT="$REPO/dist/stix-checker-lambda.zip"
WORK="$REPO/build/lambda"
APP_ARGS=()
ADD=()
DEFAULT_APP_ARGS=(--profiles examples/profiles --store-dir cache --extensions extensions --max-upload-mb 6)

usage() { sed -n '2,23p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit "${1:-0}"; }

while [[ $# -gt 0 ]]; do
  case "$1" in
    --attack-version) ATTACK_VERSION="$2"; shift 2 ;;
    --extension-ref) EXTENSION_REF="$2"; shift 2 ;;
    --arch) ARCH="$2"; shift 2 ;;
    --python) PYTHON_VERSION="$2"; shift 2 ;;
    --out) OUT="$2"; shift 2 ;;
    --work) WORK="$2"; shift 2 ;;
    --add) [[ -e "$2" ]] || { echo "--add: $2 not found" >&2; exit 2; }; ADD+=("$(cd "$(dirname "$2")" && pwd)/$(basename "$2")"); shift 2 ;;
    -h|--help) usage 0 ;;
    --) shift; APP_ARGS=("$@"); break ;;
    *) echo "unknown option: $1" >&2; usage 2 ;;
  esac
done
case "$ARCH" in
  x86_64) PLATFORM=manylinux2014_x86_64 ;;
  arm64) PLATFORM=manylinux2014_aarch64 ;;
  *) echo "--arch must be x86_64 or arm64" >&2; exit 2 ;;
esac
[[ ${#APP_ARGS[@]} -gt 0 ]] || APP_ARGS=("${DEFAULT_APP_ARGS[@]}")

# python3, or python where that is the name (Windows Git Bash)
PY=python3
"$PY" -c 'import sys; assert sys.version_info >= (3, 9)' 2>/dev/null || PY=python
"$PY" -c 'import sys; assert sys.version_info >= (3, 9)' || { echo "needs python3 (3.9+) with pip" >&2; exit 2; }

PKG="$WORK/package"
rm -rf "$WORK"
mkdir -p "$PKG" "$(dirname "$OUT")"
OUT="$(cd "$(dirname "$OUT")" && pwd)/$(basename "$OUT")"

echo "== dependencies for Python $PYTHON_VERSION on $ARCH"
# pytest is only for the test suites, so it stays out of the package
grep -v -i '^pytest' "$REPO/validator/requirements.txt" > "$WORK/requirements.txt"
grep -v '^-r' "$REPO/webapp/requirements.txt" >> "$WORK/requirements.txt"
grep -v '^#' "$REPO/lambda/requirements.txt" >> "$WORK/requirements.txt"
# Packages published only as source (such as cpe) are built into wheels here first. Only the
# pure-Python ones (*-none-any.whl) are kept: compiled ones are then downloaded for the Lambda
# platform, never taken from the build machine.
"$PY" -m pip wheel --quiet --disable-pip-version-check --wheel-dir "$WORK/wheels" -r "$WORK/requirements.txt"
find "$WORK/wheels" -name '*.whl' ! -name '*-none-any.whl' -delete
"$PY" -m pip install --quiet --disable-pip-version-check --no-compile --target "$PKG" \
  --platform "$PLATFORM" --implementation cp --python-version "$PYTHON_VERSION" --only-binary=:all: \
  --find-links "$WORK/wheels" -r "$WORK/requirements.txt"

echo "== application"
cp "$REPO/schema.json" "$PKG/"
cp "$REPO/lambda/lambda_function.py" "$PKG/"
mkdir -p "$PKG/examples"
cp -R "$REPO/validator" "$REPO/webapp" "$PKG/"
cp -R "$REPO/examples/profiles" "$REPO/examples/stix" "$PKG/examples/"
for path in "${ADD[@]+"${ADD[@]}"}"; do cp -R "$path" "$PKG/"; done
rm -rf "$PKG/webapp/tests" "$PKG/validator/test_"*.py "$PKG/validator/helpers"
"$PY" -c 'import json, sys; json.dump(sys.argv[2:], open(sys.argv[1], "w"), indent=2)' "$PKG/lambda_args.json" "${APP_ARGS[@]}"

echo "== extension schemas from cti-stix-common-objects@$EXTENSION_REF"
SPECS="$WORK/common_extensions"
git init -q "$SPECS"
git -C "$SPECS" remote add origin https://github.com/oasis-open/cti-stix-common-objects.git
git -C "$SPECS" sparse-checkout set extension-definition-specifications
git -C "$SPECS" fetch -q --depth 1 --filter=blob:none origin "$EXTENSION_REF"
git -C "$SPECS" checkout -q FETCH_HEAD

echo "== ATT&CK cache ($ATTACK_VERSION) and extension folder"
"$PY" "$REPO/docker/build_data.py" --attack-version "$ATTACK_VERSION" --cache "$PKG/cache" \
  --specs "$SPECS/extension-definition-specifications" --local "$REPO/extensions" --extensions "$PKG/extensions"

echo "== zip"
find "$PKG" -name '__pycache__' -prune -exec rm -rf {} +
rm -f "$OUT"
"$PY" - "$PKG" "$OUT" <<'PY'
import os, sys, zipfile
root, out = sys.argv[1], sys.argv[2]
with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
    for folder, dirs, files in os.walk(root):
        dirs.sort()
        for name in sorted(files):
            path = os.path.join(folder, name)
            info = zipfile.ZipInfo.from_file(path, os.path.relpath(path, root))
            info.external_attr = 0o644 << 16  # readable by the Lambda runtime user
            info.compress_type = zipfile.ZIP_DEFLATED
            with open(path, 'rb') as fh:
                zf.writestr(info, fh.read(), compresslevel=9)
PY

zipped=$("$PY" -c 'import os,sys; print(os.path.getsize(sys.argv[1]))' "$OUT")
unzipped=$("$PY" -c 'import os,sys; print(sum(os.path.getsize(os.path.join(d,f)) for d,_,fs in os.walk(sys.argv[1]) for f in fs))' "$PKG")
echo "wrote $OUT: $((zipped / 1048576)) MB zipped, $((unzipped / 1048576)) MB unzipped"
echo "settings (lambda_args.json): ${APP_ARGS[*]}"
if (( unzipped > 250 * 1048576 )); then
  echo "error: Lambda allows at most 250 MB unzipped; use --attack-version none or the container image" >&2
  exit 1
fi
if (( zipped > 50 * 1048576 )); then
  echo "note: over 50 MB zipped, so upload it through S3 (aws lambda update-function-code --s3-bucket ... --s3-key ...)"
fi
