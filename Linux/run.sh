#!/bin/bash

set -eo pipefail
export MIGRATION_POLICY=${MIGRATION_POLICY:-live}
case "$MIGRATION_POLICY" in live|strict) ;; *) echo 'MIGRATION_POLICY must be live or strict' >&2; exit 1;; esac
trap 'rc=$?; if [[ $rc -ne 0 ]]; then echo "FAIL: Linux V5 installation exited with status $rc" >&2; fi' EXIT
printf 'Migration policy: %s (live verifies fetched keys; strict also requires observed counts to remain stable)\n' "$MIGRATION_POLICY"
dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$dir/linux-preflight.sh"
linux_preflight

echo " ================================================================="
echo " ================= local environment installer ==================="
echo " ====================== peviitor.ro =============================="
echo " ================================================================="


# Prompt for Solr username and password

# Same intended password policy as the original installer, with a literal special-character check.
# Prompt for Solr username and password with validation
read -rp "Enter the Solr username: " solr_user || exit 1
valid_local_user "$solr_user" || { echo "Invalid local username (use letters, digits, dot, underscore or hyphen)" >&2; exit 1; }

while true; do
  read -rsp "Enter the Solr password: " solr_password || exit 1
  echo
  if validate_password "$solr_password"; then
    echo "Password accepted."
    break
  else
    echo "Password must be at least 15 characters long OR contain at least one lowercase letter, one uppercase letter, one digit, and one special character (!@#$%^&*_-[]()). Leading/trailing whitespace is not allowed. Please try again."
  fi
done

echo " ================================================================="
echo " ===================== use those credentials ====================="
echo " ====================== for SOLR login ==========================="
echo " ================================================================="
echo "You entered user: $solr_user"
# Note: Avoid echoing passwords in real use.


git --version
docker --version
source "$dir/sync-solr-schema.sh"
if [[ -z ${PROD_USER:-} ]]; then read -rp 'PROD username: ' PROD_USER; fi
if [[ -z ${PROD_PASS:-} ]]; then read -rsp 'PROD password: ' PROD_PASS; echo; fi
export PROD_USER PROD_PASS
SCHEMA_TMP=$(mktemp -d)
export SCHEMA_TMP
trap 'rc=$?; rm -rf -- "$SCHEMA_TMP"; if [[ $rc -ne 0 ]]; then echo "FAIL: Linux V5 installation exited with status $rc" >&2; fi' EXIT
fetch_solr_version
fetch_schemas
docker pull "$SOLR_IMAGE"
docker pull "$APACHE_IMAGE"
echo " --> preflight API source"
git clone --depth 1 --branch master --single-branch https://github.com/peviitor-ro/api.git "$SCHEMA_TMP/api"
git -C "$SCHEMA_TMP/api" rev-parse --short HEAD
python3 "$dir/apply-api-patches.py" "$SCHEMA_TMP/api" --check-only
# The API is a deployed copy, not a developer checkout. Keep Git metadata out of the web root.
rm -rf -- "$SCHEMA_TMP/api/.git"
if [[ -e "$TARGET_DIR/config/zookeeper.env" ]]; then
  echo 'Existing ZooKeeper configuration: back it up and remove it before standalone reinstall.' >&2; exit 1
fi
# Stage the actual frontend release and validate its API URL before destroying LOCAL.
echo " --> preflight frontend release"
curl -fsSL --connect-timeout 15 --max-time 120 https://api.github.com/repos/peviitor-ro/search-engine/releases/latest -o "$SCHEMA_TMP/release.json"
DOWNLOAD_URL=$(python3 - "$SCHEMA_TMP/release.json" <<'PYRELEASE'
import json,sys
r=json.load(open(sys.argv[1]))
urls=[a['browser_download_url'] for a in r['assets'] if a['name']=='build.zip']
if len(urls)!=1 or not urls[0].startswith('https://github.com/peviitor-ro/search-engine/releases/download/'):
    raise SystemExit('Unknown frontend release asset')
print(urls[0])
PYRELEASE
)
echo "Frontend asset: $DOWNLOAD_URL"
curl -fsSL --connect-timeout 15 --max-time 300 "$DOWNLOAD_URL" -o "$SCHEMA_TMP/build.zip"
mkdir -p "$SCHEMA_TMP/release"
unzip -q "$SCHEMA_TMP/build.zip" -d "$SCHEMA_TMP/release"
if [[ -d "$SCHEMA_TMP/release/dist" && ! -d "$SCHEMA_TMP/release/build" ]]; then
  mv "$SCHEMA_TMP/release/dist" "$SCHEMA_TMP/frontend"
elif [[ -d "$SCHEMA_TMP/release/build" && ! -d "$SCHEMA_TMP/release/dist" ]]; then
  mv "$SCHEMA_TMP/release/build" "$SCHEMA_TMP/frontend"
else
  echo 'FAIL: unknown frontend build layout' >&2; exit 1
fi
python3 "$dir/configure-frontend.py" "$SCHEMA_TMP/frontend"
rm -f "$SCHEMA_TMP/frontend/.htaccess"
printf "Target: %s\n" "$TARGET_DIR"
read -rp 'Recreate ~/peviitor and local containers? [y/N] ' confirm
[[ "$confirm" == y || "$confirm" == Y ]] || exit 1

echo "Remove existing containers if they exist"
for container in apache-container solr-container data-migration deploy-fe
do
  if docker container inspect "$container" >/dev/null 2>&1; then
    docker stop $container
    docker rm $container
  fi
done

remove_local_tree "$TARGET_DIR"
network='mynetwork'

# Verifică dacă rețeaua există
if docker network inspect "$network" >/dev/null 2>&1; then
  echo "Network $network exists, removing..."
  docker network rm $network
fi

# Creează rețeaua nouă
echo "Creating network $network..."
docker network create --subnet=172.168.0.0/16 $network

mkdir -p "$TARGET_DIR"
# PHP needs to read api.env in its bind mount; restrict traversal on the Linux host.
chmod 700 "$TARGET_DIR"
mv "$SCHEMA_TMP/frontend" "$TARGET_DIR/build"
mv "$SCHEMA_TMP/api" "$TARGET_DIR/build/api"
echo "PASS: preflighted frontend and API installed"

echo " --> creating api.env file for API"
(umask 077; cat > "$TARGET_DIR/build/api/api.env" <<EOF
LOCAL_SERVER = 172.168.0.10:8983
SOLR_SERVER = 172.168.0.10:8983
PROTOCOL = http
PROD_SERVER = solr.peviitor.ro
BACK_SERVER = https://api.peviitor.ro/
SOLR_USER = $solr_user
SOLR_PASS = $solr_password
EOF
)
# PHP must read this bind-mounted file; the host parent is 0700 and Apache denies HTTP access.
chmod 644 "$TARGET_DIR/build/api/api.env"

# Protect the API credential file before Apache starts accepting requests.
mkdir -p "$TARGET_DIR/config"
cat > "$TARGET_DIR/config/peviitor-local-security.conf" <<'APACHE_CONF'
<Files "api.env">
    Require all denied
</Files>
<DirectoryMatch "(^|/)\.git(/|$)">
    Require all denied
</DirectoryMatch>
<IfModule mod_headers.c>
    <FilesMatch "\.(html|js)$">
        Header always set Cache-Control "no-cache, must-revalidate"
    </FilesMatch>
</IfModule>
APACHE_CONF

echo " --> building APACHE WEB SERVER container for FRONTEND, API and SWAGGER-UI. this will take a while..."
docker run --name apache-container --network mynetwork --ip 172.168.0.11 --restart=always -d -p 127.0.0.1:8081:80 \
    -v "$TARGET_DIR/build:/var/www/html" \
    -v "$TARGET_DIR/config/peviitor-local-security.conf:/etc/apache2/conf-enabled/peviitor-local-security.conf:ro" \
    "$APACHE_IMAGE"
docker exec apache-container a2enmod headers
docker exec apache-container apache2ctl configtest

# Modificarea URL-ului pentru swagger in containerul lui Alex Stefan
if docker exec apache-container test -f /var/www/swagger-ui/swagger-initializer.js; then
  docker exec apache-container sed -i 's|url: "http://localhost:8080/api/v[01]/swagger.json"|url: "http://localhost:8081/api/v1/swagger.json"|g' /var/www/swagger-ui/swagger-initializer.js
else
  echo 'WARNING: Swagger initializer absent; inspect the Apache image if Swagger is needed.'
fi
docker restart apache-container
# Fail closed if the credential file can be downloaded. Never print its body.
for attempt in 1 2 3 4 5; do
  env_status=$(curl -sS --max-time 5 -o /dev/null -w '%{http_code}' 'http://localhost:8081/api/api.env' 2>/dev/null) || env_status=000
  case "$env_status" in 403|404) break;; esac
  if [[ "$env_status" == 200 ]]; then
    echo 'FAIL: API credential file is exposed; stopping Apache.' >&2
    docker stop apache-container >/dev/null
    exit 1
  fi
  sleep 2
done
case "$env_status" in 403|404) echo 'PASS: API credential file not served';; *) echo 'FAIL: could not verify API credential protection' >&2; docker stop apache-container >/dev/null; exit 1;; esac

git_status=$(curl -sS --max-time 5 -o /dev/null -w '%{http_code}' 'http://localhost:8081/api/.git/HEAD') || git_status=000
case "$git_status" in 403|404) echo 'PASS: API Git metadata not served';; *) echo 'FAIL: could not verify API Git metadata protection' >&2; docker stop apache-container >/dev/null; exit 1;; esac

python3 "$dir/apply-api-patches.py" "$TARGET_DIR/build/api"

LOCAL_USER="$solr_user" LOCAL_PASS="$solr_password" PEVITOR_TARGET="$TARGET_DIR" bash "$dir/solr-auth.sh" "$dir"


# The installer is only successful if both API endpoints and the frontend respond.
python3 "$dir/verify-local-api.py" "$TARGET_DIR/build/api/api.env"
python3 "$dir/verify-local-filters.py" "$TARGET_DIR/build/api/api.env"
echo "PASS Linux V5: schema, staged IDs, local API and filter smoke tests; review any PROD DRIFT warnings. Browser verification remains manual."
echo " --> end of script execution  <-- "
