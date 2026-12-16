# Python-toolchain derived image: base harness + uv + a provisioned
# CPython. Project deps still resolve per-session via `uv sync`.
FROM ground-control:latest
ARG UV_VERSION=latest
RUN curl -LsSf https://astral.sh/uv/install.sh | sh \
    && ~/.local/bin/uv python install 3.12
ENV PATH="/home/node/.local/bin:${PATH}"