FROM python:3.12-slim@sha256:191083cdf6c7bda8c76158983163ead5d5cf7b77cf3033e805bb0f5296f51b4b AS room
WORKDIR /app
COPY _chassis/requirements.txt .
COPY ghost/requirements.txt ghost-requirements.txt
RUN pip install --no-cache-dir -r requirements.txt -r ghost-requirements.txt \
    && useradd --create-home --uid 1000 agent \
    && mkdir -p /data && chown agent:agent /data
# Watch startup imports the shared tenant-memory client.
COPY _chassis/chassis /app/chassis
# Same unmodified SMTP sender Tiger uses; no Rig product code is invoked.
COPY rig/rigbox/reserve.py /app/agents/rig/rigbox/reserve.py
COPY ghost /app/ghost
COPY rig/docker-compose.room.yml /app/ghost/docker-compose.room.yml
USER agent
ENV AGENT_NAME=ghost DATA_DIR=/data PYTHONUNBUFFERED=1
EXPOSE 8000
CMD ["uvicorn", "ghost.app:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]

# Only the separate Rig lifecycle service uses this provider.
FROM room AS rig-lifecycle
COPY tisan/promotion.py /app/agents/tisan/promotion.py

FROM room AS runtime
