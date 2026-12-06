#Requires -Version 7.0
<#
.SYNOPSIS
  Register the daily task that runs scripts/model-sweep.py for the current user.
.DESCRIPTION
  Task "LocalInferenceStudio-model-sweep": trigger daily at -At (default 09:00), action
  pythonw.exe -I scripts\model-sweep.py with its defaults (config/model-sweep.json, report
  in logs/model-sweep/latest.md), working directory = repo root. pythonw.exe is the
  windowless twin of the python.exe that `python` resolves to now (the absolute path is
  stored; a python.exe under WindowsApps, the Store stub, is refused). Not elevated:
  interactive token, no stored password, so it runs only while the user is logged on; on
  battery too, a missed run starts when available, at most 1 hour per run, a second start
  is ignored while one runs. The sweep only reads the Hugging Face API anonymously and
  writes its report; it downloads nothing and does not touch llama-server. The task
  stores absolute paths, so re-run this script after moving the repo or Python. An
  existing task with the same name is replaced. -WhatIf prints the task without
  registering it. Start now: Start-ScheduledTask -TaskName LocalInferenceStudio-model-sweep.
  Remove: scripts/register-sweep.ps1 -Unregister.
.EXAMPLE
  pwsh -NoProfile -File scripts/register-sweep.ps1 -At 08:30 -WhatIf
#>
[CmdletBinding(SupportsShouldProcess)]
param(
    [string]$At = '09:00',
    [switch]$Unregister
)
$ErrorActionPreference = 'Stop'

$taskName = 'LocalInferenceStudio-model-sweep'
if ($Unregister) {
    if (-not (Get-ScheduledTask -TaskName $taskName -TaskPath '\' -ErrorAction Ignore)) {
        Write-Host "Task $taskName is not registered."
        exit 0
    }
    if ($PSCmdlet.ShouldProcess($taskName, 'Unregister-ScheduledTask')) {
        Unregister-ScheduledTask -TaskName $taskName -TaskPath '\' -Confirm:$false
        Write-Host "Unregistered $taskName."
    }
    exit 0
}

$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$sweep = Join-Path $repoRoot 'scripts\model-sweep.py'
$python = (Get-Command python -CommandType Application -ErrorAction Ignore | Select-Object -First 1).Source
if (-not $python) { throw 'python is not on PATH; install Python 3 and re-run.' }
if ($python -match '\\WindowsApps\\') {
    throw "python resolves to $python, the Microsoft Store stub; put a real Python 3 first on PATH and re-run."
}
$pythonw = Join-Path (Split-Path -Parent $python) 'pythonw.exe'
if (-not (Test-Path -LiteralPath $pythonw -PathType Leaf)) { throw "pythonw.exe not found beside $python" }
$user = "$env:USERDOMAIN\$env:USERNAME"

$action = New-ScheduledTaskAction -Execute $pythonw -WorkingDirectory $repoRoot -Argument "-I `"$sweep`""
$trigger = New-ScheduledTaskTrigger -Daily -At $At
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Hours 1) `
    -MultipleInstances IgnoreNew -StartWhenAvailable `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries

if ($PSCmdlet.ShouldProcess("$taskName ($user, daily at $At): $pythonw $($action.Arguments)", 'Register-ScheduledTask')) {
    Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Principal $principal `
        -Settings $settings -Description 'Local Inference Studio: daily Hugging Face sweep for Qwen4 quants (scripts/model-sweep.py, report only)' `
        -Force | Out-Null
    Write-Host "Registered $taskName. Report: $(Join-Path $repoRoot 'logs\model-sweep\latest.md')"
}
