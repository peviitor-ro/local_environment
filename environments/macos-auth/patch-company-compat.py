#!/usr/bin/env python3
"""Local legacy frontend adapter: preserve the singular company API and Solr."""
from pathlib import Path
import os, shutil, stat, subprocess, tempfile, sys

OLD = '    // Named lookup for the local frontend: only companies with indexed jobs.\n    if (array_key_exists(\'name\', $_GET)) {\n        if (!is_string($_GET[\'name\'])) {\n            http_response_code(400);\n            echo json_encode([\'error\'=>\'Invalid name\']);\n            exit;\n        }\n        $name = trim($_GET[\'name\']);\n        $page = max(1, (int)($_GET[\'page\'] ?? 1));\n        $rows = min(1000, max(1, (int)($_GET[\'rows\'] ?? 100)));\n        $jobBase = "$PROTOCOL://$SOLR_SERVER/solr/job/select";\n        $matches = peviitorMatchingTerms($jobBase, $SOLR_USER, $SOLR_PASS, \'company\', $name);\n        $total = count($matches);\n        $offset = $page > intdiv(PHP_INT_MAX, $rows) ? PHP_INT_MAX : ($page-1)*$rows;\n        $companies = [];\n        foreach (array_slice($matches, $offset, $rows) as $match) {\n            $companies[] = [\'name\'=>$match[\'term\'], \'company\'=>$match[\'term\'], \'jobs\'=>$match[\'count\']];\n        }\n        echo json_encode([\'total\'=>$total, \'companies\'=>$companies], JSON_UNESCAPED_UNICODE);\n        exit;\n    }\n\n'
ADAPTER = "    // PEVIITOR_LOCAL_COMPANY_ADAPTER_V2\n    // Reuse the production-style company lookup for nonempty name searches.\n    if (isset($_GET['name']) && is_string($_GET['name']) && trim($_GET['name']) !== '') {\n        $_GET['name'] = trim($_GET['name']);\n        // Never allow the CIF lookup (which may write to Solr) through this adapter.\n        unset($_GET['cif']);\n        // The legacy plural route uses one-based pagination; singular uses zero-based.\n        $_GET['page'] = max(1, (int)($_GET['page'] ?? 1)) - 1;\n        ob_start();\n        require __DIR__ . '/../company/index.php';\n        $body = ob_get_clean();\n        $decoded = json_decode($body, true);\n        if (is_array($decoded) && isset($decoded['companies']) && is_array($decoded['companies'])) {\n            foreach ($decoded['companies'] as &$entry) {\n                if (is_array($entry) && isset($entry['company'])) {\n                    $entry['name'] = $entry['company'];\n                }\n            }\n            unset($entry);\n            echo json_encode($decoded, JSON_UNESCAPED_UNICODE);\n        } else {\n            echo $body;\n        }\n        exit;\n    }\n\n"

def transform(source, singular):
    for token in ("$core = 'company';", '"q" => "company:*"', "if (!empty($name))", "if ($needsUpdate && !empty($cif) && $updateSource)", "'companies' => $docs"):
        if token not in singular:
            raise ValueError('Unknown singular company endpoint; no changes made')
    if 'PEVIITOR_LOCAL_COMPANY_ADAPTER_V2' in source:
        if ADAPTER not in source or OLD not in source:
            raise ValueError('Unknown existing adapter; no changes made')
        return source
    if source.count(OLD) != 1:
        raise ValueError('Previous company patch not found exactly; no changes made')
    return source.replace(OLD, ADAPTER + OLD, 1)

def atomic_write(path, data):
    fd, temp = tempfile.mkstemp(prefix='.peviitor-adapter-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            f.write(data)
        os.chmod(temp, stat.S_IMODE(path.stat().st_mode))
        os.replace(temp, path)
    finally:
        if os.path.exists(temp): os.unlink(temp)

def main():
    root = Path.home() / 'peviitor/build/api/v1'
    target = root / 'companies/index.php'
    singular = root / 'company/index.php'
    source = target.read_text(encoding='utf-8')
    new = transform(source, singular.read_text(encoding='utf-8'))
    if new == source:
        print('PASS: adapter already installed'); return
    subprocess.run(['docker','exec','-i','apache-container','php','-l'], input=new, text=True, check=True)
    backup = Path(tempfile.mkdtemp(prefix='peviitor-company-adapter-backup-', dir=Path.home())) / 'index.php'
    shutil.copy2(target, backup)
    print('Backup:', backup, flush=True)
    atomic_write(target, new)
    print('PASS: legacy company search uses existing singular API; no Solr changes')

if __name__ == '__main__':
    try: main()
    except (OSError, ValueError, subprocess.CalledProcessError) as e:
        print('FAIL:', e, file=sys.stderr); sys.exit(1)
