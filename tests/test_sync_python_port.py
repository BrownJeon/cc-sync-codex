"""Tests for the Python ports (sync-projects.py, sync-agent-bridge.py, codex_model_policy.py).

Everything runs in disposable synthetic workspaces under the system temp directory; the real workspace is only read
(the .ps1 originals, to prove the transcribed literals are identical, and the demo-gate registry/example).
"""
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import unicodedata
import unittest

TOOLS = Path(__file__).resolve().parents[1]
WORKSPACE = TOOLS.parent
sys.path.insert(0, str(TOOLS))


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, TOOLS / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


sp = load('sync_projects_port', 'sync-projects.py')
sb = load('sync_agent_bridge_port', 'sync-agent-bridge.py')
import codex_model_policy as policy  # noqa: E402
import cc_sync_common as common  # noqa: E402

REGISTRY = WORKSPACE / '.claude/tools/demo-gate/projects.json'
EXAMPLE = WORKSPACE / '.claude/tools/demo-gate/integration/hooks-merge.example.json'
PORT_FILES = ('sync-projects.py', 'sync-agent-bridge.py', 'codex_model_policy.py', 'cc_sync_common.py')
# Only the hooks.json BOM-removal path needs these; sync-procedure-blocks.py is not tracked in the cc-sync-codex repository.
OPTIONAL_FILES = ('normalize-hooks-bom.py', 'sync-procedure-blocks.py')


def here_strings(ps1_text):
    """Every single-quoted PowerShell here-string body, in file order."""
    return [m.group(1) for m in re.finditer(r"@'\n(.*?)\n'@", ps1_text, re.S)]


ROLE = """---
name: {name}
description: "{name} 역할 — .claude/agents/leader.md 와 CLAUDE.md 참고, 'quoted' <tag> & \\ backslash"
---

# {name}

본문은 .claude/agents/reviewer.md, .claude/agents/codex.md, .claude/agents/tutor.md, .claude/agents/_template-judge.md, .claude/tools/x, .claude/hooks/agent-vault/a.sh, .claude/hooks/other.sh, .claude/skills/s, .claude/settings.json 를 가리킨다.
"따옴표"와 역슬래시 \\ 도 들어 있다. /Volumes/homes/brownjeon/project/docs 와 Claude Artifacts/Canvas.

## judge·codex 운용 (Leader 전용)
절차.
"""


class SyntheticWorkspace:
    """A minimal workspace with the same layout the generators read."""

    def __init__(self, projects):
        self.tmp = tempfile.TemporaryDirectory(prefix='synthetic-cc-sync-')
        self.root = Path(self.tmp.name)
        self.tools = self.root / 'cc-sync-codex'
        self.tools.mkdir()
        for name in PORT_FILES:
            shutil.copyfile(TOOLS / name, self.tools / name)
        for name in OPTIONAL_FILES:
            if (TOOLS / name).is_file():
                shutil.copyfile(TOOLS / name, self.tools / name)
        (self.tools / 'templates').mkdir()
        (self.tools / 'templates/stockinvest-log-gate.sh').write_text('#!/usr/bin/env bash\necho stock log\n')
        (self.tools / 'templates/stockinvest-log-gate.ps1').write_text("Write-Output 'stock log'\n")
        hooks = self.root / '.claude/hooks/agent-vault'
        hooks.mkdir(parents=True)
        (hooks / 'context-inject.sh').write_text('#!/usr/bin/env bash\n# Agent Vault: SessionStart/SubagentStart\nproject_dir="${CLAUDE_PROJECT_DIR:-$PWD}"\n')
        (hooks / 'log-gate.sh').write_text('#!/usr/bin/env bash\r\n# Agent Vault: SubagentStop/TaskCompleted\r\nproject_dir="${CLAUDE_PROJECT_DIR:-$PWD}"\r\n')
        (hooks / 'hook-dedupe.sh').write_text('hook_dedupe() { :; }\n')
        registry = self.root / '.claude/tools/demo-gate/projects.json'
        registry.parent.mkdir(parents=True)
        shutil.copyfile(REGISTRY, registry)
        skill = self.root / '.claude/skills/신규도입'
        skill.mkdir(parents=True)
        (skill / 'SKILL.md').write_text('---\nname: 신규도입\ndescription: Claude Code 용 도입 절차\n---\n\n워크스페이스 루트의 `adoption/README.md` 와 adoption/_process/ 를 따른다.\n')
        for project in projects:
            self.add_project(project)

    def add_project(self, project, roles=('leader', 'reviewer', 'designer', 'codex', 'claude', '_template-x')):
        base = self.root / project
        (base / '.claude/agents').mkdir(parents=True, exist_ok=True)
        (base / 'CLAUDE.md').write_text(f'# {project}\n\n## AI 대화·작업 공통 원칙\n\n1. CLAUDE.md 를 따른다. $1 그대로.\n\n## 에이전트 팀\n\n├── .claude/\n`.claude/agents/*.md`\n')
        for role in roles:
            (base / f'.claude/agents/{role}.md').write_text(ROLE.format(name=role))
        return base

    def sync(self, check, projects, **kwargs):
        out, err = io.StringIO(), io.StringIO()
        runner = sp.ProjectSync(root=str(self.root), script_dir=str(self.tools), projects=projects, check=check, out=out, err=err, today='2026-11-20', **kwargs)
        return runner, out, err

    def snapshot(self):
        result = {}
        for path in self.root.rglob('*'):
            if path.is_file() and not path.is_symlink() and 'backups' not in path.parts:
                result[str(path.relative_to(self.root))] = (path.read_bytes(), stat.S_IMODE(path.stat().st_mode))
        return result

    def cleanup(self):
        self.tmp.cleanup()


class LiteralFidelityTests(unittest.TestCase):
    """The Korean/PowerShell literals were transcribed from the .ps1 files; prove they are identical."""

    def test_project_here_strings_match(self):
        source = (TOOLS / 'sync-projects.ps1').read_text(encoding='utf-8-sig')
        blocks = here_strings(source)
        self.assertIn(sp.JUDGE_NOTE.rstrip('\n'), blocks)
        self.assertIn(sp.GUIDE_NOTE.rstrip('\n'), blocks)
        self.assertIn(sp.CLAUDE_REVIEW_LEADER_TEXT, blocks)
        self.assertIn(sp.PS_CONTEXT_INJECT, blocks)
        self.assertIn(sp.PS_LOG_GATE, blocks)
        command = re.search(r"\$command = '((?:[^']|'')*)'", source).group(1).replace("''", "'")
        self.assertEqual(sp.DEMO_PROMPT_COMMAND, command)
        projects = re.search(r'\$projects = @\((.*?)\)', source, re.S).group(1)
        self.assertEqual(sp.PROJECTS, tuple(re.findall(r"'([^']+)'", projects)))
        self.assertIn('TheSecondBrain', sp.PROJECTS)
        guides = re.search(r'\$generatedGuideProjects = @\((.*?)\)', source).group(1)
        self.assertEqual(sp.GENERATED_GUIDE_PROJECTS, tuple(re.findall(r"'([^']+)'", guides)))
        # Both generators name the Python port in generated headers (user decision 2026-11-20), so their outputs stay identical.
        headers = [line for line in source.splitlines() if 'Generated from' in line and 'cc-sync-codex/' in line]
        self.assertEqual(len(headers), 3)
        self.assertTrue(all('cc-sync-codex/sync-projects.py' in line and 'sync-projects.ps1' not in line for line in headers), headers)

    def test_model_policy_matches(self):
        source = (TOOLS / 'codex-model-policy.ps1').read_text(encoding='utf-8-sig')
        blocks = here_strings(source)
        self.assertEqual([policy.LEADER_POLICY, policy.DYNAMIC_POLICY], blocks)
        table = re.search(r'\$codexModels = @\{(.*?)\n\}', source, re.S).group(1)
        pairs = dict(re.findall(r"'?([\w-]+)'? = '([^']+)'", table))
        self.assertEqual(policy.CODEX_MODELS, pairs)

    @unittest.skipUnless((TOOLS / 'sync-agent-bridge.ps1').is_file(), 'sync-agent-bridge.ps1 is not tracked in the repository; checked in the workspace')
    def test_bridge_literals_match(self):
        source = (TOOLS / 'sync-agent-bridge.ps1').read_text(encoding='utf-8-sig')
        self.assertIn('Generated from CLAUDE.md by cc-sync-codex/sync-agent-bridge.py.', source)
        self.assertIn("$excludedRoles = @('_template-codex')", source)
        self.assertEqual(sb.EXCLUDED_ROLES, ('_template-codex',))


class ModelPolicyTests(unittest.TestCase):
    def render(self, name, extra=''):
        return f'# Generated from x\nname = "{name}"\nmodel = "old"\n{extra}developer_instructions = """\n\nbody model = "keep"\n"""\n'

    def test_fixed_model_replaces_top_level_only(self):
        out = policy.set_codex_role_model(self.render('qa'), 'qa')
        self.assertIn('model = "gpt-6.1-terra"\ndeveloper_instructions', out)
        self.assertNotIn('model = "old"', out)
        self.assertIn('body model = "keep"', out)
        self.assertEqual(policy.set_codex_role_model(out, 'qa'), out)

    def test_dynamic_roles_have_no_model_and_one_note(self):
        out = policy.set_codex_role_model(self.render('designer'), 'designer')
        self.assertNotIn('\nmodel = ', out.split('developer_instructions')[0])
        self.assertTrue(out.split('developer_instructions = """')[1].startswith('<!-- CODEX-DYNAMIC-MODEL:BEGIN -->'))
        self.assertEqual(policy.set_codex_role_model(out, 'designer'), out)
        self.assertEqual(out.count('CODEX-DYNAMIC-MODEL:BEGIN'), 1)

    def test_leader_routing_and_unknown_role(self):
        out = policy.set_codex_role_model(self.render('leader'), 'leader')
        self.assertIn('model = "gpt-6.1-sol"', out)
        self.assertEqual(policy.set_codex_role_model(out, 'leader'), out)
        unknown = self.render('custom')
        self.assertEqual(policy.set_codex_role_model(unknown, 'custom'), unknown)
        with self.assertRaises(common.SyncError):
            policy.set_codex_role_model('model = "x"\n', 'qa')


class ProjectGenerationTests(unittest.TestCase):
    PROJECTS = ('TheKaiwa', 'StockInvest', 'TheRoute')

    def setUp(self):
        self.ws = SyntheticWorkspace(self.PROJECTS)
        (self.ws.root / 'TheKaiwa/.claude/agents/tutor.md').write_text(ROLE.format(name='tutor'))
        (self.ws.root / 'TheRoute/AGENTS.md').write_text('﻿# TheRoute Codex 전용\r\n\r\n## AI 대화·작업 공통 원칙\r\n\r\n옛 내용\r\n\r\n## 기타\r\n유지\r\n')

    def tearDown(self):
        self.ws.cleanup()

    def full(self, check):
        runner, out, err = self.ws.sync(check, self.PROJECTS)
        code = runner.run_full()
        return code, runner, out.getvalue(), err.getvalue()

    def test_check_is_read_only_and_reports_drift(self):
        before = self.ws.snapshot()
        code, runner, _out, err = self.full(True)
        self.assertEqual(code, 1)
        self.assertIn('Project bridge outputs are out of date', err)
        self.assertIn('TheRoute/AGENTS.md', runner.drift)
        self.assertEqual(self.ws.snapshot(), before)

    def test_write_then_check_is_clean_and_idempotent(self):
        self.assertEqual(self.full(False)[0], 0)
        first = self.ws.snapshot()
        code, runner, out, _err = self.full(True)
        self.assertEqual((code, runner.drift), (0, []))
        self.assertIn('up to date for 3 projects', out)
        self.assertEqual(self.full(False)[0], 0)
        self.assertEqual(self.ws.snapshot(), first)

    def test_encoding_line_endings_and_bom(self):
        self.full(False)
        for path in self.ws.root.glob('*/.codex/**/*'):
            if not path.is_file():
                continue
            data = path.read_bytes()
            self.assertNotIn(b'\r\n', data, path)
            if path.suffix == '.ps1':
                self.assertTrue(data.startswith(common.BOM_BYTES), path)
            else:
                self.assertFalse(data.startswith(common.BOM_BYTES), path)
        log_gate = (self.ws.root / 'TheRoute/.codex/hooks/agent-vault/log-gate.sh').read_text()
        self.assertIn('Agent Vault: Codex SubagentStop/Stop', log_gate)
        self.assertIn('CODEX_PROJECT_DIR', log_gate)
        context = (self.ws.root / 'TheRoute/.codex/hooks/agent-vault/context-inject.ps1').read_bytes()
        self.assertTrue(context.endswith(b'-Compress'))

    def test_role_exclusions_and_conversion(self):
        self.full(False)
        kaiwa = sorted(p.name for p in (self.ws.root / 'TheKaiwa/.codex/agents').iterdir())
        self.assertEqual(kaiwa, ['claude.toml', 'designer.toml', 'leader.toml', 'reviewer.toml'])
        leader = (self.ws.root / 'TheRoute/.codex/agents/leader.toml').read_text()
        self.assertTrue(leader.startswith('# Generated from .claude/agents/leader.md. Edit the Claude source, then run cc-sync-codex/sync-projects.py.\nname = "leader"\n'))
        self.assertIn('description = "leader 역할 — .codex/agents/leader.toml 와 AGENTS.md 참고, \'quoted\' <tag> & \\\\ backslash"', leader)
        instructions = leader.split('developer_instructions = """', 1)[1]
        self.assertTrue(instructions.startswith('<!-- CODEX-MODEL-ROUTING:BEGIN -->'))
        self.assertIn('<!-- CODEX-MODEL-ROUTING:END -->\n\n<!-- CODEX-CLAUDE-REVIEW:BEGIN -->', instructions)
        self.assertIn('.codex/agents/reviewer.toml', instructions)
        self.assertIn('.claude/agents/codex.md', instructions)          # excluded role keeps the real path
        self.assertIn('.claude/agents/_template-judge.md', instructions)  # templates keep the real path
        self.assertIn('.claude/tools/x', instructions)
        self.assertIn('.codex/hooks/agent-vault/a.sh', instructions)
        self.assertIn('.claude/hooks/other.sh', instructions)
        self.assertIn('.agents/skills/s', instructions)
        self.assertIn('.claude/settings.json', instructions)
        self.assertIn('\\"따옴표\\"와 역슬래시 \\\\ 도', instructions)
        self.assertIn('<workspace-root>/docs 와 Codex Artifacts/Canvas', instructions)
        self.assertIn('## judge·codex 운용 (Leader 전용)\n\n> **Codex 세션 주의 (cc-sync-codex 가 추가):**', instructions)
        kaiwa_leader = (self.ws.root / 'TheKaiwa/.codex/agents/leader.toml').read_text()
        self.assertIn('.claude/agents/tutor.md', kaiwa_leader)  # TheKaiwa tutor is excluded, path kept

    def test_generated_guide_vs_section_only(self):
        self.full(False)
        stock = (self.ws.root / 'StockInvest/AGENTS.md').read_text()
        self.assertTrue(stock.startswith('<!-- Generated from CLAUDE.md by cc-sync-codex/sync-projects.py. Edit CLAUDE.md, then run the script. -->\n\n# StockInvest'))
        self.assertIn('## 에이전트 팀\n\n> **Codex 세션 주의', stock)
        self.assertIn('├── .claude/', stock)
        self.assertIn('`.codex/agents/*.toml`', stock)
        route = (self.ws.root / 'TheRoute/AGENTS.md').read_text()
        self.assertTrue(route.startswith('# TheRoute Codex 전용\n'))
        self.assertIn('1. AGENTS.md 를 따른다. $1 그대로.', route)
        self.assertNotIn('옛 내용', route)
        self.assertTrue(route.endswith('## 기타\n유지\n'))
        kaiwa = (self.ws.root / 'TheKaiwa/AGENTS.md').read_text()
        self.assertTrue(kaiwa.startswith('<!-- Generated from CLAUDE.md by cc-sync-codex/sync-projects.py. Preserve project facts in the source. -->'))

    def test_skill_copies(self):
        self.full(False)
        codex = (self.ws.root / 'TheRoute/.agents/skills/신규도입/SKILL.md').read_text()
        self.assertIn('description: Codex 용 도입 절차', codex)
        self.assertIn('프로젝트 루트 상위의 `../adoption/README.md`', codex)
        # The original frontmatter regex has no (?s): a multi-line frontmatter gets no marker (matches current outputs).
        self.assertNotIn('<!-- Generated for this project', codex)

    def test_hooks_json_and_executable_stock_hooks(self):
        self.full(False)
        hooks = json.loads((self.ws.root / 'StockInvest/.codex/hooks.json').read_text())
        self.assertEqual(sorted(hooks['hooks']), ['SessionStart', 'Stop', 'SubagentStart', 'SubagentStop', 'UserPromptSubmit'])
        self.assertEqual(hooks['hooks']['UserPromptSubmit'][0]['hooks'][0]['command'], json.loads(EXAMPLE.read_text())['UserPromptSubmit'][0]['hooks'][0]['command'])
        self.assertNotIn('UserPromptSubmit', json.loads((self.ws.root / 'TheRoute/.codex/hooks.json').read_text())['hooks'])
        for name in ('log-gate.sh', 'log-gate.ps1'):
            mode = (self.ws.root / 'StockInvest/.codex/hooks/agent-vault' / name).stat().st_mode
            self.assertTrue(mode & stat.S_IXUSR, name)
        self.assertEqual((self.ws.root / 'StockInvest/.codex/hooks/agent-vault/log-gate.sh').read_text(), '#!/usr/bin/env bash\necho stock log\n')
        command = hooks['hooks']['Stop'][0]['hooks'][0]['command']
        self.assertEqual(command, 'bash -lc \'d="$PWD"; while [ "$d" != / ] && [ ! -f "$d/.codex/hooks/agent-vault/log-gate.sh" ]; do d=$(dirname "$d"); done; [ -f "$d/.codex/hooks/agent-vault/log-gate.sh" ] && exec bash "$d/.codex/hooks/agent-vault/log-gate.sh" || exit 0\'')

    def test_json_compared_by_value_and_hooks_bom_is_drift(self):
        self.full(False)
        path = self.ws.root / 'TheRoute/.codex/hooks.json'
        value = json.loads(path.read_text())
        path.write_text(json.dumps(value, ensure_ascii=False, sort_keys=True, indent=4))
        self.assertEqual(self.full(True)[1].drift, [])
        path.write_bytes(common.BOM_BYTES + path.read_bytes())
        self.assertEqual(self.full(True)[1].drift, ['TheRoute/.codex/hooks.json'])
        sh = self.ws.root / 'TheRoute/.codex/hooks/agent-vault/hook-dedupe.sh'
        path.write_bytes(path.read_bytes()[3:])
        sh.write_bytes(common.BOM_BYTES + sh.read_bytes())
        self.assertEqual(self.full(True)[1].drift, ['TheRoute/.codex/hooks/agent-vault/hook-dedupe.sh'])

    def test_differing_existing_hooks_refuse_write(self):
        self.full(False)
        path = self.ws.root / 'TheRoute/.codex/hooks.json'
        value = json.loads(path.read_text())
        value['hooks']['Stop'][0]['hooks'][0]['timeout'] = 99
        path.write_text(json.dumps(value))
        with self.assertRaises(common.SyncError):
            self.full(False)

    def test_stale_generated_role_is_pruned_with_backup(self):
        self.full(False)
        stale = self.ws.root / 'TheRoute/.codex/agents/old.toml'
        stale.write_text('# Generated from .claude/agents/old.md.\n')
        manual = self.ws.root / 'TheRoute/.codex/agents/manual.toml'
        manual.write_text('name = "manual"\n')
        code, runner, _o, _e = self.full(True)
        self.assertEqual(runner.drift, ['TheRoute/.codex/agents/old.toml (stale: no longer generated)'])
        self.full(False)
        self.assertFalse(stale.exists())
        self.assertTrue(manual.exists())
        backup = self.ws.tools / 'backups/project-sync-2026-11-20/TheRoute/.codex/agents/old.toml'
        self.assertEqual(backup.read_text(), '# Generated from .claude/agents/old.md.\n')

    def test_backup_only_on_first_overwrite(self):
        self.full(False)
        guide = self.ws.root / 'TheRoute/CLAUDE.md'
        guide.write_text(guide.read_text().replace('그대로', '변경1'))
        self.full(False)
        backup = self.ws.tools / 'backups/project-sync-2026-11-20/TheRoute/AGENTS.md'
        first = backup.read_bytes()
        guide.write_text(guide.read_text().replace('변경1', '변경2'))
        self.full(False)
        self.assertEqual(backup.read_bytes(), first)

    def test_models_only_and_claude_review_only(self):
        self.full(False)
        leader = self.ws.root / 'TheRoute/.codex/agents/leader.toml'
        leader.write_text(leader.read_text().replace('model = "gpt-6.1-sol"', 'model = "other"'))
        runner, out, _ = self.ws.sync(True, self.PROJECTS)
        self.assertEqual(runner.run_models_only(), 1)
        self.assertEqual(out.getvalue().strip(), 'TheRoute/.codex/agents/leader.toml')
        runner, _, _ = self.ws.sync(False, self.PROJECTS)
        self.assertEqual(runner.run_models_only(), 0)
        self.assertIn('model = "gpt-6.1-sol"', leader.read_text())
        preview = self.ws.root / 'preview'
        # Original quirk kept on purpose: after a full sync the narrow Leader update collapses one blank line
        # (Update-ClaudeReviewLeader strips every newline after the review block and re-adds two).
        runner, out, _ = self.ws.sync(True, self.PROJECTS)
        self.assertEqual(runner.run_claude_review_only(), 1)
        self.assertEqual(runner.drift, ['TheKaiwa/.codex/agents/leader.toml', 'StockInvest/.codex/agents/leader.toml', 'TheRoute/.codex/agents/leader.toml'])
        runner, _, _ = self.ws.sync(False, self.PROJECTS)
        self.assertEqual(runner.run_claude_review_only(), 0)
        runner, out, _ = self.ws.sync(True, self.PROJECTS, preview_dir=str(preview))
        self.assertEqual(runner.run_claude_review_only(), 0)
        self.assertIn('Claude review roles are up to date.', out.getvalue())
        leader.write_text(leader.read_text().replace('## Codex 주도 작업의 Claude 외부검토', '## 옛 제목'))
        runner, out, _ = self.ws.sync(True, self.PROJECTS, preview_dir=str(preview))
        self.assertEqual(runner.run_claude_review_only(leader_preview_only=True), 1)
        self.assertIn('## Codex 주도 작업의 Claude 외부검토', (preview / 'TheRoute/.codex/agents/leader.toml').read_text())


class CliTests(unittest.TestCase):
    """The scripts as a user runs them: exit codes, argument rules, the PowerShell spellings."""

    @classmethod
    def setUpClass(cls):
        cls.ws = SyntheticWorkspace(sp.PROJECTS)

    @classmethod
    def tearDownClass(cls):
        cls.ws.cleanup()

    def run_script(self, script, *args):
        env = {'PATH': os.environ.get('PATH', '/usr/bin:/bin'), 'HOME': str(self.ws.root), 'PYTHONDONTWRITEBYTECODE': '1'}
        return subprocess.run([sys.executable, str(self.ws.tools / script), *args], cwd=self.ws.root, env=env, capture_output=True, text=True)

    def test_check_exit_codes_and_argument_rules(self):
        before = self.ws.snapshot()
        for args in (['--check'], ['-Check']):
            result = self.run_script('sync-projects.py', *args)
            self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(self.ws.snapshot(), before)
        for args, message in ((['--preview-dir', 'x'], '-PreviewDir requires -Check -ClaudeReviewOnly'),
                              (['--check', '--claude-review-only', '--leader-preview-only'], '-LeaderPreviewOnly requires'),
                              (['--stockinvest-log-only', '--models-only'], 'cannot be combined'),
                              (['--demo-prompt-stock-only', '--models-only'], 'cannot be combined')):
            result = self.run_script('sync-projects.py', *args)
            self.assertEqual(result.returncode, 1, args)
            self.assertIn(message, result.stderr)
        self.assertEqual(self.ws.snapshot(), before)
        self.assertEqual(self.run_script('sync-projects.py').returncode, 0)
        result = self.run_script('sync-projects.py', '--check')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('up to date for 15 projects', result.stdout)
        self.assertEqual(self.run_script('sync-projects.py', '-StockInvestLogOnly', '-Check').returncode, 0)

    def test_stockinvest_log_only_restores_executable_mode(self):
        hook = self.ws.root / 'StockInvest/.codex/hooks/agent-vault/log-gate.sh'
        if hook.exists():
            hook.unlink()
        result = self.run_script('sync-projects.py', '--stockinvest-log-only', '--check')
        self.assertEqual((result.returncode, result.stdout.strip()), (1, 'StockInvest/.codex/hooks/agent-vault/log-gate.sh'))
        self.assertEqual(self.run_script('sync-projects.py', '--stockinvest-log-only').returncode, 0)
        self.assertTrue(hook.stat().st_mode & stat.S_IXUSR)


class DemoPromptTests(unittest.TestCase):
    """Port of test_demo_prompt_selective.py scenarios, driven through the Python CLI."""

    def setUp(self):
        self.ui_projects = tuple(json.loads(REGISTRY.read_text())['ui_projects'])
        self.ws = SyntheticWorkspace(())
        self.root = self.ws.root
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
        for project in (*self.ui_projects, 'TradingInvest', 'synthetic-other'):
            path = self.root / project / '.codex/hooks.json'
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(self.original, ensure_ascii=False, indent=2) + '\n')
            path.chmod(0o640)
            self.paths[project] = path
        self.command = json.loads(EXAMPLE.read_text())['UserPromptSubmit'][0]['hooks'][0]['command']
        self.before = self.snapshot()

    def tearDown(self):
        self.ws.cleanup()

    def snapshot(self):
        return {k: v for k, v in self.ws.snapshot().items() if not k.startswith(('cc-sync-codex/', '.claude/'))}

    def run_mode(self, *args):
        env = {'PATH': os.environ.get('PATH', '/usr/bin:/bin'), 'HOME': str(self.root), 'PYTHONDONTWRITEBYTECODE': '1'}
        return subprocess.run([sys.executable, str(self.ws.tools / 'sync-projects.py'), *args], cwd=self.root, env=env, capture_output=True, text=True)

    def bjj(self, *args):
        return self.run_mode('--demo-prompt-project', 'bjj-trainning', *args)

    def test_check_apply_idempotence_preserve_other_projects_fields_and_mode(self):
        checked = self.bjj('--check')
        self.assertEqual(checked.returncode, 1, checked.stderr)
        self.assertIn('bjj-trainning/.codex/hooks.json', checked.stdout)
        self.assertEqual(self.snapshot(), self.before)
        applied = self.bjj()
        self.assertEqual(applied.returncode, 0, applied.stderr)
        target = self.paths['bjj-trainning']
        after = json.loads(target.read_text())
        for name in ('description', 'custom'):
            self.assertEqual(after[name], self.original[name])
        self.assertEqual(after['hooks']['UserPromptSubmit'][0], self.original['hooks']['UserPromptSubmit'][0])
        self.assertEqual(after['hooks']['UserPromptSubmit'][1]['hooks'][0]['command'], self.command)
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o640)
        self.assertFalse(target.read_bytes().startswith(common.BOM_BYTES))
        rel = 'bjj-trainning/.codex/hooks.json'
        self.assertEqual({k: v for k, v in self.snapshot().items() if k != rel}, {k: v for k, v in self.before.items() if k != rel})
        data = target.read_bytes()
        self.assertEqual(self.bjj().returncode, 0)
        self.assertEqual(self.bjj('--check').returncode, 0)
        self.assertEqual(target.read_bytes(), data)
        self.assertEqual(list(target.parent.glob('.hooks-demo-*.tmp')), [])

    def test_legacy_stock_only_and_refusals(self):
        self.assertEqual(self.run_mode('-DemoPromptStockOnly').returncode, 0)
        self.assertEqual(len(json.loads(self.paths['StockInvest'].read_text())['hooks']['UserPromptSubmit']), 2)
        self.assertEqual(self.paths['bjj-trainning'].read_bytes(), self.before['bjj-trainning/.codex/hooks.json'][0])
        snapshot = self.snapshot()
        for args in (('--demo-prompt-project', 'TradingInvest'), ('--demo-prompt-project', 'home-m4-api'), ('--demo-prompt-project', '../outside'),
                     ('--demo-prompt-project', 'bjj-trainning', '--demo-prompt-stock-only'), ('--demo-prompt-project', 'bjj-trainning', '--claude-review-only')):
            self.assertNotEqual(self.run_mode(*args).returncode, 0, args)
            self.assertEqual(self.snapshot(), snapshot)

    def test_existing_lock_is_never_deleted_or_ignored(self):
        lock = Path(str(self.paths['bjj-trainning']) + '.demo-gate.lock')
        lock.write_text('synthetic-holder')
        self.assertNotEqual(self.bjj().returncode, 0)
        self.assertEqual(lock.read_text(), 'synthetic-holder')
        self.assertEqual(self.paths['bjj-trainning'].read_bytes(), self.before['bjj-trainning/.codex/hooks.json'][0])

    def test_conflict_duplicate_or_extra_handler_fields_refuse(self):
        own = {'hooks': [{'type': 'command', 'command': self.command, 'timeout': 10}]}
        for entries in ([{'hooks': [{'type': 'command', 'command': 'synthetic-conflicting codex-prompt', 'timeout': 10}]}],
                        [own, own], [{'hooks': [{**own['hooks'][0], 'async': True}]}], [{'matcher': '*', **own}]):
            value = json.loads(json.dumps(self.original))
            value['hooks']['UserPromptSubmit'] = entries
            target = self.paths['bjj-trainning']
            target.write_text(json.dumps(value))
            original = target.read_bytes()
            self.assertNotEqual(self.bjj().returncode, 0)
            self.assertEqual(target.read_bytes(), original)
            self.assertFalse(Path(str(target) + '.demo-gate.lock').exists())

    def test_symlinks_refused_without_writes(self):
        target = self.paths['bjj-trainning']
        data = target.read_bytes()
        outside = self.root / 'synthetic-outside.json'
        outside.write_bytes(data)
        target.unlink()
        target.symlink_to(outside)
        self.assertNotEqual(self.bjj().returncode, 0)
        self.assertEqual(outside.read_bytes(), data)
        target.unlink()
        self.assertNotEqual(self.bjj().returncode, 0)
        project = self.root / 'TheAdmin'
        saved = project / '.saved-codex'
        (project / '.codex').rename(saved)
        (project / '.codex').symlink_to(self.root / 'TheKaiwa' / '.codex', target_is_directory=True)
        other = self.paths['TheKaiwa'].read_bytes()
        self.assertNotEqual(self.run_mode('--demo-prompt-project', 'TheAdmin').returncode, 0)
        self.assertEqual(self.paths['TheKaiwa'].read_bytes(), other)

    def test_each_registered_project_is_selectively_updated(self):
        for project in self.ui_projects:
            before = self.snapshot()
            self.assertEqual(self.run_mode('--demo-prompt-project', project, '--check').returncode, 1, project)
            self.assertEqual(self.snapshot(), before)
            self.assertEqual(self.run_mode('--demo-prompt-project', project).returncode, 0, project)
            handler = json.loads(self.paths[project].read_text())['hooks']['UserPromptSubmit'][1]['hooks'][0]
            self.assertEqual((handler['type'], handler['timeout']), ('command', 10))
            if project in ('StockInvest', 'bjj-trainning'):
                self.assertEqual(handler['command'], self.command)
                self.assertNotIn('commandWindows', handler)
            else:
                self.assertIn('/bin/sh -c', handler['command'])
                self.assertEqual(handler['commandWindows'], 'cmd.exe /D /C exit 0')
            self.assertEqual(self.run_mode('--demo-prompt-project', project, '--check').returncode, 0)

    def test_darwin_branch_preserves_original_node_arguments_with_fake_executables(self):
        self.assertEqual(self.run_mode('--demo-prompt-project', 'TheAdmin').returncode, 0)
        handler = json.loads(self.paths['TheAdmin'].read_text())['hooks']['UserPromptSubmit'][1]['hooks'][0]
        fake_uname = self.root / 'synthetic-uname'
        fake_uname.write_text('#!/bin/sh\nprintf "Darwin\\n"\n')
        fake_uname.chmod(0o700)
        args_path = self.root / 'synthetic-node-args'
        fake_node = self.root / 'synthetic-node'
        fake_node.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > ' + shlex.quote(str(args_path)) + '\n')
        fake_node.chmod(0o700)
        candidate = handler['command'].replace('/usr/bin/uname', str(fake_uname)).replace('/Users/brownjeon/.nvm/versions/node/v25.6.1/bin/node', str(fake_node))
        run = subprocess.run(candidate, shell=True, cwd=self.root, env={'PATH': '/usr/bin:/bin'}, capture_output=True, text=True, timeout=5)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(args_path.read_text().splitlines(), shlex.split(self.command)[1:])

    def test_registry_unknown_and_non_ui_entry_refuses(self):
        path = self.root / '.claude/tools/demo-gate/projects.json'
        original = json.loads(path.read_text())
        for name in ('TradingInvest', '../outside', 'home-m4-api'):
            altered = json.loads(json.dumps(original))
            altered['ui_projects'][name] = {'stack': 'next'}
            path.write_text(json.dumps(altered))
            before = self.snapshot()
            self.assertNotEqual(self.bjj().returncode, 0, name)
            self.assertEqual(self.snapshot(), before)


class HooksMergeTests(unittest.TestCase):
    def setUp(self):
        self.ws = SyntheticWorkspace(('TheAdmin', 'StockInvest'))
        self.original = {'description': 'keep', 'custom': [1], 'hooks': {
            'SessionStart': [{'hooks': [{'type': 'command', 'command': 'synthetic-session-start'}]}],
            'Stop': [{'hooks': [{'type': 'command', 'command': 'synthetic-stop'}]}]}}
        for project in ('TheAdmin', 'StockInvest'):
            path = self.ws.root / project / '.codex/hooks.json'
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(self.original))

    def tearDown(self):
        self.ws.cleanup()

    def runner(self):
        return self.ws.sync(False, ('TheAdmin', 'StockInvest'))[0]

    def test_render_preserves_existing_configuration_and_is_idempotent(self):
        rendered = json.loads(self.runner().hooks_json('TheAdmin'))
        self.assertEqual((rendered['description'], rendered['custom']), ('keep', [1]))
        self.assertEqual(rendered['hooks']['SessionStart'][0], self.original['hooks']['SessionStart'][0])
        self.assertIn('context-inject.sh', rendered['hooks']['SessionStart'][1]['hooks'][0]['command'])
        self.assertNotIn('UserPromptSubmit', rendered['hooks'])
        path = self.ws.root / 'TheAdmin/.codex/hooks.json'
        path.write_text(json.dumps(rendered))
        self.assertEqual(json.loads(self.runner().hooks_json('TheAdmin')), rendered)
        stock = json.loads(self.runner().hooks_json('StockInvest'))
        self.assertEqual(len(stock['hooks']['UserPromptSubmit']), 1)

    def test_lifecycle_conflicts_refuse(self):
        path = self.ws.root / 'TheAdmin/.codex/hooks.json'
        rendered = json.loads(self.runner().hooks_json('TheAdmin'))
        rendered['hooks']['Stop'].append(rendered['hooks']['Stop'][-1])
        path.write_text(json.dumps(rendered))
        with self.assertRaises(common.SyncError):
            self.runner().hooks_json('TheAdmin')
        rendered['hooks']['Stop'] = self.original['hooks']['Stop'] + [{'hooks': [{'type': 'command', 'command': 'bash .codex/hooks/agent-vault/log-gate.sh --unexpected'}]}]
        path.write_text(json.dumps(rendered))
        with self.assertRaises(common.SyncError):
            self.runner().hooks_json('TheAdmin')
        rendered['hooks']['stop'] = rendered['hooks'].pop('Stop')
        path.write_text(json.dumps(rendered))
        with self.assertRaises(common.SyncError):
            self.runner().hooks_json('TheAdmin')

    def test_full_sync_preflight(self):
        before = self.ws.snapshot()
        self.runner().assert_full_sync_hooks_safe()
        self.assertEqual(self.ws.snapshot(), before)
        runner = self.runner()
        runner.hooks_json = lambda project: '{"hooks":{}}'
        with self.assertRaisesRegex(common.SyncError, 'cannot safely preserve hooks'):
            runner.assert_full_sync_hooks_safe()

    def test_atomic_helper_preserves_competing_writer_and_removes_own_temp(self):
        target = self.ws.root / 'TheAdmin/.codex/hooks.json'
        old = target.read_bytes()
        target.write_text('synthetic concurrent edit')
        with self.assertRaisesRegex(common.SyncError, 'changed concurrently'):
            sp.write_atomic_checked(str(target), old, '{}')
        self.assertEqual(target.read_text(), 'synthetic concurrent edit')
        self.assertEqual(list(target.parent.glob('.hooks-demo-*.tmp')), [])
        target.chmod(0o640)
        sp.write_atomic_checked(str(target), target.read_bytes(), '{"a": 1}')
        self.assertEqual((target.read_text(), stat.S_IMODE(target.stat().st_mode)), ('{"a": 1}', 0o640))


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.ws = SyntheticWorkspace(())
        root = self.ws.root
        (root / 'CLAUDE.md').write_text('﻿# 워크스페이스\r\n각 프로젝트의 `CLAUDE.md` · `.claude/skills/x` · x/.claude/agents/`\r\n')
        agents = root / '.claude/agents'
        agents.mkdir(parents=True)
        for name in ('_template-designer', '_template-qa', '_template-codex'):
            (agents / f'{name}.md').write_text(ROLE.format(name=name).replace('# ', '# Claude 공식 가이드 줄\n# ', 1))
        (agents / 'not-template.md').write_text(ROLE.format(name='x'))
        skills = root / '.claude/skills'
        nfd = unicodedata.normalize('NFD', '개선작업')
        (skills / nfd / 'scripts').mkdir(parents=True)
        (skills / nfd / 'SKILL.md').write_text('---\nname: 개선작업\ndescription: Claude Code 개선\n---\n본문 .claude/tools/a CLAUDE.md\n')
        (skills / nfd / 'scripts/run.sh').write_bytes(b'#!/bin/sh\r\necho hi\r\n')
        (skills / nfd / '.hidden').write_text('skip')
        (skills / nfd / '@eaDir').mkdir()
        (skills / nfd / '@eaDir/x').write_text('skip')
        (skills / '@eaDir').mkdir()
        (skills / 'nosource').mkdir()

    def tearDown(self):
        self.ws.cleanup()

    def bridge(self, check, **kwargs):
        out, err = io.StringIO(), io.StringIO()
        runner = sb.BridgeSync(root=str(self.ws.root), script_dir=str(self.ws.tools), check=check, out=out, err=err, today='2026-11-20')
        return runner, out, err

    def test_generation_check_and_idempotence(self):
        runner, _o, err = self.bridge(True)
        self.assertEqual(runner.run(), 1)
        self.assertIn('Generated files are out of date', err.getvalue())
        runner, _o, _e = self.bridge(False)
        self.assertEqual(runner.run(), 0)
        root = self.ws.root
        agents = (root / 'AGENTS.md').read_bytes()
        self.assertEqual(agents, '<!-- Generated from CLAUDE.md by cc-sync-codex/sync-agent-bridge.py. Edit CLAUDE.md, then run the script. -->\n\n# 워크스페이스\n각 프로젝트의 `AGENTS.md` · `.agents/skills/x` · x/.codex/agents/`\n'.encode())
        self.assertEqual(sorted(p.name for p in (root / '.codex/agents').iterdir()), ['_template-designer.toml', '_template-qa.toml'])
        designer = (root / '.codex/agents/_template-designer.toml').read_text()
        self.assertNotIn('Claude 공식 가이드', designer)
        self.assertIn('developer_instructions = """<!-- CODEX-DYNAMIC-MODEL:BEGIN -->', designer)
        self.assertIn('.codex/agents/leader.toml', designer)
        self.assertIn('model = "gpt-6.1-terra"', (root / '.codex/agents/_template-qa.toml').read_text())
        skill = root / '.agents/skills' / unicodedata.normalize('NFD', '개선작업')  # path keeps the listed (here NFD) name
        self.assertEqual(sorted(os.listdir(skill)), sorted(['SKILL.md', 'scripts']))
        text = (skill / 'SKILL.md').read_text()
        self.assertIn('description: Codex 개선\n---\n<!-- Generated from .claude/skills/개선작업/SKILL.md by cc-sync-codex/sync-agent-bridge.py.', text)
        self.assertTrue(unicodedata.is_normalized('NFC', text))
        self.assertIn('.claude/tools/a AGENTS.md', text)
        self.assertEqual((skill / 'scripts/run.sh').read_bytes(), b'#!/bin/sh\r\necho hi\r\n')
        self.assertFalse((root / '.agents/skills/nosource').exists())  # no SKILL.md: not mirrored
        runner, out, _e = self.bridge(True)
        self.assertEqual((runner.run(), runner.drift), (0, []))
        self.assertIn('Agent bridge outputs are up to date.', out.getvalue())

    def test_orphan_stale_and_backups(self):
        runner, _o, _e = self.bridge(False)
        runner.run()
        root = self.ws.root
        orphan = root / '.agents/skills/orphan'
        orphan.mkdir(parents=True)
        stale = root / '.codex/agents/_template-codex.toml'
        stale.write_text('# Generated from .claude/agents/_template-codex.md.\n')
        runner, _o, _e = self.bridge(True)
        self.assertEqual(runner.run(), 1)
        self.assertIn('.codex/agents/_template-codex.toml (stale: no longer generated)', runner.drift)
        self.assertIn('.agents/skills/orphan (orphan: no .claude/skills source - remove it or add the Claude skill)', runner.drift)
        (root / 'CLAUDE.md').write_text('# 바뀜\n')
        runner, _o, err = self.bridge(False)
        runner.run()
        self.assertFalse(stale.exists())
        self.assertTrue(orphan.exists())
        self.assertIn('WARNING: .agents/skills/orphan', err.getvalue())
        backups = self.ws.tools / 'backups/bridge-sync-2026-11-20'
        self.assertTrue((backups / '.codex/agents/_template-codex.toml').exists())
        self.assertTrue((backups / 'AGENTS.md').read_text().endswith('# 워크스페이스\n각 프로젝트의 `AGENTS.md` · `.agents/skills/x` · x/.codex/agents/`\n'))

    def test_workspace_only_and_models_only(self):
        runner, out, err = self.bridge(True)
        self.assertEqual(runner.run(workspace_only=True), 1)
        self.assertEqual(runner.drift, ['AGENTS.md'])
        runner, _o, _e = self.bridge(False)
        self.assertEqual(runner.run(workspace_only=True), 0)
        self.assertFalse((self.ws.root / '.codex').exists())
        runner, out, _e = self.bridge(True)
        self.assertEqual(runner.run(workspace_only=True), 0)
        self.assertIn('Workspace instructions are up to date.', out.getvalue())
        runner, _o, _e = self.bridge(False)
        runner.run()
        qa = self.ws.root / '.codex/agents/_template-qa.toml'
        qa.write_text(qa.read_text().replace('gpt-6.1-terra', 'other'))
        runner, out, _e = self.bridge(True)
        self.assertEqual(runner.run_models_only(), 1)
        self.assertEqual(out.getvalue().strip(), '.codex/agents/_template-qa.toml')


class CommonHelperTests(unittest.TestCase):
    def test_newtonsoft_string_escaping(self):
        self.assertEqual(common.ps_json_string('a"b\\c\n\t\x01 한<\'&>'), '"a\\"b\\\\c\\n\\t\\u0001\\u2028한<\'&>"')

    def test_net_trim_and_ps_eq(self):
        self.assertEqual(common.net_trim_end('a \t\n　\x1c'), 'a \t\n　\x1c')
        self.assertEqual(common.net_trim_end('a \t\n　'), 'a')
        self.assertTrue(common.ps_eq('Leader', 'leader'))
        self.assertTrue(common.ps_eq(10, '10'))
        self.assertFalse(common.ps_eq(None, ''))
        self.assertTrue(common.ps_contains(['개선작업'], unicodedata.normalize('NFD', '개선작업')))

    def test_duplicate_keys_rejected_like_powershell(self):
        with self.assertRaises(ValueError):
            common.ps_json_loads('{"a": 1, "A": 2}')
        self.assertIsNone(common.ps_json_loads(''))


if __name__ == '__main__':
    unittest.main()
