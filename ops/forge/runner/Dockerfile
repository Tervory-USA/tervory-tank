# Forgejo Runner for Server A (forge move, 15 Dec 2026). Jobs run as plain processes in this
# container ("host" labels), as user 1000, with no Docker socket and no privileges. Images are
# built by the separate rootless BuildKit service (forge-buildkit) over its socket.
# Python 3.12 and Node 22 sit in the tool cache where actions/setup-python and setup-node look
# first, so those steps never download from github.com.
FROM node:22.24.0-bookworm-slim@sha256:bb1bfa8eeb0ecbb463fc52f1b689d147b73f53cc57ab6cf0d22eb27504e27070 AS node
FROM moby/buildkit:v0.35.2-rootless@sha256:0d706fe3ed5604c894881c3c2b15a15f786f90520c3e40d3954b93c03db52585 AS buildkit

FROM python:3.12.15-slim-bookworm@sha256:57d96f71de145a98e7ceca18ee4ade77bba4103a33a72dfaea026b23625c6bf0 AS download
ARG RUNNER_VERSION=13.1.0
WORKDIR /build
COPY fetch.py ./
RUN python fetch.py "$RUNNER_VERSION" /opt/bin

FROM python:3.12.15-slim-bookworm@sha256:57d96f71de145a98e7ceca18ee4ade77bba4103a33a72dfaea026b23625c6bf0
RUN apt-get update && apt-get install -y --no-install-recommends git curl ca-certificates skopeo jq \
    && rm -rf /var/lib/apt/lists/*
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx
COPY --from=download /opt/bin/ /usr/local/bin/
COPY --from=buildkit /usr/bin/buildctl /usr/local/bin/buildctl
# The tool cache layout setup-python / setup-node check before any download.
ENV RUNNER_TOOL_CACHE=/opt/hostedtoolcache AGENT_TOOLSDIRECTORY=/opt/hostedtoolcache
RUN set -eu; py=$(python3 -c 'import platform;print(platform.python_version())'); \
    nd=$(node -p 'process.versions.node'); \
    mkdir -p /opt/hostedtoolcache/Python/$py /opt/hostedtoolcache/node/$nd; \
    ln -s /usr/local /opt/hostedtoolcache/Python/$py/x64; touch /opt/hostedtoolcache/Python/$py/x64.complete; \
    ln -s /usr/local /opt/hostedtoolcache/node/$nd/x64; touch /opt/hostedtoolcache/node/$nd/x64.complete
COPY entrypoint.sh /usr/local/bin/forge-runner-entrypoint
RUN useradd --uid 1000 --create-home runner && mkdir -p /data && chown runner /data
USER 1000:1000
WORKDIR /data
ENTRYPOINT ["/usr/local/bin/forge-runner-entrypoint"]
