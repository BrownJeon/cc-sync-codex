#!/usr/bin/env python3
"""Python port of sync-projects.ps1: per-project Codex outputs generated from the Claude Code sources.

Runs with the Python 3 standard library on macOS and Linux (no PowerShell). Generates or checks, per project:
AGENTS.md (fully for generated-guide projects, otherwise only the common-principles section), .codex/agents/*.toml,
.codex/hooks.json, the Agent Vault hook scripts and the project copy of the 신규도입 skill.

Usage (same switches as the PowerShell original; the PowerShell spellings such as -Check are accepted too):
    python3 cc-sync-codex/sync-projects.py --check
    python3 cc-sync-codex/sync-projects.py
    python3 cc-sync-codex/sync-projects.py --models-only [--check]
    python3 cc-sync-codex/sync-projects.py --claude-review-only [--check [--preview-dir DIR [--leader-preview-only]]]
    python3 cc-sync-codex/sync-projects.py --demo-prompt-stock-only | --demo-prompt-project NAME [--check]
    python3 cc-sync-codex/sync-projects.py --stockinvest-log-only [--check]

--check is read-only: it prints the drifted paths and exits 1, or exits 0 when everything is current.
"""
import argparse
import datetime
import hashlib
import os
import re
import shutil
import subprocess
import sys
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from cc_sync_common import (  # noqa: E402
    SyncError, as_array, base_name, canonical_json, ci_get, ci_property, ensure_parent, has_bom, is_link,
    json_round_trip, list_files, net_trim_end, net_trim_start, ps_contains, ps_eq, ps_json_dumps, ps_json_loads,
    ps_json_string, ps_like_contains, ps_string, read_first_line, read_frontmatter, read_text, read_text_required,
    run_main, toml_basic_multiline, write_text,
)
from codex_model_policy import has_model_policy, set_codex_role_model  # noqa: E402

# Named in every generated header (user decision 2026-11-20); sync-projects.ps1 carries the same literal.
GENERATOR_NAME = 'sync-projects.py'

PROJECTS = (
    'TheRoute', 'bjj-trainning', 'HOME-SERVER_CONFIG', 'TradingInvest',
    'StockInvest', 'home-m4-api', 'TheCareerMng', 'OdinueAnalysis',
    'TheThinker', 'OdinueDispatch', 'VoiceVault', 'TheMeal', 'TheKaiwa', 'TheAdmin',
    'TheSecondBrain',
)
# Roles that must not become Codex roles (agent-tool-bridge.md): TheKaiwa tutor.md is an app runtime persona.
# The codex role is not generated (user decision 2026-10-07): it would call Codex from inside Codex. judge IS generated from the same
# Claude definition (user decision 2026-10-07); convert_judge_section_for_codex adds the one Codex-specific note to the Leader.
GLOBAL_ROLE_EXCLUSIONS = ('codex',)
ROLE_EXCLUSIONS = {'TheKaiwa': ('tutor',)}
# Projects whose AGENTS.md is generated in full from CLAUDE.md (2026-10-22). Every other project keeps its AGENTS.md (project-specific
# Codex policy is preserved) and only the common-principles section follows CLAUDE.md.
# TheAdmin joined 2026-11-20 (user decision): its own scripts/sync-agent-instructions.mjs was retired in favour of this generator.
GENERATED_GUIDE_PROJECTS = ('StockInvest', 'TheAdmin')
DEMO_PROMPT_DEFAULT_PROJECTS = ('StockInvest', 'bjj-trainning')
STOCKINVEST_LOG_HOOKS = ('.codex/hooks/agent-vault/log-gate.sh', '.codex/hooks/agent-vault/log-gate.ps1')

JUDGE_NOTE = (
    '> **Codex 세션 주의 (cc-sync-codex 가 추가):** 아래 `codex_gate` 와 `codex` 호출 절차는 Claude 주도 세션 전용이다. '
    'Codex 주도 세션에서는 위의 Claude 외부검토 절차를 사용한다. Claude 전용 판정·스위치·한도와 Codex 전용 값을 서로 대체하지 않는다. '
    'judge 의 `developer_model`(sonnet/opus)은 Claude Code 모델 선택용이라 Codex 에서는 적용하지 않는다.\n'
)
GUIDE_NOTE = (
    '> **Codex 세션 주의 (cc-sync-codex 가 추가):** 이 파일은 Claude Code 용 `CLAUDE.md` 에서 생성된다. '
    'Codex 주도 세션의 외부 검토는 Codex용 Leader와 `claude` 역할의 Claude 전용 판정·실행 절차를 따른다. '
    '`codex_gate` 와 `codex` 호출 절차는 Claude 주도 세션용이다. judge 의 `developer_model`(sonnet/opus)과 '
    '`CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS` 는 Claude Code 용 설정이라 Codex 에서는 적용하지 않는다. '
    'Codex 역할 정의는 `.codex/agents/*.toml` 이다.\n'
)
CLAUDE_REVIEW_LEADER_TEXT = (
    '<!-- CODEX-CLAUDE-REVIEW:BEGIN -->\n'
    '## Codex 주도 작업의 Claude 외부검토\n'
    '\n'
    'Codex가 주도하는 작업에서는 기존 Claude 주도 작업의 `codex_gate`·`codex` 절차 대신 Claude 전용 판정과 `claude` 역할을 사용한다. '
    'C1 설계 직후·C2 Reviewer PASS 직후·C3 동일 결함 재발 시 Claude 전용 판정 도구와 실행 래퍼의 정본 사용법(`../.claude/tools/claude-review/README.md`)을 확인하고 '
    '그 결과와 실제 검토 여부·미검토 범위를 task 이력서에 기록한다. 호출 허용·준비 조건이 충족되고 판정 결과가 요구할 때만 `claude` 역할에 허용 범위를 위임한다. '
    'Claude의 지적은 Reviewer가 채택·기각하고 수정 시 Reviewer부터 재순환한다. 내부 검토는 Claude 외부검토가 아니다.\n'
    '\n'
    '회사 코드 외부 전송 금지 대상(OdinueAnalysis·OdinueDispatch 및 회사 원본 경로)은 Claude에도 적용한다. '
    '판정·격리·전송 허용 여부가 불명확하거나 준비가 안 됐으면 외부 전송을 하지 않고 생략 사유와 미검토 범위를 기록·보고한다. '
    '`codex_gate` 결과, Codex 스위치나 Codex 한도를 Claude의 허용·한도로 해석하지 않는다. 기존 프로젝트별 필수 승인·운영 금기를 유지한다.\n'
    '<!-- CODEX-CLAUDE-REVIEW:END -->\n'
)

PS_CONTEXT_INJECT = r'''$ErrorActionPreference = 'Stop'
$payload = [Console]::In.ReadToEnd() | ConvertFrom-Json
$event = if ($payload.hook_event_name) { $payload.hook_event_name } else { 'SessionStart' }
$dir = Get-Item -LiteralPath $payload.cwd
$project = $null
while ($dir) {
    if ((Test-Path (Join-Path $dir.FullName 'agent-vault')) -and (Test-Path (Join-Path $dir.FullName '.codex/hooks/agent-vault'))) { $project = $dir.FullName; break }
    $dir = $dir.Parent
}
if (-not $project) { exit 0 }
$vault = Join-Path $project 'agent-vault'
$ctx = "## Agent Vault — 작업이력 컨텍스트 (agent-vault/)"
$active = Join-Path $vault '00-Context/ACTIVE.md'
if (Test-Path $active) { $ctx += "`n`n### 현재 상태 (00-Context/ACTIVE.md)`n" + ((Get-Content $active -Encoding UTF8 | Select-Object -First 40) -join "`n") }
$board = Join-Path $vault '10-Flow/board.md'
if (Test-Path $board) { $ctx += "`n`n### 칸반 보드 (10-Flow/board.md)`n" + ((Get-Content $board -Encoding UTF8 | Select-Object -First 40) -join "`n") }
$logs = Get-ChildItem (Join-Path $vault '20-Log') -Filter '*.md' -File -ErrorAction SilentlyContinue | Sort-Object Name
if ($logs) { $latest = $logs[-1]; $ctx += "`n`n### 최근 활동 색인 ($($latest.Name))`n" + ((Get-Content $latest.FullName -Encoding UTF8 | Select-Object -Last 20) -join "`n") }
$ctx += "`n`nAgent Vault 프로토콜: leader/architect는 새 작업 지시 시 관련 과거 task를 찾아 새 task 이력서를 작성한다. 다른 역할은 배정받은 task 하나만 참고하고 자신의 역할 섹션에만 기록한다. 자세한 내용: docs/agent-vault-protocol.md"
@{ hookSpecificOutput = @{ hookEventName = $event; additionalContext = $ctx } } | ConvertTo-Json -Depth 8 -Compress'''

PS_LOG_GATE = r'''$ErrorActionPreference = 'Stop'
$payload = [Console]::In.ReadToEnd() | ConvertFrom-Json
$dir = Get-Item -LiteralPath $payload.cwd
$project = $null
while ($dir) {
    if ((Test-Path (Join-Path $dir.FullName 'agent-vault')) -and (Test-Path (Join-Path $dir.FullName '.codex/hooks/agent-vault'))) { $project = $dir.FullName; break }
    $dir = $dir.Parent
}
if (-not $project) { exit 0 }
$today = Get-Date -Format 'yyyy-MM-dd'
$log = Join-Path $project "agent-vault/20-Log/$today.md"
if (-not (Test-Path $log)) {
    [Console]::Error.WriteLine("오늘($today) agent-vault/20-Log/$today.md 에 아직 기록이 없습니다. 완료 전에 '- [HH:MM][역할] task-<id> 완료 → [[task-<id>-<slug>]]' 한 줄을 기록하세요. (규약: docs/agent-vault-protocol.md)")
    exit 2
}
exit 0'''

DEMO_PROMPT_COMMAND = (
    '/Users/brownjeon/.nvm/versions/node/v25.6.1/bin/node -e \'const f=require("node:fs"),u=require("node:url"),'
    'p="/Volumes/homes/brownjeon/project/.claude/tools/demo-gate/hook.mjs";try{if(f.realpathSync(p)!==p)process.exit(1)}'
    'catch{process.exit(1)};process.argv[1]=p;process.argv[2]="codex-prompt";import(u.pathToFileURL(p))\''
)


class ProjectSync:
    def __init__(self, root=None, script_dir=HERE, projects=PROJECTS, check=False, preview_dir=None, today=None, out=None, err=None):
        self.script_dir = script_dir
        self.root = os.path.normpath(root if root is not None else os.path.join(script_dir, '..'))
        self.projects = tuple(projects)
        self.check = check
        self.preview_dir = preview_dir
        date = today or datetime.date.today().strftime('%Y-%m-%d')
        self.backup_root = os.path.join(script_dir, 'backups', 'project-sync-' + date)
        self.drift = []
        self.out = out or sys.stdout
        self.err = err or sys.stderr

    # --- output -----------------------------------------------------------------------------
    def say(self, message):
        print(message, file=self.out)

    def warn(self, message):
        print('WARNING: ' + message, file=self.err)

    # --- helpers ----------------------------------------------------------------------------
    def project_root(self, project):
        return os.path.join(self.root, project)

    def role_excluded(self, project, name):
        if ps_contains(GLOBAL_ROLE_EXCLUSIONS, name):
            return True
        return project in ROLE_EXCLUSIONS and ps_contains(ROLE_EXCLUSIONS[project], name)

    def keep_as_claude(self, project, roles_dir):
        return [base_name(entry.name) for entry in list_files(roles_dir, suffix='.md') if self.role_excluded(project, base_name(entry.name))]

    def _json_equal(self, left_text, right_text):
        return canonical_json(ps_json_loads(left_text)) == canonical_json(ps_json_loads(right_text))

    def _backup(self, project, relative, path):
        backup_path = os.path.join(self.backup_root, project, relative)
        if not os.path.exists(backup_path):
            os.makedirs(os.path.dirname(backup_path), exist_ok=True)
            shutil.copy2(path, backup_path)

    # --- Write-Or-Check ---------------------------------------------------------------------
    def write_or_check(self, project, relative, content):
        path = os.path.join(self.project_root(project), relative)
        content = content.replace('\r\n', '\n')
        is_hooks = relative.replace('\\\\', '/') == '.codex/hooks.json'
        # Codex's hooks loader rejects a UTF-8 BOM. Detect it before either the text or semantic JSON equality fast path.
        # Never re-render a user-maintained hooks.json merely to remove the BOM.
        if is_hooks and os.path.exists(path) and has_bom(path):
            if self.check:
                self.drift.append(f'{project}/{relative}')
                return
            self._remove_hooks_bom(project, relative, path, content)
            return
        current = None
        if os.path.exists(path):
            current = read_text_required(path, f'{project}/{relative}').replace('\r\n', '\n')
        # Existing hooks are user-maintained and may include project-specific events. Never replace them merely because the
        # generator differs, including on the second sync after removing a BOM. New files are generated normally.
        if is_hooks and current is not None:
            try:
                same_hooks = self._json_equal(current, content)
            except ValueError:
                same_hooks = False
            if same_hooks:
                return
            if self.check:
                self.drift.append(f'{project}/{relative}')
                return
            raise SyncError(f'{project}/{relative} differs from generated hooks; existing content preserved; review or use a selective merge')
        # JSON is compared by value, ignoring key order.
        if current is not None and current != content and path.lower().endswith('.json'):
            try:
                if self._json_equal(current, content):
                    return
            except ValueError:
                pass
        # An existing shell hook carrying a BOM is drift even when the text matches.
        existing_has_bom = path.lower().endswith('.sh') and os.path.exists(path) and has_bom(path)
        if current == content and not existing_has_bom:
            return
        if self.check:
            self.drift.append(f'{project}/{relative}')
            if self.preview_dir:
                preview_path = os.path.join(self.preview_dir, project, relative)
                os.makedirs(os.path.dirname(preview_path), exist_ok=True)
                write_text(preview_path, content)
            return
        ensure_parent(path)
        if os.path.exists(path):
            self._backup(project, relative, path)
        # BOM only for .ps1 (Windows PowerShell 5.1 needs it to read Korean literals). Everything else is written BOM-less.
        new_stock_log_hook = current is None and project == 'StockInvest' and relative in STOCKINVEST_LOG_HOOKS
        write_text(path, content, bom=path.lower().endswith('.ps1'))
        # StockInvest tracks both generated log hooks as executable; a newly created file would lack the mode.
        if new_stock_log_hook:
            mode = os.stat(path).st_mode
            os.chmod(path, mode | 0o111)
        self.say(f'Updated {project}/{relative}')

    def _remove_hooks_bom(self, project, relative, path, content):
        # Use the narrowly scoped helper so existing events, formatting and user changes are preserved byte-for-byte.
        if sys.version_info < (3, 11):
            raise SyncError('Python 3.11 or newer required for safe hooks.json BOM removal; no replacement attempted')
        with open(path, 'rb') as handle:
            expected = hashlib.sha256(handle.read()).hexdigest()
        result = subprocess.run([sys.executable, os.path.join(self.script_dir, 'normalize-hooks-bom.py'), '--apply', '--project', project,
                                 '--expected-sha256', expected, '--root', self.root])
        if result.returncode != 0:
            raise SyncError(f'Safe hooks.json BOM removal failed for {project}')
        # Any custom hooks or genuine generator differences were preserved. They require a separate review.
        try:
            if not self._json_equal(read_text(path), content):
                self.warn(f'{project}/{relative} differs from generated JSON; existing content preserved, review drift separately')
        except (ValueError, OSError):
            self.warn(f'{project}/{relative} semantic comparison failed; existing content preserved, review manually')

    # --- path conversion --------------------------------------------------------------------
    @staticmethod
    def convert_claude_paths(text, keep_as_claude):
        """Convert-ClaudePathsForCodex: rename only mirrored locations (agents, agent-vault hooks, skills)."""
        def agent(match):
            name = match.group(1)
            if ps_contains(keep_as_claude, name) or name.startswith('_template-'):
                return match.group(0)
            return f'.codex/agents/{name}.toml'
        text = re.sub(r'\.claude/agents/([A-Za-z0-9_-]+)\.md', agent, text)
        text = text.replace('.claude/skills', '.agents/skills')
        return re.sub(r'\.claude(?!/(?:tools|settings)|/hooks/(?!agent-vault)|/agents/[A-Za-z0-9_-]+\.md)', '.codex', text)

    @staticmethod
    def convert_judge_section(body):
        """Convert-JudgeSectionForCodex: one Codex note under the Leader's judge·codex heading."""
        if 'codex' not in GLOBAL_ROLE_EXCLUSIONS:
            return body
        return re.sub(r'^(## judge·codex 운용[^\r\n]*\r?\n)', lambda m: m.group(1) + '\n' + net_trim_end(JUDGE_NOTE) + '\n', body, count=1, flags=re.M)

    def convert_guide(self, text, keep_as_claude):
        """Convert-GuideForCodex: the full AGENTS.md of a generated-guide project."""
        body = net_trim_start(text, '﻿').replace('\r\n', '\n')
        body = re.sub(r'^(├── )\.claude/', r'\1@@CLAUDE_DIR@@/', body, flags=re.M)
        body = self.convert_claude_paths(body, keep_as_claude)
        body = body.replace('.codex/agents/*.md', '.codex/agents/*.toml')
        body = body.replace('CLAUDE.md', 'AGENTS.md')
        body = body.replace('@@CLAUDE_DIR@@', '.claude')
        heading = re.compile(r'^## 에이전트 팀[ \t]*\n', re.M)
        if not heading.search(body):
            raise SyncError('AGENTS.md generation: the "## 에이전트 팀" heading was not found in CLAUDE.md.')
        body = heading.sub(lambda m: m.group(0) + '\n' + net_trim_end(GUIDE_NOTE) + '\n', body, count=1)
        return f'<!-- Generated from CLAUDE.md by cc-sync-codex/{GENERATOR_NAME}. Edit CLAUDE.md, then run the script. -->\n\n' + net_trim_end(body) + '\n'

    @staticmethod
    def update_claude_review_leader(existing):
        """Update-ClaudeReviewLeader: narrow regeneration that preserves every unrelated part of the generated Leader."""
        if not existing.startswith('# Generated from'):
            raise SyncError('Refusing to modify a non-generated Leader role.')
        text = existing.replace('\r\n', '\n')
        review = net_trim_end(CLAUDE_REVIEW_LEADER_TEXT) + '\n\n'
        text = re.sub(r'<!-- CODEX-CLAUDE-REVIEW:BEGIN -->.*?<!-- CODEX-CLAUDE-REVIEW:END -->\n*', '', text, flags=re.S)
        anchor = '<!-- CODEX-MODEL-ROUTING:END -->' + '\n\n'
        if anchor not in text:
            raise SyncError('Leader model routing marker missing; refusing targeted update.')
        text = text.replace(anchor, anchor + review)
        return re.sub(r'^> \*\*Codex 세션 주의[^\n]*codex_unavailable_in_codex[^\n]*$', lambda m: net_trim_end(JUDGE_NOTE), text, flags=re.M)

    def convert_role(self, role, keep_as_claude):
        """Convert-RoleForCodex: one .codex/agents/<name>.toml from a Claude role definition."""
        body = self.convert_judge_section(role['Body'])
        if ps_eq(role['Name'], 'leader'):
            body = net_trim_end(CLAUDE_REVIEW_LEADER_TEXT) + '\n\n' + body
        body = self.convert_claude_paths(body, keep_as_claude)
        body = body.replace('CLAUDE.md', 'AGENTS.md')
        body = body.replace('/Volumes/homes/brownjeon/project', '<workspace-root>')
        body = body.replace('Claude Artifacts/Canvas', 'Codex Artifacts/Canvas')
        body = body.replace('Claude Code 세션에서 불렸을 때', 'Codex 세션에서 불렸을 때')
        name = ps_json_string(role['Name'])
        description = ps_json_string(self.convert_claude_paths(role['Description'], keep_as_claude).replace('CLAUDE.md', 'AGENTS.md'))
        rendered = (f"# Generated from .claude/agents/{role['Name']}.md. Edit the Claude source, then run cc-sync-codex/{GENERATOR_NAME}.\n"
                    f'name = {name}\ndescription = {description}\ndeveloper_instructions = """{toml_basic_multiline(body)}"""\n')
        return set_codex_role_model(rendered, role['Name'])

    # --- hooks.json -------------------------------------------------------------------------
    def demo_prompt_project_names(self):
        registry_path = os.path.join(self.root, '.claude/tools/demo-gate/projects.json')
        if not os.path.isfile(registry_path):
            raise SyncError('Demo project registry missing')
        try:
            registry = ps_json_loads(read_text(registry_path))
        except ValueError as error:
            raise SyncError(f'Invalid demo project registry: {error}')
        ui_projects = ci_get(registry, 'ui_projects')
        no_ui_projects = ci_get(registry, 'no_ui_projects')
        if ui_projects is None or no_ui_projects is None:
            raise SyncError('Invalid demo project registry')
        names = list(ui_projects.keys()) if isinstance(ui_projects, dict) else []
        if not names:
            raise SyncError('Demo UI project registry empty')
        no_ui = as_array(no_ui_projects)
        for name in names:
            if (not re.match(r'^[A-Za-z0-9][A-Za-z0-9_-]*$', name) or name not in self.projects or name in no_ui or name == 'TradingInvest'):
                raise SyncError(f'Invalid or conflicting demo UI project: {name}')
        return names

    @staticmethod
    def demo_prompt_hook(project):
        # Existing two hooks keep their exact trusted command. Newly opted-in projects no-op on unsupported systems.
        command = DEMO_PROMPT_COMMAND
        if project not in DEMO_PROMPT_DEFAULT_PROJECTS:
            body = 'if [ "$(/usr/bin/uname -s)" != Darwin ]; then exit 0; fi; exec ' + command
            command = "/bin/sh -c '" + body.replace("'", "'\"'\"'") + "'"
            return {'hooks': [{'type': 'command', 'command': command, 'commandWindows': 'cmd.exe /D /C exit 0', 'timeout': 10}]}
        return {'hooks': [{'type': 'command', 'command': command, 'timeout': 10}]}

    def merge_demo_prompt_entries(self, entries, project):
        """Merge-DemoPromptEntries: preserve every existing prompt handler, reject conflicting/duplicate own definitions."""
        new = self.demo_prompt_hook(project)
        expected = new['hooks'][0]
        count = 0
        result = []
        for entry in entries:
            hooks = ci_get(entry, 'hooks')
            if entry is None or hooks is None:
                raise SyncError('Invalid UserPromptSubmit entry; refusing overwrite')
            for handler in as_array(hooks):
                command = ci_get(handler, 'command')
                if ps_eq(command, expected['command']):
                    count += 1
                    if not ps_eq(ci_get(handler, 'type'), expected['type']) or not ps_eq(ci_get(handler, 'timeout'), expected['timeout']):
                        raise SyncError('Existing demo hook type/timeout differs; refusing overwrite')
                    entry_keys = list(entry.keys())
                    handler_keys = list(handler.keys())
                    if any(not ps_eq(key, 'hooks') for key in entry_keys) or len(as_array(hooks)) != 1:
                        raise SyncError('Existing demo hook group differs; refusing overwrite')
                    expected_keys = list(expected.keys())
                    if any(not ps_contains(expected_keys, key) for key in handler_keys) or len(handler_keys) != len(expected_keys):
                        raise SyncError('Existing demo hook handler differs; refusing overwrite')
                    if 'commandWindows' in expected and ci_get(handler, 'commandWindows') != expected['commandWindows']:
                        raise SyncError('Existing demo hook Windows handler differs; refusing overwrite')
                elif ps_like_contains(command, 'codex-prompt'):
                    raise SyncError('A different codex-prompt hook exists; refusing overwrite')
            result.append(entry)
        if count > 1:
            raise SyncError('Duplicate demo prompt hook; refusing overwrite')
        if count == 0:
            result.append(new)
        return result

    @staticmethod
    def merge_required_lifecycle(entries, required, script_name):
        """Merge-RequiredLifecycle: keep existing handlers, ensure the canonical lifecycle handler exists exactly once."""
        expected = json_round_trip(required)
        expected_canonical = canonical_json(expected)
        result = []
        count = 0
        for entry in entries:
            hooks = ci_get(entry, 'hooks')
            if entry is None or hooks is None or not isinstance(hooks, list):
                raise SyncError('Invalid existing lifecycle hook group')
            same = canonical_json(entry) == expected_canonical
            if same:
                count += 1
            for handler in hooks:
                if handler is None:
                    raise SyncError('Invalid existing lifecycle handler')
                unix_marker = f'.codex/hooks/agent-vault/{script_name}.sh'
                windows_marker = f'.codex/hooks/agent-vault/{script_name}.ps1'
                if not same and (unix_marker in ps_string(ci_get(handler, 'command')) or windows_marker in ps_string(ci_get(handler, 'commandWindows'))):
                    raise SyncError(f'Conflicting required lifecycle handler: {script_name}')
            result.append(entry)
        if count > 1:
            raise SyncError(f'Duplicate required lifecycle handler: {script_name}')
        if count == 0:
            result.append(expected)
        return result

    @staticmethod
    def lifecycle_events():
        events = {}
        for event, script_name in (('SessionStart', 'context-inject'), ('SubagentStart', 'context-inject'),
                                   ('SubagentStop', 'log-gate'), ('TaskCompleted', 'log-gate')):
            codex_event = 'Stop' if event == 'TaskCompleted' else event
            if codex_event in events:
                continue
            script = f'.codex/hooks/agent-vault/{script_name}.sh'
            unix_command = (f'bash -lc \'d="$PWD"; while [ "$d" != / ] && [ ! -f "$d/{script}" ]; do d=$(dirname "$d"); done; '
                            f'[ -f "$d/{script}" ] && exec bash "$d/{script}" || exit 0\'')
            windows_path = f'.codex/hooks/agent-vault/{script_name}.ps1'
            windows_command = (f'powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "$d = Get-Item (Get-Location).Path; '
                               f"while ($d -and -not (Test-Path (Join-Path $d.FullName '{windows_path}'))) {{ $d = $d.Parent }}; "
                               f"if ($d) {{ & (Join-Path $d.FullName '{windows_path}') }}\"")
            events[codex_event] = [{
                'matcher': '',
                'hooks': [{'type': 'command', 'command': unix_command, 'commandWindows': windows_command, 'timeout': 15}],
            }]
        return events

    def hooks_json(self, project):
        """Get-HooksJson: the project's .codex/hooks.json, merged into the existing file without dropping anything."""
        events = self.lifecycle_events()
        prior_path = os.path.join(self.project_root(project), '.codex/hooks.json')
        prior = None
        if os.path.exists(prior_path):
            try:
                prior = ps_json_loads(read_text(prior_path))
            except ValueError as error:
                raise SyncError(f'{project}/.codex/hooks.json is not valid JSON: {error}')
            if prior is None or not isinstance(ci_get(prior, 'hooks'), dict):
                raise SyncError('hooks object missing or invalid; refusing overwrite')
        if project in DEMO_PROMPT_DEFAULT_PROJECTS:
            prior_entries = []
            if prior:
                found = ci_property(ci_get(prior, 'hooks'), 'UserPromptSubmit')
                if found:
                    if found[1] is None:
                        raise SyncError('UserPromptSubmit is null; refusing overwrite')
                    prior_entries = as_array(found[1])
            events['UserPromptSubmit'] = self.merge_demo_prompt_entries(prior_entries, project)
        if not prior:
            return ps_json_dumps({'description': f'Agent Vault lifecycle hooks for {project}.', 'hooks': events})
        prior_hooks = ci_get(prior, 'hooks')
        for name, value in events.items():
            present = ci_property(prior_hooks, name)
            if present and present[0] != name:
                raise SyncError(f'Ambiguous event casing: {name}')
            if not present:
                prior_hooks[name] = value
            elif name == 'UserPromptSubmit' and project in DEMO_PROMPT_DEFAULT_PROJECTS:
                prior_hooks[name] = value
            elif name != 'UserPromptSubmit':
                if not isinstance(present[1], list):
                    raise SyncError(f'Invalid lifecycle event: {name}')
                script_name = 'log-gate' if name in ('Stop', 'SubagentStop') else 'context-inject'
                prior_hooks[name] = self.merge_required_lifecycle(list(present[1]), value[0], script_name)
        return ps_json_dumps(prior)

    def assert_demo_prompt_safe_target(self, project):
        """Assert-DemoPromptSafeTarget: every component exists, is no link, has the expected type and resolves inside the workspace."""
        try:
            canonical_root = os.path.realpath(self.root, strict=True)
        except OSError:
            raise SyncError('Cannot resolve workspace root')
        current = self.root
        expected = canonical_root
        parts = (project, '.codex', 'hooks.json')
        for index, part in enumerate(parts):
            current = os.path.join(current, part)
            expected = os.path.join(expected, part)
            if not os.path.exists(current):
                raise SyncError(f'Missing demo hook path component: {current}')
            if is_link(current):
                raise SyncError(f'Symlink in demo hook path: {current}')
            is_dir = os.path.isdir(current)
            if (index < 2 and not is_dir) or (index == 2 and is_dir):
                raise SyncError(f'Unexpected demo hook path type: {current}')
            try:
                actual = os.path.realpath(current, strict=True)
            except OSError:
                actual = None
            if actual != expected:
                raise SyncError(f'Demo hook path escapes expected workspace project: {current}')
        return current

    def assert_full_sync_hooks_safe(self):
        """Fail before any file write if an existing hooks.json property or handler would be lost."""
        for project in self.projects:
            path = os.path.join(self.project_root(project), '.codex/hooks.json')
            if not os.path.exists(path):
                continue
            if self.assert_demo_prompt_safe_target(project) != path:
                raise SyncError(f'Full sync refuses unsafe hooks: {project}')
            if is_link(path):
                raise SyncError(f'Full sync refuses linked hooks: {project}')
            try:
                existing = ps_json_loads(read_text(path))
                rendered = ps_json_loads(self.hooks_json(project))
                if not isinstance(existing, dict) or not isinstance(rendered, dict):
                    raise ValueError('hooks.json is not an object')
                for name, value in existing.items():
                    following = ci_property(rendered, name)
                    if not following or following[0] != name:
                        raise ValueError(f'Top-level field lost: {name}')
                    if name != 'hooks' and canonical_json(value) != canonical_json(following[1]):
                        raise ValueError(f'Top-level field changed: {name}')
                existing_hooks = ci_get(existing, 'hooks')
                rendered_hooks = ci_get(rendered, 'hooks')
                for event, value in (existing_hooks.items() if isinstance(existing_hooks, dict) else ()):
                    following = ci_property(rendered_hooks, event)
                    if not following or following[0] != event:
                        raise ValueError(f'Event lost: {event}')
                    old_entries = as_array(value)
                    new_entries = as_array(following[1])
                    if len(new_entries) < len(old_entries):
                        raise ValueError(f'Handlers lost: {event}')
                    for index, old_entry in enumerate(old_entries):
                        if canonical_json(old_entry) != canonical_json(new_entries[index]):
                            raise ValueError(f'Handler changed: {event}')
            except Exception as error:  # PowerShell's catch {} wraps every failure the same way
                raise SyncError(f'Full sync cannot safely preserve hooks for {project} : {error}')

    # --- hook scripts -----------------------------------------------------------------------
    def codex_context_hook_script(self):
        source = read_text_required(os.path.join(self.root, '.claude/hooks/agent-vault/context-inject.sh'))
        source = source.replace('Agent Vault: SessionStart/SubagentStart', 'Agent Vault: Codex SessionStart/SubagentStart')
        return source.replace('project_dir="${CLAUDE_PROJECT_DIR:-$PWD}"', 'project_dir="${CODEX_PROJECT_DIR:-$(git rev-parse --show-toplevel 2>/dev/null || pwd)}"')

    def codex_log_hook_script(self, project):
        if project == 'StockInvest':
            return read_text_required(os.path.join(self.script_dir, 'templates/stockinvest-log-gate.sh'))
        source = read_text_required(os.path.join(self.root, '.claude/hooks/agent-vault/log-gate.sh'))
        source = source.replace('Agent Vault: SubagentStop/TaskCompleted', 'Agent Vault: Codex SubagentStop/Stop')
        return source.replace('project_dir="${CLAUDE_PROJECT_DIR:-$PWD}"', 'project_dir="${CODEX_PROJECT_DIR:-$(git rev-parse --show-toplevel 2>/dev/null || pwd)}"')

    def powershell_hook(self, kind, project=None):
        if kind == 'log-gate' and project == 'StockInvest':
            return read_text_required(os.path.join(self.script_dir, 'templates/stockinvest-log-gate.ps1'))
        if ps_eq(kind, 'context-inject'):
            return PS_CONTEXT_INJECT
        return PS_LOG_GATE

    # --- modes ------------------------------------------------------------------------------
    def report_drift_lines(self):
        for line in self.drift:
            self.say(line)

    def run_stockinvest_log_only(self):
        self.write_or_check('StockInvest', '.codex/hooks/agent-vault/log-gate.sh', self.codex_log_hook_script('StockInvest'))
        self.write_or_check('StockInvest', '.codex/hooks/agent-vault/log-gate.ps1', self.powershell_hook('log-gate', 'StockInvest'))
        if self.drift:
            self.report_drift_lines()
            return 1
        return 0

    def run_demo_prompt(self, target):
        """Narrow opt-in: update exactly one registered UI project's UserPromptSubmit hook, preserving everything else."""
        if target not in self.demo_prompt_project_names():
            raise SyncError(f'Not a registered UI project: {target}')
        path = self.assert_demo_prompt_safe_target(target)
        lock_path = path + '.demo-gate.lock'
        lock = None
        try:
            try:
                lock = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o666)
            except OSError:
                raise SyncError('Demo prompt hook lock busy; refusing overwrite')
            if self.assert_demo_prompt_safe_target(target) != path:
                raise SyncError('Demo hook target changed')
            with open(path, 'rb') as handle:
                expected = handle.read()
            original = expected.decode('utf-8', errors='replace').lstrip('﻿')
            try:
                configuration = ps_json_loads(original)
            except ValueError as error:
                raise SyncError(f'{target}/.codex/hooks.json is not valid JSON: {error}')
            hooks = ci_get(configuration, 'hooks')
            if hooks is None:
                raise SyncError('hooks object missing')
            if not isinstance(hooks, dict):
                raise SyncError('hooks object invalid; refusing overwrite')
            original_canonical = canonical_json(configuration)
            found = ci_property(hooks, 'UserPromptSubmit')
            existing = []
            if found:
                if found[1] is None:
                    raise SyncError('UserPromptSubmit is null; refusing overwrite')
                existing = as_array(found[1])
            merged = self.merge_demo_prompt_entries(existing, target)
            hooks[found[0] if found else 'UserPromptSubmit'] = merged
            new_json = ps_json_dumps(configuration)
            if canonical_json(ps_json_loads(new_json)) == original_canonical:
                self.say(f'{target} demo prompt hook already configured')
                return 0
            if self.check:
                self.say(f'{target}/.codex/hooks.json')
                return 1
            if self.assert_demo_prompt_safe_target(target) != path:
                raise SyncError('Demo hook target changed')
            write_atomic_checked(path, expected, new_json)
            self.say(f'Updated {target}/.codex/hooks.json')
            return 0
        finally:
            if lock is not None:
                os.close(lock)
                try:
                    os.remove(lock_path)
                except OSError:
                    pass

    def run_models_only(self):
        """Apply only the model policy to existing generated role files (pre-existing role drift is preserved)."""
        for project in self.projects:
            directory = os.path.join(self.project_root(project), '.codex/agents')
            if not os.path.exists(directory):
                continue
            for entry in list_files(directory, suffix='.toml'):
                name = base_name(entry.name)
                if not has_model_policy(name):
                    continue
                original = read_text_required(entry.path)
                # TheKaiwa tutor is a pre-existing, non-generated Codex role; user explicitly selected its model.
                if not original.startswith('# Generated from') and not (ps_eq(project, 'TheKaiwa') and ps_eq(name, 'tutor')):
                    raise SyncError(f'Refusing to update non-generated role: {entry.path}')
                self.write_or_check(project, '.codex/agents/' + entry.name, set_codex_role_model(original, name))
        if self.check and self.drift:
            self.say('\n'.join(self.drift))
            return 1
        return 0

    def run_claude_review_only(self, leader_preview_only=False):
        """Update only existing project Leader roles and Claude review roles (no guidance, hooks, skills or other roles)."""
        for project in self.projects:
            roles = os.path.join(self.project_root(project), '.claude/agents')
            if not os.path.exists(os.path.join(roles, 'leader.md')):
                continue
            keep = self.keep_as_claude(project, roles)
            names = ('leader',) if leader_preview_only else ('leader', 'claude')
            for name in names:
                source = os.path.join(roles, name + '.md')
                if not os.path.exists(source):
                    raise SyncError(f'Missing Claude review source: {project}/{name}')
                role = read_frontmatter(read_text(source), 'Role frontmatter must define name and description.')
                if not ps_eq(role['Name'], name):
                    raise SyncError(f'Unexpected role name: {project}/{name}')
                target = '.codex/agents/' + name + '.toml'
                if name == 'leader':
                    existing = os.path.join(self.project_root(project), target)
                    if not os.path.exists(existing):
                        raise SyncError(f'Existing Leader role missing: {project}')
                    output = self.update_claude_review_leader(read_text_required(existing))
                else:
                    output = self.convert_role(role, keep)
                self.write_or_check(project, target, output)
            if project == 'StockInvest':
                guide = read_text_required(os.path.join(self.project_root(project), 'AGENTS.md')).replace('\r\n', '\n')
                pattern = re.compile(r'^> \*\*Codex 세션 주의[^\n]*(?:codex_unavailable_in_codex|Codex 주도 세션의 외부 검토)[^\n]*$', re.M)
                if not pattern.search(guide):
                    raise SyncError('StockInvest Codex guidance marker missing.')
                guide = pattern.sub(lambda m: net_trim_end(GUIDE_NOTE), guide)
                self.write_or_check(project, 'AGENTS.md', guide)
        if self.check and self.drift:
            self.say('\n'.join(self.drift))
            return 1
        if self.check:
            self.say('Claude review roles are up to date.')
        return 0

    def run_full(self):
        if not self.check:
            self.assert_full_sync_hooks_safe()
        for project in self.projects:
            self.sync_project(project)
        if self.check:
            if self.drift:
                print('Project bridge outputs are out of date:\n - ' + '\n - '.join(self.drift), file=self.err)
                return 1
            self.say(f'Project bridge outputs are up to date for {len(self.projects)} projects.')
        return 0

    def sync_project(self, project):
        project_root = self.project_root(project)
        if not os.path.exists(project_root):
            raise SyncError(f'Project directory missing: {project}')
        claude_guide = os.path.join(project_root, 'CLAUDE.md')
        agents_guide = os.path.join(project_root, 'AGENTS.md')
        is_generated_guide = project in GENERATED_GUIDE_PROJECTS

        # Opted-in projects: AGENTS.md is regenerated from CLAUDE.md in full, so the two branches below skip them.
        if is_generated_guide:
            if not os.path.exists(claude_guide):
                raise SyncError(f'CLAUDE.md is missing for generated-guide project: {project}')
            guide_roles = os.path.join(project_root, '.claude/agents')
            keep = self.keep_as_claude(project, guide_roles) if os.path.exists(guide_roles) else []
            self.write_or_check(project, 'AGENTS.md', self.convert_guide(read_text_required(claude_guide), keep))

        if not is_generated_guide and os.path.exists(claude_guide) and not os.path.exists(agents_guide):
            body = read_text_required(claude_guide)
            body = body.replace('CLAUDE.md', 'AGENTS.md').replace('.claude/agents/', '.codex/agents/')
            body = f'<!-- Generated from CLAUDE.md by cc-sync-codex/{GENERATOR_NAME}. Preserve project facts in the source. -->\n\n' + body
            self.write_or_check(project, 'AGENTS.md', body)

        # An existing AGENTS.md keeps its project-specific Codex policy; only the common AI principles section follows CLAUDE.md.
        if not is_generated_guide and os.path.exists(claude_guide) and os.path.exists(agents_guide):
            section_pattern = re.compile(r'^## AI 대화·작업 공통 원칙[^\n]*\n.*?(?=^## |\Z)', re.M | re.S)
            claude_text = net_trim_start(read_text_required(claude_guide), '﻿')
            match = section_pattern.search(claude_text)
            if match:
                section = net_trim_end(match.group(0)).replace('CLAUDE.md', 'AGENTS.md') + '\n\n'
                agents_text = net_trim_start(read_text_required(agents_guide), '﻿').replace('\r\n', '\n')
                if section_pattern.search(agents_text):
                    agents_text = section_pattern.sub(lambda m: section, agents_text)
                else:
                    agents_text = net_trim_end(agents_text) + '\n\n' + section
                self.write_or_check(project, 'AGENTS.md', net_trim_end(agents_text) + '\n')

        claude_roles = os.path.join(project_root, '.claude/agents')
        generated_roles = []
        if os.path.exists(claude_roles):
            # Source-file names of roles Codex does not get; references to them keep pointing at the real .claude/agents/<name>.md.
            keep = self.keep_as_claude(project, claude_roles)
            for entry in list_files(claude_roles, suffix='.md'):
                name = base_name(entry.name)
                if name.startswith('_template-') or self.role_excluded(project, name):
                    continue
                role = read_frontmatter(read_text(entry.path), 'Role frontmatter must define name and description.')
                self.write_or_check(project, '.codex/agents/' + name + '.toml', self.convert_role(role, keep))
                generated_roles.append(name)

        # Prune generated Codex roles that no longer have a source or are now excluded (hand-written files are left alone).
        codex_roles = os.path.join(project_root, '.codex/agents')
        if os.path.exists(codex_roles):
            for entry in list_files(codex_roles, suffix='.toml'):
                name = base_name(entry.name)
                if name.startswith('_template-') or ps_contains(generated_roles, name):
                    continue
                first = read_first_line(entry.path)
                if first is None or not first.casefold().startswith('# generated from'):
                    continue
                relative = '.codex/agents/' + entry.name
                if self.check:
                    self.drift.append(f'{project}/{relative} (stale: no longer generated)')
                    continue
                self._backup(project, relative, entry.path)
                os.remove(entry.path)
                self.say(f'Removed {project}/{relative}')

        # The Claude Code definition is the source; the Codex copy only swaps the product name in the description.
        skill_source = os.path.join(self.root, '.claude/skills/신규도입/SKILL.md')
        if os.path.exists(skill_source):
            skill_claude = net_trim_start(read_text_required(skill_source), '﻿')
            skill_claude = skill_claude.replace('adoption/_process/', '../adoption/_process/').replace('adoption/README.md', '../adoption/README.md')
            skill_claude = skill_claude.replace('워크스페이스 루트의 `../adoption/', '프로젝트 루트 상위의 `../adoption/')
            skill_codex = re.sub(r'^description: (.*)$', lambda m: m.group(0).replace('Claude Code', 'Codex'), skill_claude, count=1, flags=re.M)
            marker = lambda m: f'---\n{m.group(1)}\n---\n<!-- Generated for this project from workspace .claude/skills/신규도입. -->'  # noqa: E731
            skill_codex = re.sub(r'^---\r?\n(.*?)\r?\n---', marker, skill_codex, count=1, flags=re.M)
            skill_claude = re.sub(r'^---\r?\n(.*?)\r?\n---', marker, skill_claude, count=1, flags=re.M)
            self.write_or_check(project, '.agents/skills/신규도입/SKILL.md', skill_codex)
            self.write_or_check(project, '.claude/skills/신규도입/SKILL.md', skill_claude)

        self.write_or_check(project, '.codex/hooks/agent-vault/context-inject.sh', self.codex_context_hook_script())
        self.write_or_check(project, '.codex/hooks/agent-vault/log-gate.sh', self.codex_log_hook_script(project))
        # Both bash hooks source hook-dedupe.sh next to themselves (ISS-0007); without this copy they exit under `set -e`.
        self.write_or_check(project, '.codex/hooks/agent-vault/hook-dedupe.sh',
                            read_text_required(os.path.join(self.root, '.claude/hooks/agent-vault/hook-dedupe.sh')))
        self.write_or_check(project, '.codex/hooks/agent-vault/context-inject.ps1', self.powershell_hook('context-inject'))
        self.write_or_check(project, '.codex/hooks/agent-vault/log-gate.ps1', self.powershell_hook('log-gate', project))
        self.write_or_check(project, '.codex/hooks.json', self.hooks_json(project))


def write_atomic_checked(path, expected, content):
    """Write-StockPromptAtomic: same-directory temp file, original mode, compare-and-replace. Caller holds the lock."""
    directory = os.path.dirname(path)
    tmp = os.path.join(directory, '.hooks-demo-' + uuid.uuid4().hex + '.tmp')
    try:
        if is_link(path):
            raise SyncError('hooks.json is a link; refusing replacement')
        mode = os.stat(path).st_mode & 0o7777
        data = content.encode('utf-8')
        handle = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        try:
            os.write(handle, data)
            os.fsync(handle)
        finally:
            os.close(handle)
        os.chmod(tmp, mode)
        with open(path, 'rb') as current:
            if hashlib.sha256(current.read()).digest() != hashlib.sha256(expected).digest():
                raise SyncError('hooks.json changed concurrently; refusing overwrite')
        # Same-directory replacement is atomic for readers; an uncooperative writer can still race after this check.
        os.replace(tmp, path)
    finally:
        if os.path.lexists(tmp):
            os.remove(tmp)


def build_parser():
    parser = argparse.ArgumentParser(description='Generate or check per-project Codex outputs from the Claude Code sources.', allow_abbrev=False)
    parser.add_argument('--check', '-Check', action='store_true', help='read-only: list drifted paths, exit 1 when any')
    parser.add_argument('--models-only', '-ModelsOnly', action='store_true', help='apply only the Codex model policy to existing generated roles')
    parser.add_argument('--claude-review-only', '-ClaudeReviewOnly', action='store_true', help='update only Leader and claude review roles')
    parser.add_argument('--preview-dir', '-PreviewDir', metavar='DIR', help='with --check --claude-review-only: write would-be outputs here')
    parser.add_argument('--leader-preview-only', '-LeaderPreviewOnly', action='store_true', help='with --check --claude-review-only --preview-dir')
    parser.add_argument('--demo-prompt-stock-only', '-DemoPromptStockOnly', action='store_true', help='add the demo prompt hook to StockInvest only')
    parser.add_argument('--demo-prompt-project', '-DemoPromptProject', metavar='NAME', help='add the demo prompt hook to one registered UI project')
    parser.add_argument('--stockinvest-log-only', '-StockInvestLogOnly', action='store_true', help='sync only the two StockInvest log hooks')
    return parser


def main(argv=None, root=None, script_dir=HERE, projects=PROJECTS):
    args = build_parser().parse_args(argv)
    if args.preview_dir and (not args.check or not args.claude_review_only):
        raise SyncError('-PreviewDir requires -Check -ClaudeReviewOnly')
    if args.leader_preview_only and (not args.check or not args.claude_review_only or not args.preview_dir):
        raise SyncError('-LeaderPreviewOnly requires -Check -ClaudeReviewOnly -PreviewDir')
    sync = ProjectSync(root=root, script_dir=script_dir, projects=projects, check=args.check, preview_dir=args.preview_dir)
    if args.stockinvest_log_only:
        if (args.models_only or args.claude_review_only or args.preview_dir or args.leader_preview_only
                or args.demo_prompt_stock_only or args.demo_prompt_project):
            raise SyncError('StockInvest log hook selection cannot be combined with other selective modes')
        return sync.run_stockinvest_log_only()
    if args.demo_prompt_stock_only or args.demo_prompt_project:
        if ((args.demo_prompt_stock_only and args.demo_prompt_project) or args.models_only or args.claude_review_only
                or args.preview_dir or args.leader_preview_only):
            raise SyncError('Demo prompt selection cannot be combined with other selective modes')
        return sync.run_demo_prompt('StockInvest' if args.demo_prompt_stock_only else args.demo_prompt_project)
    if args.models_only:
        return sync.run_models_only()
    if args.claude_review_only:
        return sync.run_claude_review_only(leader_preview_only=args.leader_preview_only)
    return sync.run_full()


if __name__ == '__main__':
    sys.exit(run_main(main))
