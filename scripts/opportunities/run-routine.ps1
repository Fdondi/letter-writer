# One wake of the opportunity pipeline on Windows (the Task Scheduler task from install.ps1 calls it
# every LW_WAKE_INTERVAL_HOURS): same as run-routine.sh. No Claude agent is involved.
$ErrorActionPreference = 'Continue'
$repo = (Resolve-Path "$PSScriptRoot\..\..").Path
Set-Location $repo
$env:PYTHONUTF8 = '1'
# A machine-wide GOOGLE_APPLICATION_CREDENTIALS (other projects) must not win over this repo's file.
if (Test-Path "$repo\gcloud-credentials.json") { $env:GOOGLE_APPLICATION_CREDENTIALS = "$repo\gcloud-credentials.json" }
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$logdir = Join-Path $repo 'temp\opportunities'
New-Item -ItemType Directory -Force $logdir | Out-Null
$log = Join-Path $logdir 'routine.log'
$py = Join-Path $repo '.venv\Scripts\python.exe'

& $py -m letter_writer.batch daemon --once 2>&1 | ForEach-Object { "$_" } | Add-Content -Encoding utf8 $log
$status = $LASTEXITCODE
$line = (& $py -m letter_writer.batch status 2>&1 | ForEach-Object { "$_" }) -join ' '
"=== $(Get-Date -Format o) exit ${status}: $line" | Add-Content -Encoding utf8 $log
exit $status
