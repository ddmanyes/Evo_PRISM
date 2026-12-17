# Evo_PRISM — Production Docker Image
# ─────────────────────────────────────────────────────────────────────────────
# Multi-stage build:
#   builder  — compiles C extensions, resolves lockfile deps with uv
#   runtime  — slim final image (no compiler toolchain)
#
# Embedding providers (EMBEDDING_PROVIDER env var):
#   llamacpp  — default; needs llamacpp sidecar (see docker-compose.yml)
#   openai    — set EMBEDDING_PROVIDER=openai + OPENAI_API_KEY  (no sidecar)
#   google    — set EMBEDDING_PROVIDER=google + GOOGLE_API_KEY  (no sidecar)
#
# Quick start (full local stack, exact paper setup):
#   docker compose up -d
#   docker compose exec evo-prism pytest tests/ -v
# ─────────────────────────────────────────────────────────────────────────────

# ── Stage 1: Builder ──────────────────────────────────────────────────────────
# Base image pinned by digest (python:3.11-slim as resolved on 2026-10-13). An unpinned tag
# moves upstream every few weeks, and any change to the base invalidates every layer after
# it — including the multi-GB dependency install. Upgrade deliberately: change the digest.
FROM python:3.11-slim@sha256:e88e9763f943ec1834f992a4b51e0f24500486803e8bc534e5767af9ea65f6ce AS builder

RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential curl libhdf5-dev \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /build
COPY pyproject.toml uv.lock ./

# `uv sync` always manages its own project .venv regardless of UV_SYSTEM_PYTHON
# (that env var only affects uv's pip-compatible commands), so it silently installed
# into /build/.venv here — a directory the runtime stage never copies, leaving the
# final image with no third-party deps at all. Use `uv export` + `uv pip install
# --system` instead, which genuinely targets system site-packages.
ENV UV_SYSTEM_PYTHON=1
# scikit-misc (transitive dep of omicverse): uv's hash-pinned requirements line makes
# `uv pip install` fall through to the sdist and try to build it from source — meson's
# version_please.py fails outside a git checkout. Plain `pip install` (no hash pinning)
# correctly picks the prebuilt manylinux wheel. Installing it FIRST, before the uv pass,
# is required — just filtering its own line out of requirements.txt isn't enough, since
# `uv pip install` still resolves+rebuilds it as omicverse's declared dependency; only a
# package that's already present and satisfies the requirement gets left alone.
#
# CPU-only PyTorch (decision 2026-10-13). Containers on this Mac host have no GPU (Docker
# Desktop has no Metal passthrough; GPU work runs host-native via MPS), and there is no plan
# to move to an NVIDIA host. The default Linux wheels are CUDA builds: nvidia-*, triton and the
# CUDA torch are ~4.1 of the ~4.9 GB of wheels and made one build take over three hours. So the
# CUDA-flavoured entries are dropped from the exported (hash-pinned, fully transitive) list,
# torch/torchvision are installed from the PyTorch CPU index at the versions the lock pins,
# and everything else is installed with --no-deps (the list is already complete).
RUN pip install --no-cache-dir "uv>=0.4,<1" scikit-misc==0.5.2 \
    && uv export --no-dev --no-install-project --extra bulk-analysis --extra mcseg \
        --format requirements-txt -o requirements.txt \
    && TORCH_VER=$(sed -n 's/^torch==\([0-9.]*\) .*/\1/p' requirements.txt) \
    && TV_VER=$(sed -n 's/^torchvision==\([0-9.]*\) .*/\1/p' requirements.txt) \
    && test -n "$TORCH_VER" && test -n "$TV_VER" \
    && awk '/^[^ #]/ { skip = ($0 ~ /^(nvidia-|triton==|torch==|torchvision==|cuda-bindings==|cuda-pathfinder==)/) } !skip' \
        requirements.txt > requirements.cpu.txt \
    && uv pip install --system --no-cache --no-deps --index-url https://download.pytorch.org/whl/cpu \
        "torch==${TORCH_VER}+cpu" "torchvision==${TV_VER}+cpu" \
    && uv pip install --system --no-cache --no-deps -r requirements.cpu.txt

# ── Stage 2: Runtime ──────────────────────────────────────────────────────────
FROM python:3.11-slim@sha256:e88e9763f943ec1834f992a4b51e0f24500486803e8bc534e5767af9ea65f6ce

LABEL org.opencontainers.image.title="Evo_PRISM" \
      org.opencontainers.image.description="Evolutionary Platform for Runtime Intelligence & Semantic Memory" \
      org.opencontainers.image.version="0.1.0" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.source="https://github.com/ddmanyes/Evo_PRISM" \
      org.opencontainers.image.documentation="https://github.com/ddmanyes/Evo_PRISM/blob/main/gigascience_reviewer_pack/REPRODUCE.md"

# libgomp1: OpenMP (numpy/scipy parallel ops); curl: healthcheck
RUN apt-get update && apt-get install -y --no-install-recommends \
        curl libgomp1 \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 1000 evoprism

WORKDIR /app

# Copy installed packages from builder (uv installed into system site-packages)
COPY --from=builder /usr/local/lib/python3.11/site-packages \
                    /usr/local/lib/python3.11/site-packages
COPY --from=builder /usr/local/bin /usr/local/bin

# Fail the build (not the first request) if the CPU-only torch swap broke anything:
# torch must be a CPU build, and the packages that import it must still load.
RUN python -c "import torch, torchvision; assert torch.version.cuda is None, 'CUDA build of torch is still installed'; assert not torch.cuda.is_available(); import cellpose, scanpy; print('torch', torch.__version__, 'ok')"

# Copy application source (.dockerignore excludes large data dirs + .duckdb files)
COPY --chown=evoprism:evoprism . .

# config/settings.py derives L1_ROOT/L2_ROOT/RESULTS_ROOT/DATA_ROOT/DYNAMIC_CODE_DIR
# as subdirectories of BIO_DB_ROOT (e.g. L1_ROOT = BIO_DB_ROOT/"gold", holding
# hermes_cache.duckdb) — they were previously created as siblings (/data/gold etc.),
# a path that nothing in settings.py actually points at, so tools writing to L1
# cache (bio_memory_write and friends) failed with "No such file or directory".
RUN chmod +x entrypoint.sh \
    && mkdir -p /data/bio_db/gold /data/bio_db/silver /data/bio_db/results_ana \
               /data/bio_db/data_ana /data/bio_db/results/dynamic_code /data/bio_db/results/mcseg \
               /data/bio_db/lab_exchange/staging /data/bio_db/lab_exchange/l3_ingested \
    && chown -R evoprism:evoprism /data \
    && chown evoprism:evoprism /app

# Environment defaults — no inline comments inside ENV block (Dockerfile syntax)
ENV PYTHONPATH=/app
ENV PYTHONUNBUFFERED=1
ENV BIO_DB_ROOT=/data/bio_db
ENV EMBEDDING_PROVIDER=llamacpp
ENV LLAMACPP_BASE_URL=http://embedding:8081/v1
ENV EMBEDDING_MODEL=bge-m3
ENV EMBEDDING_DIM=1024
ENV INFERENCE_BACKEND=claude

# MCP HTTP/SSE transport (8080) + FastAPI Web UI (8000)
EXPOSE 8000 8080

HEALTHCHECK --interval=30s --timeout=10s --start-period=15s --retries=3 \
    CMD curl -sf http://localhost:8000/health || exit 1

USER evoprism

# Bake the DuckDB VSS extension into the image (evoprism's ~/.duckdb cache) so it's
# available regardless of whether 00_init_db.py's incidental "INSTALL vss" ever runs
# in a given container instance. It only runs on genuine first boot (no existing
# bio_memory.duckdb); a container started against a pre-existing DB (e.g. a
# bind-mounted real database) skips it entirely, so any migration touching the
# HNSW-indexed analysis_artifacts table would otherwise fail with "extension vss
# not found" the first time that container runs.
RUN python -c "import duckdb; duckdb.connect().execute('INSTALL vss')"

ENTRYPOINT ["/app/entrypoint.sh"]
CMD ["server"]
