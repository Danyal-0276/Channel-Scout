param(
    [switch]$IncludeDiscoveryAndSync,
    [switch]$IncludeDrafting,
    [switch]$IncludeSending,
    [switch]$UpdateSchedule
)

$ErrorActionPreference = 'Stop'
$root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$python = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) { throw 'Install the ChannelScout virtual environment first.' }
if (-not ($IncludeDiscoveryAndSync -or $IncludeDrafting -or $IncludeSending)) {
    throw 'Specify at least one job group to register.'
}

$selected = @()
if ($IncludeDiscoveryAndSync) {
    $selected += @{ Name = 'ChannelScout Discovery'; Command = 'discover'; Offset = 0 }
    $selected += @{ Name = 'ChannelScout Sheet Sync'; Command = 'sync-sheets'; Offset = 16 }
}
if ($IncludeDrafting) {
    $selected += @{ Name = 'ChannelScout Drafting'; Command = 'draft'; Offset = 10 }
}

if ($IncludeSending) {
    $selected += @{ Name = 'ChannelScout Approved Outreach'; Command = 'send-approved' }
}

function New-ChannelScoutTrigger($job) {
    $now = Get-Date
    if ($job.Command -eq 'send-approved') {
        $karachi = [TimeZoneInfo]::FindSystemTimeZoneById('Pakistan Standard Time')
        $night = [DateTime]::SpecifyKind([TimeZoneInfo]::ConvertTime($now, $karachi).Date.AddHours(22), 'Unspecified')
        $windowsNight = [TimeZoneInfo]::ConvertTime($night, $karachi, [TimeZoneInfo]::Local)
        foreach ($minute in (0..11)) {
            New-ScheduledTaskTrigger -Daily -At ($windowsNight.AddMinutes($minute * 5))
        }
        return
    }

    $first = $now.Date.AddMinutes([Math]::Floor($now.TimeOfDay.TotalMinutes / 20) * 20 + $job.Offset)
    if ($first -le $now) { $first = $first.AddMinutes(20) }
    New-ScheduledTaskTrigger -Once -At $first -RepetitionInterval (New-TimeSpan -Minutes 20)
}

foreach ($job in $selected) {
    $existing = Get-ScheduledTask -TaskName $job.Name -ErrorAction SilentlyContinue
    if ($existing -and -not $UpdateSchedule) {
        throw "Task already exists: $($job.Name). Use -UpdateSchedule to change its schedule."
    }
}
foreach ($job in $selected) {
    $triggers = @(New-ChannelScoutTrigger $job)
    $existing = Get-ScheduledTask -TaskName $job.Name -ErrorAction SilentlyContinue
    if ($existing) {
        Set-ScheduledTask -TaskName $job.Name -TaskPath $existing.TaskPath -Trigger $triggers | Out-Null
        Write-Output "Updated $($job.Name)."
        continue
    }
    $runner = Join-Path $PSScriptRoot 'run-job.ps1'
    $powershell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $arguments = '-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "{0}" -Job {1}' -f $runner, $job.Command
    $action = New-ScheduledTaskAction -Execute $powershell -WorkingDirectory $root -Argument $arguments
    $settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Minutes 12)
    Register-ScheduledTask -TaskName $job.Name -Action $action -Trigger $triggers -Settings $settings -Description 'ChannelScout recurring job. Runs when the current Windows user is signed in.' | Out-Null
    Write-Output "Registered $($job.Name)."
}
