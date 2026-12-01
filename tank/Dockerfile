# syntax=docker/dockerfile:1
FROM node:22.23.4-bookworm-slim@sha256:ea11b74b986d520137cdef9a5346e447a00f275ecc4abc0055b7151226231e09 AS widget
WORKDIR /widget
COPY customer_widget/package*.json ./
RUN npm ci --ignore-scripts --no-audit --no-fund

FROM python:3.12-slim@sha256:191083cdf6c7bda8c76158983163ead5d5cf7b77cf3033e805bb0f5296f51b4b
WORKDIR /app
COPY requirements.lock constraints-langgraph.txt ./
COPY requirements-routellm.txt requirements-routellm.lock requirements-routellm-wheel.lock routellm_build.py semantic_encoder.py ./
# Heavy dependencies and both CPU models install BEFORE the code is copied,
# so an ordinary code change reuses this cached layer instead of reinstalling ~2 GB.
# Optional trust bundle for managed cloud builds; never retained in a layer.
RUN --mount=type=secret,id=proxy_ca \
    if [ -f /run/secrets/proxy_ca ]; then export PIP_CERT=/run/secrets/proxy_ca SSL_CERT_FILE=/run/secrets/proxy_ca; fi; \
    pip install --no-cache-dir --require-hashes --extra-index-url https://download.pytorch.org/whl/cpu -c constraints-langgraph.txt -r requirements.lock -r requirements-routellm.lock && \
    pip install --no-cache-dir --no-deps --require-hashes -r requirements-routellm-wheel.lock && \
    python routellm_build.py /opt/routellm && \
    python semantic_encoder.py
# Keep the HF Jobs SDK separate from the pinned CPU routing dependencies.
COPY training_jobs/requirements.lock /tmp/hf-jobs-requirements.lock
RUN --mount=type=secret,id=proxy_ca \
    if [ -f /run/secrets/proxy_ca ]; then export PIP_CERT=/run/secrets/proxy_ca SSL_CERT_FILE=/run/secrets/proxy_ca; fi; \
    python -m venv /opt/hf-jobs && \
    /opt/hf-jobs/bin/pip install --no-cache-dir --require-hashes -r /tmp/hf-jobs-requirements.lock
ENV HF_JOBS_PYTHON=/opt/hf-jobs/bin/python
# DECISION DeepEval's SDK schema dependencies must not alter Tank's frozen models.
COPY quality/requirements.lock /tmp/deepeval-requirements.lock
RUN python -m venv /opt/deepeval && \
    /opt/deepeval/bin/pip install --no-cache-dir --require-hashes -r /tmp/deepeval-requirements.lock
ENV TANK_DEEPEVAL_PYTHON=/opt/deepeval/bin/python DEEPEVAL_TELEMETRY_OPT_OUT=YES
# Every Tank module is copied by pattern, so a PR that adds a module never edits this line
# (it used to be a hand-kept list that clashed on almost every Tank PR).
COPY --from=widget /widget/node_modules/oidc-client-ts/dist/browser/oidc-client-ts.min.js ./customer_widget/oidc-client-ts.min.js
COPY --from=widget /widget/node_modules/oidc-client-ts/LICENSE ./customer_widget/LICENSE
COPY --from=widget /widget/node_modules/jwt-decode/LICENSE ./customer_widget/jwt-decode.LICENSE
COPY customer_widget/widget.js ./customer_widget/
COPY *.py schema.sql cl100k_base.tiktoken cl100k_base.LICENSE ./
COPY model_candidates.csv ./
COPY zinzan-tracking-lock.json ./
COPY tax_data ./tax_data
COPY command_tools ./command_tools
COPY fonts ./fonts
COPY skills ./skills
# Market Lab's feeds package, from Tank's mirror of Market Lab (build context market_lab_feeds:
# ./agents/market_lab/feeds in docker-compose.yml and docker-compose.za.yml). Skills that bundle
# no copy of it (market.series_fetch 1.7.0 on) find it here: their pure.py walks up to
# /app/agents/market_lab/feeds. Market Lab changes reach it through Market Lab's lock pull request.
COPY --from=market_lab_feeds . ./agents/market_lab/feeds
# Files the skill packages read from their owning product instead of bundling a copy (Gate 1: no
# other product's files inside a skill). Each comes from Tank's mirror of its owner (agents/zenas/core:
# Tank's shared scope_rules.py and areas.json, and Zenas's mirrored engine.py) through a build context
# named in docker-compose.yml and docker-compose.za.yml, and lands at /app/<path>, where a skill's
# _owned() finds it. An owner's change reaches the image through its own lock pull request.
# engine.py* matches nothing until Zenas's first lock pull request brings the mirrored file in.
COPY --from=market_lab_core pure.py ./agents/market_lab/core/
COPY --from=radix_scanlib . ./agents/radix/scanlib
COPY --from=rig_rigbox logic.py ground.py ./agents/rig/rigbox/
COPY --from=tiger_room page_guard.py ./agents/tiger/
COPY --from=zenas_core scope_rules.py areas.json engine.py* ./agents/zenas/core/
COPY training_jobs ./training_jobs
COPY quality ./quality
COPY plugin_packages ./plugin_packages
RUN useradd -m tank && mkdir -p /var/lib/tank-traces && chown -R tank /app /var/lib/tank-traces
# Baked at image build when GIT_SHA (local build) or SOURCE_COMMIT (Coolify with
# "include source commit in build" on) is passed. Otherwise tank_sha() reads
# SOURCE_COMMIT from the runtime environment.
ARG SOURCE_COMMIT=
ARG GIT_SHA=
ENV LANGSMITH_TRACING=false LANGCHAIN_TRACING_V2=false
ENV HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 TOKENIZERS_PARALLELISM=false
ENV TANK_GIT_SHA=${GIT_SHA:-$SOURCE_COMMIT}
USER tank
EXPOSE 8000
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
