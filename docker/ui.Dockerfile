# UI derived image: base harness + a pinned headless Chromium, so
# a contained session can run ui/check.py's Playwright smoke suite and take
# screenshots it can read back. Only the BROWSER is baked here: the
# Playwright driver comes from ui/frontend's lockfile, and the two must
# agree — ui/check.py compares GC_PLAYWRIGHT_VERSION below with the
# lockfile's @playwright/test and fails loudly on a mismatch. Bump by
# re-pinning the ARG default to the lockfile's version: `gc launch`
# rebuilds this image without --build-arg, so a --build-arg-only bump is
# undone at the next Claude Code release.
# The browser zip is fetched by Playwright's installer over TLS, with no
# checksum to verify against (below go.Dockerfile's bar), and re-fetched on
# every rebuild. Build after the base:
#   docker build -t ground-control-ui:latest -f docker/ui.Dockerfile docker/
# Then in the project .env: GC_CONTAINER_IMAGE=ground-control-ui:latest
FROM ground-control:latest
ARG PLAYWRIGHT_VERSION=1.63.0
USER root
# Root-owned and world-readable, like the npm prefix: the session that runs
# the suite cannot rewrite the browser baked here. --with-deps installs the
# OS libraries and fonts; --only-shell skips full Chromium, which a
# headless launch never uses.
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright
RUN set -eux; \
    npx -y "playwright@${PLAYWRIGHT_VERSION}" install --with-deps --only-shell chromium; \
    chmod -R a+rX "$PLAYWRIGHT_BROWSERS_PATH"; \
    rm -rf /var/lib/apt/lists/* /root/.npm
USER node
ENV GC_PLAYWRIGHT_VERSION=${PLAYWRIGHT_VERSION}
