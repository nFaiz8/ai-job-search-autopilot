#Requires -Version 7
# Windows counterpart of install.sh: (re)register the autopilot's Task Scheduler tasks under \Autopilot\.
#   daily        run_daily.ps1 at 09:00, waking the PC if it sleeps
#   decisions    decision-email watcher, every 30 min
#   review-sync  review page: pull answers / push questions, every 15 min (only if review-page.json exists)
# It also pulls the TeX Live image compile_tex.py runs TeX in, when Docker is installed.
# Uninstall one: Unregister-ScheduledTask -TaskPath '\Autopilot\' -TaskName <name> -Confirm:$false
$ErrorActionPreference = 'Stop'
$Repo = Split-Path -Parent $PSScriptRoot
New-Item -ItemType Directory -Force (Join-Path $Repo 'autopilot/logs') | Out-Null
$Pwsh = (Get-Process -Id $PID).Path
$Me = [Security.Principal.WindowsIdentity]::GetCurrent().Name
# Interactive: runs only while you are logged in (the Chrome stage needs your desktop session); a locked screen is fine.
$Principal = New-ScheduledTaskPrincipal -UserId $Me -LogonType Interactive
$Settings = New-ScheduledTaskSettingsSet -WakeToRun -StartWhenAvailable -MultipleInstances IgnoreNew `
  -ExecutionTimeLimit (New-TimeSpan -Hours 12)

function Register-AutopilotTask([string]$Name, [string]$Command, $Trigger) {
  $Action = New-ScheduledTaskAction -Execute $Pwsh -WorkingDirectory $Repo `
    -Argument "-NoProfile -NonInteractive -WindowStyle Hidden $Command"
  Register-ScheduledTask -TaskPath '\Autopilot\' -TaskName $Name -Action $Action -Trigger $Trigger `
    -Principal $Principal -Settings $Settings -Force | Out-Null
  Write-Output "installed $Name"
}

# Relative paths only: the working directory is the checkout, so no home path ends up in a task definition.
function Get-PythonTask([string]$Module, [string]$Out) {
  "-Command `"`$env:PYTHONUTF8='1'; & 'autopilot/.venv/Scripts/python.exe' -m $Module *>> 'autopilot/logs/$Out'`""
}

$Every = { param($Minutes) New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes $Minutes) }
Register-AutopilotTask 'daily' '-File autopilot/run_daily.ps1' (New-ScheduledTaskTrigger -Daily -At '09:00')
Register-AutopilotTask 'decisions' (Get-PythonTask 'autopilot.decisions' 'decisions.out') (& $Every 30)
if (Test-Path (Join-Path $Repo 'autopilot/review-page.json')) {
  Register-AutopilotTask 'review-sync' (Get-PythonTask 'autopilot.review_page sync' 'review-sync.out') (& $Every 15)
} else {
  Write-Output 'skip review-sync (no review-page.json)'
}

$Image = $env:AUTOPILOT_TEX_IMAGE ?? 'texlive/texlive:TL2025-historic'
if (Get-Command docker -ErrorAction SilentlyContinue) {
  docker image inspect $Image *> $null
  if ($LASTEXITCODE -ne 0) {
    Write-Output "pulling $Image (several GB, once)"
    docker pull $Image
  }
} else {
  Write-Output 'Docker not found: install Docker Desktop, or every draft compile is refused (TeX never runs unsandboxed).'
}
