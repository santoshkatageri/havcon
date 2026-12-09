# KubeNivarak runtime image.
#
# The application imports through the `src.` package prefix and is run from the repository
# root, so the code is copied in place with PYTHONPATH=/app rather than installed as a wheel.
# (`pip install .` would flatten the modules to top level and break every `from src...` import.)
FROM python:3.11-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONPATH=/app

WORKDIR /app

# Dependencies come from pyproject.toml so there is a single source of truth.
COPY pyproject.toml ./
RUN python -c "import tomllib; d = tomllib.load(open('pyproject.toml', 'rb')); print('\n'.join(d['project']['dependencies']))" > /tmp/requirements.txt \
    && pip install --no-cache-dir -r /tmp/requirements.txt \
    && rm -f /tmp/requirements.txt

COPY src ./src
COPY sql ./sql
COPY manifests ./manifests

RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --no-create-home app \
    && chown -R app:app /app

USER 10001:10001

EXPOSE 8000

# Default process is the Slack gateway; the watcher CronJob overrides `command`.
CMD ["uvicorn", "src.api.slack_webhook:app", "--host", "0.0.0.0", "--port", "8000"]
