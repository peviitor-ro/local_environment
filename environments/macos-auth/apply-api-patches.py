#!/usr/bin/env python3
"""Apply the three locally validated patches as one transaction, without Solr writes."""
import argparse
import importlib.util
from pathlib import Path
import shutil
import subprocess
import tempfile
import sys

ROOT = Path(__file__).resolve().parent

def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / (name + '.py'))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod

city = load('patch-city-filter')
company = load('patch-company-suggest')
compat = load('patch-company-compat')

def plan(root):
    files = {name: root / 'v1' / name / 'index.php' for name in ('search', 'companies', 'suggest', 'company')}
    old = {name: p.read_text(encoding='utf-8') for name, p in files.items()}
    new = {
        'search': city.patch(old['search']),
        'companies': compat.transform(company.patch_company(old['companies']), old['company']),
        'suggest': company.patch_suggest(old['suggest']),
    }
    return [(name, files[name], old[name], text) for name, text in new.items() if old[name] != text]

def apply(root, check_only=False):
    changes = plan(root)
    if check_only:
        print('PASS: API source compatibility preflight', flush=True)
        return
    if not changes:
        print('PASS: all API patches already installed', flush=True)
        return
    for name, path, old, new in changes:
        subprocess.run(['docker', 'exec', '-i', 'apache-container', 'php', '-l'], input=new, text=True, check=True)
    backup = Path(tempfile.mkdtemp(prefix='peviitor-v5-api-backup-', dir=Path.home()))
    for name, path, old, new in changes:
        shutil.copy2(path, backup / (name + '.php'))
    print('API backup:', backup, flush=True)
    written = []
    try:
        for name, path, old, new in changes:
            company.atomic_write(path, new)
            written.append((path, old))
    except BaseException:
        for path, old in reversed(written):
            company.atomic_write(path, old)
        raise
    print('PASS: city, company compatibility and suggestions patched; no Solr changes', flush=True)

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('api', type=Path, nargs='?', default=Path.home()/'peviitor/build/api')
    parser.add_argument('--check-only', action='store_true')
    args = parser.parse_args()
    try:
        apply(args.api, args.check_only)
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        print('FAIL: API patches:', exc, file=sys.stderr)
        sys.exit(1)
