#!/bin/bash
# Source this file from run.sh / solr-auth.sh.
prod_base=https://solr.peviitor.ro/solr
# Pass Basic Auth through curl's stdin configuration rather than process argv.
# Call only with trusted fixed endpoints; no redirect following for auth requests.
curl_auth() {
  local user="$1" pass="$2" credential
  shift 2
  if [[ -z "$user" || -z "$pass" || "$user" == *:* || "$user$pass" == *$'\n'* || "$user$pass" == *$'\r'* ]]; then
    echo 'Invalid Basic Auth credentials' >&2; return 1
  fi
  credential="$user:$pass"
  credential=${credential//\\/\\\\}
  credential=${credential//\"/\\\"}
  credential=${credential//$'\t'/\\t}
  credential=${credential//$'\v'/\\v}
  printf 'user = "%s"\n' "$credential" | curl -q --config - "$@"
}
# Resolve the exact production release before any local destructive operations.
fetch_solr_version() {
  : "${PROD_USER:?Set PROD_USER}" "${PROD_PASS:?Set PROD_PASS}"
  PROD_VERSION=$(curl_auth "$PROD_USER" "$PROD_PASS" -fsS --connect-timeout 15 --max-time 120 \
    "$prod_base/admin/info/system?wt=json" | \
    python3 -c 'import json,re,sys; v=json.load(sys.stdin)["lucene"]["solr-spec-version"]; assert re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+",v), "Unsupported Solr release: "+v; print(v)') || return 1
  SOLR_IMAGE="solr:$PROD_VERSION"
  export PROD_VERSION SOLR_IMAGE
  printf 'PROD Solr version: %s; local image: %s\n' "$PROD_VERSION" "$SOLR_IMAGE"
}
fetch_schemas() {
  : "${PROD_USER:?Set PROD_USER}" "${PROD_PASS:?Set PROD_PASS}"
  for core in job company; do
    curl_auth "$PROD_USER" "$PROD_PASS" -fsS --connect-timeout 15 --max-time 120 "$prod_base/$core/schema?wt=schema.xml" -o "$SCHEMA_TMP/$core.xml" || return 1
    curl_auth "$PROD_USER" "$PROD_PASS" -fsS --connect-timeout 15 --max-time 120 "$prod_base/$core/schema?wt=json" -o "$SCHEMA_TMP/$core.json" || return 1
    python3 - "$SCHEMA_TMP" "$core" <<'PY' || return 1
import sys,json,xml.etree.ElementTree as ET
from pathlib import Path
p=Path(sys.argv[1]); c=sys.argv[2]; s=json.loads((p/(c+'.json')).read_text())['schema']; r=ET.parse(p/(c+'.xml')).getroot()
assert r.tag=='schema' and r.findtext('uniqueKey')==s['uniqueKey']
for tag,key,attr in [('field','fields','name'),('fieldType','fieldTypes','name'),('dynamicField','dynamicFields','name')]:
 assert sorted(x.attrib[attr] for x in r.findall('.//'+tag))==sorted(x[attr] for x in s[key]), (c,key)
PY
  done
}
install_schema() {
  local core=$1 path="/var/solr/data/$1"
  docker exec "$CONTAINER_NAME" test ! -e "$path" || return 1
  docker exec "$CONTAINER_NAME" mkdir -p "$path/conf" || return 1
  docker exec "$CONTAINER_NAME" cp -R /opt/solr/server/solr/configsets/_default/conf/. "$path/conf/" || return 1
  docker exec "$CONTAINER_NAME" rm -f "$path/conf/managed-schema" "$path/conf/managed-schema.xml" "$path/conf/schema.xml" || return 1
  docker cp "$SCHEMA_TMP/$core.xml" "$CONTAINER_NAME:$path/conf/managed-schema.xml" || return 1
  docker exec -u root "$CONTAINER_NAME" chown -R solr:solr "$path" || return 1
  curl -fsS --get "$LOCAL_BASE/admin/cores" --data-urlencode action=CREATE --data-urlencode "name=$core" --data-urlencode "instanceDir=$path" --data-urlencode wt=json | python3 -c 'import json,sys; assert json.load(sys.stdin)["responseHeader"]["status"]==0' || return 1
  curl -fsS -H 'Content-Type: application/json' --data '{"set-user-property":{"update.autoCreateFields":false}}' "$LOCAL_BASE/$core/config" | python3 -c 'import json,sys; assert json.load(sys.stdin)["responseHeader"]["status"]==0' || return 1
  curl -fsS "$LOCAL_BASE/$core/schema?wt=json" -o "$SCHEMA_TMP/$core.local.json" || return 1
  python3 - "$SCHEMA_TMP/$core.json" "$SCHEMA_TMP/$core.local.json" <<'PY' || return 1
import json,sys
from pathlib import Path
a,b=[json.loads(Path(p).read_text())['schema'] for p in sys.argv[1:]]
for s in (a,b):
 for k in ('fields','fieldTypes','copyFields'):
  s[k]=sorted(s[k],key=lambda x:json.dumps(x,sort_keys=True))
if a!=b:
 raise SystemExit('Schema mismatch: '+', '.join(k for k in a.keys()|b.keys() if a.get(k)!=b.get(k)))
print('Schema verified against production snapshot')
PY
}
