#!/usr/bin/env python3
"""Read PROD, stage one core locally, import and verify the fetched key set."""
import argparse
import base64
import fnmatch
import getpass
import json
import os
import sqlite3
import sys
import tempfile
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, build_opener, HTTPRedirectHandler

PROD = 'https://solr.peviitor.ro/solr'
LOCAL = 'http://localhost:8983/solr'
CORES = ('job', 'company')

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None

class Solr:
    def __init__(self, base, user, password):
        if base not in (PROD, LOCAL) or not user or not password:
            raise ValueError('Missing credentials or invalid endpoint')
        self.base = base
        self.auth = 'Basic ' + base64.b64encode(f'{user}:{password}'.encode()).decode()
        self.opener = build_opener(NoRedirect())

    def request(self, path, params=None, body=None):
        if body is not None and self.base != LOCAL:
            raise ValueError('PROD writes are forbidden')
        url = self.base + path + '?' + urlencode(dict(params or {}, wt='json'))
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode()
        req = Request(url, data=data, headers={'Authorization': self.auth, 'Content-Type': 'application/json'})
        for attempt in range(3):
            try:
                with self.opener.open(req, timeout=120) as response:
                    obj = json.load(response)
                header = obj.get('responseHeader', {})
                if header.get('status') != 0 or header.get('partialResults') not in (None, False, 'false'):
                    raise ValueError('Solr error or partial results: ' + path)
                return obj
            except HTTPError as exc:
                if exc.code not in (429, 500, 502, 503, 504) or attempt == 2:
                    raise RuntimeError(f'HTTP {exc.code}: {path}') from None
            except (URLError, TimeoutError, ConnectionError) as exc:
                if attempt == 2:
                    raise RuntimeError(f'Network error: {path} ({type(exc).__name__})') from None
            # Only fixed GETs and idempotent LOCAL overwrite/delete-all/commit are retried.
            print(f'RETRY: {path}, attempt {attempt + 2}/3; backoff={2 ** attempt}s', flush=True)
            time.sleep(2 ** attempt)


def canonical(schema):
    return {k: sorted(v, key=lambda x: json.dumps(x, sort_keys=True))
            if k in ('fields', 'fieldTypes', 'copyFields') else v for k, v in schema.items()}


def matching_schema(prod, local, core, expected=None):
    a = canonical(prod.request(f'/{core}/schema')['schema'])
    b = canonical(local.request(f'/{core}/schema')['schema'])
    if a != b or (expected is not None and a != expected):
        raise ValueError(f'{core}: schema differs or changed; no schema differences are ignored')
    return a


def count(client, core):
    response = client.request(f'/{core}/select', {'q': '*:*', 'rows': 0})['response']
    if response.get('numFoundExact') is False:
        raise ValueError('Inexact count')
    return int(response['numFound'])


def pages(client, core, key, fields):
    cursor = '*'
    visited = set()
    while True:
        if cursor in visited or len(visited) >= 100000:
            raise ValueError('Cursor loop or safety limit')
        visited.add(cursor)
        result = client.request(f'/{core}/select', {'q': '*:*', 'rows': 1000, 'sort': key+' asc', 'fl': fields, 'cursorMark': cursor})
        response = result['response']
        if response.get('numFoundExact') is False:
            raise ValueError('Inexact count during scan')
        docs = response['docs']
        next_cursor = result['nextCursorMark']
        if not isinstance(docs, list) or not isinstance(next_cursor, str):
            raise ValueError('Invalid cursor response')
        yield docs, int(response['numFound'])
        if next_cursor == cursor:
            if docs:
                raise ValueError('Nonempty terminal cursor page')
            break
        cursor = next_cursor


def key_of(doc, key):
    value = doc.get(key)
    if not isinstance(value, str) or not value:
        raise ValueError(f'Missing or unsupported string uniqueKey: {key}')
    return value


class Progress:
    """Log first batch, then at most every two seconds, plus stage completion."""
    def __init__(self, core, stage, total=None, clock=time.monotonic):
        self.core, self.stage, self.total, self.clock = core, stage, total, clock
        self.start = clock()
        self.last = None
        self.done = 0
        self.report(force=True)

    def report(self, amount=0, total=None, force=False):
        self.done += amount
        if total is not None:
            self.total = total
        now = self.clock()
        if not force and self.done != amount and self.last is not None and now-self.last < 2:
            return
        self.last = now
        elapsed = max(0, now-self.start)
        rate = self.done / max(elapsed, 0.001)
        target = f' / {self.total:,}' if self.total is not None else ''
        pct = f' (~{min(100, 100*self.done/self.total):.1f}%)' if self.total else ''
        print(f'{self.core}: {self.stage}: {self.done:,}{target}{pct}; {elapsed:.1f}s; {rate:,.0f} docs/s', flush=True)


def migrate(prod, local, core, policy='live', attempts=2):
    started = time.monotonic()
    print(f'{core}: checking schema PROD/LOCAL...', flush=True)
    schema = matching_schema(prod, local, core)
    print(f'PASS: {core} schema identical', flush=True)
    key = schema['uniqueKey']
    targets = [x['dest'] for x in schema['copyFields']]
    fields = ','.join(f['name'] for f in schema['fields'] if f['name'] == key or
                      (not f['name'].startswith('_') and not any(fnmatch.fnmatchcase(f['name'], d) for d in targets)))
    with tempfile.TemporaryDirectory(prefix='peviitor-migration-') as tmp:
        db = sqlite3.connect(str(Path(tmp) / 'stage.sqlite'))
        try:
            db.execute('CREATE TABLE docs (id TEXT PRIMARY KEY, payload TEXT NOT NULL, seen INTEGER NOT NULL DEFAULT 0)')
            for attempt in range(1, attempts+1):
                db.execute('DELETE FROM docs')
                before = count(prod, core)
                observed = {before}
                progress = Progress(core, f'download scan {attempt}/{attempts} (live estimate)', before)
                try:
                    for batch, total in pages(prod, core, key, fields):
                        observed.add(total)
                        db.executemany('INSERT INTO docs(id,payload) VALUES (?,?)',
                                       ((key_of(d,key), json.dumps(d,ensure_ascii=False)) for d in batch))
                        progress.report(len(batch), total)
                except sqlite3.IntegrityError:
                    print(f'RETRY: {core} duplicate source key, scan {attempt}/{attempts}', flush=True)
                    if attempt == attempts:
                        raise ValueError(f'{core}: duplicate source keys; LOCAL unchanged') from None
                    continue
                progress.report(force=True)
                db.commit()
                staged = db.execute('SELECT count(*) FROM docs').fetchone()[0]
                after = count(prod, core)
                observed.add(after)
                drift = len(observed) > 1
                matching_schema(prod, local, core, schema)
                print(f'{core}: source before={before}, after={after}, observed range={min(observed)}..{max(observed)}, staged={staged}', flush=True)
                # A stable observed count with a missing/excess key is never accepted.
                if (not drift and staged != before) or (policy == 'strict' and drift):
                    if attempt == attempts:
                        raise ValueError(f'{core}: source scan not consistent; LOCAL unchanged')
                    print(f'RETRY: {core} source scan {attempt}/{attempts}', flush=True)
                    continue
                if drift and staged == 0 and max(observed) > 0:
                    raise ValueError(f'{core}: refusing to replace LOCAL with an empty moving source')
                break
            if drift:
                print(f'WARNING: {core} source changed during scan; importing observed unique keys, NOT a point-in-time PROD snapshot', flush=True)
            # Never delete LOCAL until the complete source scan and schema checks succeed.
            try:
                print(f'{core}: source staged; replacing LOCAL documents', flush=True)
                local.request(f'/{core}/update', {'commit': 'true'}, {'delete': {'query': '*:*'}})
                progress = Progress(core, 'import LOCAL', staged)
                cur = db.execute('SELECT payload FROM docs ORDER BY id')
                while True:
                    batch = cur.fetchmany(1000)
                    if not batch:
                        break
                    local.request(f'/{core}/update', {'overwrite': 'true'}, [json.loads(row[0]) for row in batch])
                    progress.report(len(batch))
                progress.report(force=True)
                print(f'{core}: committing LOCAL index...', flush=True)
                local.request(f'/{core}/update', body={'commit': {}})
                local_count = count(local, core)
                if local_count != staged:
                    raise ValueError(f'{core}: local count {local_count} differs from staged {staged}')
                # Verify exact ID set, not just number of documents.
                progress = Progress(core, 'verify LOCAL IDs', staged)
                for batch, total in pages(local, core, key, key):
                    if total != staged:
                        raise ValueError(f'{core}: LOCAL changed during verification')
                    for doc in batch:
                        result = db.execute('UPDATE docs SET seen=1 WHERE id=? AND seen=0', (key_of(doc,key),))
                        if result.rowcount != 1:
                            raise ValueError(f'{core}: unexpected or repeated LOCAL key')
                    progress.report(len(batch))
                progress.report(force=True)
                if db.execute('SELECT count(*) FROM docs WHERE seen=0').fetchone()[0]:
                    raise ValueError(f'{core}: missing LOCAL keys')
                matching_schema(prod, local, core, schema)
                final = count(prod, core)
                if final != after:
                    drift = True
                if policy == 'strict' and drift:
                    raise ValueError(f'{core}: PROD changed after staging; strict verification failed')
                if drift:
                    print(f'PASS LOCAL IMPORT / WARNING PROD DRIFT: {core}; verified {staged} unique IDs, PROD now={final}; snapshot equivalence not proven', flush=True)
                else:
                    print(f'PASS: {core}; verified {staged} unique IDs against fetched data; PROD count={final}', flush=True)
                print(f'{core}: completed in {time.monotonic()-started:.1f}s', flush=True)
            except (Exception, KeyboardInterrupt):
                print(f'WARNING: LOCAL {core} may be partially replaced; rerun --core {core} after fixing the error', file=sys.stderr, flush=True)
                raise
        finally:
            db.close()


def config(path):
    return dict((k.strip(), v.strip()) for k,v in (line.split('=',1) for line in path.read_text().splitlines() if '=' in line))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--core', choices=(*CORES, 'all'), default='all')
    parser.add_argument('--policy', choices=('live','strict'), default=os.getenv('MIGRATION_POLICY','live'))
    parser.add_argument('--noninteractive', action='store_true')
    parser.add_argument('--config', type=Path, default=Path.home()/'peviitor/build/api/api.env')
    args = parser.parse_args()
    if args.noninteractive:
        pu,pp,lu,lp = (os.environ.get(k,'') for k in ('PROD_USER','PROD_PASS','LOCAL_USER','LOCAL_PASS'))
    else:
        cfg = config(args.config)
        lu,lp = cfg['SOLR_USER'],cfg['SOLR_PASS']
        pu = input('PROD username: ').strip()
        pp = getpass.getpass('PROD password: ')
    print('Checking PROD and LOCAL authentication, versions and cores...', flush=True)
    prod,local = Solr(PROD,pu,pp),Solr(LOCAL,lu,lp)
    for c in (prod, local):
        version = c.request('/admin/info/system')['lucene']['solr-spec-version']
        if c is prod:
            expected = version
        elif version != expected:
            raise ValueError('LOCAL version differs from PROD')
    status = local.request('/admin/cores', {'action':'STATUS','indexInfo':'false'})
    if status.get('initFailures') or set(status['status']) != set(CORES):
        raise ValueError('Unexpected LOCAL core structure')
    print('PASS: authentication, version and LOCAL cores', flush=True)
    started = time.monotonic()
    for core in (CORES if args.core == 'all' else (args.core,)):
        migrate(prod,local,core,args.policy)
    print(f'PASS: selected core imports verified in {time.monotonic()-started:.1f}s; review PROD DRIFT warnings', flush=True)

if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        print('STOP: migration interrupted by user; see any partial LOCAL replacement warning above', file=sys.stderr, flush=True)
        sys.exit(130)
    except (ValueError, RuntimeError, OSError, KeyError, TypeError, sqlite3.Error) as exc:
        print('FAIL: migration:', type(exc).__name__, str(exc), file=sys.stderr)
        sys.exit(1)
