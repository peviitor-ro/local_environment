# Linux local environment — dynamic Solr schemas (V5 port)

This update targets the original repository root `Linux/`, not `environments/linux-auth/`. It uses the macOS V5 implementation validated on December 6, 2026 as a reference. Linux runtime validation is still required.

## Requirements and installation

- Debian-family Linux (Ubuntu or Debian), Python 3.9+, Git, curl, unzip, sudo, and a working local rootful Docker Engine accessible by your normal user. The installer does not install system packages or change Docker group membership. For a fresh Debian/Ubuntu VM, the distribution packages can be installed with `sudo apt-get update && sudo apt-get install -y git curl unzip python3 ca-certificates docker.io`; start Docker and configure authorized user access if needed. Docker group membership grants root-equivalent privileges; use a trusted development VM. Do not mix distro Docker packages with an existing Docker CE installation.
- Existing x86_64 Linux Apache image `alexstefan1702/php-apache`; for ARM64, the existing macOS ARM image `alexstefan1702/php-apache-arm` is selected. Both Linux runtime paths require verification. The Solr image version is detected from production every time.
- Separate LOCAL credentials and authorized read-only PROD Solr credentials. No secrets in Git. The original password policy is retained with a corrected special-character check; local usernames are limited to letters, digits, dot, underscore and hyphen. Leading/trailing whitespace in local passwords is rejected to avoid env parser differences.
- Run as a normal user, not `sudo ./run.sh`. Docker must use the local Unix socket (`/var/run/docker.sock` or `/run/docker.sock`); remote and rootless engines are not supported by this port. Keep the repository outside `~/peviitor`.
- Use a dedicated test host or VM. Back up `~/peviitor` and all relevant local Docker resources. After confirmation, the installer removes that directory (using sudo for existing Linux-owned Solr data), the named PeViitor containers, and `mynetwork`. These names and ports must not be used by unrelated applications. A failure after removal does not restore the old environment. The frontend and Apache/Solr images are staged before this step.

From `Linux/`:

```bash
chmod +x *.sh
for f in *.sh; do bash -n "$f" || exit 1; done
python3 test-v3.py && python3 test-v4.py && python3 test-v5.py && python3 test-v5-security.py && python3 test-linux.py
./run.sh
```

Open <http://localhost:8081/> and <http://localhost:8983/solr> on the Linux host. Both bind to loopback. `run.sh` is the supported installer; `solr-auth.sh` is internal. If using a VM, use its browser or a deliberately configured SSH tunnel rather than exposing the services to the network. The old automatic Java/JMeter installation and plaintext credentials info file are intentionally not recreated. Existing legacy info files (if any) should be reviewed and removed securely; never commit them. Java/JMeter are not required for migration.

## Installer workflow

1. Detect the exact production Solr version and pull that version of the official image before deleting the local environment. Fetch each production schema as XML and JSON; validate that the schema field names and unique key agree across formats.
2. Stage the latest GitHub frontend release and API master, print the release asset URL and API commit, preflight the known frontend URL and API patch anchors. Unknown layouts fail rather than guessing. Remove Git metadata from the deployed API copy.
3. Recreate local resources only after confirmation; configure the frontend for localhost `/api/v1` and version the entry script URL by its patched content. Configure Apache, local API credentials, and cache revalidation. Apply the city, company and suggestion compatibility patches with PHP lint and backups outside the web root.
4. Install the complete XML schemas into the two fresh local cores, disable automatic creation of undeclared fields and compare the schema JSON. Configure local Basic Auth and a suggestion handler. The full production configset (including analyzer resources, plugins and `solrconfig.xml`) is not cloned.
5. Migrate documents directly with Python, showing progress, elapsed time and speed. Verify the exact set of imported unique IDs against the staged data. Stop on failure and run API/filter smoke tests before printing the final PASS.

## Migration policies and recovery

- Default `live`: stage explicitly retrievable source fields in temporary SQLite using unique-key cursor pagination. Observe source counts throughout staging. Stable counts with a staging mismatch or duplicate IDs cause a bounded rescan and then failure before local deletion. If observed counts change, report `WARNING PROD DRIFT` and import the observed unique IDs, not a point-in-time snapshot. Compare local count and exact ID set to staging, recheck schema and report the current production count.
- `strict`: `MIGRATION_POLICY=strict ./run.sh` or `--policy strict` on the standalone migration helper. Fail on observed count drift after bounded staging retries, or if counts change after writing. Neither mode proves a point-in-time snapshot, unchanged field values or equality of all document values. For that, use an authorized immutable snapshot/export or a quiescent source. Dynamic-only and nonretrievable fields are not guaranteed; internal metadata and copy destinations are excluded from migration. The current unique keys `url` and `id` must be strings.
- Transient network/HTTP 429/500/502/503/504 errors receive up to three request attempts; partial results, schema mismatch and failed local writes are not accepted. Progress is printed as batches return; a slow request may be quiet until its timeout (120 seconds). Ctrl+C exits 130. If a failure happens after local replacement begins, the affected core may be incomplete. Never run this concurrently with other writers to LOCAL; allow free disk space for staging.

To refresh only the company data without reinstalling, after backing up unique local data:

```bash
python3 migrate-local.py --core company
python3 verify-local-api.py "$HOME/peviitor/build/api/api.env"
python3 verify-local-filters.py "$HOME/peviitor/build/api/api.env"
```

Use `--core job` or `--core all` as needed. The helper reads local credentials from `api.env` and prompts for production credentials. `populate_local.sh` delegates to this helper, and `migration.jmx` / `firme.jmx` are optional wrappers using explicit environment credentials (PROD_USER, PROD_PASS, LOCAL_USER, LOCAL_PASS); the default installer invokes the Python helper directly.

## API and frontend compatibility

The installer configures the API and frontend automatically. Local compatibility patches normalize city filters, use the existing singular `/company/` endpoint for legacy plural named company lookups (with a `name` alias), and return relevant normalized job-title suggestions. These patches are not proof of identical PROD business behavior. Company registry matches may have no available job. The case-sensitive singular company lookup remains unchanged. The installer checks totals, city variants and wildcard, exact employer filter, workmode, pagination, company endpoint compatibility and relevant suggestions using representative local data.

GitHub's latest release/API master are not demonstrated to be the exact deployed production versions. The HTTP frontend test does not execute JavaScript. Check browser rendering and Network requests manually. HTML/JS cache revalidation and versioned script references are enabled, but existing browser/service-worker caches can still need attention.

## Credential and deployment security

The installer prompts without echoing passwords. Authenticated schema requests pass Basic Auth through curl's stdin configuration rather than argv; local credentials are passed to the internal installer via environment variables. These remain accessible to sufficiently privileged processes, so run on a trusted host and avoid shell tracing (`bash -x`). Do not reuse the production password locally.

The Linux host directory `~/peviitor` is restricted to mode 0700. The installed `api.env` remains 0644 inside the bind mount because PHP must be able to read it; the private host parent restricts other local users' traversal. Apache denies HTTP access to `api.env` and `.git` directories. The staged API `.git` directory is removed before deployment. The installer checks HTTP protection and stops Apache if protection cannot be verified. No real secrets belong in Git. These changes do not constitute a comprehensive security audit; Docker access, image supply chain, local process environment access and broader API authorization remain outside this scope.

## Tests and recorded validation

The shared V5 Python code was copied from the macOS implementation after its security update. On Linux in the development container, 41 automated tests passed (6 V3, 11 V4, 14 V5 including PHP lint, 4 credential transport, and 6 Linux preflight tests). Bash syntax checks and JMeter XML parsing passed. These tests use fixtures/stubs and loopback HTTP; Docker Engine is not available in that development container, so actual Linux installation, PHP bind-mount access and Solr regression remain unverified. The macOS runtime results must not be treated as Linux runtime results.

After the clean Linux installation, run the disposable real Solr regression with the exact image version printed by the installer, for example:

```bash
./test-schema-regression.sh ./sync-solr-schema.sh solr:10.0.0
```

This checks both cores across initial sync, field addition, and field removal. It uses local disposable containers and loopback ports only. It never writes to the actual production environment. Check the browser and the security endpoints after installation. Review any source drift warnings before claiming parity. GitHub latest frontend/API master are not demonstrated to match deployed PROD, and the complete production configset and document values are not compared. No changes to macOS or other environments are included in this archive.

## Linux ARM64 runtime validation — 2026-12-06

Tested on Ubuntu 24.04.5 LTS ARM64 using Multipass,
Docker Engine and Solr 10.0.0.

- Clean installation: PASS
- Jobs available: 1,566
- Companies available: 433,126
- API smoke tests: PASS
- Browser functional tests: 11/11 PASS
- Solr schema regression: 6/6 PASS
- Removed schema fields did not reappear
- Credential file HTTP access: 403
- Git metadata HTTP access: 403
- Installation directory permissions: 0700

Linux AMD64 runtime validation remains pending.
Browser access was tested through an SSH tunnel,
with a temporary frontend URL adjustment outside Git.
