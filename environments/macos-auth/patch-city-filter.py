#!/usr/bin/env python3
"""Local API v1 city filter patch for the source layout at da44d24."""
from pathlib import Path
import subprocess
import tempfile
import shutil
import os
import sys
import stat

MARKER = 'function peviitorCityFilter('
HELPER = r'''// Resolve normalized frontend city tokens against exact indexed terms.
function peviitorCityFilter(string $input, string $base, $user, $pass): ?string {
    $patterns = [];
    foreach (explode(',', $input) as $item) {
        $item = trim($item);
        $prefix = substr($item, -1) === '*';
        $key = normalize($prefix ? substr($item, 0, -1) : $item);
        if ($key !== '') {
            $patterns[] = [$key, $prefix];
        }
    }
    if (!$patterns) {
        return null;
    }
    $query = http_build_query([
        'q' => '*:*', 'rows' => 0, 'wt' => 'json', 'facet' => 'true',
        'facet.field' => 'location', 'facet.limit' => -1,
        'facet.mincount' => 1, 'json.nl' => 'flat'
    ], '', '&', PHP_QUERY_RFC3986);
    $data = fetchJson($base . '?' . $query, $user, $pass, 4);
    $terms = $data['facet_counts']['facet_fields']['location'] ?? null;
    if (!is_array($terms) || array_values($terms) !== $terms || count($terms) % 2 !== 0) {
        throw new RuntimeException('Invalid Solr location facet response');
    }
    $matches = [];
    for ($i = 0; $i < count($terms); $i += 2) {
        $term = $terms[$i];
        if (!is_string($term) || !is_numeric($terms[$i + 1])) {
            throw new RuntimeException('Invalid Solr location facet entry');
        }
        $normalized = normalize($term);
        foreach ($patterns as [$key, $prefix]) {
            if ($normalized === $key || ($prefix && strpos($normalized, $key) === 0)) {
                $matches[] = $term;
                break;
            }
        }
    }
    if (!$matches) {
        return null;
    }
    // Exact-term OR filter. Use a separator that cannot collide with any term.
    $separator = '__PEVIITOR_CITY_SEPARATOR__';
    $all = implode('', $matches);
    while (strpos($all, $separator) !== false) {
        $separator .= '_';
    }
    $fq = '{!terms f=location separator=' . $separator . ' v=$peviitorCityTerms}';
    return '&fq=' . rawurlencode($fq)
        . '&peviitorCityTerms=' . rawurlencode(implode($separator, $matches));
}

'''
OLD = "$url  = $base . '?' . buildSolrQuery($params, $start, $rows);"
NEW = r'''$cityFilter = '';
    if (isset($params['city']) && trim($params['city']) !== '') {
        $cityFilter = peviitorCityFilter($params['city'], $base, $SOLR_USER, $SOLR_PASS);
        if ($cityFilter === null) {
            http_response_code(404);
            echo json_encode(['error' => 'No jobs found']);
            exit;
        }
        unset($params['city']);
    }
    $url  = $base . '?' . buildSolrQuery($params, $start, $rows) . $cityFilter;'''
ANCHOR = 'function buildSolrQuery(array $params, int $start, int $rows): string {'

def patch(source):
    if MARKER in source:
        if NEW not in source or HELPER not in source:
            raise ValueError('Partial or different patch detected; no changes made')
        return source
    for token in (ANCHOR, OLD, 'function normalize(string $v): string {'):
        if source.count(token) != 1:
            raise ValueError('Unexpected API source layout; no changes made')
    return source.replace(ANCHOR, HELPER + ANCHOR, 1).replace(OLD, NEW, 1)

def main():
    p = Path.home() / 'peviitor/build/api/v1/search/index.php'
    original = p.read_text(encoding='utf-8')
    updated = patch(original)
    if updated == original:
        print('PASS: city patch already installed')
        return
    subprocess.run(['docker', 'exec', '-i', 'apache-container', 'php', '-l'],
                   input=updated, text=True, check=True)
    backup_dir = Path(tempfile.mkdtemp(prefix='peviitor-city-backup-', dir=Path.home()))
    backup = backup_dir / 'index.php'
    shutil.copy2(p, backup)
    print('Backup:', backup, flush=True)
    # Replace atomically, retaining permission bits; backup stays outside web root.
    fd, temp = tempfile.mkstemp(prefix='.city-patch-', dir=p.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            f.write(updated)
        os.chmod(temp, stat.S_IMODE(p.stat().st_mode))
        os.replace(temp, p)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)
    print('PASS: local API city filter patched; no Solr changes')

if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError) as e:
        print('FAIL:', e, file=sys.stderr)
        sys.exit(1)
