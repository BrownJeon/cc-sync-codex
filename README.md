# StockInvest 활동 로그 훅 동기화

다른 환경에서 동기화하려면 Git, PowerShell(`pwsh`), 두 Gitea 저장소에
대한 읽기 권한이 필요하다. 두 저장소를 둘 작업공간 폴더에서 실행한다.
`StockInvest` 체크아웃이 이미 있다면 첫 번째 명령만 실행한다.

```powershell
git clone https://git.xn--lh0b87pnudm10a4vd.com/brownjeon/cc-sync-codex.git cc-sync-codex
git clone https://git.xn--lh0b87pnudm10a4vd.com/brownjeon/project_StockInvest.git StockInvest
```

같은 상위 폴더에서 StockInvest 훅을 동기화한 뒤 `-Check`로 생성 결과를 검증한다.

```powershell
pwsh -NoProfile -File ./cc-sync-codex/sync-projects.ps1 -StockInvestLogOnly
pwsh -NoProfile -File ./cc-sync-codex/sync-projects.ps1 -StockInvestLogOnly -Check
```

`-Check`는 읽기 전용 검사다. 두 파일의 내용이 생성 결과와 일치하면 종료
코드 `0`을 반환하고, 파일이 없거나 내용이 다르면 해당 경로를 출력하고 `1`을 반환한다.

동기화 대상은 `StockInvest/.codex/hooks/agent-vault/` 아래의 Bash·PowerShell
로그 훅 두 파일이다. 훅을 수정할 때는 [Bash 원본](templates/stockinvest-log-gate.sh)과
[PowerShell 원본](templates/stockinvest-log-gate.ps1)을 수정한 뒤 같은 절차로 동기화한다.
전체 프로젝트 동기화에서도 StockInvest는 이 두 템플릿을 사용한다.
