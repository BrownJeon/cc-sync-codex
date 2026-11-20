param(
    [switch]$Check,
    [switch]$WorkspaceOnly,
    [switch]$ModelsOnly
)

$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).ProviderPath
$utf8NoBom = [System.Text.UTF8Encoding]::new($false)
$drift = [System.Collections.Generic.List[string]]::new()
. (Join-Path $PSScriptRoot 'codex-model-policy.ps1')

# First-run copy of every file this script is about to overwrite, so a wrong generation can be undone (added 2026-10-07).
$backupRoot = Join-Path $PSScriptRoot ('backups/bridge-sync-' + (Get-Date -Format 'yyyy-MM-dd'))
function Backup-Existing([string]$Path, [string]$RelativePath) {
    if (-not (Test-Path -LiteralPath $Path)) { return }
    $backupPath = Join-Path $backupRoot $RelativePath
    if (-not (Test-Path -LiteralPath $backupPath)) {
        New-Item -ItemType Directory -Path (Split-Path -Parent $backupPath) -Force | Out-Null
        Copy-Item -LiteralPath $Path -Destination $backupPath
    }
}

function Write-Or-Check([string]$RelativePath, [string]$Content) {
    $path = Join-Path $root $RelativePath
    $normalized = $Content.Replace("`r`n", "`n")
    if (Test-Path -LiteralPath $path) {
        $current = (Get-Content -LiteralPath $path -Raw -Encoding UTF8).Replace("`r`n", "`n")
    } else {
        $current = $null
    }

    if ($current -cne $normalized) {
        if ($Check) {
            $drift.Add($RelativePath)
        } else {
            Backup-Existing $path $RelativePath
            $parent = Split-Path -Parent $path
            if (-not (Test-Path -LiteralPath $parent)) {
                New-Item -ItemType Directory -Path $parent -Force | Out-Null
            }
            [System.IO.File]::WriteAllText($path, $normalized, $utf8NoBom)
            Write-Output "Updated $RelativePath"
        }
    }
}

# Files that must stay byte-identical (skill helper scripts, templates) are copied as-is and compared by hash.
function Copy-Or-Check([string]$SourcePath, [string]$RelativeTarget) {
    $path = Join-Path $root $RelativeTarget
    if ((Test-Path -LiteralPath $path) -and ((Get-FileHash -LiteralPath $SourcePath -Algorithm SHA256).Hash -eq (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash)) { return }
    if ($Check) { $drift.Add($RelativeTarget); return }
    Backup-Existing $path $RelativeTarget
    $parent = Split-Path -Parent $path
    if (-not (Test-Path -LiteralPath $parent)) {
        New-Item -ItemType Directory -Path $parent -Force | Out-Null
    }
    Copy-Item -LiteralPath $SourcePath -Destination $path -Force
    Write-Output "Updated $RelativeTarget"
}

# Workspace instructions: CLAUDE.md is the source and AGENTS.md is generated (user decision 2026-09-27).
# Only rewrite facts that differ for a Codex reader. Real Claude Code paths (.claude/settings.json, ~/.claude/projects/..., .claude/hooks/...)
# and the app stack name 'Claude CLI' are facts, so they stay as-is.
# This file must stay UTF-8 *with BOM*: Windows PowerShell 5.1 reads a BOM-less .ps1 as the ANSI code page and the Korean literals below stop matching.
function Convert-WorkspaceInstructionsForCodex([string]$Source) {
    $result = $Source
    $result = $result.Replace('프로젝트의 `CLAUDE.md`', '프로젝트의 `AGENTS.md`')
    $result = $result.Replace('/.claude/agents/`', '/.codex/agents/`')
    $result = $result.Replace('`.claude/skills/', '`.agents/skills/')
    return "<!-- Generated from CLAUDE.md by cc-sync-codex/sync-agent-bridge.py. Edit CLAUDE.md, then run the script. -->`n`n" + $result
}

function Read-Frontmatter([string]$Text) {
    if ($Text -notmatch '(?s)^---\r?\n(.*?)\r?\n---\r?\n(.*)$') {
        throw 'Expected YAML frontmatter followed by a Markdown body.'
    }
    $metadata = $Matches[1]
    $body = $Matches[2]
    $nameMatch = [regex]::Match($metadata, '(?m)^name:\s*(.+?)\s*$')
    $descriptionMatch = [regex]::Match($metadata, '(?m)^description:\s*(.+?)\s*$')
    if (-not $nameMatch.Success -or -not $descriptionMatch.Success) {
        throw 'Frontmatter must define name and description.'
    }
    return @{
        Name = $nameMatch.Groups[1].Value.Trim('"', "'")
        Description = $descriptionMatch.Groups[1].Value.Trim('"', "'")
        Body = $body
    }
}

# Roles Codex does not get: the codex role would call Codex from inside Codex (user decision 2026-10-07). judge IS generated (user decision
# 2026-10-07, same definition as Claude Code); the codex-only consequences are handled in sync-projects.ps1's leader note.
$excludedRoles = @('_template-codex')

# Same rule as sync-projects.ps1: shared tooling lives only under .claude/ (tools, non-agent-vault hooks, settings), so those paths stay real.
# Mirrored locations are renamed: agents (.md -> .toml), agent-vault hooks, and skills (.claude/skills -> .agents/skills, mirrored below).
# The old blanket '.claude' -> '.Codex' also produced a capital-C directory name that does not exist on a case-sensitive filesystem.
function Convert-ClaudePathsForCodex([string]$Text) {
    $Text = [regex]::Replace($Text, '\.claude/agents/([A-Za-z0-9_-]+)\.md', {
        param($m)
        if ($excludedRoles -contains $m.Groups[1].Value) { $m.Value } else { ".codex/agents/$($m.Groups[1].Value).toml" }
    })
    $Text = $Text.Replace('.claude/skills', '.agents/skills')
    return [regex]::Replace($Text, '\.claude(?!/(?:tools|settings)|/hooks/(?!agent-vault)|/agents/[A-Za-z0-9_-]+\.md)', '.codex')
}

# Skills: the Claude Code definition (.claude/skills/<name>/) is the source and Codex gets a converted mirror in .agents/skills/<name>/
# (user decision 2026-10-07). Only SKILL.md is converted (description product name, paths, CLAUDE.md -> AGENTS.md); helper files are copied as-is.
function Convert-SkillTextForCodex([string]$Text, [string]$SkillName) {
    $Text = $Text.TrimStart([char]0xFEFF)
    $Text = [regex]::Replace($Text, '(?m)^description: (.*)$', {
        param($m)
        $m.Groups[0].Value.Replace('Claude Code', 'Codex')
    }, 1)
    $Text = (Convert-ClaudePathsForCodex $Text).Replace('CLAUDE.md', 'AGENTS.md')
    $marker = "<!-- Generated from .claude/skills/$SkillName/SKILL.md by cc-sync-codex/sync-agent-bridge.py. Edit the Claude source, then run the script. -->"
    return [regex]::Replace($Text, '(?s)^(---\r?\n.*?\r?\n---\r?\n)', {
        param($m)
        $m.Groups[1].Value + $marker + "`n"
    }, 1)
}

function Convert-RoleBodyForCodex([string]$Body) {
    $result = [regex]::Replace($Body, '(?m)^.*Claude 공식 가이드.*(?:\r?\n|$)', '')
    $result = Convert-ClaudePathsForCodex $result
    $result = $result.Replace('CLAUDE.md', 'AGENTS.md')
    $result = $result.Replace('Claude Artifacts/Canvas', 'Codex Artifacts/Canvas')
    # Keep shared role guidance provider-neutral; the old Codex template pointed to a non-official URL.
    return $result
}

# Only update template model metadata and the leader routing note. Preserve any
# existing template body drift and skip the excluded legacy Codex template.
if ($ModelsOnly) {
    $agents = Join-Path $root '.codex/agents'
    foreach ($f in Get-ChildItem -LiteralPath $agents -Filter '_template-*.toml' -File) {
        $role = $f.BaseName.Substring('_template-'.Length)
        if (-not ($codexModels.ContainsKey($role) -or $role -eq 'designer' -or $role -eq 'developer')) { continue }
        $content = Get-Content -LiteralPath $f.FullName -Raw -Encoding UTF8
        if (-not $content.StartsWith('# Generated from')) { throw "Refusing non-generated template: $($f.FullName)" }
        Write-Or-Check ('.codex/agents/' + $f.Name) (Set-CodexRoleModel $content $role)
    }
    if ($Check -and $drift.Count -gt 0) { Write-Output ($drift -join "`n"); exit 1 }
    exit 0
}

$claudePath = Join-Path $root 'CLAUDE.md'
$claude = (Get-Content -LiteralPath $claudePath -Raw -Encoding UTF8).TrimStart([char]0xFEFF)
Write-Or-Check 'AGENTS.md' (Convert-WorkspaceInstructionsForCodex $claude)

if ($WorkspaceOnly) {
    if ($Check -and $drift.Count -gt 0) {
        Write-Error ("Generated files are out of date:`n - " + ($drift -join "`n - "))
    }
    if ($Check) { Write-Output 'Workspace instructions are up to date.' }
    return
}

$roleFiles = Get-ChildItem -LiteralPath (Join-Path $root '.claude/agents') -Filter '_template-*.md' -File | Where-Object { $excludedRoles -notcontains $_.BaseName }
foreach ($file in $roleFiles) {
    $relativeSource = '.claude/agents/' + $file.Name
    $parsed = Read-Frontmatter (Get-Content -LiteralPath $file.FullName -Raw -Encoding UTF8)
    $name = ConvertTo-Json -InputObject $parsed.Name -Compress
    $descriptionText = (Convert-ClaudePathsForCodex $parsed.Description).Replace('CLAUDE.md', 'AGENTS.md')
    $description = ConvertTo-Json -InputObject $descriptionText -Compress
    $body = Convert-RoleBodyForCodex $parsed.Body
    $tomlBody = $body.Replace('\', '\\').Replace('"', '\"')
    $toml = "# Generated from $relativeSource. Edit the Markdown source and run cc-sync-codex/sync-agent-bridge.py.`n"
    $toml += "name = $name`ndescription = $description`ndeveloper_instructions = `"`"`"$tomlBody`"`"`"`n"
    $roleName = [System.IO.Path]::GetFileNameWithoutExtension($file.Name).Substring('_template-'.Length)
    $toml = Set-CodexRoleModel $toml $roleName
    Write-Or-Check ('.codex/agents/' + [System.IO.Path]::GetFileNameWithoutExtension($file.Name) + '.toml') $toml
}

# Prune generated template roles Codex no longer gets (stale files keep their generator header; hand-written files are left alone).
$codexAgents = Join-Path $root '.codex/agents'
if (Test-Path -LiteralPath $codexAgents) {
    foreach ($stale in Get-ChildItem -LiteralPath $codexAgents -Filter '_template-*.toml' -File | Where-Object { $excludedRoles -contains $_.BaseName }) {
        if (-not ((Get-Content -LiteralPath $stale.FullName -TotalCount 1 -Encoding UTF8) -like '# Generated from*')) { continue }
        $relativeStale = '.codex/agents/' + $stale.Name
        if ($Check) { $drift.Add("$relativeStale (stale: no longer generated)"); continue }
        $backupPath = Join-Path $PSScriptRoot ('backups/bridge-sync-' + (Get-Date -Format 'yyyy-MM-dd') + '/' + $relativeStale)
        if (-not (Test-Path -LiteralPath $backupPath)) {
            New-Item -ItemType Directory -Path (Split-Path -Parent $backupPath) -Force | Out-Null
            Copy-Item -LiteralPath $stale.FullName -Destination $backupPath
        }
        Remove-Item -LiteralPath $stale.FullName
        Write-Output "Removed $relativeStale"
    }
}

# Skills: .claude/skills/<name>/ (Claude Code definition) -> .agents/skills/<name>/ (Codex). The direction was reversed on 2026-10-07: the old
# .agents -> .claude copy would have overwritten real Claude skills with the broken '.Codex/tools/...' copies found in .agents/skills.
# Project-level 신규도입 copies are generated by sync-projects.ps1 from the same Claude source.
$mirroredSkills = [System.Collections.Generic.List[string]]::new()
$skillSourceRoot = Join-Path $root '.claude/skills'
foreach ($skillDir in Get-ChildItem -LiteralPath $skillSourceRoot -Directory | Where-Object { $_.Name -notlike '@*' }) {
    if (-not (Test-Path -LiteralPath (Join-Path $skillDir.FullName 'SKILL.md'))) { continue }
    $mirroredSkills.Add($skillDir.Name)
    foreach ($file in Get-ChildItem -LiteralPath $skillDir.FullName -File -Recurse | Where-Object { $_.FullName -notmatch '[\\/]@eaDir([\\/]|$)' }) {
        $inside = $file.FullName.Substring($skillDir.FullName.Length).TrimStart('\', '/').Replace('\', '/')
        $target = ".agents/skills/$($skillDir.Name)/$inside"
        if ($inside -eq 'SKILL.md') {
            Write-Or-Check $target (Convert-SkillTextForCodex (Get-Content -LiteralPath $file.FullName -Raw -Encoding UTF8) $skillDir.Name)
        } else {
            Copy-Or-Check $file.FullName $target
        }
    }
}

# A Codex skill with no Claude source is not deleted automatically (no recursive delete in this script); it is reported instead.
$agentSkillRoot = Join-Path $root '.agents/skills'
if (Test-Path -LiteralPath $agentSkillRoot) {
    foreach ($orphan in Get-ChildItem -LiteralPath $agentSkillRoot -Directory | Where-Object { $_.Name -notlike '@*' -and $mirroredSkills -notcontains $_.Name }) {
        $message = ".agents/skills/$($orphan.Name) (orphan: no .claude/skills source - remove it or add the Claude skill)"
        if ($Check) { $drift.Add($message) } else { Write-Warning $message }
    }
}

if ($Check) {
    if ($drift.Count -gt 0) {
        Write-Error ("Generated files are out of date:`n - " + ($drift -join "`n - "))
        exit 1
    }
    Write-Output 'Agent bridge outputs are up to date.'
}
