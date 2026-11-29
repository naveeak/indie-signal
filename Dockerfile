FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PROJECT_SIGNAL_ROOT=/app

WORKDIR /app

# trafilatura/lxml publish manylinux wheels, so no compiler toolchain is
# required for the default install.
COPY pyproject.toml README.md ./
COPY src ./src
COPY prompts ./prompts
COPY config ./config
COPY migrations ./migrations
COPY alembic.ini ./

RUN pip install --no-cache-dir .

RUN useradd --create-home --uid 10001 signal \
    && mkdir -p /app/data \
    && chown -R signal:signal /app

USER signal

CMD ["signal", "worker"]
