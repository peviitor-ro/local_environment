#!/usr/bin/env python3
"""Offline migration and cache regression tests using synthetic Solr fixtures."""
import importlib.util
import io
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parent

def load(name):
    spec=importlib.util.spec_from_file_location(name,ROOT/(name+'.py'))
    mod=importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
    return mod

m=load('migrate-local'); frontend=load('configure-frontend')
SCHEMA={'uniqueKey':'id','fields':[{'name':'id'},{'name':'company'},{'name':'_version_'}],'copyFields':[],'fieldTypes':[],'dynamicFields':[]}

def docs(*ids):
    return [{'id':i,'company':'Company '+i} for i in ids]

class Fake:
    def __init__(self, data, counts=None, page_totals=None, schema=None):
        self.data={d['id']:d for d in data}; self.counts=iter(counts or [])
        self.page_totals=iter(page_totals or []); self.schema=SCHEMA if schema is None else schema
        self.writes=[]; self.corrupt=False; self.fail_write=False
    def request(self,path,params=None,body=None):
        params=params or {}
        if path.endswith('/schema'): return {'schema':self.schema}
        if path.endswith('/update'):
            self.writes.append(body)
            if self.fail_write: raise RuntimeError('mock error')
            if isinstance(body, list):
                self.data.update((d['id'],d) for d in body)
            elif 'delete' in body: self.data.clear()
            elif 'commit' in body and self.corrupt and self.data:
                self.data.pop(next(iter(self.data))); self.data['foreign']={'id':'foreign'}
            return {}
        if params['rows']==0: return {'response':{'numFound':next(self.counts,len(self.data))}}
        keys=sorted(self.data); cursor=params['cursorMark']; start=0 if cursor=='*' else int(cursor)
        batch=keys[start:start+2]; next_cursor=str(start+len(batch)) if batch else cursor
        return {'response':{'numFound':next(self.page_totals,len(self.data)), 'docs':[self.data[k] for k in batch]},'nextCursorMark':next_cursor}

class Migration(unittest.TestCase):
    def setUp(self):
        self.local=Fake(docs('old'))
        self.out=io.StringIO(); self.err=io.StringIO()
        a=redirect_stdout(self.out); b=redirect_stderr(self.err); a.__enter__(); b.__enter__()
        self.addCleanup(a.__exit__,None,None,None); self.addCleanup(b.__exit__,None,None,None)
    def test_stable(self):
        prod=Fake(docs('a','b','c')); m.migrate(prod,self.local,'company')
        self.assertEqual(self.local.data,prod.data); self.assertFalse(prod.writes)
    def test_live_growth(self):
        prod=Fake(docs('a','b','c'),counts=[2,3,4],page_totals=[2,3,3]); m.migrate(prod,self.local,'company')
        self.assertEqual(self.local.data,prod.data); self.assertIn('WARNING PROD DRIFT',self.out.getvalue()); self.assertFalse(prod.writes)
    def test_strict_growth_no_delete(self):
        prod=Fake(docs('a','b','c'),counts=[2,3,2,3],page_totals=[2,3,3]*2)
        with self.assertRaises(ValueError): m.migrate(prod,self.local,'company','strict')
        self.assertFalse(self.local.writes)
    def test_stable_missing_no_delete(self):
        prod=Fake(docs('a','b'),counts=[3]*4,page_totals=[3]*4)
        with self.assertRaises(ValueError): m.migrate(prod,self.local,'company')
        self.assertFalse(self.local.writes)
    def test_stable_mismatch_retry(self):
        prod=Fake(docs('a','b'),counts=[3,3,2,2,2],page_totals=[3,3,2,2])
        m.migrate(prod,self.local,'company'); self.assertIn('RETRY:',self.out.getvalue())
    def test_same_count_wrong_keys_rejected(self):
        prod=Fake(docs('a','b')); self.local.corrupt=True
        with self.assertRaises(ValueError): m.migrate(prod,self.local,'company')
    def test_schema_mismatch_no_delete(self):
        prod=Fake(docs('a'),schema=dict(SCHEMA,uniqueKey='wrong'))
        with self.assertRaises(ValueError): m.migrate(prod,self.local,'company')
        self.assertFalse(self.local.writes)
    def test_local_failure_not_hidden(self):
        self.local.fail_write=True
        with self.assertRaises(RuntimeError): m.migrate(Fake(docs('a')),self.local,'company')
        self.assertIn('may be partially replaced',self.err.getvalue())
    def test_prod_write_blocked(self):
        client=m.Solr(m.PROD,'test','test')
        with self.assertRaises(ValueError): client.request('/company/update',body={'delete':{'query':'*:*'}})
    def test_retry_get(self):
        from urllib.error import HTTPError
        client=m.Solr(m.PROD,'test','test')
        with patch.object(client.opener,'open',side_effect=[HTTPError('https://example.org',503,'x',{},None),io.BytesIO(b'{"responseHeader":{"status":0}}')]) as opener, patch.object(m.time,'sleep'):
            self.assertEqual(client.request('/company/schema')['responseHeader']['status'],0)
            self.assertEqual(opener.call_count,2)

class Cache(unittest.TestCase):
    def test_versioned_and_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); (root/'assets').mkdir(); p=root/'assets/app.js'
            p.write_bytes(b'const base="'+frontend.OLD+b'";')
            html=root/'index.html'; html.write_text('<script src="/assets/app.js"></script>')
            frontend.configure(root); first=html.read_text(); self.assertIn('?peviitor_v=',first)
            frontend.configure(root); self.assertEqual(first,html.read_text())
            p.write_bytes(p.read_bytes()+b'//new'); frontend.configure(root); self.assertNotEqual(first,html.read_text())

if __name__=='__main__': unittest.main(verbosity=2)
