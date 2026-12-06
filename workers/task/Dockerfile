# The slim base for window agent task containers: Python, Node 22, Git and Chromium via
# Playwright. No coding tool is installed here (the old Aider worker was dropped on 1 Dec 2026);
# workers/window_agent/Dockerfile builds on this image and adds the Tervory CLI.
# The repo is cloned at run time. No keys are baked into this image. It runs as UID 1001.
FROM node:22-bookworm-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    PYTHONPATH=/opt/tervory \
    PATH=/opt/venv/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin

RUN apt-get update && apt-get install -y --no-install-recommends \
        python3 python3-venv python3-pip git ca-certificates nftables openssl util-linux \
    && rm -rf /var/lib/apt/lists/* \
    && python3 -m venv /opt/venv \
    && useradd --create-home --uid 1001 --shell /usr/sbin/nologin worker

COPY workers/task/requirements.lock /tmp/requirements.lock
RUN pip install --no-cache-dir --require-hashes -r /tmp/requirements.lock \
    && playwright install --with-deps chromium \
    && rm /tmp/requirements.lock

COPY workers /opt/tervory/workers

WORKDIR /work
USER 1001:1001
