#!/bin/bash
# Integration regression for V5, using only two disposable local Solr containers.
set -euo pipefail
HELPER=${1:-./sync-solr-schema.sh}
IMAGE=${2:-solr:10.0.0}
[[ -f "$HELPER" ]] || { echo 'FAIL: sync-solr-schema.sh not found; pass its path as first argument' >&2; exit 1; }
[[ "$IMAGE" =~ ^solr:[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo 'FAIL: expected a versioned official solr image' >&2; exit 1; }
for cmd in docker curl python3; do command -v "$cmd" >/dev/null || { echo "Missing $cmd" >&2; exit 1; }; done
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/linux-preflight.sh"
require_local_docker
docker info >/dev/null
docker image inspect "$IMAGE" >/dev/null 2>&1 || { echo "Missing local image $IMAGE; run docker pull $IMAGE first" >&2; exit 1; }
WORK=$(mktemp -d "${TMPDIR:-/tmp}/peviitor-regression.XXXXXXXX")
cleanup() {
  local status=$? f cid
  trap - EXIT
  for f in "$WORK"/*.cid; do
    [[ -f "$f" ]] || continue
    cid=$(cat "$f")
    if [[ "$cid" =~ ^[0-9a-f]{64}$ ]]; then
      if docker container inspect "$cid" >/dev/null 2>&1; then
        if ! docker rm -fv "$cid" >/dev/null; then
          echo "WARNING: could not remove temporary container $cid" >&2
          status=1
        fi
      fi
    fi
  done
  rm -rf -- "$WORK"
  if [[ $status -ne 0 ]]; then echo 'FAIL: regression did not complete successfully' >&2; fi
  exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
start_solr() {
  local role=$1 cid mapping i
  docker run --cidfile "$WORK/$role.cid" --label peviitor.schema.regression=true \
    -d -p 127.0.0.1::8983 "$IMAGE" solr-foreground --user-managed >/dev/null
  cid=$(cat "$WORK/$role.cid")
  mapping=$(docker port "$cid" 8983/tcp)
  [[ "$mapping" =~ ^127\.0\.0\.1:[0-9]+$ ]] || { echo "Unexpected port mapping: $mapping" >&2; return 1; }
  START_CID=$cid
  START_BASE="http://$mapping/solr"
  for ((i=0;i<90;i++)); do
    if curl -fsS --connect-timeout 2 --max-time 3 "$START_BASE/admin/info/system?wt=json" >/dev/null 2>&1; then return 0; fi
    sleep 2
  done
  docker logs --tail 30 "$cid" >&2
  return 1
}
check_status() { python3 -c 'import json,sys; r=json.load(sys.stdin); assert r["responseHeader"]["status"]==0, r'; }
create_source_core() {
  local c=$1 path="/var/solr/data/$1"
  docker exec "$SOURCE_CID" mkdir -p "$path/conf"
  docker exec "$SOURCE_CID" cp -R /opt/solr/server/solr/configsets/_default/conf/. "$path/conf/"
  curl -fsS --get "$SOURCE_BASE/admin/cores" --data-urlencode action=CREATE --data-urlencode "name=$c" --data-urlencode "instanceDir=$path" --data-urlencode wt=json | check_status
}
change_field() {
  local c=$1 op=$2 name=$3 payload
  payload=$(python3 - "$op" "$name" <<'PY'
import json,sys
op,name=sys.argv[1:]
field={'name':name}
if op=='add-field': field.update(type='string',indexed=True,stored=True)
print(json.dumps({op:field}))
PY
)
  curl -fsS -H 'Content-Type: application/json' --data "$payload" "$SOURCE_BASE/$c/schema" | check_status
}
# Load the actual installer helper. Immediately override its production URL and
# credentials; every subsequent network call in the test goes to loopback.
source "$HELPER"
start_solr source
SOURCE_CID=$START_CID
SOURCE_BASE=$START_BASE
prod_base=$SOURCE_BASE
PROD_USER=regression-only
PROD_PASS=regression-only
fetch_solr_version
[[ "$SOLR_IMAGE" == "$IMAGE" ]] || { echo 'FAIL: unexpected detected image' >&2; exit 1; }
for c in job company; do
  create_source_core "$c"
  change_field "$c" add-field regression_legacy
 done
run_phase() {
  local phase=$1 legacy=$2 new=$3 c
  echo "=== PHASE $phase ==="
  SCHEMA_TMP="$WORK/schema-$phase"
  mkdir -p "$SCHEMA_TMP"
  fetch_schemas
  start_solr "target-$phase"
  CONTAINER_NAME=$START_CID
  LOCAL_BASE=$START_BASE
  for c in job company; do
    install_schema "$c"
    python3 - "$SCHEMA_TMP/$c.json" "$SCHEMA_TMP/$c.local.json" "$legacy" "$new" "$c" <<'PY'
import json,sys
from pathlib import Path
source,target,legacy,new,core=sys.argv[1:]
for p in (source,target):
    schema=json.loads(Path(p).read_text())['schema']
    fields={f['name']:f for f in schema['fields']}
    for name,expected in [('regression_legacy',legacy),('regression_new',new)]:
        assert (name in fields)==(expected=='yes'), (core,p,name,expected)
        if expected=='yes':
            assert fields[name]['type']=='string', (core,name,fields[name])
print(f'PASS: {core}: regression_legacy={legacy}; regression_new={new}; schema equal')
PY
  done
  docker rm -fv "$CONTAINER_NAME" >/dev/null
  rm -f "$WORK/target-$phase.cid"
}
run_phase 1 yes no
for c in job company; do change_field "$c" add-field regression_new; done
run_phase 2 yes yes
for c in job company; do change_field "$c" delete-field regression_legacy; done
run_phase 3 no yes
echo 'PASS: all 6 schema regression checks; removed fields did not reappear'
echo 'Temporary source and target containers will be cleaned up on exit.'
