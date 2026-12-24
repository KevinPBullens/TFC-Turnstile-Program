# Removes the TFC Turnstile task and the desktop shortcuts. Keeps C:\TFC Turnstile and its data.
# After this, the old turnstile folder can be used again with its own Start Turnstile.bat.
$ErrorActionPreference = "SilentlyContinue"
Stop-ScheduledTask -TaskName "TFC Turnstile"
Unregister-ScheduledTask -TaskName "TFC Turnstile" -Confirm:$false
$desktop = [Environment]::GetFolderPath("CommonDesktopDirectory")
Remove-Item "$desktop\Start Turnstile.lnk", "$desktop\Restart Turnstile.lnk"
Write-Host "The TFC Turnstile task and shortcuts are removed. C:\TFC Turnstile was kept, with its data and logs."
