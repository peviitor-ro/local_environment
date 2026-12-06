#!/usr/bin/env python3
"""Local compatibility patch for API da44d24. Does not write to Solr."""
from pathlib import Path
import os, shutil, stat, subprocess, tempfile, sys

HELPERS = r'''// PEVIITOR_LOCAL_JOB_FACET_V1
function peviitorFold($s) {
    return strtr(mb_strtolower(trim($s), 'UTF-8'), [
        'ă'=>'a','â'=>'a','î'=>'i','ș'=>'s','ş'=>'s','ț'=>'t','ţ'=>'t'
    ]);
}
function peviitorMatchingTerms($base, $user, $pass, $field, $input) {
    if (!in_array($field, ['company', 'title'], true)) {
        throw new RuntimeException('Unexpected facet field');
    }
    $qs = http_build_query([
        'q'=>'*:*', 'rows'=>0, 'wt'=>'json', 'facet'=>'true',
        'facet.field'=>$field, 'facet.limit'=>-1, 'facet.mincount'=>1,
        'json.nl'=>'flat'
    ], '', '&', PHP_QUERY_RFC3986);
    $data = fetchJson($base . '?' . $qs, $user, $pass, 4);
    $terms = $data['facet_counts']['facet_fields'][$field] ?? null;
    if (!is_array($terms) || array_values($terms) !== $terms || count($terms)%2 !== 0) {
        throw new RuntimeException('Invalid Solr facet response');
    }
    $needle = peviitorFold($input);
    $result = [];
    for ($i=0; $i<count($terms); $i+=2) {
        $term = $terms[$i]; $count = $terms[$i+1];
        if (!is_string($term) || !is_numeric($count)) {
            throw new RuntimeException('Invalid Solr facet entry');
        }
        if (trim($term) === '') { continue; }
        $fold = peviitorFold($term);
        if ($needle !== '' && strpos($fold, $needle) === false) { continue; }
        $result[] = ['term'=>$term, 'count'=>(int)$count,
            'rank'=>$fold === $needle ? 0 : (strpos($fold, $needle) === 0 ? 1 : 2)];
    }
    usort($result, function($a,$b) {
        return ($a['rank'] <=> $b['rank']) ?: ($b['count'] <=> $a['count']) ?: strcmp($a['term'],$b['term']);
    });
    return $result;
}

'''
COMPANY_BRANCH = r'''    // Named lookup for the local frontend: only companies with indexed jobs.
    if (array_key_exists('name', $_GET)) {
        if (!is_string($_GET['name'])) {
            http_response_code(400);
            echo json_encode(['error'=>'Invalid name']);
            exit;
        }
        $name = trim($_GET['name']);
        $page = max(1, (int)($_GET['page'] ?? 1));
        $rows = min(1000, max(1, (int)($_GET['rows'] ?? 100)));
        $jobBase = "$PROTOCOL://$SOLR_SERVER/solr/job/select";
        $matches = peviitorMatchingTerms($jobBase, $SOLR_USER, $SOLR_PASS, 'company', $name);
        $total = count($matches);
        $offset = $page > intdiv(PHP_INT_MAX, $rows) ? PHP_INT_MAX : ($page-1)*$rows;
        $companies = [];
        foreach (array_slice($matches, $offset, $rows) as $match) {
            $companies[] = ['name'=>$match['term'], 'company'=>$match['term'], 'jobs'=>$match['count']];
        }
        echo json_encode(['total'=>$total, 'companies'=>$companies], JSON_UNESCAPED_UNICODE);
        exit;
    }

'''
SUGGEST_BODY = r'''    if (!isset($_GET['q']) || !is_string($_GET['q']) || trim($_GET['q']) === '') {
        echo json_encode(['suggestions'=>[]], JSON_UNESCAPED_UNICODE);
        exit;
    }
    $query = trim($_GET['q']);
    $base = "$PROTOCOL://$SOLR_SERVER/solr/job/select";
    $matches = peviitorMatchingTerms($base, $SOLR_USER, $SOLR_PASS, 'title', $query);
    $suggestions = [];
    $seen = [];
    foreach ($matches as $match) {
        $key = peviitorFold($match['term']);
        if (isset($seen[$key])) { continue; }
        $seen[$key] = true;
        $suggestions[] = ['term'=>$match['term'], 'weight'=>0, 'payload'=>''];
        if (count($suggestions) >= 10) { break; }
    }
    echo json_encode(['suggestions'=>$suggestions], JSON_UNESCAPED_UNICODE);
'''

def replace_once(src, old, new):
    if src.count(old) != 1:
        raise ValueError('Unexpected source layout: ' + old[:80])
    return src.replace(old,new,1)

def patch_company(src):
    if 'PEVIITOR_LOCAL_JOB_FACET_V1' in src:
        if HELPERS not in src or COMPANY_BRANCH not in src:
            raise ValueError('Different company patch already present')
        return src
    for token in ('"fl" => "id,company"', "'name' => $doc['company'] ?? null", "$core = 'company';"):
        if token not in src: raise ValueError('Unknown companies endpoint')
    src=replace_once(src, 'try {', HELPERS+'try {')
    return replace_once(src, "    $page = max(1, (int)($_GET['page'] ?? 1));", COMPANY_BRANCH+"    $page = max(1, (int)($_GET['page'] ?? 1));")

def patch_suggest(src):
    if 'PEVIITOR_LOCAL_JOB_FACET_V1' in src:
        if HELPERS not in src or SUGGEST_BODY not in src:
            raise ValueError('Different suggest patch already present')
        return src
    for token in ('suggest.dictionary=jobTitleSuggester', "echo json_encode(['suggestions' => $suggestions], JSON_UNESCAPED_UNICODE);"):
        if token not in src: raise ValueError('Unknown suggest endpoint')
    src=replace_once(src,'try {',HELPERS+'try {')
    start="    if (!isset($_GET['q']) || empty(trim($_GET['q']))) {"
    end="} catch (Exception $e) {"
    if src.count(start)!=1 or src.count(end)!=1: raise ValueError('Unexpected suggest source layout')
    a,b=src.index(start),src.index(end)
    if a>=b: raise ValueError('Unexpected suggest source order')
    return src[:a]+SUGGEST_BODY+'\n'+src[b:]

def atomic_write(path, data):
    fd, temp = tempfile.mkstemp(prefix='.peviitor-patch-', dir=path.parent)
    try:
        with os.fdopen(fd,'w',encoding='utf-8') as f: f.write(data)
        os.chmod(temp,stat.S_IMODE(path.stat().st_mode))
        os.replace(temp,path)
    finally:
        if os.path.exists(temp): os.unlink(temp)

def main():
    root=Path.home()/'peviitor/build/api/v1'
    specs=[('companies',patch_company),('suggest',patch_suggest)]
    changes=[]
    for name, patch in specs:
        p=root/name/'index.php'; original=p.read_text(encoding='utf-8'); new=patch(original)
        if new!=original: changes.append((name,p,original,new))
    if not changes:
        print('PASS: patches already installed'); return
    for name,p,old,new in changes:
        subprocess.run(['docker','exec','-i','apache-container','php','-l'],input=new,text=True,check=True)
    backup=Path(tempfile.mkdtemp(prefix='peviitor-company-suggest-backup-',dir=Path.home()))
    for name,p,old,new in changes: shutil.copy2(p,backup/(name+'.php'))
    print('Backup:',backup,flush=True)
    written=[]
    try:
        for name,p,old,new in changes:
            atomic_write(p,new); written.append((p,old))
    except Exception:
        for p,old in reversed(written): atomic_write(p,old)
        raise
    print('PASS: local companies and suggest API patched; no Solr changes')

if __name__=='__main__':
    try: main()
    except (OSError,ValueError,subprocess.CalledProcessError) as e:
        print('FAIL:',e,file=sys.stderr); sys.exit(1)
