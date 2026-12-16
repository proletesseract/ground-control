# Go-toolchain derived image: base harness + a pinned Go release +
# golangci-lint + golines — a typical Go pre-push gauntlet (`make
# fmt-check`, `make lint`, `go test`) — plus the Pulumi CLI with its
# bundled YAML and Go language hosts, for infrastructure-as-code projects:
# a session can run `pulumi preview`/`up` on YAML specs (and a custom
# provider's checks) without bootstrapping a CLI into /tmp. Everything
# lands root-owned under /usr/local so the toolchain the gauntlet runs is
# not rewritable by the session that runs it (same reasoning as the
# base's root-owned npm prefix). Module and build caches live under the
# node user's home, which is image-local and writable. Build after the
# base:
#   docker build -t ground-control-go:latest -f docker/go.Dockerfile docker/
# Then in the project .env: GC_CONTAINER_IMAGE=ground-control-go:latest
FROM ground-control:latest
ARG GO_VERSION=1.26.8
ARG GOLANGCI_LINT_VERSION=2.13.2
ARG GOLINES_VERSION=latest
ARG PULUMI_VERSION=3.253.0
ARG TARGETARCH
USER root
# Go itself — official tarball for the build arch, checksum verified
# against the release manifest.
RUN set -eux; cd /tmp; \
    tgz="go${GO_VERSION}.linux-${TARGETARCH}.tar.gz"; \
    curl -fsSLo "$tgz" "https://go.dev/dl/${tgz}"; \
    curl -fsSL "https://go.dev/dl/?mode=json&include=all" \
      | python3 -c 'import json,sys; want=sys.argv[1]; \
          print(next(f["sha256"] for r in json.load(sys.stdin) for f in r["files"] if f["filename"]==want))' "$tgz" \
      > "$tgz.sha256"; \
    echo "$(cat "$tgz.sha256")  $tgz" | sha256sum -c -; \
    tar -C /usr/local -xzf "$tgz"; rm -f "$tgz" "$tgz.sha256"
# golangci-lint — release tarball, checksum verified against the
# release's checksums.txt (its install.sh checksum step is known to fail
# spuriously, so the checksum is verified by hand).
RUN set -eux; cd /tmp; \
    tgz="golangci-lint-${GOLANGCI_LINT_VERSION}-linux-${TARGETARCH}.tar.gz"; \
    base="https://github.com/golangci/golangci-lint/releases/download/v${GOLANGCI_LINT_VERSION}"; \
    curl -fsSLO "${base}/${tgz}"; \
    curl -fsSLO "${base}/golangci-lint-${GOLANGCI_LINT_VERSION}-checksums.txt"; \
    grep " ${tgz}\$" "golangci-lint-${GOLANGCI_LINT_VERSION}-checksums.txt" | sha256sum -c -; \
    tar -xzf "$tgz"; \
    install -m 0755 "golangci-lint-${GOLANGCI_LINT_VERSION}-linux-${TARGETARCH}/golangci-lint" /usr/local/bin/; \
    rm -rf "golangci-lint-${GOLANGCI_LINT_VERSION}-linux-${TARGETARCH}" "$tgz" "golangci-lint-${GOLANGCI_LINT_VERSION}-checksums.txt"
# golines — built from source with the Go just installed; the throwaway
# build cache is discarded so it does not bloat the layer.
RUN set -eux; \
    GOPATH=/tmp/gopath GOMODCACHE=/tmp/gomod GOCACHE=/tmp/gocache GOBIN=/usr/local/bin \
      /usr/local/go/bin/go install "github.com/segmentio/golines@${GOLINES_VERSION}"; \
    rm -rf /tmp/gopath /tmp/gomod /tmp/gocache
# Pulumi CLI — release tarball for the build arch (Pulumi names amd64
# "x64"), SHA-512 verified against the release's SHA512SUMS. Only the CLI
# and the two language hosts this family uses are kept: pulumi-language-
# yaml runs the YAML specs, pulumi-language-go backs `pulumi convert
# --language go` and Go programs; the other hosts (nodejs, python, dotnet,
# java, bun, pcl) are ~200 MB of dead weight here — widen the `install`
# line if a project needs one. Resource plugins are NOT baked in:
# a project's own provider plugin is its branch's own `make build`, and the
# YAML *converter* plugin (`pulumi convert --from yaml`) is fetched on
# demand into PULUMI_HOME. Pin the CLI to the host's version so a spec
# diff seen inside is the one the operator sees outside.
RUN set -eux; cd /tmp; \
    case "${TARGETARCH}" in amd64) parch=x64 ;; arm64) parch=arm64 ;; \
      *) echo "unsupported TARGETARCH ${TARGETARCH}" >&2; exit 1 ;; esac; \
    tgz="pulumi-v${PULUMI_VERSION}-linux-${parch}.tar.gz"; \
    base="https://github.com/pulumi/pulumi/releases/download/v${PULUMI_VERSION}"; \
    curl -fsSLO "${base}/${tgz}"; \
    curl -fsSLO "${base}/SHA512SUMS"; \
    grep " ${tgz}\$" SHA512SUMS | sha512sum -c -; \
    tar -xzf "$tgz"; \
    install -d -m 0755 /usr/local/pulumi; \
    install -m 0755 pulumi/pulumi pulumi/pulumi-language-yaml pulumi/pulumi-language-go /usr/local/pulumi/; \
    rm -rf pulumi "$tgz" SHA512SUMS; \
    /usr/local/pulumi/pulumi version
USER node
ENV PATH="/usr/local/go/bin:/usr/local/pulumi:/home/node/go/bin:${PATH}" \
    GOPATH="/home/node/go" \
    GOTOOLCHAIN=local \
    PULUMI_SKIP_UPDATE_CHECK=true
