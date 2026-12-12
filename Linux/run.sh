#!/bin/bash
# PeViitor test environment (Linux / macOS, standalone Solr).
# ./run.sh           fetch PROD, fall back to last verified local export
# ./run.sh --offline use last verified export, without contacting PROD
# ./run.sh --resume  retry a complete staged export without contacting PROD
set -euo pipefail
set +x
umask 077
export LC_ALL=C
PROD=https://solr.peviitor.ro/solr
LOCAL=http://127.0.0.1:8983/solr
TARGET="$HOME/peviitor"
BACKUP="$HOME/peviitor-backup"
CORES=(job company)
MODE=online
FRONTEND_PORT=${FRONTEND_PORT:-8081}
[[ "$FRONTEND_PORT" == 8081 || "$FRONTEND_PORT" == 8082 ]] || { echo "FRONTEND_PORT must be 8081 or 8082" >&2; exit 1; }
case "${1:-}" in '') ;; --offline) MODE=offline;; --resume) MODE=resume;; *) echo 'Usage: ./run.sh [--offline|--resume]' >&2; exit 1;; esac
[[ $# -le 1 ]] || exit 1
fail() { echo "ERROR: $*" >&2; exit 1; }
log() { printf '%s\n' "$*" >&2; }

# Keep credentials out of command arguments; do not follow authenticated redirects.
auth_curl() {
    local credential="$1:$2"; shift 2
    credential=${credential//\\/\\\\}; credential=${credential//\"/\\\"}
    printf 'user = "%s"\n' "$credential" | curl -q --config - -fsS --connect-timeout 15 --max-time 120 "$@"
}
prod_get() { local path="$1"; shift; auth_curl "$PROD_USER" "$PROD_PASS" --get "$PROD/$path" "$@"; }
local_get() { local path="$1"; shift; auth_curl "$LOCAL_USER" "$LOCAL_PASS" --noproxy '*' --get "$LOCAL/$path" "$@"; }
local_post() { local path="$1"; shift; auth_curl "$LOCAL_USER" "$LOCAL_PASS" --noproxy '*' -H 'Content-Type: application/json' "$LOCAL/$path" "$@" | jq -e '.responseHeader.status == 0' >/dev/null; }
json_ok() { jq -e '.responseHeader.status == 0 and (.responseHeader.partialResults == null or .responseHeader.partialResults == false or .responseHeader.partialResults == "false")' "$1" >/dev/null; }
schema_normalize() { jq -Se '.schema | select(type=="object") | .fields |= sort_by(.name) | .fieldTypes |= sort_by(.name) | .copyFields |= sort_by(.)' "$1"; }
count_docs() {
    "$1" "$2/select" --data-urlencode 'q=*:*' --data-urlencode rows=0 --data-urlencode wt=json |
        jq -er 'select(.responseHeader.status==0 and (.responseHeader.partialResults==null or .responseHeader.partialResults==false or .responseHeader.partialResults=="false") and .response.numFoundExact!=false) | .response.numFound | select(type=="number" and .>=0 and floor==.)'
}

# Stage the two cores completely before touching the current installation.
# fl=* exports retrievable fields; remove generated copyField targets and internal fields.
fetch_core() {
    local core="$1" dest="$2/$1" key before after cursor='*' next n total=0 page=0 observed
    mkdir -p "$dest" || return 1
    prod_get "$core/schema" --data-urlencode wt=schema.xml > "$dest/schema.xml" || return 1
    prod_get "$core/schema" --data-urlencode wt=json > "$dest/schema.json" || return 1
    json_ok "$dest/schema.json" || return 1
    key=$(jq -er '.schema.uniqueKey | select(type=="string" and length>0)' "$dest/schema.json") || return 1
    [[ "$key" =~ ^[A-Za-z0-9_.-]+$ ]] || return 1
    before=$(count_docs prod_get "$core") || return 1
    # A test-data export should never replace a good cache with an empty core.
    [[ "$before" -gt 0 ]] || { log "$core: refusing empty PROD export"; return 1; }
    : > "$dest/documents.ndjson" || return 1
    while :; do
        page=$((page+1)); [[ $page -le 100000 ]] || return 1
        prod_get "$core/select" --data-urlencode 'q=*:*' --data-urlencode rows=1000 \
            --data-urlencode "sort=$key asc" --data-urlencode 'fl=*' --data-urlencode "cursorMark=$cursor" --data-urlencode wt=json > "$dest/page.json" || return 1
        json_ok "$dest/page.json" || return 1
        observed=$(jq -er 'select(.response.numFoundExact!=false) | .response.numFound | select(type=="number")' "$dest/page.json") || return 1
        [[ "$observed" == "$before" ]] || { log "$core: PROD count changed; export discarded"; return 1; }
        n=$(jq -er '.response.docs | select(type=="array") | length' "$dest/page.json") || return 1
        next=$(jq -er '.nextCursorMark | select(type=="string" and length>0)' "$dest/page.json") || return 1
        if [[ "$next" == "$cursor" ]]; then [[ "$n" == 0 ]] || return 1; break; fi
        [[ "$n" -gt 0 ]] || return 1
        jq -c --arg key "$key" --slurpfile schema "$dest/schema.json" '
          def matches($name;$pattern): ($pattern|split("*")) as $p |
            if ($p|length)==1 then $name==$pattern
            elif ($p|length)==2 then ($name|startswith($p[0])) and ($name|endswith($p[1]))
            else error("Unsupported copyField wildcard") end;
          ($schema[0].schema.copyFields // [] | map(.dest)) as $targets |
          .response.docs[] | if (.[ $key ] | type)!="string" or .[$key]=="" then error("Missing string uniqueKey") else . end |
          with_entries(.key as $name | select($name==$key or
            (((["_version_","_root_","_nest_path_","_text_"]|index($name))==null) and (any($targets[]; matches($name;.))|not))))
        ' "$dest/page.json" >> "$dest/documents.ndjson" || return 1
        total=$((total+n)); [[ "$total" -le "$before" ]] || return 1
        cursor="$next"
        if [[ $((page % 25)) == 1 ]]; then log "$core: $total / $before downloaded"; fi
    done
    after=$(count_docs prod_get "$core") || return 1
    [[ "$before" == "$after" && "$total" == "$before" ]] || { log "$core: incomplete or moving export"; return 1; }
    jq -c --arg key "$key" '.[$key]' "$dest/documents.ndjson" | sort -u > "$dest/keys.tmp" || return 1
    [[ $(wc -l < "$dest/keys.tmp" | tr -d '[:space:]') == "$total" ]] || { log "$core: duplicate IDs"; return 1; }
    prod_get "$core/schema" --data-urlencode wt=json > "$dest/schema.after" || return 1
    json_ok "$dest/schema.after" || return 1
    schema_normalize "$dest/schema.json" > "$dest/schema.norm" || return 1
    schema_normalize "$dest/schema.after" > "$dest/schema.after.norm" || return 1
    cmp -s "$dest/schema.norm" "$dest/schema.after.norm" || { log "$core: schema changed during export"; return 1; }
    printf '%s\n' "$total" > "$dest/count.txt" || return 1
    rm -f "$dest/page.json" "$dest/keys.tmp" "$dest/schema.after" "$dest/schema.norm" "$dest/schema.after.norm" || return 1
    log "$core: export staged ($total unique documents)"
}
checksum() { (cd "$1" && shasum -a 256 version.txt job/schema.xml job/schema.json job/documents.ndjson job/count.txt company/schema.xml company/schema.json company/documents.ndjson company/count.txt); }
fetch_snapshot() {
    local dir="$1" core version final
    version=$(prod_get admin/info/system --data-urlencode wt=json | jq -er '.lucene["solr-spec-version"]') || return 1
    [[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || return 1
    printf '%s\n' "$version" > "$dir/version.txt" || return 1
    for core in "${CORES[@]}"; do fetch_core "$core" "$dir" || return 1; done
    final=$(prod_get admin/info/system --data-urlencode wt=json | jq -er '.lucene["solr-spec-version"]') || return 1
    [[ "$final" == "$version" ]] || return 1
    # Recheck both schemas at the end of the export.
    for core in "${CORES[@]}"; do
        prod_get "$core/schema" --data-urlencode wt=json > "$dir/recheck.json" || return 1
        json_ok "$dir/recheck.json" || return 1
        schema_normalize "$dir/recheck.json" > "$dir/recheck.norm" || return 1
        schema_normalize "$dir/$core/schema.json" > "$dir/expected.norm" || return 1
        cmp -s "$dir/recheck.norm" "$dir/expected.norm" || return 1
    done
    rm -f "$dir/recheck.json" "$dir/recheck.norm" "$dir/expected.norm" || return 1
    checksum "$dir" > "$dir/SHA256SUMS" || return 1
}
last_snapshot() {
    local name dir prefix="${1:-snapshot}"
    # Newest intact export first; pending exports are selected only by --resume.
    while IFS= read -r name; do
        [[ "$name" =~ ^${prefix}-[0-9]{8}T[0-9]{6}Z-[A-Za-z0-9]+$ ]] || continue
        dir="$BACKUP/$name"
        [[ -d "$dir" && ! -L "$dir" ]] || continue
        # Compare computed manifest, rather than trusting manifest filenames.
        if checksum "$dir" > "$WORK/cache-check" && cmp -s "$dir/SHA256SUMS" "$WORK/cache-check"; then
            printf '%s\n' "$dir"; return 0
        fi
        log "Ignoring damaged snapshot: $name"
    done < <(for dir in "$BACKUP"/"$prefix"-*; do printf '%s\n' "${dir##*/}"; done | sort -r)
    return 1
}

# Use the matching Solr image and default configset, replacing only the schema.
install_core() {
    local core="$1" dir="$SNAPSHOT/$1" path="/var/solr/data/$1" batch expected actual batches=0
    docker exec solr-container mkdir -p "$path/conf"
    docker exec solr-container cp -R /opt/solr/server/solr/configsets/_default/conf/. "$path/conf/"
    docker exec solr-container rm -f "$path/conf/managed-schema" "$path/conf/managed-schema.xml" "$path/conf/schema.xml"
    docker cp "$dir/schema.xml" "solr-container:$path/conf/managed-schema.xml"
    docker exec -u root solr-container chown -R solr:solr "$path"
    local_get admin/cores --data-urlencode action=CREATE --data-urlencode "name=$core" --data-urlencode "instanceDir=$path" --data-urlencode wt=json | jq -e '.responseHeader.status==0' >/dev/null
    local_post "$core/config" --data '{"set-user-property":{"update.autoCreateFields":false}}'
    local_get "$core/schema" --data-urlencode wt=json > "$WORK/local-schema.json"
    schema_normalize "$dir/schema.json" > "$WORK/expected.norm"
    schema_normalize "$WORK/local-schema.json" > "$WORK/actual.norm"
    cmp -s "$WORK/expected.norm" "$WORK/actual.norm" || fail "$core: LOCAL schema differs from export"
    log "$core: schema matches saved PROD schema"
    expected=$(cat "$dir/count.txt")
    log "$core: importing $expected documents"
    mkdir -p "$WORK/batches"
    split -a 5 -l 1000 "$dir/documents.ndjson" "$WORK/batches/page-"
    for batch in "$WORK/batches/"page-*; do
        jq -s '.' "$batch" > "$WORK/batch.json"
        local_post "$core/update?overwrite=true&wt=json" --data-binary "@$WORK/batch.json"
        batches=$((batches+1))
        if [[ $((batches % 25)) == 1 ]]; then log "$core: $batches batches sent (up to 1000 documents per batch)"; fi
    done
    local_post "$core/update?wt=json" --data '{"commit":{}}'
    actual=$(count_docs local_get "$core")
    [[ "$actual" == "$expected" ]] || fail "$core: expected $expected documents, got $actual"
    rm -rf "$WORK/batches"
    log "$core: $actual documents imported"
}

main() {
    local os endpoint version image apache build_url repo_dir old id fresh=0 auth_hash salt digest c status
    [[ $EUID -ne 0 ]] || fail 'Run as your normal user, not root.'
    [[ "$HOME" == /* && "$HOME" != / && ! -L "$TARGET" && ! -L "$BACKUP" ]] || fail 'Unsafe target or backup directory.'
    repo_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)
    [[ "$repo_dir" != "$TARGET" && "$repo_dir" != "$TARGET/"* ]] || fail 'Keep the installer outside ~/peviitor.'
    for c in curl jq docker git unzip openssl shasum; do command -v "$c" >/dev/null || fail "Missing dependency: $c"; done
    os=$(uname -s); case "$os" in Linux|Darwin) ;; *) fail 'Linux/macOS only';; esac
    [[ -z ${DOCKER_HOST:-} && -z ${DOCKER_CONTEXT:-} ]] || fail 'Unset DOCKER_HOST and DOCKER_CONTEXT.'
    endpoint=$(docker context inspect --format '{{.Endpoints.docker.Host}}' "$(docker context show)")
    case "$endpoint" in unix:///var/run/docker.sock|unix:///run/docker.sock|"unix://$HOME/.docker/run/docker.sock") ;; *) fail 'Select a local Docker Engine / Desktop context.';; esac
    docker info >/dev/null || fail 'Start Docker first.'
    case "$(docker info --format '{{.Architecture}}')" in aarch64|arm64) apache=alexstefan1702/php-apache-arm;; x86_64|amd64) apache=alexstefan1702/php-apache;; *) fail 'Unsupported Docker architecture';; esac
    mkdir -p "$BACKUP"; chmod 700 "$BACKUP"
    mkdir "$BACKUP/.lock" 2>/dev/null || fail 'Another installer is running (or a stale ~/peviitor-backup/.lock exists).'
    WORK=''; STAGE=''
    trap 'rc=$?; [[ -z "$WORK" ]] || rm -rf -- "$WORK"; [[ -z "$STAGE" ]] || rm -rf -- "$STAGE"; rmdir "$BACKUP/.lock"; if [[ $rc != 0 ]]; then echo "Installation failed; previous verified backups and completed pending exports retained. Use --resume if a pending export exists." >&2; fi' EXIT
    trap 'exit 130' INT; trap 'exit 143' TERM
    WORK=$(mktemp -d "$BACKUP/.work.XXXXXXXX")
    unset PROD_USER PROD_PASS LOCAL_USER LOCAL_PASS
    # Validate local credentials before a potentially large PROD export.
    while :; do
        read -r -p 'LOCAL Solr username: ' LOCAL_USER || fail 'Input cancelled'
        IFS= read -r -s -p 'LOCAL Solr password (15+ characters): ' LOCAL_PASS || fail 'Input cancelled'; echo
        if [[ "$LOCAL_USER" =~ ^[A-Za-z0-9._-]+$ && ${#LOCAL_PASS} -ge 15 && "$LOCAL_PASS" != *[[:cntrl:]]* && "$LOCAL_PASS" != [[:space:]]* && "$LOCAL_PASS" != *[[:space:]] ]]; then break; fi
        log 'Invalid LOCAL credentials. Username: letters, digits, dot, underscore or hyphen; password: 15+ characters, no leading/trailing whitespace or control characters. Try again.'
    done
    # BasicAuthPlugin expects base64(SHA256(SHA256(salt+password))) + base64(salt).
    openssl rand 32 > "$WORK/salt"
    salt=$(openssl base64 -A -in "$WORK/salt")
    digest=$({ cat "$WORK/salt"; printf '%s' "$LOCAL_PASS"; } | openssl dgst -sha256 -binary | openssl dgst -sha256 -binary | openssl base64 -A)
    auth_hash="$digest $salt"
    printf '%s' "$auth_hash" | jq -Rs --arg u "$LOCAL_USER" '{authentication:{class:"solr.BasicAuthPlugin",blockUnknown:true,credentials:{($u):.}},authorization:{class:"solr.RuleBasedAuthorizationPlugin",permissions:[{name:"all",role:"admin"}],"user-role":{($u):"admin"}}}' > "$WORK/security.json"
    jq -e --arg u "$LOCAL_USER" '(.authentication.credentials[$u]|type=="string") and .authorization["user-role"][$u]=="admin" and .authentication.blockUnknown==true' "$WORK/security.json" >/dev/null
    unset auth_hash salt digest
    rm -f "$WORK/salt"
    if [[ "$MODE" == online ]]; then
        read -r -p 'PROD username: ' PROD_USER
        IFS= read -r -s -p 'PROD password: ' PROD_PASS; echo
        [[ -n "$PROD_USER" && -n "$PROD_PASS" && "$PROD_USER" != *:* && "$PROD_USER$PROD_PASS" != *[[:cntrl:]]* ]] || fail 'Invalid PROD credentials'
        STAGE=$(mktemp -d "$BACKUP/.staging.XXXXXXXX")
        if fetch_snapshot "$STAGE"; then
            id="pending-$(date -u +%Y%m%dT%H%M%SZ)-${STAGE##*.}"
            mv "$STAGE" "$BACKUP/$id"
            SNAPSHOT="$BACKUP/$id"; STAGE=''; fresh=1
            log "Complete export retained for retry: $SNAPSHOT"

        else log 'WARNING: PROD export failed. Trying the last verified test-data copy.'; SNAPSHOT=$(last_snapshot) || fail 'No valid cached export; existing installation unchanged.'; fi
        unset PROD_USER PROD_PASS
    elif [[ "$MODE" == resume ]]; then
        SNAPSHOT=$(last_snapshot pending) || fail 'No intact pending export; use ./run.sh or --offline.'
        fresh=1
        log 'Resuming a complete saved export, not current PROD.'
    else
        SNAPSHOT=$(last_snapshot) || fail 'No valid cached export; existing installation unchanged.'
    fi
    version=$(cat "$SNAPSHOT/version.txt"); [[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || fail 'Invalid cached Solr version'
    image="solr:$version"
    log "Using $SNAPSHOT (Solr $version)"
    if [[ "$fresh" == 0 ]]; then log 'WARNING: using saved test data, not current PROD.'; fi
    # Images and frontend/API downloads still need Internet unless already available.
    docker image inspect "$image" >/dev/null 2>&1 || docker pull "$image"
    docker image inspect "$apache" >/dev/null 2>&1 || docker pull "$apache"
    build_url=$(curl -q -fsSL --connect-timeout 15 --max-time 120 https://api.github.com/repos/peviitor-ro/search-engine/releases/latest | jq -er '[.assets[] | select(.name=="build.zip") | .browser_download_url] | select(length==1) | .[0]')
    [[ "$build_url" == https://github.com/peviitor-ro/search-engine/releases/download/* ]] || fail 'Unexpected release URL'
    curl -q -fsSL --connect-timeout 15 --max-time 300 "$build_url" -o "$WORK/build.zip"
    (umask 022; mkdir "$WORK/release"; unzip -q "$WORK/build.zip" -d "$WORK/release")
    if [[ -d "$WORK/release/build" && ! -e "$WORK/release/dist" ]]; then BUILD="$WORK/release/build"
    elif [[ -d "$WORK/release/dist" && ! -e "$WORK/release/build" ]]; then BUILD="$WORK/release/dist"
    else fail 'Unexpected frontend release layout'; fi
    [[ -f "$BUILD/index.html" && -d "$BUILD/assets" && ! -e "$BUILD/api" ]] || fail 'Unexpected frontend content'
    (umask 022; git clone --depth 1 --branch master --single-branch https://github.com/peviitor-ro/api.git "$BUILD/api")
    rm -rf "$BUILD/api/.git"; rm -f "$BUILD/.htaccess"
    chmod -R a+rX "$BUILD"
    # Minimal URL adjustment, not application-code patches. Port 8082 supports the VM demo.
    find "$BUILD/assets" -type f -name '*.js' | while IFS= read -r c; do
        sed "s|http://zimbor\.go\.ro:8091/api/v0|http://localhost:$FRONTEND_PORT/api/v1|g; s|https://api\.peviitor\.ro/v1|http://localhost:$FRONTEND_PORT/api/v1|g; s|http://localhost:8081/api/v1|http://localhost:$FRONTEND_PORT/api/v1|g" "$c" > "$WORK/js.tmp"
        cat "$WORK/js.tmp" > "$c"
    done
    grep -r -q "http://localhost:$FRONTEND_PORT/api/v1" "$BUILD/assets" || fail 'Frontend API URL not recognized; inspect new release.'
    [[ ! -e "$TARGET/config/zookeeper.env" ]] || fail 'Existing ZooKeeper configuration; back it up before using standalone.'
    read -r -p 'Replace local PeViitor containers and move existing ~/peviitor aside? [y/N] ' confirm
    [[ "$confirm" == y || "$confirm" == Y ]] || fail 'Cancelled'
    for c in apache-container solr-container; do
        if docker container inspect "$c" >/dev/null 2>&1; then docker rm -f "$c" >/dev/null; fi
    done
    if [[ -e "$TARGET" ]]; then
        old=$(mktemp -d "$HOME/peviitor-previous.XXXXXXXX"); rmdir "$old"; mv "$TARGET" "$old"; log "Previous local files: $old"
    fi
    if docker network inspect mynetwork >/dev/null 2>&1; then docker network rm mynetwork >/dev/null; fi
    docker network create --subnet=172.168.0.0/16 mynetwork >/dev/null
    mkdir -p "$TARGET/solr/core/data" "$TARGET/config"
    mv "$BUILD" "$TARGET/build"
    cp "$WORK/security.json" "$TARGET/solr/core/data/security.json"
    docker run --rm --user 0:0 --entrypoint sh -v "$TARGET/solr/core/data:/var/solr/data" "$image" -c 'chown 8983:8983 /var/solr/data /var/solr/data/security.json && chmod 775 /var/solr/data && chmod 600 /var/solr/data/security.json'
    docker run -d --name solr-container --network mynetwork --ip 172.168.0.10 --restart=always -p 127.0.0.1:8983:8983 -v "$TARGET/solr/core/data:/var/solr/data" "$image" solr-foreground --user-managed >/dev/null
    for ((id=0; id<90; id++)); do if local_get admin/info/system --data-urlencode wt=json > "$WORK/local-info.json" 2>/dev/null; then break; fi; sleep 2; done
    [[ $id -lt 90 ]] || fail 'Solr did not become ready; inspect docker logs solr-container'
    [[ $(jq -er '.lucene["solr-spec-version"]' "$WORK/local-info.json") == "$version" ]] || fail 'Solr version mismatch'
    for c in "${CORES[@]}"; do install_core "$c"; done
    local_get admin/cores --data-urlencode action=STATUS --data-urlencode indexInfo=false --data-urlencode wt=json | jq -e '.responseHeader.status==0 and (.initFailures|length)==0 and (.status|keys)==["company","job"]' >/dev/null
    # Publish only a successfully imported export by atomic rename; older snapshots retained.
    if [[ "$fresh" == 1 ]]; then
        id="${SNAPSHOT##*/}"; id="snapshot-${id#pending-}"
        [[ ! -e "$BACKUP/$id" ]] || fail 'Snapshot already exists'
        mv "$SNAPSHOT" "$BACKUP/$id"; SNAPSHOT="$BACKUP/$id"
        log "Verified test-data copy saved: $BACKUP/$id"
    fi
    # Keep the original local suggestion handler, when the current schema supports it.
    if jq -e 'any(.schema.fields[]; .name=="title") and any(.schema.fieldTypes[]; .name=="text_general")' "$SNAPSHOT/job/schema.json" >/dev/null; then
        local_post job/config --data '{"add-searchcomponent":{"name":"suggest","class":"solr.SuggestComponent","suggester":{"name":"jobTitleSuggester","lookupImpl":"FuzzyLookupFactory","dictionaryImpl":"DocumentDictionaryFactory","field":"title","suggestAnalyzerFieldType":"text_general","buildOnCommit":"true","buildOnStartup":"false"}}}'
        local_post job/config --data '{"add-requesthandler":{"name":"/suggest","class":"solr.SearchHandler","startup":"lazy","defaults":{"suggest":"true","suggest.dictionary":"jobTitleSuggester","suggest.count":"10"},"components":["suggest"]}}'
        local_get job/suggest --data-urlencode suggest=true --data-urlencode suggest.build=true --data-urlencode wt=json >/dev/null
    fi
    cat > "$TARGET/build/api/api.env" <<EOF
LOCAL_SERVER = 172.168.0.10:8983
SOLR_SERVER = 172.168.0.10:8983
PROTOCOL = http
PROD_SERVER = solr.peviitor.ro
BACK_SERVER = https://api.peviitor.ro/
SOLR_USER = $LOCAL_USER
SOLR_PASS = $LOCAL_PASS
EOF
    chmod 644 "$TARGET/build/api/api.env"
    cat > "$TARGET/config/local-security.conf" <<'EOF'
<Files "api.env">
    Require all denied
</Files>
<DirectoryMatch "(^|/)\.git(/|$)">
    Require all denied
</DirectoryMatch>
EOF
    chmod 644 "$TARGET/config/local-security.conf"
    docker run -d --name apache-container --network mynetwork --ip 172.168.0.11 --restart=always -p 127.0.0.1:8081:80 \
        -v "$TARGET/build:/var/www/html" -v "$TARGET/config/local-security.conf:/etc/apache2/conf-enabled/local-security.conf:ro" "$apache" >/dev/null
    docker exec apache-container apache2ctl configtest
    if docker exec apache-container test -f /var/www/swagger-ui/swagger-initializer.js; then
        docker exec apache-container sed -i 's|http://localhost:8080/api/v[01]/swagger.json|http://localhost:8081/api/v1/swagger.json|g' /var/www/swagger-ui/swagger-initializer.js
    fi
    docker restart apache-container >/dev/null
    for ((id=0; id<15; id++)); do
        status=$(curl -q --noproxy '*' -s -o /dev/null -w '%{http_code}' --max-time 5 http://127.0.0.1:8081/api/api.env) || status=000
        case "$status" in 403|404) break;; 200) break;; esac; sleep 1
    done
    case "$status" in 403|404) ;; *) docker stop apache-container >/dev/null; fail 'Could not verify credential-file protection';; esac
    unset LOCAL_PASS
    log 'Done. Check frontend/API manually. This export is for tests, not PROD disaster recovery.'
    printf 'Frontend: http://localhost:8081/\nSolr: %s/\nBackup: %s\n' "$LOCAL" "$BACKUP"
}
main "$@"
