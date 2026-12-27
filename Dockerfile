# STIX submission checker (webapp/) in a distroless container.
#
#   docker build -t stix-checker .
#   docker run --rm -p 8080:8080 stix-checker
#   docker run --rm -p 8080:8080 -v "$PWD/my-profiles:/profiles:ro" stix-checker \
#       --profiles /profiles --store-dir /app/cache --max-depth 2 --max-objects 5000
#
# Settings are command line arguments of webapp.app (it reads no environment variables). Arguments
# after the image name replace CMD below and are added after ENTRYPOINT's, so a later --port or
# --host overrides the default. See webapp/README.md.
#
# Build arguments:
#   ATTACK_VERSION  MITRE ATT&CK release split into the object cache: 20.1 (default), another
#                   release such as 19.2, "latest", or "none" for an empty cache
#   EXTENSION_REF   commit of oasis-open/cti-stix-common-objects to take extension schemas from

# The builder's Python must match the runtime image's (3.13 in distroless python3-debian13), because
# dependencies with compiled parts (rpds-py, markupsafe, ...) are installed here and copied over.
ARG PYTHON_VERSION=3.13
ARG ATTACK_VERSION=latest
ARG EXTENSION_REF=main

# ---- deps: install the runtime dependencies into /deps ----------------------------------------
FROM python:${PYTHON_VERSION}-slim-trixie AS deps
WORKDIR /src
COPY validator/requirements.txt validator/requirements.txt
COPY webapp/requirements.txt webapp/requirements.txt
# pytest is only for the test suites, so it stays out of the image
RUN grep -v -i '^pytest' validator/requirements.txt > validator/requirements.runtime.txt \
 && sed 's#validator/requirements.txt#validator/requirements.runtime.txt#' webapp/requirements.txt > webapp/requirements.runtime.txt \
 && pip install --no-cache-dir --disable-pip-version-check --target /deps -r webapp/requirements.runtime.txt \
 && find /deps -name '__pycache__' -prune -exec rm -rf {} +

# ---- data: download reference data; only /out/cache and /out/extensions go into the image -----
# The full (non-slim) Python image already has git, so this stage needs no package installs.
FROM python:${PYTHON_VERSION}-trixie AS data
WORKDIR /data
# Extension schemas: only the extension-definition-specifications folder, at a fixed commit
ARG EXTENSION_REF
RUN git init -q common_extensions \
 && git -C common_extensions remote add origin https://github.com/oasis-open/cti-stix-common-objects.git \
 && git -C common_extensions sparse-checkout set extension-definition-specifications \
 && git -C common_extensions fetch -q --depth 1 --filter=blob:none origin "${EXTENSION_REF}" \
 && git -C common_extensions checkout -q FETCH_HEAD
COPY extensions ./local-extensions
COPY docker/build_data.py ./build_data.py
# ATT&CK objects to /out/cache/<STIX id>.json; extension schemas (no examples) to /out/extensions,
# with the repository's extensions/ folders replacing downloaded ones of the same name
ARG ATTACK_VERSION
RUN python build_data.py --attack-version "${ATTACK_VERSION}" --cache /out/cache \
        --specs common_extensions/extension-definition-specifications --local local-extensions --extensions /out/extensions

# ---- types: list every STIX object type and property for the validator's question checks ---------
FROM python:${PYTHON_VERSION}-slim-trixie AS types
COPY --from=deps /deps /deps
COPY --from=data /out/extensions /extensions
COPY validator /validator
RUN PYTHONPATH=/deps python /validator/QuestionTypes.py --extensions /extensions --output /stix_types.json

# ---- runtime: distroless Python, no shell or package manager, runs as a non-root user ---------
FROM gcr.io/distroless/python3-debian13:nonroot
WORKDIR /app
COPY --from=deps /deps /deps
COPY schema.json ./schema.json
COPY validator ./validator
COPY webapp ./webapp
COPY examples/profiles ./examples/profiles
COPY examples/stix ./examples/stix
COPY --from=data /out/extensions ./extensions
COPY --from=data /out/cache ./cache
COPY --from=types /stix_types.json ./stix_types.json

ENV PYTHONPATH=/deps:/app \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

USER nonroot
EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD ["python3", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/api/profiles', timeout=4).status == 200 else 1)"]

ENTRYPOINT ["python3", "-m", "webapp.app", "--server", "waitress", "--host", "0.0.0.0", "--port", "8080"]
CMD ["--profiles", "/app/examples/profiles", "--store-dir", "/app/cache"]
