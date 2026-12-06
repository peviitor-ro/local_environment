#!/usr/bin/env python3
"""Linux-specific offline preflight tests; no Docker or sudo execution."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
ROOT = Path(__file__).resolve().parent

class LinuxPreflight(unittest.TestCase):
    def run_shell(self, command, **extra):
        env=dict(os.environ, HELPER=str(ROOT/'linux-preflight.sh'), **extra)
        env.pop('BASH_ENV',None)
        env.pop('DOCKER_HOST',None)
        env.pop('DOCKER_CONTEXT',None)
        return subprocess.run(['bash','-ec','source "$HELPER"; '+command],env=env,capture_output=True,text=True)

    def test_password_policy(self):
        result=self.run_shell('for p in "Abcd123!" "Abcd123@" "Abcd123_" "Abcd123-" "Abcd123[" "Abcd123]" "abcdefghijklmno"; do validate_password "$p" || exit 1; done; for p in "short" "Abcd123" "" " Abcd123!" "Abcd123! "; do if validate_password "$p"; then exit 1; fi; done')
        self.assertEqual(result.returncode,0,result.stderr)

    def test_username(self):
        result=self.run_shell('valid_local_user "test-user_1"; if valid_local_user "bad:name" || valid_local_user ""; then exit 1; fi')
        self.assertEqual(result.returncode,0,result.stderr)

    def test_architecture(self):
        for arch,image in [('amd64','alexstefan1702/php-apache'),('x86_64','alexstefan1702/php-apache'),('aarch64','alexstefan1702/php-apache-arm'),('arm64','alexstefan1702/php-apache-arm')]:
            result=self.run_shell('choose_apache_image "$ARCH"',ARCH=arch)
            self.assertEqual(result.stdout.strip(),image)
            self.assertEqual(result.returncode,0)
        self.assertNotEqual(self.run_shell('choose_apache_image unknown').returncode,0)

    def test_docker_endpoint(self):
        stub='docker() { case "$1 $2" in "context show") echo default;; "context inspect") echo "$ENDPOINT";; "info ") return 0;; *) return 1;; esac; }; require_local_docker'
        self.assertEqual(self.run_shell(stub,ENDPOINT='unix:///var/run/docker.sock').returncode,0)
        for endpoint in ['ssh://remote','tcp://localhost:2375','unix:///run/user/1000/docker.sock']:
            self.assertNotEqual(self.run_shell(stub,ENDPOINT=endpoint).returncode,0)
        self.assertNotEqual(self.run_shell('export DOCKER_HOST=ssh://remote; require_local_docker').returncode,0)

    def test_target_safety(self):
        with tempfile.TemporaryDirectory() as h:
            result=self.run_shell('validate_target "$H/peviitor" "$H" "$H/project"',H=h)
            self.assertEqual(result.returncode,0,result.stderr)
            for command in ['validate_target / "$H" "$H/project"','validate_target "$H/peviitor" "$H" "$H/peviitor/project"']:
                self.assertNotEqual(self.run_shell(command,H=h).returncode,0)
            (Path(h)/'peviitor').symlink_to('/tmp')
            self.assertNotEqual(self.run_shell('validate_target "$H/peviitor" "$H" "$H/project"',H=h).returncode,0)

    def test_legacy_populate_delegates(self):
        with tempfile.TemporaryDirectory() as h:
            stub=Path(h)/'python3'
            stub.write_text('#!/bin/bash\nprintf "%s\\n" "$@"\n');stub.chmod(0o755)
            env=dict(os.environ,PATH=h+':'+os.environ['PATH'])
            result=subprocess.run(['bash',str(ROOT/'populate_local.sh'),'--core','company'],env=env,capture_output=True,text=True)
            self.assertEqual(result.returncode,0)
            self.assertEqual(result.stdout.splitlines(),['-u',str(ROOT/'migrate-local.py'),'--core','company'])

if __name__=='__main__': unittest.main(verbosity=2)
