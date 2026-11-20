"""Selective hook generation tests. Writes only disposable /tmp synthetic workspaces."""
import json
import os
from pathlib import Path
import shutil
import shlex
import stat
import subprocess
import tempfile
import unittest

SOURCE = Path(__file__).resolve().parents[1] / 'sync-projects.ps1'
EXAMPLE = SOURCE.parent.parent / '.claude/tools/demo-gate/integration/hooks-merge.example.json'
REGISTRY = SOURCE.parent.parent / '.claude/tools/demo-gate/projects.json'
UI_PROJECTS = tuple(json.loads(REGISTRY.read_text())['ui_projects'])
PWSH = os.environ.get('PWSH') or shutil.which('pwsh')


@unittest.skipUnless(PWSH, 'PowerShell unavailable; set PWSH to an explicitly reviewed executable')
class DemoPromptSelectiveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='synthetic-demo-prompt-', dir='/tmp')
        self.root = Path(self.tmp.name)
        tools = self.root / 'cc-sync-codex'
        tools.mkdir()
        self.script = tools / 'sync-projects.ps1'
        shutil.copyfile(SOURCE, self.script)
        shutil.copyfile(SOURCE.parent / 'codex-model-policy.ps1', tools / 'codex-model-policy.ps1')
        registry = self.root / '.claude/tools/demo-gate/projects.json'
        registry.parent.mkdir(parents=True)
        shutil.copyfile(REGISTRY, registry)
        self.original = {
            'description': 'synthetic preserved description',
            'custom': {'keep': ['synthetic-value', 7]},
            'hooks': {
                'SessionStart': [{'hooks': [{'type': 'command', 'command': 'synthetic-session-start'}]}],
                'Stop': [{'hooks': [{'type': 'command', 'command': 'synthetic-stop'}]}],
                'UserPromptSubmit': [{'matcher': '', 'hooks': [{'type': 'command', 'command': 'synthetic-existing-prompt', 'timeout': 4}]}],
            },
        }
        self.paths = {}
        for project in (*UI_PROJECTS, 'TradingInvest', 'synthetic-other'):
            path = self.root / project / '.codex/hooks.json'
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(self.original, ensure_ascii=False, indent=2) + '\n')
            path.chmod(0o640)
            self.paths[project] = path
            sentinel = path.parent / 'agents/synthetic-keep.toml'
            sentinel.parent.mkdir()
            sentinel.write_text('synthetic = "preserve"\n')
        self.command = json.loads(EXAMPLE.read_text())['UserPromptSubmit'][0]['hooks'][0]['command']
        self.before = self.snapshot()

    def tearDown(self):
        self.tmp.cleanup()

    def snapshot(self):
        return {str(p.relative_to(self.root)): p.read_bytes() for p in self.root.rglob('*') if p.is_file() and not p.is_symlink() and p.relative_to(self.root).parts[0] != 'synthetic_home'}

    def run_mode(self, *args):
        # No real HOME/Codex/PowerShell state or task environment is inherited.
        home = self.root / 'synthetic_home'
        home.mkdir(exist_ok=True)
        env = {'HOME': str(home), 'PATH': os.environ.get('PATH', '/usr/bin:/bin'), 'TMPDIR': '/tmp', 'POWERSHELL_TELEMETRY_OPTOUT': '1', 'DOTNET_CLI_TELEMETRY_OPTOUT': '1'}
        return subprocess.run([PWSH, '-NoLogo', '-NoProfile', '-NonInteractive', '-File', str(self.script), *args], cwd=self.root, env=env, capture_output=True, text=True)

    def bjj(self, *args):
        return self.run_mode('-DemoPromptProject', 'bjj-trainning', *args)

    def assert_expected_handler(self, project, handler):
        self.assertEqual(handler['type'], 'command')
        self.assertEqual(handler['timeout'], 10)
        if project in ('StockInvest', 'bjj-trainning'):
            self.assertEqual(handler['command'], self.command)
            self.assertNotIn('commandWindows', handler)
        else:
            self.assertIn('/bin/sh -c', handler['command'])
            self.assertIn('/usr/bin/uname -s', handler['command'])
            self.assertIn('codex-prompt', handler['command'])
            self.assertEqual(handler['commandWindows'], 'cmd.exe /D /C exit 0')

    def test_check_apply_idempotence_preserve_other_projects_fields_and_mode(self):
        checked = self.bjj('-Check')
        self.assertEqual(checked.returncode, 1, checked.stderr)
        self.assertIn('bjj-trainning/.codex/hooks.json', checked.stdout)
        self.assertEqual(self.snapshot(), self.before)
        applied = self.bjj()
        self.assertEqual(applied.returncode, 0, applied.stderr)
        target = self.paths['bjj-trainning']
        after = json.loads(target.read_text())
        for name in ('description', 'custom'):
            self.assertEqual(after[name], self.original[name])
        for event in ('SessionStart', 'Stop'):
            self.assertEqual(after['hooks'][event], self.original['hooks'][event])
        self.assertEqual(after['hooks']['UserPromptSubmit'][0], self.original['hooks']['UserPromptSubmit'][0])
        self.assertEqual(after['hooks']['UserPromptSubmit'][1]['hooks'][0]['command'], self.command)
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o640)
        self.assertFalse(target.read_bytes().startswith(b'\xef\xbb\xbf'))
        self.assertEqual({k: v for k, v in self.snapshot().items() if k != 'bjj-trainning/.codex/hooks.json'}, {k: v for k, v in self.before.items() if k != 'bjj-trainning/.codex/hooks.json'})
        data = target.read_bytes()
        self.assertEqual(self.bjj().returncode, 0)
        self.assertEqual(self.bjj('-Check').returncode, 0)
        self.assertEqual(target.read_bytes(), data)

    def test_legacy_stock_only_remains_exactly_one_target(self):
        result = self.run_mode('-DemoPromptStockOnly')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.paths['bjj-trainning'].read_bytes(), self.before['bjj-trainning/.codex/hooks.json'])
        self.assertEqual(len(json.loads(self.paths['StockInvest'].read_text())['hooks']['UserPromptSubmit']), 2)
        self.assertEqual(self.run_mode('-DemoPromptStockOnly', '-Check').returncode, 0)

    def test_unknown_target_and_mixed_modes_refuse_without_changes(self):
        for args in [('-DemoPromptProject', 'TradingInvest'), ('-DemoPromptProject', 'home-m4-api'), ('-DemoPromptProject', '../outside'), ('-DemoPromptProject', 'bjj-trainning', '-DemoPromptStockOnly'), ('-DemoPromptProject', 'bjj-trainning', '-ModelsOnly'), ('-DemoPromptProject', 'bjj-trainning', '-ClaudeReviewOnly')]:
            self.assertNotEqual(self.run_mode(*args).returncode, 0, args)
            self.assertEqual(self.snapshot(), self.before)

    def test_existing_lock_is_never_deleted_or_ignored(self):
        lock = Path(str(self.paths['bjj-trainning']) + '.demo-gate.lock')
        lock.write_text('synthetic-holder')
        result = self.bjj()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(lock.read_text(), 'synthetic-holder')
        self.assertEqual(self.paths['bjj-trainning'].read_bytes(), self.before['bjj-trainning/.codex/hooks.json'])

    def test_conflict_duplicate_or_extra_handler_fields_refuse(self):
        own = {'hooks': [{'type': 'command', 'command': self.command, 'timeout': 10}]}
        variants = [
            [{'hooks': [{'type': 'command', 'command': 'synthetic-conflicting codex-prompt', 'timeout': 10}]}],
            [own, own],
            [{'hooks': [{**own['hooks'][0], 'async': True}]}],
            [{'matcher': '*', **own}],
        ]
        for entries in variants:
            value = json.loads(json.dumps(self.original)); value['hooks']['UserPromptSubmit'] = entries
            target = self.paths['bjj-trainning']; target.write_text(json.dumps(value))
            original = target.read_bytes()
            self.assertNotEqual(self.bjj().returncode, 0)
            self.assertEqual(target.read_bytes(), original)
            self.assertFalse(Path(str(target) + '.demo-gate.lock').exists())

    def test_symlink_target_and_missing_target_refuse(self):
        target = self.paths['bjj-trainning']; data = target.read_bytes()
        outside = self.root / 'synthetic-outside.json'; outside.write_bytes(data)
        target.unlink(); target.symlink_to(outside)
        self.assertNotEqual(self.bjj().returncode, 0)
        self.assertTrue(target.is_symlink()); self.assertEqual(outside.read_bytes(), data)
        target.unlink()
        self.assertNotEqual(self.bjj().returncode, 0)
        self.assertFalse(target.exists())

    def test_atomic_helper_preserves_competing_writer_and_removes_own_temp(self):
        # Exercise the unchanged real helper with a synthetic stale preimage, without running full sync.
        source = SOURCE.read_text(encoding='utf-8-sig')
        helper = source[source.index('function Write-StockPromptAtomic'):source.index('# Narrow opt-in:')]
        harness = self.root / 'synthetic-cas.ps1'
        harness.write_text("param([string]$Target)\n$ErrorActionPreference='Stop'\n" + helper + "\n$old=[System.IO.File]::ReadAllBytes($Target)\n[System.IO.File]::WriteAllText($Target,'synthetic concurrent edit')\nWrite-StockPromptAtomic $Target $old '{}'\n")
        result = subprocess.run([PWSH, '-NoLogo', '-NoProfile', '-NonInteractive', '-File', str(harness), str(self.paths['bjj-trainning'])], capture_output=True, text=True, env={'HOME': str(self.root), 'PATH': os.environ.get('PATH', '/usr/bin:/bin'), 'TMPDIR': '/tmp'})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('changed concurrently', result.stderr)
        self.assertEqual(self.paths['bjj-trainning'].read_text(), 'synthetic concurrent edit')
        self.assertEqual(list(self.paths['bjj-trainning'].parent.glob('.hooks-demo-*.tmp')), [])

    def test_full_renderer_preserves_existing_configuration_and_events(self):
        source = SOURCE.read_text(encoding='utf-8-sig')
        canonical = source[source.index('function ConvertTo-CanonicalJson'):source.index('function Write-Or-Check')]
        functions = source[source.index('function Get-DemoPromptProjectNames'):source.index('function Get-CodexContextHookScript')]
        harness = self.root / 'synthetic-render.ps1'
        project_list = ','.join("'" + x + "'" for x in UI_PROJECTS)
        harness.write_text("param([string]$Project)\n$ErrorActionPreference='Stop'\n$root=$PSScriptRoot\n$projects=@(" + project_list + ")\nfunction Get-ProjectRoot([string]$Project){return Join-Path $root $Project}\n" + canonical + functions + "\nGet-HooksJson $Project\n")
        for project in (*UI_PROJECTS, 'synthetic-other'):
            result = subprocess.run([PWSH, '-NoLogo', '-NoProfile', '-NonInteractive', '-File', str(harness), project], capture_output=True, text=True, env={'HOME': str(self.root), 'PATH': os.environ.get('PATH', '/usr/bin:/bin'), 'TMPDIR': '/tmp'})
            self.assertEqual(result.returncode, 0, result.stderr)
            hooks = json.loads(result.stdout)['hooks']
            self.assertEqual(hooks['SessionStart'][0], self.original['hooks']['SessionStart'][0])
            self.assertEqual(len(hooks['SessionStart']), 2)
            self.assertIn('.codex/hooks/agent-vault/context-inject.sh', hooks['SessionStart'][1]['hooks'][0]['command'])
            self.assertEqual(hooks['Stop'][0], self.original['hooks']['Stop'][0])
            self.assertEqual(len(hooks['Stop']), 2)
            self.assertIn('.codex/hooks/agent-vault/log-gate.sh', hooks['Stop'][1]['hooks'][0]['command'])
            self.assertEqual(hooks['UserPromptSubmit'][0], self.original['hooks']['UserPromptSubmit'][0])
            if project in ('StockInvest', 'bjj-trainning'):
                self.assertEqual(hooks['UserPromptSubmit'][1]['hooks'][0]['command'], self.command)
            else:
                self.assertEqual(len(hooks['UserPromptSubmit']), 1)
            rendered = json.loads(result.stdout)
            self.assertEqual(rendered['description'], self.original['description'])
            self.assertEqual(rendered['custom'], self.original['custom'])

    def test_lifecycle_merge_is_idempotent_and_refuses_conflicts(self):
        source = SOURCE.read_text(encoding='utf-8-sig')
        canonical = source[source.index('function ConvertTo-CanonicalJson'):source.index('function Write-Or-Check')]
        funcs = source[source.index('function Get-DemoPromptProjectNames'):source.index('function Get-CodexContextHookScript')]
        harness = self.root / 'synthetic-lifecycle.ps1'
        project_list = ','.join("'" + x + "'" for x in UI_PROJECTS)
        harness.write_text("param([string]$Project)\n$ErrorActionPreference='Stop'\n$root=$PSScriptRoot\n$projects=@(" + project_list + ")\nfunction Get-ProjectRoot([string]$Project){return Join-Path $root $Project}\n" + canonical + funcs + "\nGet-HooksJson $Project\n")
        env={'HOME': str(self.root / 'synthetic_home'), 'PATH':os.environ.get('PATH','/usr/bin:/bin'), 'TMPDIR':'/tmp'}
        (self.root / 'synthetic_home').mkdir(exist_ok=True)
        def render():
            return subprocess.run([PWSH,'-NoLogo','-NoProfile','-NonInteractive','-File',str(harness),'TheAdmin'],capture_output=True,text=True,env=env)
        first = render(); self.assertEqual(first.returncode, 0, first.stderr)
        rendered = json.loads(first.stdout); target = self.paths['TheAdmin']
        target.write_text(json.dumps(rendered))
        second = render(); self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(json.loads(second.stdout), rendered)
        required = rendered['hooks']['Stop'][-1]
        rendered['hooks']['Stop'].append(required)
        target.write_text(json.dumps(rendered)); data=target.read_bytes()
        self.assertNotEqual(render().returncode, 0)
        self.assertEqual(target.read_bytes(), data)
        rendered['hooks']['Stop'] = self.original['hooks']['Stop'] + [{'hooks':[{'type':'command','command':'bash .codex/hooks/agent-vault/log-gate.sh --unexpected'}]}]
        target.write_text(json.dumps(rendered)); data=target.read_bytes()
        self.assertNotEqual(render().returncode, 0)
        self.assertEqual(target.read_bytes(), data)

    def test_project_and_codex_parent_symlinks_refused_without_writes(self):
        project = self.root / 'TheAdmin'
        target = project / '.codex/hooks.json'
        external = self.root / 'outside'
        external.mkdir()
        outside_hooks = external / 'hooks.json'
        outside_hooks.write_text(json.dumps(self.original))
        outside_before = outside_hooks.read_bytes()
        saved = project / '.saved-codex'
        (project / '.codex').rename(saved)
        (project / '.codex').symlink_to(external, target_is_directory=True)
        self.assertNotEqual(self.run_mode('-DemoPromptProject', 'TheAdmin').returncode, 0)
        self.assertEqual(outside_hooks.read_bytes(), outside_before)
        self.assertTrue((project / '.codex').is_symlink())
        (project / '.codex').unlink()
        (project / '.codex').symlink_to(self.root / 'TheKaiwa' / '.codex', target_is_directory=True)
        other = self.paths['TheKaiwa'].read_bytes()
        self.assertNotEqual(self.run_mode('-DemoPromptProject', 'TheAdmin').returncode, 0)
        self.assertEqual(self.paths['TheKaiwa'].read_bytes(), other)
        (project / '.codex').unlink()
        saved.rename(project / '.codex')
        saved_project = self.root / 'TheAdmin-saved'
        project.rename(saved_project)
        project.symlink_to(self.root / 'TheKaiwa', target_is_directory=True)
        self.assertNotEqual(self.run_mode('-DemoPromptProject', 'TheAdmin').returncode, 0)
        self.assertEqual(self.paths['TheKaiwa'].read_bytes(), other)
        project.unlink()
        saved_project.rename(project)

    def test_full_sync_preflight_accepts_preserved_custom_hooks_without_writes(self):
        before = self.snapshot()
        source = SOURCE.read_text(encoding='utf-8-sig')
        canonical = source[source.index('function ConvertTo-CanonicalJson'):source.index('function Write-Or-Check')]
        funcs = source[source.index('function Get-DemoPromptProjectNames'):source.index('function Get-CodexContextHookScript')]
        safe = source[source.index('function Assert-DemoPromptSafeTarget'):source.index('# Narrow opt-in:')]
        harness = self.root / 'synthetic-full-guard.ps1'
        project_list = ','.join("'" + x + "'" for x in UI_PROJECTS)
        harness.write_text("$ErrorActionPreference='Stop'\n$root=$PSScriptRoot\n$projects=@(" + project_list + ")\nfunction Get-ProjectRoot([string]$Project){return Join-Path $root $Project}\n" + canonical + funcs + safe + "\nAssert-FullSyncHooksSafe\n")
        home = self.root / 'synthetic_home'
        home.mkdir(exist_ok=True)
        before = self.snapshot()
        result = subprocess.run([PWSH, '-NoLogo', '-NoProfile', '-NonInteractive', '-File', str(harness)], capture_output=True, text=True, env={'HOME': str(home), 'PATH': os.environ.get('PATH', '/usr/bin:/bin'), 'TMPDIR': '/tmp'})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.snapshot(), before)

    def test_full_sync_preflight_rejects_renderer_that_drops_custom_fields(self):
        source = SOURCE.read_text(encoding='utf-8-sig')
        canonical = source[source.index('function ConvertTo-CanonicalJson'):source.index('function Write-Or-Check')]
        funcs = source[source.index('function Get-DemoPromptProjectNames'):source.index('function Get-CodexContextHookScript')]
        safe = source[source.index('function Assert-DemoPromptSafeTarget'):source.index('# Narrow opt-in:')]
        harness = self.root / 'synthetic-loss-guard.ps1'
        project_list = ','.join("'" + x + "'" for x in UI_PROJECTS)
        harness.write_text("$ErrorActionPreference='Stop'\n$root=$PSScriptRoot\n$projects=@(" + project_list + ")\nfunction Get-ProjectRoot([string]$Project){return Join-Path $root $Project}\n" + canonical + funcs + safe + "\nfunction Get-HooksJson([string]$Project){return '{\"hooks\":{}}'}\nAssert-FullSyncHooksSafe\n")
        home = self.root / 'synthetic_home'; home.mkdir(exist_ok=True)
        before = self.snapshot()
        result = subprocess.run([PWSH, '-NoLogo', '-NoProfile', '-NonInteractive', '-File', str(harness)], capture_output=True, text=True, env={'HOME': str(home), 'PATH': os.environ.get('PATH', '/usr/bin:/bin'), 'TMPDIR': '/tmp'})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('cannot safely preserve hooks', result.stderr)
        self.assertEqual(self.snapshot(), before)

    def test_each_registered_project_is_selectively_updated(self):
        for project in UI_PROJECTS:
            before = self.snapshot()
            checked = self.run_mode('-DemoPromptProject', project, '-Check')
            self.assertEqual(checked.returncode, 1, (project, checked.stderr))
            self.assertEqual(self.snapshot(), before)
            applied = self.run_mode('-DemoPromptProject', project)
            self.assertEqual(applied.returncode, 0, (project, applied.stderr))
            target = self.paths[project]
            updated = json.loads(target.read_text())
            self.assertEqual(updated['description'], self.original['description'])
            self.assertEqual(updated['custom'], self.original['custom'])
            self.assertEqual(updated['hooks']['Stop'], self.original['hooks']['Stop'])
            self.assertEqual(updated['hooks']['UserPromptSubmit'][0], self.original['hooks']['UserPromptSubmit'][0])
            self.assert_expected_handler(project, updated['hooks']['UserPromptSubmit'][1]['hooks'][0])
            after = self.snapshot()
            rel = f'{project}/.codex/hooks.json'
            self.assertEqual({k:v for k,v in after.items() if k != rel}, {k:v for k,v in before.items() if k != rel})
            self.assertEqual(self.run_mode('-DemoPromptProject', project, '-Check').returncode, 0)

    def test_new_project_unix_hook_is_safe_noop_on_linux(self):
        if os.uname().sysname != 'Linux':
            self.skipTest('requires Linux runtime to exercise unsupported-OS behavior')
        self.assertEqual(self.run_mode('-DemoPromptProject', 'TheAdmin').returncode, 0)
        handler = json.loads(self.paths['TheAdmin'].read_text())['hooks']['UserPromptSubmit'][1]['hooks'][0]
        before = self.snapshot()
        run = subprocess.run(handler['command'], shell=True, cwd=self.root, env={'HOME': str(self.root / 'synthetic_home'), 'PATH':'/usr/bin:/bin'}, capture_output=True, text=True, timeout=5)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(self.snapshot(), before)

    def test_darwin_branch_preserves_original_node_arguments_with_fake_executables(self):
        self.assertEqual(self.run_mode('-DemoPromptProject', 'TheAdmin').returncode, 0)
        handler = json.loads(self.paths['TheAdmin'].read_text())['hooks']['UserPromptSubmit'][1]['hooks'][0]
        fake_uname = self.root / 'synthetic-uname'
        fake_uname.write_text('#!/bin/sh\nprintf "Darwin\\n"\n')
        fake_uname.chmod(0o700)
        args_path = self.root / 'synthetic-node-args'
        fake_node = self.root / 'synthetic-node'
        fake_node.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > ' + shlex.quote(str(args_path)) + '\n')
        fake_node.chmod(0o700)
        candidate = handler['command'].replace('/usr/bin/uname', str(fake_uname)).replace('/Users/brownjeon/.nvm/versions/node/v25.6.1/bin/node', str(fake_node))
        run = subprocess.run(candidate, shell=True, cwd=self.root, env={'HOME': str(self.root / 'synthetic_home'), 'PATH':'/usr/bin:/bin'}, capture_output=True, text=True, timeout=5)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(args_path.read_text().splitlines(), shlex.split(self.command)[1:])

    def test_registry_unknown_and_non_ui_entry_refuses(self):
        path = self.root / '.claude/tools/demo-gate/projects.json'
        original = json.loads(path.read_text())
        for name in ('TradingInvest', '../outside', 'home-m4-api'):
            altered = json.loads(json.dumps(original))
            altered['ui_projects'][name] = {'stack':'next'}
            path.write_text(json.dumps(altered))
            before = self.snapshot()
            self.assertNotEqual(self.bjj().returncode, 0, name)
            self.assertEqual(self.snapshot(), before)


if __name__ == '__main__':
    unittest.main()
