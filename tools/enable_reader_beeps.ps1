# Lets the turnstile program beep the ACS reader even after a tag has left.
# Windows' built-in reader driver blocks the reader's "escape" commands unless this is switched on.
# Only touches ACS readers (USB vendor ID 072F). Safe to run more than once.

$found = 0
Get-ChildItem "HKLM:\SYSTEM\CurrentControlSet\Enum\USB" -ErrorAction SilentlyContinue |
  Where-Object { $_.PSChildName -like "VID_072F*" } |
  ForEach-Object {
    Get-ChildItem $_.PSPath -ErrorAction SilentlyContinue | ForEach-Object {
      $params = Join-Path $_.PSPath "Device Parameters"
      if (Test-Path $params) {
        $key = Join-Path $params "WUDFUsbccidDriver"
        if (-not (Test-Path $key)) { New-Item -Path $key -Force | Out-Null }
        New-ItemProperty -Path $key -Name "EscapeCommandEnable" -Value 1 -PropertyType DWord -Force | Out-Null
        $found++
        Write-Host "Enabled for reader: $($_.PSChildName)"
      }
    }
  }

if ($found -eq 0) {
  Write-Host "No ACS reader found. Plug the reader in and run this again."
} else {
  Write-Host ""
  Write-Host "Done. Now UNPLUG the reader, wait 5 seconds, and plug it back in."
}
