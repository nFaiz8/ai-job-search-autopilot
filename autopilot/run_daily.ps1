#Requires -Version 7
# Windows counterpart of run_daily.sh, started by the Task Scheduler task install.ps1 registers. Extra args pass
# through (e.g. --dry-run). Keep the two scripts in step.
$ErrorActionPreference = 'Continue'
$Repo = Split-Path -Parent $PSScriptRoot      # the checkout this script lives in
Set-Location -LiteralPath $Repo
New-Item -ItemType Directory -Force autopilot/logs | Out-Null
$env:PYTHONUTF8 = '1'                         # Python's default text encoding on Windows is the ANSI code page
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$OutputEncoding = [Text.UTF8Encoding]::new($false)
$Py = 'autopilot/.venv/Scripts/python.exe'
$DryRun = $args -contains '--dry-run'

# One run_daily at a time (see run_daily.sh): an exclusive handle on the lock file, released when this process exits.
try {
  $DailyLock = [IO.File]::Open("$Repo/autopilot/.daily.lock", 'OpenOrCreate', 'ReadWrite', 'None')
} catch {
  exit 75
}

$Log = "autopilot/logs/$(Get-Date -Format yyyy-MM-dd).log"
function Write-Log([string]$Line) { Add-Content -LiteralPath $Log -Value $Line -Encoding utf8NoBOM }

# Keep the machine awake while this script runs (caffeinate -i on macOS): ES_CONTINUOUS | ES_SYSTEM_REQUIRED.
Add-Type -Namespace Autopilot -Name Power -MemberDefinition @'
[DllImport("kernel32.dll")] public static extern uint SetThreadExecutionState(uint esFlags);
'@
[void][Autopilot.Power]::SetThreadExecutionState([uint32]'0x80000001')

if ($null -eq $env:AUTOPILOT_CHROME_ATS) { $env:AUTOPILOT_CHROME_ATS = 'greenhouse,workday' }
Write-Log "=== $(Get-Date) start $($args -join ' ')"
if (-not $DryRun) {
  & $Py -m autopilot.review_page pull *>> $Log
  if ($LASTEXITCODE -ne 0) { Write-Log 'review page pull failed' }
}
& $Py -m autopilot.run @args *>> $Log
$rc = $LASTEXITCODE
Write-Log "=== $(Get-Date) exit $rc"
$busy = [bool](Get-Content -LiteralPath $Log -Tail 3 | Select-String -SimpleMatch 'another autopilot run is in progress')

# Stage 8, the real-Chrome session: same conditions as run_daily.sh.
if (-not $busy -and $env:AUTOPILOT_SEARCH_ONLY -ne '1' -and -not $DryRun -and -not (Test-Path autopilot/PAUSE) -and
    -not (Test-Path autopilot/CHROME_HOLD) -and ($env:AUTOPILOT_CHROME ?? '1') -eq '1') {
  $Queue = (& $Py -m autopilot.chrome_queue build --cap 30 2>> $Log | Select-Object -Last 1)
  if ($Queue -and (Get-Content -Raw -LiteralPath $Queue).Trim() -ne '[]') {
    $Results = Join-Path (Split-Path -Parent $Queue) 'chrome-results.json'
    if ((Test-Path $Results) -and (Get-Item $Results).Length -gt 0) {
      Move-Item -LiteralPath $Results ($Results -replace '\.json$', "-$(Get-Date -Format HHmmss).json")
    }
    [IO.File]::WriteAllText($Results, '[]')
    $Prompt = (Get-Content -Raw -LiteralPath autopilot/prompts/chrome.md).
      Replace('$queue_path', $Queue).Replace('$results_path', $Results).Replace('$python', 'autopilot/.venv/Scripts/python')
    # Claude Code matches Windows paths in POSIX form: C:\x\y -> /c/x/y, and a rule's leading // means absolute.
    $ResultsRule = '/' + ($Results -replace '^([A-Za-z]):', { '/' + $_.Groups[1].Value.ToLower() }) -replace '\\', '/'
    Write-Log "=== $(Get-Date) chrome stage: $((Select-String -LiteralPath $Queue -SimpleMatch '"company"').Count) jobs"
    # The prompt goes in on stdin, which also keeps a multi-line argument away from claude.cmd shims.
    # autopilot/text_me.sh is left out: texting goes through macOS Messages.
    $Prompt | & claude -p --chrome --model sonnet `
      --allowedTools 'mcp__claude-in-chrome__*' 'Read' "Edit($ResultsRule)" `
        'Bash(autopilot/.venv/Scripts/python -c *)' 'Bash(autopilot/.venv/Scripts/python -m autopilot.chrome_queue verify-link *)' `
        'Bash(autopilot/.venv/Scripts/python -m autopilot.ask_user ask *)' *>> $Log
    Write-Log "=== $(Get-Date) chrome stage exit $LASTEXITCODE"
    if ((Get-Item $Results).Length -gt 0) { & $Py -m autopilot.chrome_queue record $Results *>> $Log }
  }
}
if (-not $DryRun) {
  & $Py -m autopilot.review_page push *>> $Log
  if ($LASTEXITCODE -ne 0) { Write-Log 'review page push failed' }
}
$DailyLock.Dispose()
exit $rc
