# Edge helpers for the new servers: the crawler egress proxy and the Postgres relay.
# Standard library only, no packages installed. Built in CI (server-release.yml), never on a server.
FROM python:3.12.15-slim-bookworm@sha256:57d96f71de145a98e7ceca18ee4ade77bba4103a33a72dfaea026b23625c6bf0
WORKDIR /app
COPY egress_proxy.py pg_relay.py ./
RUN useradd --system --no-create-home edge
USER edge
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
CMD ["python", "egress_proxy.py"]
