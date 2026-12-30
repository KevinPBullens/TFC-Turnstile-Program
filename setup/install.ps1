# TFC Turnstile version 2.3 installer. Run it through "Install Turnstile v2.bat" (it asks for admin rights).
#
# What it does:
#   1. Checks that the old turnstile is closed and that Python 3.10 or newer is installed for all users.
#   2. Installs the reader software (pyscard).
#   3. Copies the program to C:\TFC Turnstile.
#   4. On the first install, brings over the member list, waiting check-ins and logs from the old folder.
#   5. Locks C:\TFC Turnstile to Administrators and SYSTEM. Only its viewer folder is readable by other users.
#   6. Creates the "TFC Turnstile" task. It runs the program as SYSTEM, only when started (not at boot).
#   7. Lets standard users (like Check In) start and stop that task.
#   8. Creates the "TFC Turnstile Watchdog" task. It checks the turnstile every 5 minutes and sends phone alerts.
#   9. Puts "Start Turnstile" and "Restart Turnstile" shortcuts on every user's desktop.
# Running it again updates the program and keeps settings.ini, data and logs.

param([string]$OldFolder = "C:\Users\Check In\Desktop\API\turnstile")

# "Continue", because Windows PowerShell 5 stops on any text a program writes to its error output.
$ErrorActionPreference = "Continue"
$setup = Split-Path -Parent $MyInvocation.MyCommand.Path
$src = Split-Path -Parent $setup
$dest = "C:\TFC Turnstile"
$viewer = "$dest\viewer"
$taskName = "TFC Turnstile"
$watchdogTask = "TFC Turnstile Watchdog"
$admins = "*S-1-5-32-544"; $system = "*S-1-5-18"; $users = "*S-1-5-32-545"

function Step($text) { Write-Host ""; Write-Host "== $text" -ForegroundColor Cyan }
function Ok($text) { Write-Host "   $text" -ForegroundColor Green }
function Note($text) { Write-Host "   $text" }
function Fail($text) { Write-Host ""; Write-Host "STOPPED: $text" -ForegroundColor Red; Write-Host "Nothing else was changed."; exit 1 }

Write-Host "TFC Turnstile version 2.3 installer" -ForegroundColor Cyan

# --- 1. Checks -----------------------------------------------------------------
Step "Checking the old turnstile is closed"
if (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue) {
    Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
    Start-Sleep -Seconds 2
    Note "Stopped the running v2 turnstile so it can be updated."
}
$old = Get-CimInstance Win32_Process -Filter "Name LIKE 'python%' OR Name LIKE 'py.exe'" |
       Where-Object { $_.CommandLine -match 'turnstile\.py' }
if ($old) { Fail "The old turnstile is still running. Close its black window, then run this installer again." }
# Close the payment popup too, so Start Turnstile opens the new version of it.
Get-CimInstance Win32_Process -Filter "Name LIKE 'python%'" | Where-Object { $_.CommandLine -match 'popup\.pyw' } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Ok "No turnstile is running."

Step "Finding Python"
function Find-Python($exe, $extra) {
    try {
        $out = & $exe @extra -c "import sys; print(sys.executable)" 2>$null
        if ($LASTEXITCODE -eq 0 -and $out) { return "$out".Trim() }
    } catch { }
    return $null
}
$py = Find-Python "py" @("-3")
if (-not $py) { $py = Find-Python "python" @() }
if (-not $py) { Fail "Python was not found. Install Python 3.10 or newer from python.org with 'Install Python for all users' ticked." }
Note "Found: $py"
$newEnough = & $py -c "import sys; print(sys.version_info >= (3, 10))" 2>$null
if ("$newEnough".Trim() -ne "True") { Fail "$py is older than Python 3.10. Install a newer Python from python.org for all users." }
if ($py -like "C:\Users\*") {
    Fail ("Python is installed for one Windows account only ($py). The turnstile runs as SYSTEM, and " +
          "a copy under C:\Users can be changed by that account. Reinstall Python from python.org, " +
          "choose 'Customize installation' and tick 'Install Python for all users'. Then run this again.")
}
$pyw = Join-Path (Split-Path -Parent $py) "pythonw.exe"
if (-not (Test-Path $pyw)) { Fail "pythonw.exe was not found next to $py." }
Ok "Python is installed for all users."

# --- 2. Reader software ------------------------------------------------------------
Step "Installing the reader software (pyscard)"
& $py -m pip install --upgrade --quiet --disable-pip-version-check pyscard 2>&1 | Out-Host
& $py -c "import smartcard" 2>&1 | Out-Null
if ($LASTEXITCODE -ne 0) { Fail "pyscard did not install. Check the internet connection and run this again." }
Ok "pyscard is installed."

# --- 3. Copy files -----------------------------------------------------------------
Step "Copying the program to $dest"
$firstInstall = -not (Test-Path "$dest\data\members_cache.json")
New-Item -ItemType Directory -Force -Path $dest, "$dest\data", "$dest\logs", $viewer | Out-Null
robocopy "$src\TFC Turnstile\program" "$dest\program" /MIR /NFL /NDL /NJH /NJS /NP | Out-Null
robocopy "$src\TFC Turnstile\tools" "$dest\tools" /E /NFL /NDL /NJH /NJS /NP | Out-Null
if (Test-Path "$dest\settings.ini") {
    Note "settings.ini already there: kept as it is."
} elseif (Test-Path "$src\TFC Turnstile\settings.ini") {
    Copy-Item "$src\TFC Turnstile\settings.ini" "$dest\settings.ini"
    Note "settings.ini copied."
} else {
    # A copy from GitHub has no settings.ini, because it holds the API secret.
    Copy-Item "$src\TFC Turnstile\settings.example.ini" "$dest\settings.ini"
    Write-Host "   settings.ini made from settings.example.ini." -ForegroundColor Yellow
    Write-Host "   Fill in client_secret in $dest\settings.ini before you start the turnstile." -ForegroundColor Yellow
}
Copy-Item "$src\README.md" "$dest\README.md" -Force
Remove-Item "$dest\data\problems.csv" -ErrorAction SilentlyContinue     # version 2.1 no longer makes this list
robocopy "$src\TFC Turnstile\viewer" $viewer viewer.py popup.pyw "Start Turnstile.bat" "Restart Turnstile.bat" /NFL /NDL /NJH /NJS /NP | Out-Null
New-Item -ItemType Directory -Force -Path "$dest\watchdog" | Out-Null
Copy-Item "$src\TFC Turnstile\watchdog\watchdog.py" "$dest\watchdog\watchdog.py" -Force
if (-not (Test-Path "$dest\watchdog\watchdog_settings.ini")) {
    Copy-Item "$src\TFC Turnstile\watchdog\watchdog_settings.example.ini" "$dest\watchdog\watchdog_settings.ini"
}
Ok "Program, viewer and watchdog copied."

# --- 4. Data from the old folder (first install only) -------------------------------------
if ($firstInstall) {
    Step "Bringing data and logs from the old turnstile"
    if (Test-Path "$OldFolder\data\members_cache.json") {
        foreach ($f in "members_cache.json", "checkin_queue.json") {
            if (Test-Path "$OldFolder\data\$f") { Copy-Item "$OldFolder\data\$f" "$dest\data\$f" -Force }
        }
        foreach ($sub in "taps", "checkins", "api") {
            if (Test-Path "$OldFolder\logs\$sub") {
                robocopy "$OldFolder\logs\$sub" "$dest\logs\$sub" /E /NFL /NDL /NJH /NJS /NP | Out-Null
            }
        }
        Ok "Copied the member list, waiting check-ins and logs from $OldFolder."
        Note "The old folder was not changed. Delete it after a few days of good running."
    } elseif (Test-Path "$src\TFC Turnstile\data\members_cache.json") {
        Copy-Item "$src\TFC Turnstile\data\members_cache.json" "$dest\data\members_cache.json" -Force
        Note "Old folder not found at $OldFolder. Using the member list from this package."
        Note "The first download from Club Automation replaces it within a minute."
    } else {
        Note "Old folder not found at $OldFolder, and this copy has no member list."
        Note "The turnstile downloads the list from Club Automation when it starts."
    }
}

# --- 5. Lock the folders -------------------------------------------------------------
Step "Locking $dest to Administrators and SYSTEM"
icacls $dest /inheritance:r /grant:r "${admins}:(OI)(CI)F" "${system}:(OI)(CI)F" /Q | Out-Null
icacls "$dest\*" /reset /T /C /Q | Out-Null
Ok "Only Administrators and SYSTEM can open $dest."
# Users can still not open or list C:\TFC Turnstile itself. Windows lets them reach the viewer
# folder by its full path ("bypass traverse checking", on by default), which the shortcuts use.
icacls $viewer /grant "${users}:(OI)(CI)RX" /Q | Out-Null
Ok "Other users can read $viewer only, and cannot change it."

# --- 6. The scheduled task -------------------------------------------------------------
Step "Creating the '$taskName' task"
$action = New-ScheduledTaskAction -Execute $pyw -Argument "`"$dest\program\turnstile.py`"" -WorkingDirectory $dest
$principal = New-ScheduledTaskPrincipal -UserId "NT AUTHORITY\SYSTEM" -LogonType ServiceAccount -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) `
            -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
$settings.Priority = 4
try {
    Register-ScheduledTask -TaskName $taskName -Action $action -Principal $principal -Settings $settings -Force `
        -Description "TFC turnstile, version 2.3. Runs as SYSTEM. Started by the Start Turnstile shortcut, not at boot." `
        -ErrorAction Stop | Out-Null
} catch { Fail "Could not create the task: $($_.Exception.Message)" }
Ok "Task created. It has no start-up trigger: it only runs when started."

# --- 7. Let standard users start and stop it ----------------------------------------------
Step "Letting standard users start and stop the turnstile"
try {
    $service = New-Object -ComObject Schedule.Service
    $service.Connect()
    $task = $service.GetFolder("\").GetTask($taskName)
    $sd = $task.GetSecurityDescriptor(4)
    if ($sd -notmatch "\(A;;GRGX;;;BU\)") { $task.SetSecurityDescriptor($sd + "(A;;GRGX;;;BU)", 0) }
    Ok "Users can start and stop the task. They still can't open $dest."
} catch {
    Write-Host "   WARNING: could not let standard users start the task ($($_.Exception.Message))." -ForegroundColor Yellow
    Write-Host "   Check In may get 'Access is denied' from Start Turnstile. Tell Claude." -ForegroundColor Yellow
}

# --- 8. The watchdog ----------------------------------------------------------------------
Step "Creating the '$watchdogTask' task"
$wdAction = New-ScheduledTaskAction -Execute $pyw -Argument "`"$dest\watchdog\watchdog.py`"" -WorkingDirectory "$dest\watchdog"
$wdTrigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(5) -RepetitionInterval (New-TimeSpan -Minutes 5)
$wdSettings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 4) `
              -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable
try {
    Register-ScheduledTask -TaskName $watchdogTask -Action $wdAction -Trigger $wdTrigger -Principal $principal `
        -Settings $wdSettings -Force -Description "Checks every 5 minutes that the turnstile is running, and sends a phone alert if it is not." `
        -ErrorAction Stop | Out-Null
    Ok "The watchdog checks the turnstile every 5 minutes."
} catch {
    Write-Host "   WARNING: could not create the watchdog task ($($_.Exception.Message)). The turnstile still works." -ForegroundColor Yellow
}
if (-not (Select-String -Path "$dest\watchdog\watchdog_settings.ini" -Pattern '^\s*topic\s*=\s*\S' -Quiet)) {
    Write-Host "   No phone alerts yet: fill in topic in $dest\watchdog\watchdog_settings.ini." -ForegroundColor Yellow
}

# --- 9. Shortcuts ------------------------------------------------------------------------
Step "Adding desktop shortcuts for every user"
$desktop = [Environment]::GetFolderPath("CommonDesktopDirectory")
$shell = New-Object -ComObject WScript.Shell
foreach ($name in "Start Turnstile", "Restart Turnstile") {
    $lnk = $shell.CreateShortcut("$desktop\$name.lnk")
    $lnk.TargetPath = "$viewer\$name.bat"
    $lnk.WorkingDirectory = $viewer
    $lnk.IconLocation = "$env:SystemRoot\System32\shell32.dll," + $(if ($name -like "Start*") { 137 } else { 238 })
    $lnk.Save()
}
Ok "Shortcuts added to the shared desktop."

Write-Host ""
Write-Host "Done. Version 2.3 is installed." -ForegroundColor Green
Write-Host "Next:"
Write-Host "  1. Sign in as Check In. Delete the OLD 'Start Turnstile' shortcut that points to the Desktop\API folder."
Write-Host "  2. Double-click the new 'Start Turnstile' shortcut. The live feed opens."
Write-Host "  3. Tap a member tag and a staff tag, and check that the gate opens and the check-in reaches CA."
Write-Host "  4. Fill in the watchdog topic, then run tools\Test watchdog now.bat (see README.md)."
