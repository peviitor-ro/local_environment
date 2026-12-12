# PeViitor local environment — Linux

A single Bash installer for a standalone, authenticated Solr test environment, the PeViitor frontend and API. The installer reads the current Solr schemas and retrievable documents from production, and retains local test-data exports for use when production Solr is unavailable. No Python, Java or JMeter installation on the host is required.

## Requirements

- Linux with Bash; Ubuntu 24.04 LTS ARM64 has been used for runtime validation. AMD64 image selection is implemented but runtime validation is pending.
- A running **local** Docker Engine and permission to use it as your normal user.
- `curl`, `jq`, `git`, `unzip`, `openssl`, `shasum` and standard shell utilities.
- Internet access for the initial export and for downloading the frontend, API and any missing Docker images.
- Authorized read access to `https://solr.peviitor.ro/solr` for an online installation.
- Sufficient free disk space for exports, temporary import batches, Solr indexes, Docker images and retained previous installations. Data volumes change over time; check `df -h "$HOME"` before installation.

On Ubuntu/Debian, if needed:

```bash
sudo apt update
sudo apt install -y docker.io curl jq git unzip openssl perl libdigest-sha-perl ca-certificates
sudo systemctl enable --now docker
sudo usermod -aG docker "$USER"
```

Log out and back in after changing group membership, or start a shell with `newgrp docker`. Membership in the Docker group grants root-equivalent privileges; use a trusted development machine. If Docker is already installed and working, keep that installation rather than installing a second engine.

```bash
docker info
```

## Install

From the root of this repository:

```bash
cd Linux
bash run.sh
```

Do **not** run the installer with `sudo`. Keep the checkout outside `~/peviitor`.

Enter a local Solr username (for example `solr`) and choose a local password of at least 15 characters, without control characters or leading/trailing whitespace. Then enter your authorized production credentials when prompted. Password input is hidden. Use different local and production passwords. Never commit credentials or data exports to Git.

The installer downloads and stages both cores before requesting confirmation to replace the existing local containers. Answer `y` only if you intend to replace the local installation. It removes the containers `solr-container` and `apache-container` if present, recreates the Docker network `mynetwork`, and moves an existing `~/peviitor` to a separate `~/peviitor-previous.*` directory. Back up any local work or container-only data first. This is not a transactional reinstall and the old containers are not automatically restored on failure. Use a dedicated test machine if other projects use these container or network names.

## Access the local services

Open the following URLs in a browser **on the Linux machine** after installation:

| Service | URL |
| --- | --- |
| Frontend | <http://localhost:8081/> |
| API totals (JSON) | <http://localhost:8081/api/v1/total/> |
| Solr Admin | <http://localhost:8983/solr/> |
| Job schema (JSON) | <http://localhost:8983/solr/job/schema?wt=json> |
| Company schema (JSON) | <http://localhost:8983/solr/company/schema?wt=json> |
| Job documents (sample) | <http://localhost:8983/solr/job/select?q=*:*&rows=10&wt=json> |
| Company documents (sample) | <http://localhost:8983/solr/company/select?q=*:*&rows=10&wt=json> |

Use the **local** Solr credentials for Solr Admin and direct Solr requests. In Solr Admin, select the `job` or `company` core and use **Schema** to inspect fields and types or **Query** to search documents. Set `q` to `*:*` and `rows` to `10` to inspect a small sample. The `numFound` value is the number of matching documents.

If the Apache image includes Swagger UI, its initializer is adjusted for the local API; availability and the UI route depend on the image. The frontend and API are served by Apache; there is no separate `npm start` command.

Both host ports are bound to loopback (`127.0.0.1`). A remote browser needs an SSH tunnel or equivalent approved access. For example, from your workstation (replace the login/host with your Linux SSH host):

```bash
ssh -N -L 127.0.0.1:8081:127.0.0.1:8081 -L 127.0.0.1:8983:127.0.0.1:8983 user@linux-host
```

If workstation port 8081 is already occupied, install with `FRONTEND_PORT=8082 bash run.sh` and forward workstation port 8082 to Linux port 8081. `FRONTEND_PORT` changes the frontend bundle's API URL, **not** the Docker host port. The Solr tunnel may likewise use another free workstation port, such as 8984. No tunnel is needed when browsing directly on Linux.

## Start, stop and inspect an existing installation

```bash
sudo systemctl start docker
docker start solr-container apache-container
docker ps
```

To stop it without removing containers or data:

```bash
docker stop apache-container solr-container
```

If a service does not start:

```bash
docker logs --tail 100 solr-container
docker logs --tail 100 apache-container
```

Do not run `run.sh` just to restart the environment: it is an installer, not a start command.

## Dynamic Solr schemas and data

For an online installation, the script:

1. Detects the production Solr version and selects the corresponding `solr:<version>` Docker image.
2. Retrieves the current XML and JSON schema for each of the `job` and `company` cores directly from production. Business field definitions are not hardcoded in the installer.
3. Downloads documents in batches using `cursorMark`, sorted by the unique key declared by each schema. The export excludes internal/generated fields and copy-field targets, which are regenerated when applicable during indexing.
4. Checks that the source document counts remain stable during each core export, that exported unique keys are not duplicated and that the source schemas and Solr version have not changed during the export. An empty core is rejected as a safeguard against replacing useful test data with an empty export.
5. Creates fresh local cores using the saved XML schemas and the matching image's default configset. Automatic creation of undeclared fields is disabled.
6. Compares normalized local JSON schemas against the exported schemas, then imports documents and checks the resulting local document counts. Both cores must import successfully before a completed export becomes a verified snapshot.

An online reinstall therefore uses the schema available at export time: fields added in production are picked up and removed fields are not deliberately recreated by hardcoded definitions. If a custom field type depends on resources not included in the default configset, additional work may be needed. Schema equality here does not mean full Solr configuration or index equality.

The installer does not continuously synchronize after installation. Local changes do not propagate back to production through the installer. The frontend and API are downloaded separately from GitHub, so their deployed versions and business-rule behavior are not guaranteed to match production exactly.

## Backup and production outages

Exports are stored outside the installation directory, under `~/peviitor-backup/` (restricted to the current user). A verified snapshot has the following layout:

```text
~/peviitor-backup/
└── snapshot-<UTC timestamp>-<suffix>/
    ├── version.txt
    ├── SHA256SUMS
    ├── job/
    │   ├── schema.xml
    │   ├── schema.json
    │   ├── documents.ndjson
    │   └── count.txt
    └── company/
        ├── schema.xml
        ├── schema.json
        ├── documents.ndjson
        └── count.txt
```

`documents.ndjson` contains one JSON document per line. `SHA256SUMS` records integrity checks for the export files. Older verified snapshots are retained; there is no automatic expiration or pruning. Check available disk space regularly. Do not publish these data files or copy them outside approved test environments.

| Situation | What to do / what happens |
| --- | --- |
| Production Solr is available | `bash run.sh` downloads the current schemas and documents. |
| Production Solr cannot be reached, rejects the request, or the export fails validation | Normal installation attempts to use the newest intact verified snapshot automatically. Online mode still prompts for production credentials first. |
| Production Solr is known to be unavailable | `bash run.sh --offline` skips production Solr and uses the newest intact verified snapshot. |
| The newest verified snapshot is corrupted | The installer checks older snapshots and uses the newest one that passes integrity checks. |
| No verified snapshot exists | Installation stops before replacing the existing local containers. A first-time installation needs a successful export or an existing authorized snapshot. |
| A complete export was saved, but local import failed | `bash run.sh --resume` uses the newest intact `pending-*` export, without downloading production data again. |
| Production goes down after a local installation | Locally indexed data remains available as long as the local services are running. No reinstall is necessary solely because of the Solr outage. |

The automatic fallback applies to **production export failures**, not every possible installer failure. For example, a failed local Docker import must be diagnosed or retried. A complete staged export is kept as `pending-*` before destructive local changes; successful Solr import promotes it to `snapshot-*`. If later frontend/API setup fails, a verified Solr snapshot may already exist.

`--offline` and `--resume` mean **without contacting production Solr during installation**. They still fetch frontend and API files from GitHub and may need Docker image downloads; they are not fully air-gapped installs. They also replace the local containers after confirmation. A snapshot can be older than the current production schema.

Inspect saved copies:

```bash
ls -lah ~/peviitor-backup/
du -sh ~/peviitor-backup/*
```

To inspect the integrity and counts of a specific snapshot, replace the example directory with its actual name:

```bash
cd ~/peviitor-backup/snapshot-YYYYMMDDTHHMMSSZ-suffix
shasum -a 256 -c SHA256SUMS
cat version.txt job/count.txt company/count.txt
```

Return to the repository's `Linux/` directory before running the installer again. A previously saved snapshot can be transferred to another authorized test machine under its user's `~/peviitor-backup/` with the directory name and files preserved, subject to project data-handling rules. Restore from an intact snapshot only.

## Security and scope

- The installer performs read requests against production Solr and writes schemas/documents to local Solr. It does not restore data into production.
- Production credentials are not embedded in the script or snapshot. The local API credential file is `~/peviitor/build/api/api.env`; do not share its contents. It is readable by the local Apache process (mode 0644 inside a restricted installation directory). Apache is configured to deny direct HTTP access to it and `.git` metadata, and the installer checks that direct access to `api.env` is blocked.
- The local Solr instance uses Basic Authentication. The services are intended for loopback development use, not exposure to the public Internet.
- This is a logical export of retrievable documents and schemas for **development/testing only**, not a full Solr disaster-recovery backup. It does not capture all non-retrievable indexed fields, custom config resources, transaction logs, production security configuration or other infrastructure. Stable counts do not guarantee a transactionally consistent point-in-time snapshot or exact document contents while production is changing.
- No continuous backup scheduler, automatic retention policy, SolrCloud or ZooKeeper support is included here. Other environment directories are outside this change.

## Manual validation

After installation, check `docker ps`, log in to the local Solr Admin UI, inspect both core schemas and run sample queries. Open the frontend and exercise search, city/remote/company filters, suggestions and pagination. Check that the frontend uses the local API in browser developer tools.

```bash
curl -fsS http://localhost:8081/api/v1/total/
curl -s -o /dev/null -w 'Solr without credentials: HTTP %{http_code}\n' http://localhost:8983/solr/job/select
curl -s -o /dev/null -w 'Credential file: HTTP %{http_code}\n' http://localhost:8081/api/api.env
```

Expected: JSON totals, HTTP 401 for unauthenticated Solr and HTTP 403 or 404 for the credential file. To test offline installation, first confirm a verified snapshot exists, save any local work, then run `bash run.sh --offline` from the installer directory and check both cores and the UI again.

Validation status: the simplified installer has been reported working on Ubuntu ARM64 in a Multipass VM, with frontend and Solr access through SSH. Full AMD64 runtime validation, a complete offline reinstallation and detailed frontend regression testing remain to be confirmed for this simplified implementation. No auxiliary test scripts are required or included.
