# Sets up the opportunity routine on this Windows machine (counterpart of install.sh).
#   install.ps1 venv     .venv with the batch's requirements (uv)
#   install.ps1 timer    Task Scheduler task "LetterOpportunities": run-routine.ps1 every
#                        LW_WAKE_INTERVAL_HOURS (default 3) while you are logged in; a run missed
#                        while the machine was off or asleep happens once on wake
#   install.ps1 remove   delete the task
param([Parameter(Mandatory)][ValidateSet('venv', 'timer', 'remove')][string]$Action)
$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path "$PSScriptRoot\..\..").Path
$name = 'LetterOpportunities'

switch ($Action) {
    'venv' {
        Set-Location $repo
        uv venv .venv --python 3.13
        $env:VIRTUAL_ENV = Join-Path $repo '.venv'
        uv pip install -r requirements.txt
    }
    'timer' {
        $hours = if ($env:LW_WAKE_INTERVAL_HOURS) { [int]$env:LW_WAKE_INTERVAL_HOURS } else { 3 }
        $script = Join-Path $repo 'scripts\opportunities\run-routine.ps1'
        $run = New-ScheduledTaskAction -Execute 'powershell.exe' -WorkingDirectory $repo `
            -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$script`""
        $trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).Date -RepetitionInterval (New-TimeSpan -Hours $hours)
        $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew `
            -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 2)
        Register-ScheduledTask -TaskName $name -Action $run -Trigger $trigger -Settings $settings -Force | Out-Null
        Write-Host "Task '$name' registered, every $hours h. Run once now:  Start-ScheduledTask $name"
        Write-Host "Log: $repo\temp\opportunities\routine.log"
    }
    'remove' { Unregister-ScheduledTask -TaskName $name -Confirm:$false }
}
