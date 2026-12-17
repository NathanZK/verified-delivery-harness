# The harness as one linux/amd64 image for the Sim Hours sandbox (Final 2).
# Entrypoint serves the front door on $PORT. Everything the harness and the apps it builds need at run time is baked in;
# at run time only the world, the model service, the git remote and a package mirror are reachable.
FROM public.ecr.aws/docker/library/python:3.12-slim

RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates procps \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --system --create-home --home-dir /home/builder  --shell /usr/sbin/nologin builder \
 && useradd --system --create-home --home-dir /home/examiner --shell /usr/sbin/nologin examiner \
 && useradd --system --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin subject \
 && chmod 0700 /home/builder /home/examiner

WORKDIR /app
# dependencies first (slow, cached), then the harness itself
COPY pyproject.toml README.md ./
RUN pip install --no-cache-dir "mcp>=1.30,<2" "httpx>=0.27" "uvicorn>=0.30" "starlette>=0.40" "pytest>=8"
COPY harness ./harness
COPY examples ./examples
# pytest is installed system-wide for the builder's visible tests (the examiner does not use it); the harness and /app are root-only,
# so neither role can read the harness's code or anything embedded in it (the smoke task's hidden checks).
RUN pip install --no-cache-dir --no-deps . \
 && chmod -R go-rwx /app "$(cd / && python -P -c 'import harness, os; print(os.path.dirname(harness.__file__))')"

COPY scripts/isolation_demo.py ./scripts/
# guard: the build fails if the builder identity can read the harness code
RUN chmod -R go-rwx /app \
 && ! runuser -u builder -- python3 -P -c 'import harness.smoke' 2>/dev/null \
 && ! runuser -u builder -- cat /app/scripts/isolation_demo.py >/dev/null 2>&1

ENV TRANSPORT=https \
    PORT=8080 \
    SIMHOURS_WORKDIR=/work \
    HARNESS_DB=/work/harness/harness.db \
    EVIDENCE_DIR=/work/harness/evidence \
    PYTHONUNBUFFERED=1
EXPOSE 8080
ENTRYPOINT ["python", "-m", "harness"]
