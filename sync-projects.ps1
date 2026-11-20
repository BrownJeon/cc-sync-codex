param([switch]$Check, [switch]$ModelsOnly, [switch]$ClaudeReviewOnly, [string]$PreviewDir, [switch]$LeaderPreviewOnly, [switch]$DemoPromptStockOnly, [string]$DemoPromptProject, [switch]$StockInvestLogOnly)

if ($PreviewDir -and (-not $Check -or -not $ClaudeReviewOnly)) { throw "-PreviewDir requires -Check -ClaudeReviewOnly" }
if ($LeaderPreviewOnly -and (-not $Check -or -not $ClaudeReviewOnly -or -not $PreviewDir)) { throw "-LeaderPreviewOnly requires -Check -ClaudeReviewOnly -PreviewDir" }

$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).ProviderPath
$backupRoot = Join-Path $PSScriptRoot ('backups/project-sync-' + (Get-Date -Format 'yyyy-MM-dd'))
$projects = @(
    'TheRoute', 'bjj-trainning', 'HOME-SERVER_CONFIG', 'TradingInvest',
    'StockInvest', 'home-m4-api', 'TheCareerMng', 'OdinueAnalysis',
    'TheThinker', 'OdinueDispatch', 'VoiceVault', 'TheMeal', 'TheKaiwa', 'TheAdmin',
    'TheSecondBrain'
)
$drift = [System.Collections.Generic.List[string]]::new()
# Roles that must not become Codex roles (agent-tool-bridge.md): TheKaiwa tutor.md is an app runtime persona.
# The codex role is not generated (user decision 2026-10-07): it would call Codex from inside Codex. judge IS generated from the same
# Claude definition (user decision 2026-10-07); Convert-JudgeSectionForCodex adds the one Codex-specific note to the Leader.
$globalRoleExclusions = @('codex')
$roleExclusions = @{ 'TheKaiwa' = @('tutor') }
# Projects whose AGENTS.md is generated in full from CLAUDE.md (2026-10-22). Every other project keeps its AGENTS.md (project-specific Codex
# policy is preserved) and only the common-principles section follows CLAUDE.md. StockInvest is opted in because its AGENTS.md had drifted
# into a stale copy of the coin project (TradingInvest) and held no Codex-only content worth preserving.
# TheAdmin joined 2026-11-20 (user decision): its own scripts/sync-agent-instructions.mjs was retired in favour of this generator.
$generatedGuideProjects = @('StockInvest', 'TheAdmin')

function Test-RoleExcluded([string]$Project, [string]$Name) {
    if ($globalRoleExclusions -contains $Name) { return $true }
    return ($roleExclusions.ContainsKey($Project) -and ($roleExclusions[$Project] -contains $Name))
}

function Get-ProjectRoot([string]$Project) {
    return Join-Path $root $Project
}

function ConvertTo-CanonicalJson($Value) {
    if ($null -eq $Value) { return 'null' }
    if ($Value -is [string]) { return (ConvertTo-Json -InputObject $Value -Compress) }
    if ($Value -is [System.Management.Automation.PSCustomObject]) {
        $parts = foreach ($property in ($Value.PSObject.Properties | Sort-Object Name)) {
            (ConvertTo-Json -InputObject $property.Name -Compress) + ':' + (ConvertTo-CanonicalJson $property.Value)
        }
        return '{' + ($parts -join ',') + '}'
    }
    if ($Value -is [System.Collections.IEnumerable]) {
        return '[' + ((@($Value) | ForEach-Object { ConvertTo-CanonicalJson $_ }) -join ',') + ']'
    }
    return (ConvertTo-Json -InputObject $Value -Compress)
}

function Write-Or-Check([string]$Project, [string]$RelativePath, [string]$Content) {
    $path = Join-Path (Get-ProjectRoot $Project) $RelativePath
    $content = $Content.Replace("`r`n", "`n")
    # Codex's hooks loader rejects a UTF-8 BOM. Get-Content silently strips it,
    # so detect it before either the text or semantic JSON equality fast path.
    # Never re-render a user-maintained hooks.json merely to remove the BOM.
    if ($RelativePath.Replace('\\', '/') -ceq '.codex/hooks.json' -and (Test-Path -LiteralPath $path)) {
        $raw = [System.IO.File]::ReadAllBytes($path)
        if ($raw.Length -ge 3 -and $raw[0] -eq 0xEF -and $raw[1] -eq 0xBB -and $raw[2] -eq 0xBF) {
            if ($Check) {
                $drift.Add("$Project/$RelativePath")
                return
            }
            # Use the narrowly scoped helper so existing events, formatting and
            # user changes are preserved byte-for-byte; unsupported platforms
            # or concurrent changes fail closed rather than re-rendering JSON.
            $python = $null
            foreach ($candidate in @('python3', 'python3.12', 'python3.11', 'python')) {
                $cmd = Get-Command $candidate -ErrorAction SilentlyContinue
                if (-not $cmd) { continue }
                $versionOk = & $cmd.Source -c 'import sys; print(int(sys.version_info >= (3,11)))'
                if ($LASTEXITCODE -eq 0 -and $versionOk -eq '1') { $python = $cmd; break }
            }
            if (-not $python) { throw 'Python 3.11 or newer required for safe hooks.json BOM removal; no replacement attempted' }
            $expected = (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant()
            & $python.Source (Join-Path $PSScriptRoot 'normalize-hooks-bom.py') --apply --project $Project --expected-sha256 $expected
            if ($LASTEXITCODE -ne 0) { throw "Safe hooks.json BOM removal failed for $Project" }
            # Any custom hooks or genuine generator differences were preserved.
            # They require a separate review; do not hide them behind BOM repair.
            try {
                $after = Get-Content -LiteralPath $path -Raw -Encoding UTF8
                if ((ConvertTo-CanonicalJson ($after | ConvertFrom-Json)) -cne (ConvertTo-CanonicalJson ($content | ConvertFrom-Json))) {
                    Write-Warning "$Project/$RelativePath differs from generated JSON; existing content preserved, review drift separately"
                }
            } catch { Write-Warning "$Project/$RelativePath semantic comparison failed; existing content preserved, review manually" }
            return
        }
    }
    if (Test-Path -LiteralPath $path) {
        $current = (Get-Content -LiteralPath $path -Raw -Encoding UTF8).Replace("`r`n", "`n")
    } else {
        $current = $null
    }
    # Existing hooks are user-maintained and may include project-specific
    # events. Never replace them merely because the generator differs, including
    # on the second sync after removing a BOM. New files are generated normally.
    if ($RelativePath.Replace('\\', '/') -ceq '.codex/hooks.json' -and $null -ne $current) {
        $sameHooks = $false
        try {
            $sameHooks = ((ConvertTo-CanonicalJson ($current | ConvertFrom-Json)) -ceq (ConvertTo-CanonicalJson ($content | ConvertFrom-Json)))
        } catch { }
        if ($sameHooks) { return }
        if ($Check) { $drift.Add("$Project/$RelativePath"); return }
        throw "$Project/$RelativePath differs from generated hooks; existing content preserved; review or use a selective merge"
    }
    # JSON is compared by value, ignoring key order: Windows PowerShell 5.1 and PowerShell 7 indent ConvertTo-Json differently and
    # enumerate plain hashtables in a different order, so a byte compare reports every hooks.json as drifted (and would rewrite
    # inactive projects such as TradingInvest for nothing).
    if ($null -ne $current -and $current -cne $content -and $path.EndsWith('.json', [System.StringComparison]::OrdinalIgnoreCase)) {
        try {
            if ((ConvertTo-CanonicalJson ($current | ConvertFrom-Json)) -ceq (ConvertTo-CanonicalJson ($content | ConvertFrom-Json))) { return }
        } catch { }
    }
    # An existing shell hook carrying a BOM (written by Windows PowerShell 5.1) is drift even when the text matches.
    $existingHasBom = $false
    if ($path.EndsWith('.sh', [System.StringComparison]::OrdinalIgnoreCase) -and (Test-Path -LiteralPath $path)) {
        $head = [System.IO.File]::ReadAllBytes($path)
        $existingHasBom = ($head.Length -ge 3 -and $head[0] -eq 0xEF -and $head[1] -eq 0xBB -and $head[2] -eq 0xBF)
    }
    if (($current -cne $content) -or $existingHasBom) {
        if ($Check) {
            $drift.Add("$Project/$RelativePath")
            if ($PreviewDir) {
                $previewPath = Join-Path $PreviewDir (Join-Path $Project $RelativePath)
                New-Item -ItemType Directory -Path (Split-Path -Parent $previewPath) -Force | Out-Null
                [System.IO.File]::WriteAllText($previewPath, $content, [System.Text.UTF8Encoding]::new($false))
            }
            return
        }
        $parent = Split-Path -Parent $path
        if (-not (Test-Path -LiteralPath $parent)) {
            New-Item -ItemType Directory -Path $parent -Force | Out-Null
        }
        if (Test-Path -LiteralPath $path) {
            $backupPath = Join-Path $backupRoot (Join-Path $Project $RelativePath)
            if (-not (Test-Path -LiteralPath $backupPath)) {
                $backupParent = Split-Path -Parent $backupPath
                New-Item -ItemType Directory -Path $backupParent -Force | Out-Null
                Copy-Item -LiteralPath $path -Destination $backupPath
            }
        }
        # BOM only for .ps1 (Windows PowerShell 5.1 needs it to read Korean literals). Everything else is written BOM-less on every
        # runtime: 5.1's 'Set-Content -Encoding UTF8' adds a BOM, which makes bash print "#!/usr/bin/env: No such file" on each hook call.
        $encoding = [System.Text.UTF8Encoding]::new($path.EndsWith('.ps1', [System.StringComparison]::OrdinalIgnoreCase))
        # StockInvest tracks both generated log hooks as executable. WriteAllText
        # preserves the mode on existing files but creates missing files without it.
        $newStockInvestLogHook = $null -eq $current -and $Project -ceq 'StockInvest' -and
            $RelativePath -cin @('.codex/hooks/agent-vault/log-gate.sh', '.codex/hooks/agent-vault/log-gate.ps1')
        [System.IO.File]::WriteAllText($path, $content, $encoding)
        if ($newStockInvestLogHook -and [System.IO.Path]::DirectorySeparatorChar -eq '/') {
            & chmod a+x -- $path
            if ($LASTEXITCODE -ne 0) { throw "Could not restore executable mode for $Project/$RelativePath" }
        }
        Write-Output "Updated $Project/$RelativePath"
    }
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
        throw 'Role frontmatter must define name and description.'
    }
    return @{
        Name = $nameMatch.Groups[1].Value.Trim('"', "'")
        Description = $descriptionMatch.Groups[1].Value.Trim('"', "'")
        Body = $Matches[2]
    }
}

# Shared workspace tooling exists only under .claude/ (tools, non-agent-vault hooks, settings) and has no .codex/ twin,
# so those paths stay real. Only mirrored locations are renamed: agents (.md -> .toml, except roles Codex does not get), agent-vault hooks,
# and skills (.claude/skills -> .agents/skills, mirrored by sync-agent-bridge.ps1 and, for 신규도입, below).
# A blanket '.claude' -> '.codex' (used until 2026-10-05) turned ~200 .claude/tools/... references into dangling paths.
function Convert-ClaudePathsForCodex([string]$Text, [string[]]$KeepAsClaude) {
    $Text = [regex]::Replace($Text, '\.claude/agents/([A-Za-z0-9_-]+)\.md', {
        param($m)
        if ($KeepAsClaude -contains $m.Groups[1].Value -or $m.Groups[1].Value.StartsWith('_template-')) { $m.Value } else { ".codex/agents/$($m.Groups[1].Value).toml" }
    })
    $Text = $Text.Replace('.claude/skills', '.agents/skills')
    return [regex]::Replace($Text, '\.claude(?!/(?:tools|settings)|/hooks/(?!agent-vault)|/agents/[A-Za-z0-9_-]+\.md)', '.codex')
}

# The Leader's judge·codex procedure is kept exactly as in Claude Code (user decision 2026-10-07). The only Codex-specific difference is that
# there is no codex role to call, so one note under the section heading tells the Leader to log an override and move on. Sections titled
# "judge 운용 (규칙 엔진 전용)" (company-code projects) have no codex step and are left untouched.
function Convert-JudgeSectionForCodex([string]$Body) {
    if ($globalRoleExclusions -notcontains 'codex') { return $Body }
    $note = @'
> **Codex 세션 주의 (cc-sync-codex 가 추가):** 아래 `codex_gate` 와 `codex` 호출 절차는 Claude 주도 세션 전용이다. Codex 주도 세션에서는 위의 Claude 외부검토 절차를 사용한다. Claude 전용 판정·스위치·한도와 Codex 전용 값을 서로 대체하지 않는다. judge 의 `developer_model`(sonnet/opus)은 Claude Code 모델 선택용이라 Codex 에서는 적용하지 않는다.
'@
    return [regex]::Replace($Body, '(?m)^(## judge·codex 운용[^\r\n]*\r?\n)', {
        param($m)
        $m.Groups[1].Value + "`n" + $note.TrimEnd() + "`n"
    }, 1)
}

# Full AGENTS.md for the projects in $generatedGuideProjects. Path rules are the ones used for roles (the codex role is not generated, so its
# references keep pointing at the real .claude/agents/codex.md). The project tree in CLAUDE.md describes the real .claude/ directory, which still
# exists, so that one line is protected from the rename. A note under the team heading tells a Codex session what does not carry over.
function Convert-GuideForCodex([string]$Text, [string[]]$KeepAsClaude) {
    $note = @'
> **Codex 세션 주의 (cc-sync-codex 가 추가):** 이 파일은 Claude Code 용 `CLAUDE.md` 에서 생성된다. Codex 주도 세션의 외부 검토는 Codex용 Leader와 `claude` 역할의 Claude 전용 판정·실행 절차를 따른다. `codex_gate` 와 `codex` 호출 절차는 Claude 주도 세션용이다. judge 의 `developer_model`(sonnet/opus)과 `CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS` 는 Claude Code 용 설정이라 Codex 에서는 적용하지 않는다. Codex 역할 정의는 `.codex/agents/*.toml` 이다.
'@
    $body = $Text.TrimStart([char]0xFEFF).Replace("`r`n", "`n")
    $body = [regex]::Replace($body, '(?m)^(├── )\.claude/', '$1@@CLAUDE_DIR@@/')
    $body = Convert-ClaudePathsForCodex $body $KeepAsClaude
    $body = $body.Replace('.codex/agents/*.md', '.codex/agents/*.toml')
    $body = $body.Replace('CLAUDE.md', 'AGENTS.md')
    $body = $body.Replace('@@CLAUDE_DIR@@', '.claude')
    $heading = '(?m)^## 에이전트 팀[ \t]*\n'
    if (-not [regex]::IsMatch($body, $heading)) { throw 'AGENTS.md generation: the "## 에이전트 팀" heading was not found in CLAUDE.md.' }
    $body = [regex]::Replace($body, $heading, { param($m) $m.Value + "`n" + $note.TrimEnd() + "`n" }, 1)
    return "<!-- Generated from CLAUDE.md by cc-sync-codex/sync-projects.py. Edit CLAUDE.md, then run the script. -->`n`n" + $body.TrimEnd() + "`n"
}

# Shared policy also generates the workspace-level Codex role templates.
. (Join-Path $PSScriptRoot 'codex-model-policy.ps1')

function Get-ClaudeReviewLeaderText {
    return @'
<!-- CODEX-CLAUDE-REVIEW:BEGIN -->
## Codex 주도 작업의 Claude 외부검토

Codex가 주도하는 작업에서는 기존 Claude 주도 작업의 `codex_gate`·`codex` 절차 대신 Claude 전용 판정과 `claude` 역할을 사용한다. C1 설계 직후·C2 Reviewer PASS 직후·C3 동일 결함 재발 시 Claude 전용 판정 도구와 실행 래퍼의 정본 사용법(`../.claude/tools/claude-review/README.md`)을 확인하고 그 결과와 실제 검토 여부·미검토 범위를 task 이력서에 기록한다. 호출 허용·준비 조건이 충족되고 판정 결과가 요구할 때만 `claude` 역할에 허용 범위를 위임한다. Claude의 지적은 Reviewer가 채택·기각하고 수정 시 Reviewer부터 재순환한다. 내부 검토는 Claude 외부검토가 아니다.

회사 코드 외부 전송 금지 대상(OdinueAnalysis·OdinueDispatch 및 회사 원본 경로)은 Claude에도 적용한다. 판정·격리·전송 허용 여부가 불명확하거나 준비가 안 됐으면 외부 전송을 하지 않고 생략 사유와 미검토 범위를 기록·보고한다. `codex_gate` 결과, Codex 스위치나 Codex 한도를 Claude의 허용·한도로 해석하지 않는다. 기존 프로젝트별 필수 승인·운영 금기를 유지한다.
<!-- CODEX-CLAUDE-REVIEW:END -->

'@
}

# Narrow regeneration preserves every unrelated part of the existing generated Leader.
function Update-ClaudeReviewLeader([string]$Existing) {
    if (-not $Existing.StartsWith('# Generated from')) { throw 'Refusing to modify a non-generated Leader role.' }
    $text = $Existing.Replace("`r`n", "`n")
    $review = (Get-ClaudeReviewLeaderText).TrimEnd() + "`n`n"
    $reviewPattern = '(?s)<!-- CODEX-CLAUDE-REVIEW:BEGIN -->.*?<!-- CODEX-CLAUDE-REVIEW:END -->\n*'
    $text = [regex]::Replace($text, $reviewPattern, '')
    $anchor = '<!-- CODEX-MODEL-ROUTING:END -->' + "`n`n"
    if (-not $text.Contains($anchor)) { throw 'Leader model routing marker missing; refusing targeted update.' }
    $text = $text.Replace($anchor, $anchor + $review)
    $note = @'
> **Codex 세션 주의 (cc-sync-codex 가 추가):** 아래 `codex_gate` 와 `codex` 호출 절차는 Claude 주도 세션 전용이다. Codex 주도 세션에서는 위의 Claude 외부검토 절차를 사용한다. Claude 전용 판정·스위치·한도와 Codex 전용 값을 서로 대체하지 않는다. judge 의 `developer_model`(sonnet/opus)은 Claude Code 모델 선택용이라 Codex 에서는 적용하지 않는다.
'@
    $oldPattern = '(?m)^> \*\*Codex 세션 주의[^\n]*codex_unavailable_in_codex[^\n]*$'
    return [regex]::Replace($text, $oldPattern, { param($m) $note.TrimEnd() })
}

function Convert-RoleForCodex($Role, [string[]]$KeepAsClaude) {
    $body = Convert-JudgeSectionForCodex $Role.Body
    if ($Role.Name -eq 'leader') { $body = (Get-ClaudeReviewLeaderText).TrimEnd() + "`n`n" + $body }
    $body = Convert-ClaudePathsForCodex $body $KeepAsClaude
    $body = $body.Replace('CLAUDE.md', 'AGENTS.md')
    $body = $body.Replace('/Volumes/homes/brownjeon/project', '<workspace-root>')
    $body = $body.Replace('Claude Artifacts/Canvas', 'Codex Artifacts/Canvas')
    $body = $body.Replace('Claude Code 세션에서 불렸을 때', 'Codex 세션에서 불렸을 때')
    $name = ConvertTo-Json -InputObject $Role.Name -Compress
    $descriptionText = (Convert-ClaudePathsForCodex $Role.Description $KeepAsClaude).Replace('CLAUDE.md', 'AGENTS.md')
    $description = ConvertTo-Json -InputObject $descriptionText -Compress
    $tomlBody = $body.Replace('\', '\\').Replace('"', '\"')
    $rendered = "# Generated from .claude/agents/$($Role.Name).md. Edit the Claude source, then run cc-sync-codex/sync-projects.py.`nname = $name`ndescription = $description`ndeveloper_instructions = `"`"`"$tomlBody`"`"`"`n"
    return Set-CodexRoleModel $rendered $Role.Name
}

function Get-DemoPromptProjectNames {
    $registryPath = Join-Path $root '.claude/tools/demo-gate/projects.json'
    if (-not (Test-Path -LiteralPath $registryPath -PathType Leaf)) { throw 'Demo project registry missing' }
    $registry = Get-Content -LiteralPath $registryPath -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($null -eq $registry.ui_projects -or $null -eq $registry.no_ui_projects) { throw 'Invalid demo project registry' }
    $names = @($registry.ui_projects.PSObject.Properties.Name)
    if ($names.Count -eq 0) { throw 'Demo UI project registry empty' }
    foreach ($name in $names) {
        if ($name -cnotmatch '^[A-Za-z0-9][A-Za-z0-9_-]*$' -or $name -cnotin $projects -or $name -cin @($registry.no_ui_projects) -or $name -ceq 'TradingInvest') {
            throw "Invalid or conflicting demo UI project: $name"
        }
    }
    return $names
}

function Get-DemoPromptHook([string]$Project) {
    # Existing two hooks keep their exact trusted command. Newly opted-in projects
    # no-op on unsupported systems; no-op never creates approval evidence.
    $command = '/Users/brownjeon/.nvm/versions/node/v25.6.1/bin/node -e ''const f=require("node:fs"),u=require("node:url"),p="/Volumes/homes/brownjeon/project/.claude/tools/demo-gate/hook.mjs";try{if(f.realpathSync(p)!==p)process.exit(1)}catch{process.exit(1)};process.argv[1]=p;process.argv[2]="codex-prompt";import(u.pathToFileURL(p))'''
    if ($Project -cnotin @('StockInvest', 'bjj-trainning')) {
        $body = 'if [ "$(/usr/bin/uname -s)" != Darwin ]; then exit 0; fi; exec ' + $command
        $singleQuoteEscape = [string]::Concat("'", '"', "'", '"', "'")
        $command = "/bin/sh -c '" + $body.Replace("'", $singleQuoteEscape) + "'"
        return @{ hooks = @(@{ type = 'command'; command = $command; commandWindows = 'cmd.exe /D /C exit 0'; timeout = 10 }) }
    }
    return @{ hooks = @(@{ type = 'command'; command = $command; timeout = 10 }) }
}

# Preserve every existing prompt handler. Reject conflicting/duplicate own definitions.
function Merge-DemoPromptEntries($Entries, [string]$Project) {
    $new = Get-DemoPromptHook $Project
    $expected = $new.hooks[0]
    $count = 0
    $result = [System.Collections.Generic.List[object]]::new()
    foreach ($entry in $Entries) {
        if ($null -eq $entry -or $null -eq $entry.hooks) { throw 'Invalid UserPromptSubmit entry; refusing overwrite' }
        foreach ($handler in @($entry.hooks)) {
            if ($handler.command -eq $expected.command) {
                $count++
                if ($handler.type -ne $expected.type -or $handler.timeout -ne $expected.timeout) { throw 'Existing demo hook type/timeout differs; refusing overwrite' }
                $entryKeys = @($entry.PSObject.Properties.Name)
                $handlerKeys = @($handler.PSObject.Properties.Name)
                if (($entryKeys | Where-Object { $_ -notin @('hooks') }).Count -gt 0 -or @($entry.hooks).Count -ne 1) { throw 'Existing demo hook group differs; refusing overwrite' }
                $expectedKeys = @($expected.Keys)
                if (($handlerKeys | Where-Object { $_ -notin $expectedKeys }).Count -gt 0 -or $handlerKeys.Count -ne $expectedKeys.Count) { throw 'Existing demo hook handler differs; refusing overwrite' }
                if ($expected.ContainsKey('commandWindows') -and $handler.commandWindows -cne $expected.commandWindows) { throw 'Existing demo hook Windows handler differs; refusing overwrite' }
            } elseif ($handler.command -like '*codex-prompt*') { throw 'A different codex-prompt hook exists; refusing overwrite' }
        }
        $result.Add($entry)
    }
    if ($count -gt 1) { throw 'Duplicate demo prompt hook; refusing overwrite' }
    if ($count -eq 0) { $result.Add($new) }
    return $result.ToArray()
}

function Merge-RequiredLifecycle($Entries, $Required, [string]$ScriptName) {
    # Preserve existing handlers, but ensure the exact canonical lifecycle handler exists once.
    $expected = ($Required | ConvertTo-Json -Depth 32) | ConvertFrom-Json
    $expectedCanonical = ConvertTo-CanonicalJson $expected
    $result = [System.Collections.Generic.List[object]]::new()
    $count = 0
    foreach ($entry in $Entries) {
        if ($null -eq $entry -or $null -eq $entry.hooks -or $entry.hooks -isnot [System.Array]) { throw 'Invalid existing lifecycle hook group' }
        $same = (ConvertTo-CanonicalJson $entry) -ceq $expectedCanonical
        if ($same) { $count++ }
        foreach ($handler in @($entry.hooks)) {
            if ($null -eq $handler) { throw 'Invalid existing lifecycle handler' }
            $unixMarker = ".codex/hooks/agent-vault/$ScriptName.sh"
            $windowsMarker = ".codex/hooks/agent-vault/$ScriptName.ps1"
            if (-not $same -and (([string]$handler.command).Contains($unixMarker) -or ([string]$handler.commandWindows).Contains($windowsMarker))) {
                throw "Conflicting required lifecycle handler: $ScriptName"
            }
        }
        $result.Add($entry)
    }
    if ($count -gt 1) { throw "Duplicate required lifecycle handler: $ScriptName" }
    if ($count -eq 0) { $result.Add($expected) }
    return $result.ToArray()
}

function Get-HooksJson([string]$Project) {
    $events = [ordered]@{}
    $eventMap = [ordered]@{
        'SessionStart' = 'context-inject'
        'SubagentStart' = 'context-inject'
        'SubagentStop' = 'log-gate'
        'TaskCompleted' = 'log-gate'
    }
    foreach ($event in $eventMap.Keys) {
        $codexEvent = if ($event -eq 'TaskCompleted') { 'Stop' } else { $event }
        if (-not $events.Contains($codexEvent)) {
            $scriptName = $eventMap[$event]
            $unixCommand = "bash -lc 'd=`"`$PWD`"; while [ `"`$d`" != / ] && [ ! -f `"`$d/.codex/hooks/agent-vault/$scriptName.sh`" ]; do d=`$(dirname `"`$d`"`); done; [ -f `"`$d/.codex/hooks/agent-vault/$scriptName.sh`" ] && exec bash `"`$d/.codex/hooks/agent-vault/$scriptName.sh`" || exit 0'"
            $windowsPath = ".codex/hooks/agent-vault/$scriptName.ps1"
            $windowsCommand = "powershell.exe -NoProfile -ExecutionPolicy Bypass -Command `"`$d = Get-Item (Get-Location).Path; while (`$d -and -not (Test-Path (Join-Path `$d.FullName '$windowsPath'))) { `$d = `$d.Parent }; if (`$d) { & (Join-Path `$d.FullName '$windowsPath') }`""
            $events[$codexEvent] = @(@{
                matcher = ''
                hooks = @(@{
                    type = 'command'
                    command = $unixCommand
                    commandWindows = $windowsCommand
                    timeout = 15
                })
            })
        }
    }
    $priorPath = Join-Path (Get-ProjectRoot $Project) '.codex/hooks.json'
    $prior = $null
    if (Test-Path -LiteralPath $priorPath) {
        $prior = Get-Content -LiteralPath $priorPath -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($null -eq $prior -or $null -eq $prior.hooks -or $prior.hooks -isnot [System.Management.Automation.PSCustomObject]) { throw 'hooks object missing or invalid; refusing overwrite' }
    }
    if ($Project -in @('StockInvest', 'bjj-trainning')) {
        $priorEntries = @()
        if ($prior) {
            $prop = $prior.hooks.PSObject.Properties['UserPromptSubmit']
            if ($prop) { if ($null -eq $prop.Value) { throw 'UserPromptSubmit is null; refusing overwrite' }; $priorEntries = @($prop.Value) }
        }
        $events['UserPromptSubmit'] = @(Merge-DemoPromptEntries $priorEntries $Project)
    }
    if (-not $prior) { return @{ description = "Agent Vault lifecycle hooks for $Project."; hooks = $events } | ConvertTo-Json -Depth 32 }
    foreach ($name in $events.Keys) {
        $present = $prior.hooks.PSObject.Properties[$name]
        if ($present -and $present.Name -cne $name) { throw "Ambiguous event casing: $name" }
        if (-not $present) { $prior.hooks | Add-Member -MemberType NoteProperty -Name $name -Value $events[$name] }
        elseif ($name -ceq 'UserPromptSubmit' -and $Project -in @('StockInvest', 'bjj-trainning')) { $present.Value = $events[$name] }
        elseif ($name -cne 'UserPromptSubmit') {
            if ($present.Value -isnot [System.Array]) { throw "Invalid lifecycle event: $name" }
            $scriptName = if ($name -in @('Stop', 'SubagentStop')) { 'log-gate' } else { 'context-inject' }
            $present.Value = @(Merge-RequiredLifecycle -Entries @($present.Value) -Required $events[$name][0] -ScriptName $scriptName)
        }
    }
    return $prior | ConvertTo-Json -Depth 32
}

function Assert-FullSyncHooksSafe {
    # Fail before any file write if an existing property or handler would be lost.
    foreach ($project in $projects) {
        $path = Join-Path (Get-ProjectRoot $project) '.codex/hooks.json'
        if (-not (Test-Path -LiteralPath $path)) { continue }
        if ((Assert-DemoPromptSafeTarget $project) -cne $path) { throw "Full sync refuses unsafe hooks: $project" }
        $item = Get-Item -LiteralPath $path -Force
        if ($item.LinkType) { throw "Full sync refuses linked hooks: $project" }
        try {
            $existing = Get-Content -LiteralPath $path -Raw -Encoding UTF8 | ConvertFrom-Json
            $rendered = Get-HooksJson $project | ConvertFrom-Json
            foreach ($property in $existing.PSObject.Properties) {
                $next = $rendered.PSObject.Properties[$property.Name]
                if (-not $next -or $next.Name -cne $property.Name) { throw "Top-level field lost: $($property.Name)" }
                if ($property.Name -cne 'hooks' -and (ConvertTo-CanonicalJson $property.Value) -cne (ConvertTo-CanonicalJson $next.Value)) { throw "Top-level field changed: $($property.Name)" }
            }
            foreach ($event in $existing.hooks.PSObject.Properties) {
                $nextEvent = $rendered.hooks.PSObject.Properties[$event.Name]
                if (-not $nextEvent -or $nextEvent.Name -cne $event.Name) { throw "Event lost: $($event.Name)" }
                $oldEntries = @($event.Value); $newEntries = @($nextEvent.Value)
                if ($newEntries.Count -lt $oldEntries.Count) { throw "Handlers lost: $($event.Name)" }
                for ($i = 0; $i -lt $oldEntries.Count; $i++) {
                    if ((ConvertTo-CanonicalJson $oldEntries[$i]) -cne (ConvertTo-CanonicalJson $newEntries[$i])) { throw "Handler changed: $($event.Name)" }
                }
            }
        } catch { throw "Full sync cannot safely preserve hooks for $project : $($_.Exception.Message)" }
    }
}

function Get-CodexContextHookScript {
    $source = Get-Content -LiteralPath (Join-Path $root '.claude/hooks/agent-vault/context-inject.sh') -Raw -Encoding UTF8
    $source = $source.Replace('Agent Vault: SessionStart/SubagentStart', 'Agent Vault: Codex SessionStart/SubagentStart')
    $source = $source.Replace('project_dir="${CLAUDE_PROJECT_DIR:-$PWD}"', 'project_dir="${CODEX_PROJECT_DIR:-$(git rev-parse --show-toplevel 2>/dev/null || pwd)}"')
    return $source
}

function Get-CodexLogHookScript([string]$Project) {
    if ($Project -ceq 'StockInvest') {
        return Get-Content -LiteralPath (Join-Path $PSScriptRoot 'templates/stockinvest-log-gate.sh') -Raw -Encoding UTF8
    }
    $source = Get-Content -LiteralPath (Join-Path $root '.claude/hooks/agent-vault/log-gate.sh') -Raw -Encoding UTF8
    $source = $source.Replace('Agent Vault: SubagentStop/TaskCompleted', 'Agent Vault: Codex SubagentStop/Stop')
    $source = $source.Replace('project_dir="${CLAUDE_PROJECT_DIR:-$PWD}"', 'project_dir="${CODEX_PROJECT_DIR:-$(git rev-parse --show-toplevel 2>/dev/null || pwd)}"')
    return $source
}

function Get-PowerShellHook([string]$Kind, [string]$ProjectName) {
    if ($Kind -ceq 'log-gate' -and $ProjectName -ceq 'StockInvest') {
        return Get-Content -LiteralPath (Join-Path $PSScriptRoot 'templates/stockinvest-log-gate.ps1') -Raw -Encoding UTF8
    }
    if ($Kind -eq 'context-inject') {
        return @'
$ErrorActionPreference = 'Stop'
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
@{ hookSpecificOutput = @{ hookEventName = $event; additionalContext = $ctx } } | ConvertTo-Json -Depth 8 -Compress
'@
    }
    return @'
$ErrorActionPreference = 'Stop'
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
exit 0
'@
}

# Atomic selective update helper. Caller holds the cooperating lock.
function Write-StockPromptAtomic([string]$Path, [byte[]]$Expected, [string]$Content) {
    $tmp = Join-Path (Split-Path -Parent $Path) ('.hooks-demo-' + [Guid]::NewGuid().ToString('N') + '.tmp')
    try {
        $item = Get-Item -LiteralPath $Path -Force
        if ($item.LinkType) { throw 'hooks.json is a link; refusing replacement' }
        $mode = [System.IO.File]::GetUnixFileMode($Path)
        $bytes = [System.Text.UTF8Encoding]::new($false).GetBytes($Content)
        $out = [System.IO.File]::Open($tmp, [System.IO.FileMode]::CreateNew, [System.IO.FileAccess]::Write, [System.IO.FileShare]::None)
        try { $out.Write($bytes, 0, $bytes.Length); $out.Flush($true) } finally { $out.Dispose() }
        [System.IO.File]::SetUnixFileMode($tmp, $mode)
        $expectedHash = [Convert]::ToHexString([System.Security.Cryptography.SHA256]::HashData($Expected))
        $currentHash = [Convert]::ToHexString([System.Security.Cryptography.SHA256]::HashData([System.IO.File]::ReadAllBytes($Path)))
        if ($currentHash -cne $expectedHash) { throw 'hooks.json changed concurrently; refusing overwrite' }
        # Same-directory replacement is atomic for readers; an uncooperative writer can still race after this check.
        [System.IO.File]::Move($tmp, $Path, $true)
    } finally { if (Test-Path -LiteralPath $tmp) { Remove-Item -LiteralPath $tmp -Force } }
}

function Assert-DemoPromptSafeTarget([string]$Project) {
    # No shell interpolation. Refuse unsupported systems rather than trusting a lexical path.
    $realpathCmd = @('/usr/bin/realpath', '/bin/realpath') | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } | Select-Object -First 1
    if (-not $realpathCmd) { throw 'realpath unavailable; refusing to update hooks' }
    $canonicalRoot = & $realpathCmd -- $root
    if ($LASTEXITCODE -ne 0 -or -not $canonicalRoot) { throw 'Cannot resolve workspace root' }
    $parts = @($Project, '.codex', 'hooks.json')
    $current = $root
    $expected = $canonicalRoot
    for ($i = 0; $i -lt $parts.Count; $i++) {
        $current = Join-Path $current $parts[$i]
        $expected = Join-Path $expected $parts[$i]
        if (-not (Test-Path -LiteralPath $current)) { throw "Missing demo hook path component: $current" }
        $item = Get-Item -LiteralPath $current -Force
        if ($item.LinkType) { throw "Symlink in demo hook path: $current" }
        if (($i -lt 2 -and -not $item.PSIsContainer) -or ($i -eq 2 -and $item.PSIsContainer)) { throw "Unexpected demo hook path type: $current" }
        $actual = & $realpathCmd -- $current
        if ($LASTEXITCODE -ne 0 -or -not [string]::Equals($actual, $expected, [StringComparison]::Ordinal)) { throw "Demo hook path escapes expected workspace project: $current" }
    }
    return $current
}

if ($StockInvestLogOnly) {
    if ($ModelsOnly -or $ClaudeReviewOnly -or $PreviewDir -or $LeaderPreviewOnly -or $DemoPromptStockOnly -or $DemoPromptProject) { throw 'StockInvest log hook selection cannot be combined with other selective modes' }
    Write-Or-Check 'StockInvest' '.codex/hooks/agent-vault/log-gate.sh' (Get-CodexLogHookScript 'StockInvest')
    Write-Or-Check 'StockInvest' '.codex/hooks/agent-vault/log-gate.ps1' (Get-PowerShellHook 'log-gate' 'StockInvest')
    if ($drift.Count -gt 0) { $drift | Write-Output; exit 1 }
    exit 0
}

# Narrow opt-in: select exactly one reviewed target and preserve every other setting/project.
# Keep the original StockInvest switch compatible. Only registered UI projects qualify.
if ($DemoPromptStockOnly -or $DemoPromptProject) {
    if (($DemoPromptStockOnly -and $DemoPromptProject) -or $ModelsOnly -or $ClaudeReviewOnly -or $PreviewDir -or $LeaderPreviewOnly) { throw 'Demo prompt selection cannot be combined with other selective modes' }
    $demoPromptTarget = if ($DemoPromptStockOnly) { 'StockInvest' } else { $DemoPromptProject }
    if ($demoPromptTarget -cnotin @(Get-DemoPromptProjectNames)) { throw "Not a registered UI project: $demoPromptTarget" }
    $path = Assert-DemoPromptSafeTarget $demoPromptTarget
    $lockPath = "$path.demo-gate.lock"
    $lock = $null
    try {
        try { $lock = [System.IO.File]::Open($lockPath, [System.IO.FileMode]::CreateNew, [System.IO.FileAccess]::Write, [System.IO.FileShare]::None) }
        catch { throw 'Demo prompt hook lock busy; refusing overwrite' }
        if ((Assert-DemoPromptSafeTarget $demoPromptTarget) -cne $path) { throw 'Demo hook target changed' }
        $expected = [System.IO.File]::ReadAllBytes($path)
        $original = [System.Text.Encoding]::UTF8.GetString($expected).TrimStart([char]0xFEFF)
        $configuration = $original | ConvertFrom-Json
        if ($null -eq $configuration.hooks) { throw 'hooks object missing' }
        $originalCanonical = ConvertTo-CanonicalJson $configuration
        $existingProperty = $configuration.hooks.PSObject.Properties['UserPromptSubmit']
        $existing = @()
        if ($existingProperty) { if ($null -eq $existingProperty.Value) { throw 'UserPromptSubmit is null; refusing overwrite' }; $existing = @($existingProperty.Value) }
        $merged = @(Merge-DemoPromptEntries $existing $demoPromptTarget)
        if ($existingProperty) { $existingProperty.Value = $merged }
        else { $configuration.hooks | Add-Member -MemberType NoteProperty -Name 'UserPromptSubmit' -Value $merged }
        # Round-trip mixed hashtable/PSCustomObject to canonical JSON values before comparison.
        $newJson = $configuration | ConvertTo-Json -Depth 32
        if ((ConvertTo-CanonicalJson ($newJson | ConvertFrom-Json)) -ceq $originalCanonical) { Write-Output "$demoPromptTarget demo prompt hook already configured"; exit 0 }
        if ($Check) { Write-Output "$demoPromptTarget/.codex/hooks.json"; exit 1 }
        if ((Assert-DemoPromptSafeTarget $demoPromptTarget) -cne $path) { throw 'Demo hook target changed' }
        Write-StockPromptAtomic $path $expected $newJson
        Write-Output "Updated $demoPromptTarget/.codex/hooks.json"
    } finally {
        if ($null -ne $lock) { $lock.Dispose(); Remove-Item -LiteralPath $lockPath -Force -ErrorAction SilentlyContinue }
    }
    exit 0
}

# Apply only the requested model policy to existing generated role files. This mode
# deliberately preserves pre-existing role drift and does not sync hooks or guides.
if ($ModelsOnly) {
    foreach ($project in $projects) {
        $dir = Join-Path (Get-ProjectRoot $project) '.codex/agents'
        if (-not (Test-Path -LiteralPath $dir)) { continue }
        foreach ($roleFile in Get-ChildItem -LiteralPath $dir -Filter '*.toml' -File) {
            $name = $roleFile.BaseName
            if (-not ($codexModels.ContainsKey($name) -or $name -eq 'designer' -or $name -eq 'developer')) { continue }
            $original = Get-Content -LiteralPath $roleFile.FullName -Raw -Encoding UTF8
            # TheKaiwa tutor is a pre-existing, non-generated Codex role; user explicitly selected its model.
            if (-not $original.StartsWith('# Generated from') -and -not ($project -eq 'TheKaiwa' -and $name -eq 'tutor')) { throw "Refusing to update non-generated role: $($roleFile.FullName)" }
            Write-Or-Check $project ('.codex/agents/' + $roleFile.Name) (Set-CodexRoleModel $original $name)
        }
    }
    if ($Check -and $drift.Count -gt 0) { Write-Output ($drift -join "`n"); exit 1 }
    exit 0
}

# A narrow run updates only existing project Leader roles and Claude review roles.
# It never touches guidance, hooks, skills, other roles, or removes files.
if ($ClaudeReviewOnly) {
    foreach ($project in $projects) {
        $roles = Join-Path (Get-ProjectRoot $project) '.claude/agents'
        if (-not (Test-Path -LiteralPath (Join-Path $roles 'leader.md'))) { continue }
        $keepAsClaude = @(Get-ChildItem -LiteralPath $roles -Filter '*.md' -File | Where-Object { Test-RoleExcluded $project $_.BaseName } | ForEach-Object { $_.BaseName })
        $names = if ($LeaderPreviewOnly) { @('leader') } else { @('leader', 'claude') }
        foreach ($name in $names) {
            $source = Join-Path $roles ($name + '.md')
            if (-not (Test-Path -LiteralPath $source)) { throw "Missing Claude review source: $project/$name" }
            $role = Read-Frontmatter (Get-Content -LiteralPath $source -Raw -Encoding UTF8)
            if ($role.Name -ne $name) { throw "Unexpected role name: $project/$name" }
            $target = '.codex/agents/' + $name + '.toml'
            if ($name -eq 'leader') {
                $existing = Join-Path (Get-ProjectRoot $project) $target
                if (-not (Test-Path -LiteralPath $existing)) { throw "Existing Leader role missing: $project" }
                $output = Update-ClaudeReviewLeader (Get-Content -LiteralPath $existing -Raw -Encoding UTF8)
            } else { $output = Convert-RoleForCodex $role $keepAsClaude }
            Write-Or-Check $project $target $output
        }
        if ($project -eq 'StockInvest') {
            $guidePath = Join-Path (Get-ProjectRoot $project) 'AGENTS.md'
            $guide = (Get-Content -LiteralPath $guidePath -Raw -Encoding UTF8).Replace("`r`n", "`n")
            $guideNote = @'
> **Codex 세션 주의 (cc-sync-codex 가 추가):** 이 파일은 Claude Code 용 `CLAUDE.md` 에서 생성된다. Codex 주도 세션의 외부 검토는 Codex용 Leader와 `claude` 역할의 Claude 전용 판정·실행 절차를 따른다. `codex_gate` 와 `codex` 호출 절차는 Claude 주도 세션용이다. judge 의 `developer_model`(sonnet/opus)과 `CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS` 는 Claude Code 용 설정이라 Codex 에서는 적용하지 않는다. Codex 역할 정의는 `.codex/agents/*.toml` 이다.
'@
            $guidePattern = '(?m)^> \*\*Codex 세션 주의[^\n]*(?:codex_unavailable_in_codex|Codex 주도 세션의 외부 검토)[^\n]*$'
            if (-not [regex]::IsMatch($guide, $guidePattern)) { throw 'StockInvest Codex guidance marker missing.' }
            $guide = [regex]::Replace($guide, $guidePattern, { param($m) $guideNote.TrimEnd() })
            Write-Or-Check $project 'AGENTS.md' $guide
        }
    }
    if ($Check -and $drift.Count -gt 0) { Write-Output ($drift -join "`n"); exit 1 }
    if ($Check) { Write-Output 'Claude review roles are up to date.' }
    exit 0
}

if (-not $Check) { Assert-FullSyncHooksSafe }

foreach ($project in $projects) {
    $projectRoot = Get-ProjectRoot $project
    if (-not (Test-Path -LiteralPath $projectRoot)) { throw "Project directory missing: $project" }

    $claudeGuide = Join-Path $projectRoot 'CLAUDE.md'
    $agentsGuide = Join-Path $projectRoot 'AGENTS.md'
    $isGeneratedGuide = $generatedGuideProjects -contains $project

    # Opted-in projects: AGENTS.md is regenerated from CLAUDE.md in full, so the two branches below must skip them (a second write to the
    # same path with different content would make -Check report drift forever).
    if ($isGeneratedGuide) {
        if (-not (Test-Path -LiteralPath $claudeGuide)) { throw "CLAUDE.md is missing for generated-guide project: $project" }
        $guideRoles = Join-Path $projectRoot '.claude/agents'
        $guideKeepAsClaude = @()
        if (Test-Path -LiteralPath $guideRoles) {
            $guideKeepAsClaude = @(Get-ChildItem -LiteralPath $guideRoles -Filter '*.md' -File | Where-Object { Test-RoleExcluded $project $_.BaseName } | ForEach-Object { $_.BaseName })
        }
        Write-Or-Check $project 'AGENTS.md' (Convert-GuideForCodex (Get-Content -LiteralPath $claudeGuide -Raw -Encoding UTF8) $guideKeepAsClaude)
    }

    if (-not $isGeneratedGuide -and (Test-Path $claudeGuide) -and -not (Test-Path $agentsGuide)) {
        $body = Get-Content -LiteralPath $claudeGuide -Raw -Encoding UTF8
        $body = $body.Replace('CLAUDE.md', 'AGENTS.md')
        $body = $body.Replace('.claude/agents/', '.codex/agents/')
        $body = "<!-- Generated from CLAUDE.md by cc-sync-codex/sync-projects.py. Preserve project facts in the source. -->`n`n" + $body
        Write-Or-Check $project 'AGENTS.md' $body
    }

    # An existing AGENTS.md keeps its project-specific Codex policy; only the common AI principles section (user decision 2026-10-05)
    # follows the project's CLAUDE.md, so Codex sessions get the same conversation rules.
    if (-not $isGeneratedGuide -and (Test-Path -LiteralPath $claudeGuide) -and (Test-Path -LiteralPath $agentsGuide)) {
        $sectionPattern = '(?ms)^## AI 대화·작업 공통 원칙[^\n]*\n.*?(?=^## |\z)'
        $claudeText = (Get-Content -LiteralPath $claudeGuide -Raw -Encoding UTF8).TrimStart([char]0xFEFF)
        $sectionMatch = [regex]::Match($claudeText, $sectionPattern)
        if ($sectionMatch.Success) {
            $section = $sectionMatch.Value.TrimEnd().Replace('CLAUDE.md', 'AGENTS.md') + "`n`n"
            $agentsText = (Get-Content -LiteralPath $agentsGuide -Raw -Encoding UTF8).TrimStart([char]0xFEFF).Replace("`r`n", "`n")
            if ([regex]::IsMatch($agentsText, $sectionPattern)) {
                $agentsText = [regex]::Replace($agentsText, $sectionPattern, $section.Replace('$', '$$'))
            } else {
                $agentsText = $agentsText.TrimEnd() + "`n`n" + $section
            }
            Write-Or-Check $project 'AGENTS.md' ($agentsText.TrimEnd() + "`n")
        }
    }

    $claudeRoles = Join-Path $projectRoot '.claude/agents'
    $generatedRoles = [System.Collections.Generic.List[string]]::new()
    if (Test-Path $claudeRoles) {
        # Source-file names of roles Codex does not get; references to them keep pointing at the real .claude/agents/<name>.md.
        $keepAsClaude = @(Get-ChildItem -LiteralPath $claudeRoles -Filter '*.md' -File | Where-Object { Test-RoleExcluded $project $_.BaseName } | ForEach-Object { $_.BaseName })
        foreach ($sourceFile in Get-ChildItem -LiteralPath $claudeRoles -Filter '*.md' -File) {
            if ($sourceFile.BaseName.StartsWith('_template-')) { continue }
            if (Test-RoleExcluded $project $sourceFile.BaseName) { continue }
            $role = Read-Frontmatter (Get-Content -LiteralPath $sourceFile.FullName -Raw -Encoding UTF8)
            $codexRole = Convert-RoleForCodex $role $keepAsClaude
            Write-Or-Check $project ('.codex/agents/' + $sourceFile.BaseName + '.toml') $codexRole
            $generatedRoles.Add($sourceFile.BaseName)
        }
    }

    # Prune generated Codex roles that no longer have a source or are now excluded (files without the generator header are left alone).
    $codexRoles = Join-Path $projectRoot '.codex/agents'
    if (Test-Path -LiteralPath $codexRoles) {
        foreach ($existing in Get-ChildItem -LiteralPath $codexRoles -Filter '*.toml' -File) {
            if ($existing.BaseName.StartsWith('_template-') -or ($generatedRoles -contains $existing.BaseName)) { continue }
            if (-not ((Get-Content -LiteralPath $existing.FullName -TotalCount 1 -Encoding UTF8) -like '# Generated from*')) { continue }
            $relative = '.codex/agents/' + $existing.Name
            if ($Check) { $drift.Add("$project/$relative (stale: no longer generated)"); continue }
            $backupPath = Join-Path $backupRoot (Join-Path $project $relative)
            if (-not (Test-Path -LiteralPath $backupPath)) {
                New-Item -ItemType Directory -Path (Split-Path -Parent $backupPath) -Force | Out-Null
                Copy-Item -LiteralPath $existing.FullName -Destination $backupPath
            }
            Remove-Item -LiteralPath $existing.FullName
            Write-Output "Removed $project/$relative"
        }
    }

    # The Claude Code definition is the source (user decision 2026-10-07); the Codex copy only swaps the product name in the description.
    $skillSource = Join-Path $root '.claude/skills/신규도입/SKILL.md'
    if (Test-Path $skillSource) {
        $skillClaude = (Get-Content -LiteralPath $skillSource -Raw -Encoding UTF8).TrimStart([char]0xFEFF)
        $skillClaude = $skillClaude.Replace('adoption/_process/', '../adoption/_process/').Replace('adoption/README.md', '../adoption/README.md')
        $skillClaude = $skillClaude.Replace('워크스페이스 루트의 `../adoption/', '프로젝트 루트 상위의 `../adoption/')
        $skillCodex = [regex]::Replace($skillClaude, '(?m)^description: (.*)$', { param($m) $m.Groups[0].Value.Replace('Claude Code', 'Codex') }, 1)
        $skillCodex = [regex]::Replace($skillCodex, '(?m)^---\r?\n(.*?)\r?\n---', { param($m) "---`n$($m.Groups[1].Value)`n---`n<!-- Generated for this project from workspace .claude/skills/신규도입. -->" }, 1)
        $skillClaude = [regex]::Replace($skillClaude, '(?m)^---\r?\n(.*?)\r?\n---', { param($m) "---`n$($m.Groups[1].Value)`n---`n<!-- Generated for this project from workspace .claude/skills/신규도입. -->" }, 1)
        Write-Or-Check $project '.agents/skills/신규도입/SKILL.md' $skillCodex
        Write-Or-Check $project '.claude/skills/신규도입/SKILL.md' $skillClaude
    }

    $contextBash = Get-CodexContextHookScript
    $logBash = Get-CodexLogHookScript $project
    $contextPs = Get-PowerShellHook 'context-inject'
    $logPs = Get-PowerShellHook 'log-gate' $project
    Write-Or-Check $project '.codex/hooks/agent-vault/context-inject.sh' $contextBash
    Write-Or-Check $project '.codex/hooks/agent-vault/log-gate.sh' $logBash
    # Both bash hooks source hook-dedupe.sh next to themselves (ISS-0007, 2026-10-19); without this copy they exit under `set -e`
    # (2026-10-20: the first regeneration after that change left every Codex hook sourcing a missing file).
    Write-Or-Check $project '.codex/hooks/agent-vault/hook-dedupe.sh' (Get-Content -LiteralPath (Join-Path $root '.claude/hooks/agent-vault/hook-dedupe.sh') -Raw -Encoding UTF8)
    Write-Or-Check $project '.codex/hooks/agent-vault/context-inject.ps1' $contextPs
    Write-Or-Check $project '.codex/hooks/agent-vault/log-gate.ps1' $logPs
    Write-Or-Check $project '.codex/hooks.json' (Get-HooksJson $project)
}

if ($Check) {
    if ($drift.Count -gt 0) {
        Write-Error ("Project bridge outputs are out of date:`n - " + ($drift -join "`n - "))
        exit 1
    }
    Write-Output "Project bridge outputs are up to date for $($projects.Count) projects."
}


