FROM python:3.12-slim AS build

WORKDIR /build
COPY pyproject.toml README.md ./
COPY src ./src
RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir --upgrade pip \
    && /opt/venv/bin/pip install --no-cache-dir .


# The CPU build of torch comes from the PyTorch index, because PyPI serves the much larger CUDA
# build. Local embedding models run on the CPU.
FROM python:3.12-slim AS torch

ARG TORCH_VERSION=2.15.0

RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir --upgrade pip \
    && /opt/venv/bin/pip install --no-cache-dir \
        --index-url https://download.pytorch.org/whl/cpu "torch==${TORCH_VERSION}"


FROM torch AS build-embeddings

WORKDIR /build
COPY pyproject.toml README.md ./
COPY src ./src
RUN /opt/venv/bin/pip install --no-cache-dir ".[embeddings]"


# Development tools. The repository is bind mounted over /workspace at run time.
FROM torch AS dev

ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    MYPY_CACHE_DIR=/tmp/mypy \
    RUFF_CACHE_DIR=/tmp/ruff \
    PYTEST_ADDOPTS="-o cache_dir=/tmp/pytest"

WORKDIR /workspace
COPY pyproject.toml README.md ./
COPY src ./src
RUN /opt/venv/bin/pip install --no-cache-dir -e ".[dev,embeddings]"


FROM python:3.12-slim AS runtime-base

ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN groupadd --system --gid 10001 lexbh \
    && useradd --system --uid 10001 --gid lexbh --no-create-home --shell /usr/sbin/nologin lexbh

WORKDIR /app
COPY alembic.ini ./
COPY migrations ./migrations

USER lexbh

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)"]

CMD ["uvicorn", "lexbh.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]


# Answers questions. Loading the model takes a while, so the container starts slowly.
FROM runtime-base AS runtime-embeddings

COPY --from=build-embeddings /opt/venv /opt/venv

HEALTHCHECK --interval=30s --timeout=5s --start-period=120s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)"]


# Keep this stage last so a plain docker build produces the image without torch.
FROM runtime-base AS runtime

COPY --from=build /opt/venv /opt/venv
