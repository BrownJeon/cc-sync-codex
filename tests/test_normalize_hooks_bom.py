import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import os
import shutil

TOOL = Path(__file__).resolve().parents[1] / 'normalize-hooks-bom.py'


class NormalizeHooksBomTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='hooks-bom-test-')
        self.root = Path(self.tmp.name)
        (self.root / 'cc-sync-codex').mkdir()
        (self.root / 'TheRoute/.codex').mkdir(parents=True)
        self.target = self.root / 'TheRoute/.codex/hooks.json'
        self.data = b'\xef\xbb\xbf{\r\n  "hooks": {"SessionStart": [], "UserPromptSubmit": [{"custom": "keep"}]},\r\n  "custom": true\r\n}\r\n'
        self.target.write_bytes(self.data)

    def tearDown(self): self.tmp.cleanup()

    def run_tool(self, *extra):
        return subprocess.run([sys.executable, str(TOOL), '--root', str(self.root),
                               '--project', 'TheRoute', *extra], capture_output=True, text=True)

    def test_check_apply_and_idempotence_preserve_bytes(self):
        sha = hashlib.sha256(self.data).hexdigest()
        self.assertEqual(self.run_tool().returncode, 1)
        self.assertEqual(self.target.read_bytes(), self.data)
        result = self.run_tool('--apply', '--expected-sha256', sha)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.target.read_bytes(), self.data[3:])
        backup, = (self.root / 'cc-sync-codex/backups').glob('hooks-bom-*/hooks.json.before')
        self.assertEqual(backup.read_bytes(), self.data)
        self.assertEqual(json.loads(self.target.read_text())['hooks']['UserPromptSubmit'][0]['custom'], 'keep')
        self.assertEqual(self.run_tool().returncode, 0)

    def test_wrong_sha_and_invalid_json_are_unchanged(self):
        self.assertNotEqual(self.run_tool('--apply', '--expected-sha256', '0' * 64).returncode, 0)
        self.assertEqual(self.target.read_bytes(), self.data)
        self.target.write_bytes(b'\xef\xbb\xbf{"hooks":')
        current = self.target.read_bytes()
        self.assertNotEqual(self.run_tool('--apply', '--expected-sha256', hashlib.sha256(current).hexdigest()).returncode, 0)
        self.assertEqual(self.target.read_bytes(), current)

    def test_backup_symlink_and_target_symlink_rejected(self):
        (self.root / 'outside').mkdir()
        (self.root / 'cc-sync-codex/backups').symlink_to(self.root / 'outside')
        sha = hashlib.sha256(self.data).hexdigest()
        self.assertNotEqual(self.run_tool('--apply', '--expected-sha256', sha).returncode, 0)
        self.assertEqual(self.target.read_bytes(), self.data)
        self.assertEqual(list((self.root / 'outside').iterdir()), [])
        self.target.unlink()
        self.target.symlink_to(self.root / 'outside')
        self.assertNotEqual(self.run_tool().returncode, 0)


class GeneratorIntegrationTests(unittest.TestCase):
    def test_bom_fix_does_not_erase_custom_hooks_on_next_run(self):
        pwsh = os.environ.get('PWSH') or shutil.which('pwsh')
        if not pwsh:
            self.skipTest('PowerShell unavailable')
        source = (TOOL.parent / 'sync-projects.ps1').read_text(encoding='utf-8-sig')
        functions = source[source.index('function Get-ProjectRoot'):source.index('function Read-Frontmatter')]
        with tempfile.TemporaryDirectory(prefix='hooks-generator-test-') as name:
            root = Path(name)
            tools = root / 'cc-sync-codex'
            tools.mkdir()
            for item in ('normalize-hooks-bom.py', 'sync-procedure-blocks.py'):
                shutil.copyfile(TOOL.parent / item, tools / item)
            target = root / 'TheRoute/.codex/hooks.json'
            target.parent.mkdir(parents=True)
            original = b'\xef\xbb\xbf{"hooks":{"UserPromptSubmit":[{"custom":"keep"}]},"extra":true}'
            target.write_bytes(original)
            harness = tools / 'harness.ps1'
            harness.write_text('''param([switch]$Check)
$ErrorActionPreference='Stop'
$root=Split-Path $PSScriptRoot -Parent
$backupRoot=Join-Path $PSScriptRoot 'backups'
$PreviewDir=$null
$drift=[System.Collections.Generic.List[string]]::new()
''' + functions + '''
Write-Or-Check 'TheRoute' '.codex/hooks.json' '{"hooks":{}}'
if ($Check -and $drift.Count -ne 1) { throw 'drift missing' }
''', encoding='utf-8')
            command = [pwsh, '-NoProfile', '-File', str(harness)]
            checked = subprocess.run(command + ['-Check'], capture_output=True, text=True)
            self.assertEqual(checked.returncode, 0, checked.stderr)
            self.assertEqual(target.read_bytes(), original)
            applied = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(applied.returncode, 0, applied.stderr)
            self.assertEqual(target.read_bytes(), original[3:])
            self.assertIn('differs from generated JSON', applied.stdout)
            repeated = subprocess.run(command, capture_output=True, text=True)
            self.assertNotEqual(repeated.returncode, 0)
            self.assertEqual(target.read_bytes(), original[3:])


if __name__ == '__main__': unittest.main()
