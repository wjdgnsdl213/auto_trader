<#
register_scheduled_tasks.ps1로 등록한 작업을 제거한다.
실행: powershell -ExecutionPolicy Bypass -File scripts\unregister_scheduled_tasks.ps1
#>

Unregister-ScheduledTask -TaskName "AITrading-Orchestrator" -Confirm:$false -ErrorAction SilentlyContinue
Unregister-ScheduledTask -TaskName "AITrading-Dashboard" -Confirm:$false -ErrorAction SilentlyContinue
Write-Host "해제 완료"
