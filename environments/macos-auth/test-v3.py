#!/usr/bin/env python3
"""Offline regression tests for the V3 additions; no Docker or network required."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


frontend = load('configure-frontend')
api = load('verify-local-api')


class FrontendTests(unittest.TestCase):
    def test_patch_and_idempotence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'index.html').write_text('<script src="/assets/app.js"></script>')
            (root / 'assets').mkdir()
            bundle = root / 'assets' / 'app.js'
            unrelated = root / 'assets' / 'other.js'
            unrelated.write_bytes(b'const x="https://example.org";')
            before = b'const base="' + frontend.OLD + b'/";'
            bundle.write_bytes(before)
            frontend.configure(root)
            self.assertEqual(bundle.read_bytes(), before.replace(frontend.OLD, frontend.LOCAL))
            frontend.configure(root)
            self.assertEqual(bundle.read_bytes(), before.replace(frontend.OLD, frontend.LOCAL))
            self.assertEqual(unrelated.read_bytes(), b'const x="https://example.org";')

    def test_unknown_release_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'index.html').touch()
            (root / 'assets').mkdir()
            (root / 'assets' / 'app.js').write_bytes(b'const x="https://example.org/api/v0/";')
            with self.assertRaises(SystemExit):
                frontend.configure(root)


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config = Path(self.tmp.name) / 'api.env'
        self.config.write_text('SOLR_SERVER = 172.168.0.10:8983\nPROTOCOL = http\nSOLR_USER = example\nSOLR_PASS = test-only\n')
        self.docs = [{'url': f'https://example.org/{i}', 'title': 'Job'} for i in range(4)]

    def fake_get(self, url, headers=None):
        if url.startswith(api.SOLR):
            self.assertTrue(headers.get('Authorization', '').startswith('Basic '))
            data = {'response': {'numFound': 1512}}
        elif url.endswith('/api/v1/total/'):
            data = {'total': 1512}
        elif '/api/v1/search/' in url:
            data = {'response': {'numFound': 1512, 'docs': self.docs}}
        else:
            return b'<html>Frontend</html>'
        return json.dumps(data).encode()

    def test_good_response(self):
        with patch.object(api, 'get', side_effect=self.fake_get):
            api.verify(self.config)

    def test_empty_page_is_rejected(self):
        self.docs = []
        with patch.object(api, 'get', side_effect=self.fake_get):
            with self.assertRaises(ValueError):
                api.verify(self.config)

    def test_api_error_json_rejected(self):
        def bad(url, headers=None):
            if url.endswith('/api/v1/total/'):
                return b'{"error":"SOLR_SERVER not set"}'
            return self.fake_get(url, headers)
        with patch.object(api, 'get', side_effect=bad):
            with self.assertRaises(ValueError):
                api.verify(self.config)

    def test_config_error(self):
        self.config.write_text('LOCAL_SERVER = 172.168.0.10:8983\n')
        with self.assertRaises(ValueError):
            api.verify(self.config)


if __name__ == '__main__':
    unittest.main(verbosity=2)
