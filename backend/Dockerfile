# --- Build stage: compilers and headers only live here ---------------------
FROM python:3.12-slim AS build

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential \
        libpq-dev \
    && rm -rf /var/lib/apt/lists/*

# Everything Python goes into one venv that the runtime stage copies as is.
# The PyTorch CPU wheel index keeps torch at a few hundred MB instead of multi-GB CUDA.
RUN python -m venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH
WORKDIR /app
COPY pyproject.toml /app/
RUN pip install --upgrade pip setuptools && \
    pip install --extra-index-url https://download.pytorch.org/whl/cpu \
        -e ".[dev,research]"

# spaCy English model — required by Presidio for NER (PERSON/LOCATION/NRP).
RUN python -m spacy download en_core_web_lg

# --- Runtime stage ---------------------------------------------------------
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PATH=/opt/venv/bin:$PATH \
    HF_HOME=/cache/huggingface \
    HF_HUB_CACHE=/cache/huggingface \
    XDG_CACHE_HOME=/cache

# `fonts-dejavu-core` for Cyrillic PDF renderings; nothing else is needed at runtime.
RUN apt-get update && apt-get upgrade -y && apt-get install -y --no-install-recommends \
        fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

COPY --from=build /opt/venv /opt/venv

WORKDIR /app

# Cache directory for HuggingFace model downloads; mounted as a Docker volume
# in compose so model pulls persist across container restarts.
# The service runs as an unprivileged user that owns only this cache.
RUN useradd --create-home --uid 10001 app && mkdir -p /cache/huggingface && chown -R app:app /cache

# Copy the rest of the app
COPY . /app

USER app

EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=5s --retries=5 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/healthz', timeout=4)" || exit 1

# Production server (compose adds TLS and --reload). Not the Flask development server.
CMD ["gunicorn", "app.wsgi:app", "--bind", "0.0.0.0:8000", "--worker-class", "gthread", \
     "--workers", "4", "--threads", "4", "--timeout", "60", "--graceful-timeout", "30", \
     "--keep-alive", "5"]
