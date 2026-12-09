#!/usr/bin/env bash
set -euo pipefail

PG_VERSION="17"
CLUSTER_NAME="kubenivarak"
PG_PORT="55432"
PG_HOST="127.0.0.1"
DB_NAME="kubenivarak"
DB_USER="kubenivarak"
PG_CONFIG_BIN="/usr/lib/postgresql/17/bin/pg_config"

if [[ -z "${KUBENIVARAK_PG_PASSWORD:-}" ]]; then
  echo "ERROR: KUBENIVARAK_PG_PASSWORD must be set in the environment." >&2
  echo "Example: export KUBENIVARAK_PG_PASSWORD=\"$(openssl rand -base64 24 | tr -d '=+/' | cut -c1-24)\"" >&2
  exit 1
fi

dsn="postgresql://${DB_USER}:${KUBENIVARAK_PG_PASSWORD}@${PG_HOST}:${PG_PORT}/${DB_NAME}"

sudo -n apt-get update
sudo -n apt-get install -y postgresql-17 postgresql-17-pgvector postgresql-server-dev-17 postgresql-client-17

if ! sudo -n pg_lsclusters | awk '{print $1":"$2}' | grep -q "^${PG_VERSION}:${CLUSTER_NAME}$"; then
  sudo -n pg_createcluster "${PG_VERSION}" "${CLUSTER_NAME}" --start-conf=manual
fi

CONF_DIR="/etc/postgresql/${PG_VERSION}/${CLUSTER_NAME}"
sudo -n sed -i "s/^#\?port = .*/port = ${PG_PORT}/" "${CONF_DIR}/postgresql.conf"
if grep -q "^#\?listen_addresses" "${CONF_DIR}/postgresql.conf"; then
  sudo -n sed -i "s/^#\?listen_addresses = .*/listen_addresses = '127.0.0.1'/" "${CONF_DIR}/postgresql.conf"
else
  echo "listen_addresses = '127.0.0.1'" | sudo -n tee -a "${CONF_DIR}/postgresql.conf" >/dev/null
fi
if ! sudo -n grep -q "host\s\+all\s\+all\s\+127.0.0.1/32\s\+scram-sha-256" "${CONF_DIR}/pg_hba.conf"; then
  echo "host all all 127.0.0.1/32 scram-sha-256" | sudo -n tee -a "${CONF_DIR}/pg_hba.conf" >/dev/null
fi

sudo -n pg_ctlcluster "${PG_VERSION}" "${CLUSTER_NAME}" start || true
sudo -n pg_ctlcluster "${PG_VERSION}" "${CLUSTER_NAME}" restart

sudo -n -u postgres psql -p "${PG_PORT}" -v ON_ERROR_STOP=1 <<SQL
DO \$\$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '${DB_USER}') THEN
        CREATE ROLE ${DB_USER} LOGIN PASSWORD '${KUBENIVARAK_PG_PASSWORD}';
    ELSE
        ALTER ROLE ${DB_USER} LOGIN PASSWORD '${KUBENIVARAK_PG_PASSWORD}';
    END IF;
END
\$\$;
SQL

if ! sudo -n -u postgres psql -p "${PG_PORT}" -tAc "SELECT 1 FROM pg_database WHERE datname='${DB_NAME}'" | grep -q 1; then
  sudo -n -u postgres createdb -p "${PG_PORT}" -O "${DB_USER}" "${DB_NAME}"
fi

ensure_base_extensions() {
  sudo -n -u postgres psql -p "${PG_PORT}" -d "${DB_NAME}" -v ON_ERROR_STOP=1 -c "CREATE EXTENSION IF NOT EXISTS vector;"
}

pgmq_smoke_test() {
  psql "$dsn" -v ON_ERROR_STOP=1 <<'SQL'
SELECT pgmq.create('kk_probe_queue');
SELECT pgmq.send('kk_probe_queue', '{"check":"ok"}'::jsonb) AS msg_id \gset
SELECT (SELECT message FROM pgmq.read('kk_probe_queue', 30, 1) WHERE msg_id = :msg_id) AS msg;
SELECT pgmq.archive('kk_probe_queue', :msg_id);
SQL
}

ensure_clean_db_for_extension_install() {
  local has_schema
  local has_extension
  has_schema=$(psql "$dsn" -tAc "SELECT 1 FROM information_schema.schemata WHERE schema_name='pgmq'" || true)
  has_extension=$(psql "$dsn" -tAc "SELECT 1 FROM pg_extension WHERE extname='pgmq'" || true)

  if [[ "$has_schema" == *"1"* && "$has_extension" != *"1"* ]]; then
    sudo -n -u postgres psql -p "${PG_PORT}" -v ON_ERROR_STOP=1 <<SQL
SELECT pg_terminate_backend(pid)
FROM pg_stat_activity
WHERE datname = '${DB_NAME}' AND pid <> pg_backend_pid();
SQL
    sudo -n -u postgres dropdb -p "${PG_PORT}" --if-exists "${DB_NAME}"
    sudo -n -u postgres createdb -p "${PG_PORT}" -O "${DB_USER}" "${DB_NAME}"
    ensure_base_extensions
  fi
}

ensure_base_extensions

PGMQ_METHOD=""

# If already healthy, stop early (only when extension state is consistent).
if pgmq_smoke_test >/tmp/pgmq_smoke.out 2>/tmp/pgmq_smoke.err; then
  has_available_ext=$(psql "$dsn" -tAc "SELECT 1 FROM pg_available_extensions WHERE name='pgmq'" || true)
  has_installed_ext=$(psql "$dsn" -tAc "SELECT 1 FROM pg_extension WHERE extname='pgmq'" || true)
  if [[ "$has_available_ext" != *"1"* || "$has_installed_ext" == *"1"* ]]; then
    PGMQ_METHOD="existing-install"
  fi
fi

# Route (a): packaged extension
if [[ -z "${PGMQ_METHOD}" ]] && psql "$dsn" -tAc "SELECT 1 FROM pg_available_extensions WHERE name='pgmq'" | grep -q 1; then
  ensure_clean_db_for_extension_install
  psql "$dsn" -v ON_ERROR_STOP=1 -c "CREATE EXTENSION IF NOT EXISTS pgmq;"
  if pgmq_smoke_test >/tmp/pgmq_smoke.out 2>/tmp/pgmq_smoke.err; then
    PGMQ_METHOD="packaged-extension"
  fi
fi

# Route (b): source build/install from GitHub
if [[ -z "${PGMQ_METHOD}" ]]; then
  rm -rf /home/ubuntu/.tmp/pgmq-src
  mkdir -p /home/ubuntu/.tmp
  git clone --depth 1 https://github.com/tembo-io/pgmq.git /home/ubuntu/.tmp/pgmq-src

  if command -v cargo >/dev/null 2>&1; then
    cargo install cargo-pgrx >/tmp/pgmq_cargo_install.out 2>/tmp/pgmq_cargo_install.err || true
    (
      cd /home/ubuntu/.tmp/pgmq-src/pgmq-extension
      cargo pgrx install --release --pg-config "$PG_CONFIG_BIN"
    ) >/tmp/pgmq_build.out 2>/tmp/pgmq_build.err || true
  fi

  (
    cd /home/ubuntu/.tmp/pgmq-src/pgmq-extension
    make
    sudo -n make install PG_CONFIG="$PG_CONFIG_BIN"
  )

  if psql "$dsn" -tAc "SELECT 1 FROM pg_available_extensions WHERE name='pgmq'" | grep -q 1; then
    ensure_clean_db_for_extension_install
    psql "$dsn" -v ON_ERROR_STOP=1 -c "CREATE EXTENSION IF NOT EXISTS pgmq;"
    if pgmq_smoke_test >/tmp/pgmq_smoke.out 2>/tmp/pgmq_smoke.err; then
      PGMQ_METHOD="source-build"
    fi
  fi
fi

# Route (c): plain SQL install
if [[ -z "${PGMQ_METHOD}" ]]; then
  mkdir -p /home/ubuntu/.tmp
  curl -fsSL https://raw.githubusercontent.com/tembo-io/pgmq/main/pgmq-extension/sql/pgmq.sql -o /home/ubuntu/.tmp/pgmq.sql
  psql "$dsn" -v ON_ERROR_STOP=1 -f /home/ubuntu/.tmp/pgmq.sql
  if pgmq_smoke_test >/tmp/pgmq_smoke.out 2>/tmp/pgmq_smoke.err; then
    PGMQ_METHOD="plain-sql"
  fi
fi

if [[ -z "${PGMQ_METHOD}" ]]; then
  echo "ERROR: failed to install working pgmq via packaged extension, source build, or plain SQL." >&2
  exit 2
fi

echo "Postgres cluster ready: version=${PG_VERSION}, cluster=${CLUSTER_NAME}, host=${PG_HOST}, port=${PG_PORT}"
echo "Database: ${DB_NAME}, Role: ${DB_USER}"
echo "PGMQ install method: ${PGMQ_METHOD}"
echo "Export this DSN for tests:"
echo "export KUBENIVARAK_TEST_DATABASE_URL='${dsn}'"
