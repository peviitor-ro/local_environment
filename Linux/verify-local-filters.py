#!/usr/bin/env python3
"""Read-only live smoke tests of V5 API filters, using current LOCAL index terms."""
import argparse
import base64
import json
from pathlib import Path
import re
import sys
import unicodedata
from urllib.parse import urlencode
from urllib.request import Request, build_opener, HTTPRedirectHandler
from urllib.error import HTTPError, URLError

UI = 'http://localhost:8081/api/v1'
SOLR = 'http://localhost:8983/solr'
class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None

def get(base, path, params=None, auth=None):
    url = base + path + '?' + urlencode(params or {})
    headers = {'Authorization': auth} if auth else {}
    with build_opener(NoRedirect()).open(Request(url, headers=headers), timeout=30) as resp:
        data = json.load(resp)
    if not isinstance(data, dict) or data.get('error'):
        raise ValueError('Invalid response: ' + path)
    return data

def fold(text):
    return ''.join(c for c in unicodedata.normalize('NFD', text.lower()) if not unicodedata.combining(c))

def cityfold(text):
    return re.sub(r'[.,;:]', '', fold(text.strip()))

def facets(core, field, auth):
    d = get(SOLR, '/' + core + '/select', {'q':'*:*','rows':0,'wt':'json','facet':'true','facet.field':field,'facet.limit':-1,'facet.mincount':1,'json.nl':'flat'}, auth)
    values = d['facet_counts']['facet_fields'][field]
    if len(values)%2:
        raise ValueError('Invalid facet response')
    return [v for v in values[::2] if isinstance(v,str) and v.strip()]

def count_search(params):
    r = get(UI, '/search/', dict(params, page=1, rows=4))['response']
    if r['numFound'] <= 0 or not r['docs']:
        raise ValueError('Search returned no documents')
    return r

def verify(path):
    cfg = dict((k.strip(),v.strip()) for k,v in (line.split('=',1) for line in path.read_text().splitlines() if '=' in line))
    if cfg.get('SOLR_SERVER') != '172.168.0.10:8983' or cfg.get('PROTOCOL') != 'http':
        raise ValueError('Unexpected local config')
    auth = 'Basic ' + base64.b64encode((cfg['SOLR_USER']+':'+cfg['SOLR_PASS']).encode()).decode()
    counts = {core:get(SOLR, '/'+core+'/select', {'q':'*:*','rows':0,'wt':'json'}, auth)['response']['numFound'] for core in ('job','company')}
    total = get(UI,'/total/')['total']
    if total.get('jobs')!=counts['job'] or total.get('companies')!=counts['company']:
        raise ValueError('API totals do not match LOCAL counts')
    print(f"PASS: API totals match LOCAL ({counts['job']:,} jobs; {counts['company']:,} companies)",flush=True)
    cities = [x for x in facets('job','location',auth) if ',' not in x and '*' not in x and cityfold(x) not in ('romania','')]
    if not cities: raise ValueError('No suitable indexed location to test')
    city = next((x for x in cities if cityfold(x)=='bucuresti'), None) or next((x for x in cities if fold(x)!=x.lower()),cities[0])
    variants = [city, cityfold(city), cityfold(city).upper()]
    results = [count_search({'city':v})['numFound'] for v in variants]
    if len(set(results))!=1: raise ValueError('City variants yield different counts')
    wildcard=count_search({'city':cityfold(city)+','+cityfold(city)+'*'})['numFound']
    if wildcard<results[0]: raise ValueError('City prefix search lost exact matches')
    print(f'PASS: city variants ({city}; {results[0]} jobs), wildcard {wildcard}',flush=True)
    companies = [x for x in facets('job','company',auth) if not any(c in x for c in ',"\\')]
    if not companies: raise ValueError('No suitable indexed job company to test')
    company = next((x for x in companies if 'FINASTRA' in x),None) or next((x for x in companies if not re.search(r'[.,;:]',x)), companies[0])
    r=count_search({'company':company})
    if not all(d.get('company') in (company, re.sub(r'[.,;:]', '', company), company.replace('.', '')) for d in r['docs']): raise ValueError('Company filter returned unexpected employer')
    print(f"PASS: exact job company filter ({company}; {r['numFound']} jobs)",flush=True)
    modes=[x for x in facets('job','workmode',auth) if not any(c in x for c in ',"\\')]
    if not modes: raise ValueError('No indexed workmode to test')
    mode=next((x for x in modes if x=='remote'), modes[0])
    r=count_search({'workmode':mode})
    if not all(d.get('workmode')==mode for d in r['docs']): raise ValueError('Workmode filter returned unexpected value')
    print(f"PASS: workmode filter ({mode}; {r['numFound']} jobs)",flush=True)
    if counts['job'] > 4:
        a=get(UI,'/search/',{'page':1,'rows':4})['response']
        b=get(UI,'/search/',{'page':2,'rows':4})['response']
        ak={d['url'] for d in a['docs']}; bk={d['url'] for d in b['docs']}
        if a['numFound']!=counts['job'] or b['numFound']!=counts['job'] or len(ak)!=4 or len(bk)!=min(4,counts['job']-4) or ak&bk:
            raise ValueError('Pagination returned overlapping or missing records')
        print('PASS: pagination pages 1 and 2',flush=True)
    else:
        print('WARNING: too few jobs to test pagination',flush=True)
    # Use an indexed registry document, not a hardcoded company or a job-only registry.
    raw=get(SOLR,'/company/select',{'q':'*:*','rows':30,'fl':'id,company','wt':'json'},auth)['response']['docs']
    terms=[m.group() for d in raw if isinstance(d.get('company'),str) for m in re.finditer(r'[A-Za-z0-9]{4,}',d['company']) if m.group().upper() not in ('SOCIETATEA','COMPANY')]
    if not terms: raise ValueError('No suitable registry name to test')
    query=terms[0]
    singular=get(UI,'/company/',{'name':query,'rows':10})
    plural=get(UI,'/companies/',{'name':query,'rows':10})
    if singular['total']<=0 or plural['total']!=singular['total'] or not plural['companies'] or not all(d.get('name') and d.get('name')==d.get('company') for d in plural['companies']) or {d['company'] for d in plural['companies']}!={d['company'] for d in singular['companies']}:
        raise ValueError('Company compatibility response mismatch')
    print(f"PASS: plural/singular company lookup ({query}; {plural['total']} matches)",flush=True)
    titles=facets('job','title',auth)
    if not titles: raise ValueError('No indexed job titles')
    tokens=[m.group() for t in titles for m in re.finditer(r'[^\W\d_]{3,}',t)]
    if not tokens: raise ValueError('No suitable suggestion query')
    query='cur' if any('cur' in fold(t) for t in titles) else fold(tokens[0])[:4]
    suggestions=get(UI,'/suggest/',{'q':query})['suggestions']
    keys=[fold(d['term'].strip()) for d in suggestions]
    if not keys or len(keys)!=len(set(keys)) or any(query not in k for k in keys):
        raise ValueError('Suggestions missing, duplicated or irrelevant')
    print(f'PASS: relevant unique suggestions ({query}; {len(keys)} returned)',flush=True)

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('config',type=Path); args=p.parse_args()
    try: verify(args.config)
    except (HTTPError,URLError,OSError,ValueError,KeyError,TypeError) as e:
        print('FAIL: local filter smoke test:',str(e) if isinstance(e,ValueError) else type(e).__name__,file=sys.stderr)
        sys.exit(1)
