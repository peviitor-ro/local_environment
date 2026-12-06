#!/bin/bash
set -euo pipefail
RUNSH_DIR=${1:?Missing script directory}
: "${LOCAL_USER:?Missing LOCAL_USER environment variable}"
: "${LOCAL_PASS:?Missing LOCAL_PASS environment variable}"
export LOCAL_USER LOCAL_PASS
[[ $EUID -ne 0 ]] || { echo "Run as your normal Linux user" >&2; exit 1; }
: "${PEVITOR_TARGET:?Run the main Linux installer}"
[[ "$PEVITOR_TARGET" == "$HOME/peviitor" ]] || { echo "Unexpected target" >&2; exit 1; }
CONTAINER_NAME=solr-container
LOCAL_BASE=http://localhost:8983/solr
source "$RUNSH_DIR/sync-solr-schema.sh"
if [[ -z ${SCHEMA_TMP:-} ]]; then
 SCHEMA_TMP=$(mktemp -d)
 trap 'rm -rf -- "$SCHEMA_TMP"' EXIT
 fetch_solr_version
 fetch_schemas
 docker pull "$SOLR_IMAGE"
fi
: "${PROD_VERSION:?Missing production version}" "${SOLR_IMAGE:?Missing production image}"
[[ "$SOLR_IMAGE" == "solr:$PROD_VERSION" ]] || { echo "Solr image/version mismatch" >&2; exit 1; }
volume="$PEVITOR_TARGET/solr/core/data"
mkdir -p "$volume"
docker run --rm --user 0:0 --entrypoint sh -v "$volume:/var/solr/data" "$SOLR_IMAGE" -c 'chown 8983:8983 /var/solr/data && chmod 775 /var/solr/data'
docker run --name "$CONTAINER_NAME" --network mynetwork --ip 172.168.0.10 --restart=always -d -p 127.0.0.1:8983:8983 -v "$volume:/var/solr/data" "$SOLR_IMAGE" solr-foreground --user-managed
local_solr_curl() {
 if [[ ${1:-} == authenticated ]]; then
  shift
  curl_auth "$LOCAL_USER" "$LOCAL_PASS" "$@"
 else
  curl -q "$@"
 fi
}
wait_solr() {
 for i in $(seq 1 90); do
  if local_solr_curl "$@" -fsS "$LOCAL_BASE/admin/info/system" >/dev/null 2>&1; then return 0; fi
  sleep 2
 done
 docker logs --tail 30 "$CONTAINER_NAME" >&2
 return 1
}
wait_solr
actual_version=$(curl -fsS "$LOCAL_BASE/admin/info/system?wt=json" | python3 -c 'import json,sys; print(json.load(sys.stdin)["lucene"]["solr-spec-version"])')
[[ "$actual_version" == "$PROD_VERSION" ]] || { echo "LOCAL version $actual_version differs from PROD $PROD_VERSION" >&2; exit 1; }
echo "PASS: Solr version $actual_version"
post_json() {
 curl -fsS -H 'Content-Type: application/json' --data "$2" "$1" | python3 -c 'import json,sys; assert json.load(sys.stdin)["responseHeader"]["status"]==0'
}
for core in job company; do
 echo "Installing schema for $core"
 install_schema "$core"
done
check_cores() {
 local_solr_curl "$@" -fsS "$LOCAL_BASE/admin/cores?action=STATUS&indexInfo=false&wt=json" | python3 -c 'import json,sys; r=json.load(sys.stdin); assert r["responseHeader"]["status"]==0; assert not r.get("initFailures"), r.get("initFailures"); assert set(r["status"])=={"job","company"}, list(r["status"]); print("PASS: exactly job and company")'
}
check_cores
# Preserve the existing suggestion handler, now based on the production title field.
post_json "$LOCAL_BASE/job/config" '{"add-searchcomponent":{"name":"suggest","class":"solr.SuggestComponent","suggester":{"name":"jobTitleSuggester","lookupImpl":"FuzzyLookupFactory","dictionaryImpl":"DocumentDictionaryFactory","field":"title","suggestAnalyzerFieldType":"text_general","buildOnCommit":"true","buildOnStartup":"false"}}}'
post_json "$LOCAL_BASE/job/config" '{"add-requesthandler":{"name":"/suggest","class":"solr.SearchHandler","startup":"lazy","defaults":{"suggest":"true","suggest.dictionary":"jobTitleSuggester","suggest.count":"10"},"components":["suggest"]}}'
# Generate the local security configuration without a fixed bootstrap password.
python3 - <<'PY' | docker exec -i "$CONTAINER_NAME" sh -c 'umask 077; cat > /var/solr/data/security.json'
import os,json,hashlib,base64
u=os.environ['LOCAL_USER']; p=os.environ['LOCAL_PASS'].encode(); salt=os.urandom(32)
b64=lambda x:base64.b64encode(x).decode()
cred=b64(hashlib.sha256(hashlib.sha256(salt+p).digest()).digest())+' '+b64(salt)
print(json.dumps({'authentication':{'class':'solr.BasicAuthPlugin','blockUnknown':True,'credentials':{u:cred}},'authorization':{'class':'solr.RuleBasedAuthorizationPlugin','permissions':[{'name':'all','role':'admin'}],'user-role':{u:'admin'}}}))
PY
docker restart "$CONTAINER_NAME"
wait_solr authenticated
check_cores authenticated
# Direct execution keeps progress visible and Ctrl+C reaches the Python process.
# The JMeter plan remains available for separate optional runs.
python3 -u "$RUNSH_DIR/migrate-local.py" --core all --noninteractive
printf 'Solr: %s\nUI: http://localhost:8081/\n' "$LOCAL_BASE"
