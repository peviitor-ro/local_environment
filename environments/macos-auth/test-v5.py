#!/usr/bin/env python3
"""Offline integration tests: no Docker, credentials, or network required."""
import importlib.util
import io
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parent

def load(name):
    spec=importlib.util.spec_from_file_location(name,ROOT/(name+'.py'))
    module=importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    return module

patches=load('apply-api-patches'); migration=load('migrate-local'); filters=load('verify-local-filters'); v4=load('test-v4')
# Minimal synthetic snippets match the exact patch anchors, not full API copies.
SEARCH='''<?php
function normalize(string $v): string {return strtolower($v);}
function buildSolrQuery(array $params, int $start, int $rows): string {return '';}
try {
    $url  = $base . '?' . buildSolrQuery($params, $start, $rows);
} catch (Exception $e) { }
'''
COMPANIES='''<?php
try {
    $page = max(1, (int)($_GET['page'] ?? 1));
    $core = 'company';
    $qs = ["fl" => "id,company"];
    $result = ['name' => $doc['company'] ?? null];
} catch (Exception $e) { }
'''
SINGULAR='''<?php
$core = 'company';
if (!empty($name)) { $qs = ["q" => "company:*" . $name . "*"]; }
if ($needsUpdate && !empty($cif) && $updateSource) { }
echo json_encode(['companies' => $docs]);
'''
SUGGEST='''<?php
try {
    if (!isset($_GET['q']) || empty(trim($_GET['q']))) { exit; }
    $url = '?suggest.dictionary=jobTitleSuggester';
    echo json_encode(['suggestions' => $suggestions], JSON_UNESCAPED_UNICODE);
} catch (Exception $e) { }
'''

class Patches(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        for name,src in [('search',SEARCH),('companies',COMPANIES),('company',SINGULAR),('suggest',SUGGEST)]:
            p=self.root/'v1'/name/'index.php'; p.parent.mkdir(parents=True); p.write_text(src)
    def test_combined_and_idempotent(self):
        plan=patches.plan(self.root); self.assertEqual(len(plan),3)
        for name,p,old,new in plan:
            if name=='companies':
                self.assertIn("unset($_GET['cif']);",new)
                self.assertIn("$entry['name'] = $entry['company'];",new)
                self.assertLess(new.index(patches.compat.ADAPTER),new.index(patches.compat.OLD))
            p.write_text(new)
        self.assertEqual(patches.plan(self.root),[])
        self.assertEqual((self.root/'v1/company/index.php').read_text(),SINGULAR)
    def test_preflight_no_writes(self):
        patches.apply(self.root,True)
        self.assertEqual((self.root/'v1/search/index.php').read_text(),SEARCH)
    def test_unknown_source_no_writes(self):
        (self.root/'v1/suggest/index.php').write_text('<?php echo 1;')
        with self.assertRaises(ValueError): patches.apply(self.root,True)
        self.assertEqual((self.root/'v1/search/index.php').read_text(),SEARCH)
    def test_lint_failure_no_writes(self):
        with patch.object(patches.subprocess,'run',side_effect=subprocess.CalledProcessError(1,'php')):
            with self.assertRaises(subprocess.CalledProcessError): patches.apply(self.root)
        self.assertEqual((self.root/'v1/search/index.php').read_text(),SEARCH)
    def test_rollback_on_write_failure(self):
        real=patches.company.atomic_write; calls=[]
        def fail_second(p, text):
            calls.append(p)
            if len(calls)==2: raise OSError('simulated write error')
            real(p,text)
        with patch.object(patches.subprocess,'run'), patch.object(patches.Path,'home',return_value=self.root), patch.object(patches.company,'atomic_write',side_effect=fail_second):
            with self.assertRaises(OSError): patches.apply(self.root)
        self.assertEqual((self.root/'v1/search/index.php').read_text(),SEARCH)
        self.assertEqual((self.root/'v1/companies/index.php').read_text(),COMPANIES)
    @unittest.skipUnless(shutil.which('php'),'optional host PHP CLI not installed; installer lints PHP in Docker')
    def test_generated_php_lints(self):
        for name,p,old,new in patches.plan(self.root):
            result=subprocess.run(['php','-l'],input=new,text=True,capture_output=True)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr)

class Progress(unittest.TestCase):
    def test_stages_and_live_totals(self):
        prod=v4.Fake(v4.docs('a','b','c'),counts=[2,3,4],page_totals=[2,3,3]); local=v4.Fake(v4.docs('old'))
        out=io.StringIO()
        with redirect_stdout(out): migration.migrate(prod,local,'company')
        for token in ('schema identical','download scan','import LOCAL','verify LOCAL IDs','docs/s','WARNING PROD DRIFT','completed in'):
            self.assertIn(token,out.getvalue())
    def test_interrupt_before_write_preserves_local(self):
        prod=v4.Fake(v4.docs('a')); local=v4.Fake(v4.docs('old'))
        with patch.object(migration,'pages',side_effect=KeyboardInterrupt),redirect_stdout(io.StringIO()):
            with self.assertRaises(KeyboardInterrupt): migration.migrate(prod,local,'company')
        self.assertFalse(local.writes)
    def test_interrupt_after_delete_warns(self):
        prod=v4.Fake(v4.docs('a')); local=v4.Fake(v4.docs('old')); orig=local.request
        def request(path,params=None,body=None):
            if isinstance(body,list): raise KeyboardInterrupt
            return orig(path,params,body)
        err=io.StringIO()
        with patch.object(local,'request',side_effect=request),redirect_stdout(io.StringIO()),redirect_stderr(err):
            with self.assertRaises(KeyboardInterrupt): migration.migrate(prod,local,'company')
        self.assertIn('may be partially replaced',err.getvalue())
    def test_changed_schema_rejected_before_delete(self):
        # Simulated added/removed schema field mismatch; not a Docker schema install test.
        changed=dict(v4.SCHEMA,fields=v4.SCHEMA['fields']+[{'name':'new_field'}])
        for a,b in [(changed,v4.SCHEMA),(v4.SCHEMA,changed)]:
            prod=v4.Fake(v4.docs('a'),schema=a); local=v4.Fake(v4.docs('old'),schema=b)
            with redirect_stdout(io.StringIO()), self.assertRaises(ValueError): migration.migrate(prod,local,'company')
            self.assertFalse(local.writes)

class Filters(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.cfg=Path(self.tmp.name)/'api.env'; self.cfg.write_text('SOLR_SERVER = 172.168.0.10:8983\nPROTOCOL = http\nSOLR_USER = example\nSOLR_PASS = test-only\n')
        self.bad_city=False; self.bad_company=False; self.bad_suggestion=False
    def fake(self,base,path,params=None,auth=None):
        p=params or {}
        if base==filters.SOLR:
            if p.get('facet')=='true':
                field=p['facet.field']; values={'location':['București',3],'company':['FINASTRA ROMANIA S.R.L.',3],'title':['CURIER',3],'workmode':['remote',3]}[field]
                return {'facet_counts':{'facet_fields':{field:values}}}
            if path=='/company/select' and p['rows']==30: return {'response':{'docs':[{'company':'QUALITY SRL','id':'1'}]}}
            return {'response':{'numFound':3}}
        if path=='/total/': return {'total':{'jobs':3,'companies':3}}
        if path=='/search/':
            n=2 if self.bad_city and p.get('city')=='bucuresti' else 3
            return {'response':{'numFound':n,'docs':[{'company':'FINASTRA ROMANIA S.R.L.','workmode':'remote'}]}}
        if path in ('/company/','/companies/'):
            return {'total':3,'companies':[{'company':'QUALITY SRL','name':None if self.bad_company else 'QUALITY SRL'}]}
        if path=='/suggest/': return {'suggestions':[{'term':'Cariera' if self.bad_suggestion else 'CURIER'}]}
        raise AssertionError(path)
    def test_good(self):
        with patch.object(filters,'get',side_effect=self.fake): filters.verify(self.cfg)
    def test_bad_city(self):
        self.bad_city=True
        with patch.object(filters,'get',side_effect=self.fake), self.assertRaises(ValueError): filters.verify(self.cfg)
    def test_bad_adapter(self):
        self.bad_company=True
        with patch.object(filters,'get',side_effect=self.fake), self.assertRaises(ValueError): filters.verify(self.cfg)
    def test_bad_suggestion(self):
        self.bad_suggestion=True
        with patch.object(filters,'get',side_effect=self.fake), self.assertRaises(ValueError): filters.verify(self.cfg)

if __name__=='__main__': unittest.main(verbosity=2)
