#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SVC_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
REPO_ROOT="$(cd "$SVC_DIR/../.." && pwd)"
GO_BIN="${GO_BIN:-/home/debian/go/pkg/mod/golang.org/toolchain@v0.0.1-go1.27.1.linux-amd64/bin/go}"
if ! command -v "$GO_BIN" >/dev/null 2>&1; then
  GO_BIN="go"
fi

PG_CONTAINER="hs-all-pg-$$"
CH_CONTAINER="hs-all-ch-$$"
WORK_DIR="$(mktemp -d /tmp/hs-all-stages.XXXXXX)"

cleanup() {
  docker rm -f "$PG_CONTAINER" "$CH_CONTAINER" >/dev/null 2>&1 || true
  rm -rf "$WORK_DIR"
}
trap cleanup EXIT

echo "[1/6] Starting ephemeral PostgreSQL 17 and ClickHouse 24.12 containers..."
docker run -d --rm --name "$PG_CONTAINER" \
  -e POSTGRES_USER=hs_test -e POSTGRES_PASSWORD=hs_test -e POSTGRES_DB=hs_test \
  -p 127.0.0.1:0:5432 postgres:17-alpine >/dev/null

docker run -d --rm --name "$CH_CONTAINER" \
  -e CLICKHOUSE_DB=default -e CLICKHOUSE_USER=default -e CLICKHOUSE_DEFAULT_ACCESS_MANAGEMENT=1 \
  -p 127.0.0.1:0:9000 -p 127.0.0.1:0:8123 clickhouse/clickhouse-server:24.12-alpine >/dev/null

PG_PORT="$(docker port "$PG_CONTAINER" 5432/tcp | head -n1 | awk -F: '{print $NF}')"
CH_PORT="$(docker port "$CH_CONTAINER" 9000/tcp | head -n1 | awk -F: '{print $NF}')"
CH_HTTP_PORT="$(docker port "$CH_CONTAINER" 8123/tcp | head -n1 | awk -F: '{print $NF}')"

PG_URL="postgres://hs_test:hs_test@127.0.0.1:${PG_PORT}/hs_test?sslmode=disable"
CH_ADDR="127.0.0.1:${CH_PORT}"

for _ in $(seq 1 40); do
  if docker exec "$PG_CONTAINER" pg_isready -U hs_test -d hs_test >/dev/null 2>&1; then
    break
  fi
  sleep 0.25
done
for _ in $(seq 1 40); do
  if curl -fsS "http://127.0.0.1:${CH_HTTP_PORT}/ping" >/dev/null 2>&1; then
    break
  fi
  sleep 0.25
done

echo "[2/6] Building hs-api binary & checking go vet..."
(cd "$SVC_DIR" && "$GO_BIN" vet ./... && make GO="$GO_BIN" build >/dev/null)

echo "[3/6] Applying ALL PostgreSQL (001..004) & ClickHouse (001..002) migrations..."
"$SVC_DIR/bin/hs-api" migrate \
  --dir "$SVC_DIR/migrations" \
  --postgres-url "$PG_URL" \
  --clickhouse-addr "$CH_ADDR"

echo "[4/6] Running FULL Go -race test suite (Stages 1–7 + Disaster Recovery Drill)..."
(cd "$SVC_DIR" && \
  HS_TEST_POSTGRES_URL="$PG_URL" \
  HS_TEST_CLICKHOUSE_ADDR="$CH_ADDR" \
  "$GO_BIN" test -race -count=1 -v ./...)

echo "[5/6] Running live Nginx 1.30.6 canary & safe-rollback rehearsal..."
PYTHONPATH="$REPO_ROOT" "$REPO_ROOT/.venv/bin/python" "$SCRIPT_DIR/rehearse_nginx_pilot.py" \
  --work-dir "$WORK_DIR/nginx-rehearsal" \
  --hs-api-bin "$SVC_DIR/bin/hs-api" \
  --clickhouse-addr "$CH_ADDR" \
  --postgres-url "$PG_URL" \
  --python-bin "$REPO_ROOT/.venv/bin/python"

echo "[6/6] Running 50,000-row A/B/C byte-parity & latency verification..."
PYTHONPATH="$REPO_ROOT" "$REPO_ROOT/.venv/bin/python" "$SCRIPT_DIR/bench_pilot_abc.py" \
  --work-dir "$WORK_DIR/abc-bench" \
  --hs-api-bin "$SVC_DIR/bin/hs-api" \
  --clickhouse-addr "$CH_ADDR" \
  --postgres-url "$PG_URL" \
  --rows 50000 \
  --runs 15
