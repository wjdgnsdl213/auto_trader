<#
Windows 작업 스케줄러에 오케스트레이터/대시보드를 등록해 재부팅·로그온 후 자동 시작되게 한다.
NSSM 등 외부 도구 없이 Windows 내장 기능(ScheduledTasks 모듈)만 사용한다.

실행 (관리자 권한 PowerShell 권장 — AtLogOn만 쓸 경우 일반 권한도 가능):
  powershell -ExecutionPolicy Bypass -File scripts\register_scheduled_tasks.ps1

해제:
  powershell -ExecutionPolicy Bypass -File scripts\unregister_scheduled_tasks.ps1

등록되는 작업 (둘 다 로그온 시 시작, 실패 시 5회까지 1분 간격 재시작):
  - AITrading-Orchestrator : python -m src.orchestrator      (모의매매 사이클)
  - AITrading-Dashboard    : uvicorn src.server.app:app       (대시보드, :8000)
#>

param(
    [string]$ProjectRoot = (Resolve-Path "$PSScriptRoot\..").Path,
    [string]$PythonExe = (Get-Command python).Source
)

$trigger = New-ScheduledTaskTrigger -AtLogOn
$settings = New-ScheduledTaskSettingsSet `
    -RestartCount 5 -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit (New-TimeSpan -Days 0) `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries

$orchestratorAction = New-ScheduledTaskAction -Execute $PythonExe `
    -Argument "-m src.orchestrator" -WorkingDirectory $ProjectRoot
$dashboardAction = New-ScheduledTaskAction -Execute $PythonExe `
    -Argument "-m uvicorn src.server.app:app --host 0.0.0.0 --port 8000" -WorkingDirectory $ProjectRoot

Register-ScheduledTask -TaskName "AITrading-Orchestrator" -Action $orchestratorAction `
    -Trigger $trigger -Settings $settings `
    -Description "AI 모의매매 오케스트레이터 (자동 시작)" -Force | Out-Null
Register-ScheduledTask -TaskName "AITrading-Dashboard" -Action $dashboardAction `
    -Trigger $trigger -Settings $settings `
    -Description "AI 트레이딩 대시보드 서버 (자동 시작, :8000)" -Force | Out-Null

Write-Host "등록 완료: AITrading-Orchestrator, AITrading-Dashboard"
Write-Host "지금 바로 시작하려면:"
Write-Host "  Start-ScheduledTask -TaskName AITrading-Orchestrator"
Write-Host "  Start-ScheduledTask -TaskName AITrading-Dashboard"
Write-Host "상태 확인: Get-ScheduledTask -TaskName 'AITrading-*' | Get-ScheduledTaskInfo"
Write-Host "로그는 logs\orchestrator.log / logs\server.log 에서 확인 (콘솔 창 없이 실행되므로)"
