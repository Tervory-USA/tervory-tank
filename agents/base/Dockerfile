FROM python:3.12-slim
# A read-only context mount follows the split repo's pinned vendor symlinks
# and the monorepo's real directories; both use the same deployment recipe.
ARG TANK_SOURCE=.
WORKDIR /app
RUN --mount=type=bind,target=/source,ro cp -L /source/${TANK_SOURCE}/agents/_chassis/requirements.txt /app/.
RUN --mount=type=secret,id=proxy_ca \
    if [ -f /run/secrets/proxy_ca ]; then export PIP_CERT=/run/secrets/proxy_ca; fi \
    && pip install --no-cache-dir -r requirements.txt \
    && pip install --no-cache-dir pgserver==0.1.4 pytest==9.1.1 pytest-asyncio==1.4.1 tiktoken==0.14.0 \
    && useradd --create-home --uid 1000 agent \
    && mkdir -p /data /browser-evidence \
    && chown agent:agent /data /browser-evidence
RUN --mount=type=bind,target=/source,ro cp -rL /source/${TANK_SOURCE}/agents/_chassis/chassis /app/chassis
COPY agents/base/app.py /app/app.py
COPY agents/base/configuration.py /app/configuration.py
COPY agents/base/network.py /app/network.py
COPY agents/base/training_day.py /app/training_day.py
COPY agents/base/savings.py agents/base/memo.py agents/base/recovery.py /app/
RUN --mount=type=bind,target=/source,ro cp -L /source/${TANK_SOURCE}/tank/cl100k_base.tiktoken /source/${TANK_SOURCE}/tank/cl100k_base.LICENSE /app/
# The explicitly offline rehearsal reuses the same recorded worker/resume proof
# as CI. Keep its small dependency closure; never copy credentials or a checkout.
COPY tests/base_gate4_dry_run.py tests/test_base_finish_training.py tests/test_b3_base_room.py /app/tests/
COPY tests/fixtures/base-atf/0925-ffl-list-complete.txt.gz /app/tests/fixtures/base-atf/0925-ffl-list-complete.txt.gz
RUN mkdir -p /app/tank/skills/ffl.ingest/1.0.1
RUN --mount=type=bind,target=/source,ro cp -L /source/${TANK_SOURCE}/tank/schema.sql /app/tank/schema.sql
RUN --mount=type=bind,target=/source,ro cp -L /source/${TANK_SOURCE}/tank/skills/ffl.ingest/1.0.1/run.py /app/tank/skills/ffl.ingest/1.0.1/run.py
COPY agents/base/app.py /app/agents/base/app.py
COPY agents/base/pipeline.py /app/pipeline.py
RUN --mount=type=bind,target=/source,ro cp -L /source/${TANK_SOURCE}/tank/base_source_scores.py /app/base_source_scores.py
COPY agents/base/room.py agents/base/record_exchange.py agents/base/exchange.sql /app/
COPY agents/base/base_brain.py /app/base_brain.py
COPY agents/base/base_gates_memory.py agents/base/base_brain_route.py agents/base/base_memory_api.py /app/
COPY agents/base/browser_evidence.py /app/browser_evidence.py
COPY agents/base/access_sources.py /app/access_sources.py
COPY agents/base/sources /app/sources
# Engine data files only (word lists, tables). Skill code stays in Skala.
# Every version's data is in the image; at runtime Base reads only the approved version's folder.
RUN --mount=type=bind,target=/source,ro cp -rL /source/${TANK_SOURCE}/tank/skills /tmp/skills
RUN mkdir -p /app/skills && cd /tmp/skills \
    && find . -path './*.profile/*/data/*.json' -exec cp --parents {} /app/skills/ \; \
    && rm -rf /tmp/skills
COPY agents/base/base_gold /app/base_gold
COPY agents/base/engines /app/engines
# Reuse the existing public-address validator; no second URL policy.
RUN --mount=type=bind,target=/source,ro cp -L /source/${TANK_SOURCE}/agents/_brain/security.py /app/reference_security.py
RUN chmod -R a+rX /app
USER agent
ENV AGENT_NAME=base \
    PYTHONPATH=/app:/app/tests \
    DATA_DIR=/data \
    SKILLS_DIR=/app/skills \
    PYTHONUNBUFFERED=1
# Fail the build if the production module closure is missing from this image.
RUN --network=none python -c "import training_day, savings, memo, recovery"
EXPOSE 8000
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000"]
