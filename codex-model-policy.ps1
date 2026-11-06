# User-selected Codex models. Dynamic roles intentionally have no model key: a fixed
# custom-agent model overrides the parent's explicit model choice at spawn time.
$codexModels = @{
    leader = 'gpt-6.1-sol'; analyst = 'gpt-6-astra'; reviewer = 'gpt-6.1-terra'
    qa = 'gpt-6.1-terra'; deployer = 'gpt-6-luna'; judge = 'gpt-6-luna'
    'prompt-engineer' = 'gpt-6.1-terra'; tester = 'gpt-6.1-terra'
    'gym-master' = 'gpt-6.1-sol'; tutor = 'gpt-6.1-sol'
}
function Set-CodexRoleModel([string]$Content, [string]$Name) {
    if (-not ($codexModels.ContainsKey($Name) -or $Name -eq 'designer' -or $Name -eq 'developer')) { return $Content }
    $text = $Content.Replace("`r`n", "`n")
    # Only remove a top-level model, never a string within developer_instructions.
    $idx = $text.IndexOf('developer_instructions = """')
    if ($idx -lt 0) { throw "Missing developer_instructions in role $Name" }
    $head = $text.Substring(0, $idx)
    $tail = $text.Substring($idx)
    $head = [regex]::Replace($head, '(?m)^model\s*=\s*[^\n]*\n', '')
    if ($codexModels.ContainsKey($Name)) { $head += 'model = "' + $codexModels[$Name] + '"' + "`n" }
    if ($Name -eq 'leader') {
        $begin = '<!-- CODEX-MODEL-ROUTING:BEGIN -->'
        $end = '<!-- CODEX-MODEL-ROUTING:END -->'
        $pattern = '(?s)<!-- CODEX-MODEL-ROUTING:BEGIN -->.*?<!-- CODEX-MODEL-ROUTING:END -->\n*'
        $tail = [regex]::Replace($tail, $pattern, '')
        $policy = @'
<!-- CODEX-MODEL-ROUTING:BEGIN -->
Codex 모델 배정: designer·developer 호출 전 judge intake 결과 JSON을 워크스페이스 .claude/tools/jev-judge/codex-model-router.mjs의 stdin으로 전달하고 반환된 model을 호출 시 명시한다. 판정기는 프로젝트별 임계값을 적용해 낮은 복잡도 Terra, 높은 복잡도 Sol을 선택하고 오류·저신뢰에는 Sol로 대체한다. judge 결과나 판정기가 없거나 실행에 실패하면 Sol을 지정하고 사유를 기록한다. 호출 도구가 필요로 하면 fork_turns=none을 사용하고 작업·승인·안전 제약과 판단 근거를 명시적으로 인계한다. Claude 전용 developer_model은 Codex 모델명이 아니며, 위험도·역할·데모 게이트 및 프로젝트별 검증 절차는 그대로 유지한다. 모델 인자를 전달하지 못하면 적용 실패를 보고하며 자동 전환됐다고 주장하지 않는다.
<!-- CODEX-MODEL-ROUTING:END -->

'@
        $prefix = 'developer_instructions = """'
        $policy = $policy.TrimEnd([char]10, [char]13) + "`n`n"
        $tail = $prefix + $policy + $tail.Substring($prefix.Length).TrimStart([char]10, [char]13)
    } elseif ($Name -eq 'designer' -or $Name -eq 'developer') {
        $pattern = '(?s)<!-- CODEX-DYNAMIC-MODEL:BEGIN -->.*?<!-- CODEX-DYNAMIC-MODEL:END -->\n*'
        $tail = [regex]::Replace($tail, $pattern, '')
        $policy = @'
<!-- CODEX-DYNAMIC-MODEL:BEGIN -->
Codex 역할 모델: judge intake 복잡도가 낮으면 gpt-6.1-terra, 높으면 gpt-6.1-sol. 상위 에이전트가 codex-model-router.mjs 결과로 호출 모델을 지정한다. 이 파일에 고정 model을 넣지 않는다. 호출 결과의 실제 모델은 런타임 메타데이터로만 확인할 수 있으며 역할 스스로 모델을 바꿀 수 없다.
<!-- CODEX-DYNAMIC-MODEL:END -->

'@
        $prefix = 'developer_instructions = """'
        $policy = $policy.TrimEnd([char]10, [char]13) + "`n`n"
        $tail = $prefix + $policy + $tail.Substring($prefix.Length).TrimStart([char]10, [char]13)
    }
    return $head + $tail
}

