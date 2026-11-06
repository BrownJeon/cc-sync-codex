# StockInvest 활동 로그 훅 동기화

이 저장소는 공유 NAS의 cc-sync-codex 폴더에 있다. 다른 환경에서는
NAS에 접근할 수 있는 경로로 이 저장소를 복제하고, 기존 StockInvest
체크아웃과 같은 상위 디렉터리에 cc-sync-codex라는 이름으로 둔다.

StockInvest 활동 로그 훅의 원본은 templates/stockinvest-log-gate.sh와
templates/stockinvest-log-gate.ps1이다. 변경 후 작업공간 상위에서 다음을 실행한다.

\`\`\`powershell
pwsh -NoProfile -File ./cc-sync-codex/sync-projects.ps1 -StockInvestLogOnly
pwsh -NoProfile -File ./cc-sync-codex/sync-projects.ps1 -StockInvestLogOnly -Check
\`\`\`

이 모드는 StockInvest의 Bash·PowerShell 로그 훅 두 파일만 생성한다.
전체 프로젝트 동기화도 StockInvest에는 같은 템플릿을 사용하며, 전체 모드에
필요한 다른 프로젝트와 워크스페이스 입력 파일은 기존 위치에 둔다.
