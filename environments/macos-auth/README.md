# macOS local environment — dynamic Solr schemas (V5)

Install a standalone PeViitor development environment on macOS, with the same Solr version and the complete `job` and `company` schemas fetched at installation time from `https://solr.peviitor.ro/solr`. No production schema or document is modified by the installer.

## Requirements and installation

- macOS with Homebrew, Docker Desktop, Git, curl, unzip and Python 3.9 or later. The existing ARM Apache image is used; Intel macOS has not been validated. JMeter is optional.
- Authorized read-only production Solr credentials and a separate local Solr login. Never commit or share credentials or `api.env`.
- Use the local Docker Desktop context, not a remote Docker engine. Run as your normal macOS user, not root, with the repository outside `~/peviitor`.
- Back up any local data or custom files. The installer recreates `~/peviitor`, the named PeViitor containers and `mynetwork` after explicit confirmation. A late failure is not automatically rolled back to the previous environment.

From `environments/macos-auth`:

```bash
chmod +x run.sh solr-auth.sh sync-solr-schema.sh test-schema-regression.sh
bash -n run.sh && bash -n solr-auth.sh && bash -n sync-solr-schema.sh && bash -n test-schema-regression.sh
python3 test-v3.py && python3 test-v4.py && python3 test-v5.py && python3 test-v5-security.py
./run.sh
```

Open <http://localhost:8081/> after installation. Solr is at <http://localhost:8983/solr>. Both host ports bind to loopback. `run.sh` is the supported installer entry point. The internal `solr-auth.sh` receives `LOCAL_USER` and `LOCAL_PASS` through its environment, not positional arguments.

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

Use `--core job` or `--core all` as needed. The helper reads local credentials from `api.env` and prompts for production credentials. `migration.jmx` is retained for optional JMeter use with the existing environment variables; the default installer invokes the Python helper directly.

## API and frontend compatibility

The installer configures the API and frontend automatically. Local compatibility patches normalize city filters, use the existing singular `/company/` endpoint for legacy plural named company lookups (with a `name` alias), and return relevant normalized job-title suggestions. These patches are not proof of identical PROD business behavior. Company registry matches may have no available job. The case-sensitive singular company lookup remains unchanged. The installer checks totals, city variants and wildcard, exact employer filter, workmode, pagination, company endpoint compatibility and relevant suggestions using representative local data.

GitHub's latest release/API master are not demonstrated to be the exact deployed production versions. The HTTP frontend test does not execute JavaScript. Check browser rendering and Network requests manually. HTML/JS cache revalidation and versioned script references are enabled, but existing browser/service-worker caches can still need attention.

## Credential and deployment security

The installer prompts without echoing passwords. Authenticated schema requests pass Basic Auth through curl's stdin configuration rather than argv; local credentials are passed to the internal installer via environment variables. These remain accessible to sufficiently privileged processes, so run on a trusted host and avoid shell tracing (`bash -x`). Do not reuse the production password locally.

The macOS host directory `~/peviitor` is restricted to mode 0700. The installed `api.env` remains 0644 inside the bind mount because PHP must be able to read it; the private host parent restricts other local users' traversal. Apache denies HTTP access to `api.env` and `.git` directories. The staged API `.git` directory is removed before deployment. The installer checks HTTP protection and stops Apache if protection cannot be verified. No real secrets belong in Git. These changes do not constitute a comprehensive security audit; Docker access, image supply chain, local process environment access and broader API authorization remain outside this scope.

## Tests and recorded validation

On 2026-12-06, V5 was tested by the user on macOS ARM64 with Solr 10.0.0, frontend release v119 and API commit da44d24:

- 30 Python tests passed on the Mac; the optional host PHP CLI lint was skipped because PHP CLI was unavailable. The installer subsequently passed the actual PHP lint in Docker.
- A clean installation completed without manual patches. Both schemas compared equal to the production schema captured by the installer. 1,673 jobs and 433,126 companies (434,799 IDs total across both cores) were imported and verified. Observed counts were stable; migration took 213.2 seconds. All API/filter smoke tests passed. The user confirmed the frontend worked. The previously observed individual MARA selection anomaly was not separately reconfirmed after the clean install.
- All six isolated real Solr schema regression checks passed: initial sync, field addition and field removal for both `job` and `company`. Production and the regular local installation were not changed by the test. This demonstrates that removed explicit fields do not reappear in fresh cores for the tested scenario.

Run the isolated regression again with the matching image already installed locally:

```bash
./test-schema-regression.sh ./sync-solr-schema.sh solr:10.0.0
```

The test uses disposable containers with automatically assigned loopback ports; it cleans them up on exit. Use your actual local Docker Desktop context. Change the image argument for another supported version. Do not use production for schema modification tests.

The post-validation security/documentation update changes credential transport and installation filesystem/Apache protection, not the schema comparison, migration or PHP compatibility logic. In the development environment, all 31 previous Python tests and four new loopback HTTP credential-transport tests passed, with PHP CLI lint available. Bash syntax was checked. The updated installer and isolated regression must still be re-run on macOS/Docker Desktop before claiming the security update is runtime-validated.
