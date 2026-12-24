@echo off
title Why did the turnstile stop?
rem Reads Windows' records for the last 7 days and the turnstile logs. Changes nothing.
rem Lives in TFC Turnstile\tools. Reads the logs in TFC Turnstile\logs. Run it as an administrator.
cd /d "%~dp0"
set "TS_HERE=%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$s = Get-Content -LiteralPath '%~f0' -Raw; $i = $s.IndexOf('::PS' + 'BEGIN'); Invoke-Expression $s.Substring($i + 9)"
echo.
echo Opening the results. Send why_stopped_results.txt (or a photo of it) to Claude.
start "" notepad "%~dp0why_stopped_results.txt"
pause
exit /b

::PSBEGIN
# Why did the turnstile stop?
# Reads Windows' own records for the last 7 days and the turnstile's logs, and saves a summary
# to why_stopped_results.txt. It changes nothing. Send that file to Claude.

$ErrorActionPreference = "SilentlyContinue"
$here = $env:TS_HERE.TrimEnd('\')
$out = Join-Path $here "why_stopped_results.txt"
$since = (Get-Date).AddDays(-7)
$lines = New-Object System.Collections.Generic.List[string]
function Say($text) { $lines.Add($text); Write-Host $text }
function Short($msg) {
    if (-not $msg) { return "" }
    $one = ($msg -replace "\s+", " ").Trim()
    if ($one.Length -gt 260) { $one = $one.Substring(0, 260) + "..." }
    return $one
}

Say "Why did the turnstile stop?   Checked $(Get-Date -Format 'yyyy-MM-dd HH:mm')   Computer: $env:COMPUTERNAME   User: $env:USERNAME"
Say ("=" * 90)

$os = Get-CimInstance Win32_OperatingSystem
Say "Last time this PC started up: $($os.LastBootUpTime)"
Say ""

# What Windows recorded. Each entry: when, what kind, details.
$events = @()
$events += Get-WinEvent -FilterHashtable @{LogName='System'; Id=1074,1076,6005,6006,6008; StartTime=$since}
$events += Get-WinEvent -FilterHashtable @{LogName='System'; ProviderName='Microsoft-Windows-Kernel-Power'; Id=41,42,107,109; StartTime=$since}
$events += Get-WinEvent -FilterHashtable @{LogName='System'; ProviderName='Microsoft-Windows-Power-Troubleshooter'; Id=1; StartTime=$since}
$events += Get-WinEvent -FilterHashtable @{LogName='System'; ProviderName='Microsoft-Windows-WindowsUpdateClient'; Id=19,20,43; StartTime=$since}
$events += Get-WinEvent -FilterHashtable @{LogName='System'; ProviderName='Microsoft-Windows-Winlogon'; Id=7001,7002; StartTime=$since}
$events += Get-WinEvent -FilterHashtable @{LogName='System'; Id=1001; ProviderName='Microsoft-Windows-WER-SystemErrorReporting'; StartTime=$since}
$events += Get-WinEvent -FilterHashtable @{LogName='Application'; Id=1000,1002; StartTime=$since} |
           Where-Object { $_.Message -match 'python|pythonw|py\.exe|cmd\.exe|conhost' }

$kind = @{
  1074 = 'RESTART/SHUTDOWN started by a program or person'
  1076 = 'Reason given for an unexpected shutdown'
  6005 = 'PC started up'
  6006 = 'PC shut down cleanly'
  6008 = 'PC shut down UNEXPECTEDLY'
  41   = 'PC restarted without shutting down (power loss, crash or hard reset)'
  42   = 'PC went to SLEEP'
  107  = 'PC woke up from sleep'
  109  = 'Shutdown started by the system'
  1    = 'PC woke up from sleep'
  19   = 'Windows Update installed an update'
  20   = 'Windows Update failed to install an update'
  43   = 'Windows Update started installing'
  7001 = 'User SIGNED IN'
  7002 = 'User SIGNED OUT'
  1001 = 'BLUE SCREEN crash'
  1000 = 'Program CRASHED'
  1002 = 'Program stopped responding'
}

Say "What Windows recorded in the last 7 days (newest first):"
if (-not $events) { Say "  Nothing found." }
foreach ($e in ($events | Sort-Object TimeCreated -Descending)) {
    $label = $kind[[int]$e.Id]; if (-not $label) { $label = "Event $($e.Id)" }
    Say ("  {0:ddd MM-dd HH:mm}  {1}" -f $e.TimeCreated, $label)
    if ($e.Id -in 1074, 1076, 20, 1000, 1002, 41) { Say ("               " + (Short $e.Message)) }
}
Say ""

# Windows Update restart settings
Say "Windows Update restart settings:"
$ux = Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\WindowsUpdate\UX\Settings'
if ($ux) { Say "  Active hours: $($ux.ActiveHoursStart):00 to $($ux.ActiveHoursEnd):00 (Windows avoids restarting during these hours)" }
$au = Get-ItemProperty 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate\AU'
if ($au) { Say "  Policy set by your IT/organization: $((($au.PSObject.Properties | Where-Object { $_.Name -notlike 'PS*' } | ForEach-Object { "$($_.Name)=$($_.Value)" }) -join ', '))" }
Say ""

# Scheduled tasks that restart or shut down the PC
Say "Scheduled tasks that restart, shut down or sign out the PC:"
$found = $false
foreach ($t in Get-ScheduledTask) {
    foreach ($a in $t.Actions) {
        $cmd = "$($a.Execute) $($a.Arguments)"
        if ($cmd -match 'shutdown|logoff|Restart-Computer|Stop-Computer|tsdiscon') {
            Say "  $($t.TaskPath)$($t.TaskName)  [$($t.State)]  $cmd"; $found = $true
        }
    }
}
if (-not $found) { Say "  None found." }
Say ""

# The turnstile's scheduled task
Say "The TFC Turnstile task:"
$ti = Get-ScheduledTaskInfo -TaskName "TFC Turnstile"
$tk = Get-ScheduledTask -TaskName "TFC Turnstile"
if ($tk) {
    Say "  State now: $($tk.State)   Last started: $($ti.LastRunTime)   Last result: $($ti.LastTaskResult) (267009 = still running, 0 = ended normally)"
} else { Say "  The task is missing. Run the v2 installer again." }
Say ""

# The turnstile's own logs
$logDir = Join-Path (Split-Path -Parent $here) "logs"
Say "Turnstile program log (last 30 lines):"
$tl = Get-ChildItem (Join-Path $logDir 'program') -Filter 'program-*.log' | Sort-Object Name | Select-Object -Last 2
if ($tl) { Get-Content $tl.FullName | Select-Object -Last 30 | ForEach-Object { Say "  $_" } }
else { Say "  No program log found." }
Say ""
Say "Times the turnstile started (last 10):"
if ($tl) { Get-Content $tl.FullName | Where-Object { $_ -match 'starting\.|stopped because' } | Select-Object -Last 10 | ForEach-Object { Say "  $_" } }
Say ""
Say "Last Club Automation call (shows roughly when the program was last alive):"
$dl = Get-ChildItem (Join-Path $logDir 'api') -Filter 'daxko-api-*.log' | Sort-Object Name | Select-Object -Last 2
if ($dl) {
    foreach ($f in $dl) {
        $last = Get-Content $f.FullName | Where-Object { $_ -match '^\d{4}-\d\d-\d\d|^\[' } | Select-Object -Last 1
        Say "  $($f.Name): $(Short $last)"
    }
} else { Say "  No Club Automation log found." }

$lines | Set-Content -Path $out -Encoding UTF8
Write-Host ""
Write-Host "Saved to $out"
