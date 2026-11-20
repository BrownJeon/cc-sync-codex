#!/usr/bin/env python3
"""Python port of sync-agent-bridge.ps1: workspace-level Codex outputs generated from the Claude Code sources.

Runs with the Python 3 standard library on macOS and Linux (no PowerShell). Generates or checks the workspace
AGENTS.md (from CLAUDE.md), the .codex/agents/_template-*.toml role templates and the .agents/skills mirror of
.claude/skills. Every overwritten file is first copied once a day to backups/bridge-sync-<date>/.

Usage (the PowerShell spellings such as -Check are accepted too):
    python3 cc-sync-codex/sync-agent-bridge.py --check
    python3 cc-sync-codex/sync-agent-bridge.py
    python3 cc-sync-codex/sync-agent-bridge.py --workspace-only [--check]
    python3 cc-sync-codex/sync-agent-bridge.py --models-only [--check]

--check is read-only: it prints the drifted paths and exits 1, or exits 0 when everything is current.
"""
import argparse
import datetime
import hashlib
import os
import re
import shutil
import sys
import unicodedata

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from cc_sync_common import (  # noqa: E402
    SyncError, base_name, ensure_parent, list_dirs, list_files, net_trim_start, ps_contains, ps_eq, ps_json_string,
    read_first_line, read_frontmatter, read_text, read_text_required, run_main, toml_basic_multiline, walk_files, write_text,
)
from codex_model_policy import has_model_policy, set_codex_role_model  # noqa: E402

# Named in every generated header (user decision 2026-11-20); sync-agent-bridge.ps1 carries the same literal.
GENERATOR_NAME = 'sync-agent-bridge.py'

# Roles Codex does not get: the codex role would call Codex from inside Codex (user decision 2026-10-07).
EXCLUDED_ROLES = ('_template-codex',)
TEMPLATE_PREFIX = '_template-'


def _sha256(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        for block in iter(lambda: handle.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


class BridgeSync:
    def __init__(self, root=None, script_dir=HERE, check=False, today=None, out=None, err=None):
        self.script_dir = script_dir
        self.root = os.path.normpath(root if root is not None else os.path.join(script_dir, '..'))
        self.check = check
        date = today or datetime.date.today().strftime('%Y-%m-%d')
        self.backup_root = os.path.join(script_dir, 'backups', 'bridge-sync-' + date)
        self.drift = []
        self.out = out or sys.stdout
        self.err = err or sys.stderr

    def say(self, message):
        print(message, file=self.out)

    def backup_existing(self, path, relative):
        """First-run copy of every file about to be overwritten, so a wrong generation can be undone."""
        if not os.path.exists(path):
            return
        backup_path = os.path.join(self.backup_root, relative)
        if not os.path.exists(backup_path):
            os.makedirs(os.path.dirname(backup_path), exist_ok=True)
            shutil.copy2(path, backup_path)

    def write_or_check(self, relative, content):
        path = os.path.join(self.root, relative)
        normalized = content.replace('\r\n', '\n')
        current = read_text_required(path, relative).replace('\r\n', '\n') if os.path.exists(path) else None
        if current == normalized:
            return
        if self.check:
            self.drift.append(relative)
            return
        self.backup_existing(path, relative)
        ensure_parent(path)
        write_text(path, normalized)
        self.say(f'Updated {relative}')

    def copy_or_check(self, source, relative):
        """Files that must stay byte-identical (skill helper scripts, templates) are copied as-is and compared by hash."""
        path = os.path.join(self.root, relative)
        if os.path.exists(path) and _sha256(source) == _sha256(path):
            return
        if self.check:
            self.drift.append(relative)
            return
        self.backup_existing(path, relative)
        ensure_parent(path)
        shutil.copy(source, path)
        self.say(f'Updated {relative}')

    # --- conversion -------------------------------------------------------------------------
    @staticmethod
    def convert_workspace_instructions(source):
        """CLAUDE.md -> AGENTS.md: only rewrite facts that differ for a Codex reader."""
        result = source
        result = result.replace('프로젝트의 `CLAUDE.md`', '프로젝트의 `AGENTS.md`')
        result = result.replace('/.claude/agents/`', '/.codex/agents/`')
        result = result.replace('`.claude/skills/', '`.agents/skills/')
        return f'<!-- Generated from CLAUDE.md by cc-sync-codex/{GENERATOR_NAME}. Edit CLAUDE.md, then run the script. -->\n\n' + result

    @staticmethod
    def convert_claude_paths(text):
        def agent(match):
            if ps_contains(EXCLUDED_ROLES, match.group(1)):
                return match.group(0)
            return f'.codex/agents/{match.group(1)}.toml'
        text = re.sub(r'\.claude/agents/([A-Za-z0-9_-]+)\.md', agent, text)
        text = text.replace('.claude/skills', '.agents/skills')
        return re.sub(r'\.claude(?!/(?:tools|settings)|/hooks/(?!agent-vault)|/agents/[A-Za-z0-9_-]+\.md)', '.codex', text)

    def convert_skill_text(self, text, skill_name):
        text = net_trim_start(text, '﻿')
        text = re.sub(r'^description: (.*)$', lambda m: m.group(0).replace('Claude Code', 'Codex'), text, count=1, flags=re.M)
        text = self.convert_claude_paths(text).replace('CLAUDE.md', 'AGENTS.md')
        marker = (f'<!-- Generated from .claude/skills/{skill_name}/SKILL.md by cc-sync-codex/{GENERATOR_NAME}. '
                  'Edit the Claude source, then run the script. -->')
        return re.sub(r'^(---\r?\n.*?\r?\n---\r?\n)', lambda m: m.group(1) + marker + '\n', text, count=1, flags=re.S)

    def convert_role_body(self, body):
        result = re.sub(r'^.*Claude 공식 가이드.*(?:\r?\n|$)', '', body, flags=re.M)
        result = self.convert_claude_paths(result)
        result = result.replace('CLAUDE.md', 'AGENTS.md')
        return result.replace('Claude Artifacts/Canvas', 'Codex Artifacts/Canvas')

    # --- modes ------------------------------------------------------------------------------
    def run_models_only(self):
        """Only update template model metadata and the leader routing note; preserve existing template body drift."""
        agents = os.path.join(self.root, '.codex/agents')
        if not os.path.isdir(agents):
            raise SyncError(f"Cannot find path '{agents}' because it does not exist.")
        for entry in list_files(agents, suffix='.toml', prefix=TEMPLATE_PREFIX):
            role = base_name(entry.name)[len(TEMPLATE_PREFIX):]
            if not has_model_policy(role):
                continue
            content = read_text_required(entry.path)
            if not content.startswith('# Generated from'):
                raise SyncError(f'Refusing non-generated template: {entry.path}')
            self.write_or_check('.codex/agents/' + entry.name, set_codex_role_model(content, role))
        if self.check and self.drift:
            self.say('\n'.join(self.drift))
            return 1
        return 0

    def report_drift(self):
        print('Generated files are out of date:\n - ' + '\n - '.join(self.drift), file=self.err)
        return 1

    def run(self, workspace_only=False):
        claude = net_trim_start(read_text_required(os.path.join(self.root, 'CLAUDE.md')), '﻿')
        self.write_or_check('AGENTS.md', self.convert_workspace_instructions(claude))
        if workspace_only:
            if self.check and self.drift:
                return self.report_drift()
            if self.check:
                self.say('Workspace instructions are up to date.')
            return 0

        for entry in list_files(os.path.join(self.root, '.claude/agents'), suffix='.md', prefix=TEMPLATE_PREFIX):
            if ps_contains(EXCLUDED_ROLES, base_name(entry.name)):
                continue
            relative_source = '.claude/agents/' + entry.name
            parsed = read_frontmatter(read_text(entry.path), 'Frontmatter must define name and description.')
            name = ps_json_string(parsed['Name'])
            description = ps_json_string(self.convert_claude_paths(parsed['Description']).replace('CLAUDE.md', 'AGENTS.md'))
            body = self.convert_role_body(parsed['Body'])
            toml = (f'# Generated from {relative_source}. Edit the Markdown source and run cc-sync-codex/{GENERATOR_NAME}.\n'
                    f'name = {name}\ndescription = {description}\ndeveloper_instructions = """{toml_basic_multiline(body)}"""\n')
            stem = base_name(entry.name)
            toml = set_codex_role_model(toml, stem[len(TEMPLATE_PREFIX):])
            self.write_or_check('.codex/agents/' + stem + '.toml', toml)

        # Prune generated template roles Codex no longer gets (hand-written files are left alone).
        codex_agents = os.path.join(self.root, '.codex/agents')
        if os.path.exists(codex_agents):
            for entry in list_files(codex_agents, suffix='.toml', prefix=TEMPLATE_PREFIX):
                if not ps_contains(EXCLUDED_ROLES, base_name(entry.name)):
                    continue
                first = read_first_line(entry.path)
                if first is None or not first.casefold().startswith('# generated from'):
                    continue
                relative_stale = '.codex/agents/' + entry.name
                if self.check:
                    self.drift.append(f'{relative_stale} (stale: no longer generated)')
                    continue
                self.backup_existing(entry.path, relative_stale)
                os.remove(entry.path)
                self.say(f'Removed {relative_stale}')

        # Skills: .claude/skills/<name>/ (Claude Code definition) -> .agents/skills/<name>/ (Codex).
        mirrored = []
        for skill_dir in list_dirs(os.path.join(self.root, '.claude/skills')):
            if skill_dir.name.startswith('@'):
                continue
            if not os.path.exists(os.path.join(skill_dir.path, 'SKILL.md')):
                continue
            mirrored.append(skill_dir.name)
            # The macOS SMB client lists Korean names decomposed (NFD) although the share stores them composed (NFC), which is what
            # the previous outputs contain. Paths keep the listed name (the share maps either form to the same file); the marker
            # text uses NFC so a run from the Mac produces the same bytes as a run on the server.
            marker_name = unicodedata.normalize('NFC', skill_dir.name)
            for file_path in walk_files(skill_dir.path):
                if re.search(r'[\\/]@eaDir([\\/]|$)', file_path):
                    continue
                inside = os.path.relpath(file_path, skill_dir.path).replace('\\', '/')
                target = f'.agents/skills/{skill_dir.name}/{inside}'
                if ps_eq(inside, 'SKILL.md'):
                    self.write_or_check(target, self.convert_skill_text(read_text_required(file_path), marker_name))
                else:
                    self.copy_or_check(file_path, target)

        # A Codex skill with no Claude source is not deleted automatically; it is reported instead.
        agent_skills = os.path.join(self.root, '.agents/skills')
        if os.path.exists(agent_skills):
            for orphan in list_dirs(agent_skills):
                if orphan.name.startswith('@') or ps_contains(mirrored, orphan.name):
                    continue
                message = f'.agents/skills/{orphan.name} (orphan: no .claude/skills source - remove it or add the Claude skill)'
                if self.check:
                    self.drift.append(message)
                else:
                    print('WARNING: ' + message, file=self.err)

        if self.check:
            if self.drift:
                return self.report_drift()
            self.say('Agent bridge outputs are up to date.')
        return 0


def build_parser():
    parser = argparse.ArgumentParser(description='Generate or check workspace-level Codex outputs from the Claude Code sources.', allow_abbrev=False)
    parser.add_argument('--check', '-Check', action='store_true', help='read-only: list drifted paths, exit 1 when any')
    parser.add_argument('--workspace-only', '-WorkspaceOnly', action='store_true', help='only the workspace AGENTS.md')
    parser.add_argument('--models-only', '-ModelsOnly', action='store_true', help='apply only the Codex model policy to the role templates')
    return parser


def main(argv=None, root=None, script_dir=HERE):
    args = build_parser().parse_args(argv)
    sync = BridgeSync(root=root, script_dir=script_dir, check=args.check)
    if args.models_only:
        return sync.run_models_only()
    return sync.run(workspace_only=args.workspace_only)


if __name__ == '__main__':
    sys.exit(run_main(main))
