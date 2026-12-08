# Tervory's own Postgres for servers a and b (founder, 8 Dec 2026): the official image at the
# digest Tank already pins for postgres:16.15, plus pgBackRest (backups and the standby's WAL,
# from the PostgreSQL apt repository the official image already trusts) and the guard
# (db_guard.py: which server is primary, nightly backups, takeover). Built in CI only
# (server-release build-edge), never on a server.
FROM postgres:16.15@sha256:933463a6c8eba2b9f5cd414138738cd8d5519cd2c471214c222652f547a66a32
RUN apt-get update \
    && apt-get install -y --no-install-recommends pgbackrest python3 ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && install -d -o postgres -g postgres -m 0750 /var/log/pgbackrest /var/lib/pgbackrest /var/spool/pgbackrest \
    && rm -f /etc/pgbackrest.conf /etc/pgbackrest/pgbackrest.conf
COPY r2.py db_guard.py /opt/tervory/
ENV PGDATA=/var/lib/postgresql/data/pgdata \
    PGBACKREST_REPO1_TYPE=s3 \
    PGBACKREST_REPO1_S3_REGION=auto \
    PGBACKREST_REPO1_S3_URI_STYLE=path \
    PGBACKREST_REPO1_CIPHER_TYPE=aes-256-cbc \
    PGBACKREST_REPO1_RETENTION_FULL=14 \
    PGBACKREST_COMPRESS_TYPE=zst \
    PGBACKREST_PROCESS_MAX=2 \
    PGBACKREST_LOG_LEVEL_CONSOLE=warn \
    PGBACKREST_LOG_LEVEL_FILE=off \
    PGBACKREST_PG1_SOCKET_PATH=/var/run/postgresql \
    PGBACKREST_START_FAST=y \
    PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
# The servers run it as 999:999 (postgres) too; the guard also copes with root.
USER postgres
ENTRYPOINT ["python3", "/opt/tervory/db_guard.py"]
CMD ["start"]
HEALTHCHECK NONE
