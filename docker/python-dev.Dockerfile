# python-dev derived image: the python-uv image plus Debian's pip/venv/pytest
# for projects whose scripts and benches run under the Debian python3 (uv's
# managed 3.12 already carries pip), shellcheck for projects that ship bash,
# and zstd for compressing results. Derives from python-uv, not the base, so
# the uv toolchain rides along. Build after python-uv:
#   docker build -t ground-control-python-dev:latest -f docker/python-dev.Dockerfile docker/
# Then in the project .env: GC_CONTAINER_IMAGE=ground-control-python-dev:latest
FROM ground-control-python-uv:latest
USER root
RUN apt-get update && apt-get install -y --no-install-recommends \
        python3-pip python3-venv python3-pytest shellcheck zstd \
    && rm -rf /var/lib/apt/lists/*
USER node
