#!/usr/bin/env python3
"""Exercise the installer credential transport against a local HTTP server only."""
import base64
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

ROOT = Path(__file__).resolve().parent
USER = 'test-user'
PASSWORD = 'fake "quoted" \\ backslash : colon\t tab'
EXPECTED = 'Basic ' + base64.b64encode(f'{USER}:{PASSWORD}'.encode()).decode()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        self.server.requests.append(self.path)
        if self.headers.get('Authorization') != EXPECTED:
            self.send_response(401)
            self.end_headers()
            return
        if '/admin/info/system' in self.path:
            body = json.dumps({'lucene': {'solr-spec-version': '10.0.0'}})
        elif '/schema?' in self.path:
            key = 'url' if '/job/' in self.path else 'id'
            if 'wt=schema.xml' in self.path:
                body = f'<schema><uniqueKey>{key}</uniqueKey><field name="{key}" type="string"/></schema>'
            else:
                body = json.dumps({'schema': {'uniqueKey': key, 'fields': [{'name': key}], 'fieldTypes': [], 'dynamicFields': []}})
        else:
            body = 'ok'
        self.send_response(200)
        self.end_headers()
        self.wfile.write(body.encode())


class Transport(unittest.TestCase):
    def setUp(self):
        self.server = HTTPServer(('127.0.0.1', 0), Handler)
        self.server.requests = []
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.tmp = tempfile.TemporaryDirectory()
        self.env = dict(os.environ, PROD_USER=USER, PROD_PASS=PASSWORD,
                        TEST_BASE=f'http://127.0.0.1:{self.server.server_port}/solr',
                        SCHEMA_TMP=self.tmp.name, HELPER=str(ROOT/'sync-solr-schema.sh'))
        self.env['NO_PROXY'] = self.env['no_proxy'] = '127.0.0.1,localhost'
        self.env.pop('BASH_ENV', None)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.tmp.cleanup()

    def shell(self, command):
        return subprocess.run(['bash', '-ec', 'set -o pipefail; source "$HELPER"; prod_base="$TEST_BASE"; '+command],
                              env=self.env, capture_output=True, text=True, timeout=15)

    def test_fetch_version_and_both_schema_formats(self):
        result = self.shell('fetch_solr_version; fetch_schemas')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('solr:10.0.0', result.stdout)
        self.assertEqual(len(self.server.requests), 5)
        for core in ('job', 'company'):
            for ext in ('xml', 'json'):
                self.assertTrue((Path(self.tmp.name)/f'{core}.{ext}').is_file())

    def test_wrong_credentials_fail(self):
        self.env['PROD_PASS'] = 'wrong'
        result = self.shell('fetch_solr_version')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(len(self.server.requests), 1)

    def test_newline_rejected_before_request(self):
        self.env['PROD_PASS'] = 'fake\nurl = "http://example.invalid"'
        result = self.shell('fetch_solr_version')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Invalid Basic Auth credentials', result.stderr)
        self.assertEqual(self.server.requests, [])

    def test_no_secret_in_curl_arguments(self):
        result = self.shell('curl() { [[ "$*" != *"$PROD_PASS"* ]] || return 99; command curl "$@"; }; fetch_solr_version')
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == '__main__':
    unittest.main(verbosity=2)
