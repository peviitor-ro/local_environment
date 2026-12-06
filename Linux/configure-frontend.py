#!/usr/bin/env python3
"""Configure the released frontend for the local API (known V2 release URL)."""
import argparse
import hashlib
import re
from pathlib import Path

OLD = b"http://zimbor.go.ro:8091/api/v0"
LOCAL = b"http://localhost:8081/api/v1"


def configure(root):
    assets = root / "assets"
    if not (root / "index.html").is_file() or not assets.is_dir():
        raise SystemExit("Frontend build is missing index.html or assets/")
    files = sorted(assets.rglob("*.js"))
    if not files:
        raise SystemExit("No frontend JavaScript bundles found")
    updated = 0
    recognized = False
    for path in files:
        content = path.read_bytes()
        if OLD in content:
            content = content.replace(OLD, LOCAL)
            path.write_bytes(content)
            print("UPDATED:", path.relative_to(root))
            updated += 1
        if LOCAL in content or any(q + b"/api/v1/" in content for q in (b'"', b"'", b'`')):
            recognized = True
    if not recognized:
        raise SystemExit("Unknown frontend API configuration: review the release before continuing")
    if any(OLD in path.read_bytes() for path in files):
        raise SystemExit("Legacy frontend API URL remains")
    # Version HTML references to the actual patched bundle bytes. Keep filenames
    # unchanged so imports between Vite chunks remain valid.
    html_path = root / "index.html"
    html = html_path.read_text(encoding="utf-8")
    versions = {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()[:16] for p in files}
    references = set()
    def version_ref(match):
        prefix, quote, path, old_query = match.groups()
        key = path.lstrip("/")
        if key.startswith("./"):
            key = key[2:]
        if key not in versions:
            return match.group(0)
        references.add(key)
        params = [x for x in (old_query or "").lstrip("?").split("&") if x and not x.startswith("peviitor_v=")]
        params.append("peviitor_v=" + versions[key])
        return prefix + quote + path + "?" + "&".join(params) + quote
    html_new = re.sub(r"((?:src|href)\s*=\s*)([\"'])([^\"'?]+\.js)(\?[^\"']*)?\2", version_ref, html)
    if not references:
        raise SystemExit("No local JavaScript reference found in index.html; cannot version entry bundles")
    if html_new != html:
        html_path.write_text(html_new, encoding="utf-8")
    print("PASS: frontend API configured; bundles changed:", updated)
    print("PASS: frontend HTML bundle references versioned")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    configure(parser.parse_args().build)
