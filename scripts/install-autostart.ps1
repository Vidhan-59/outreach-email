# Starts the outreach app automatically (hidden, in the background) every time you sign in to Windows.
# The app serves the dashboard at http://localhost:8765 and runs the daily lead search itself.
#   powershell -ExecutionPolicy Bypass -File scripts\install-autostart.ps1            # install and start now
#   powershell -ExecutionPolicy Bypass -File scripts\install-autostart.ps1 -Remove    # uninstall
param([switch]$Remove)

$name = "Sheetal Outreach"
$legacy = "Sheetal Daily Lead Crawler"     # the old separate crawler task, replaced by the app's own scheduler
if (Get-ScheduledTask -TaskName $legacy -ErrorAction SilentlyContinue) {
    Unregister-ScheduledTask -TaskName $legacy -Confirm:$false
    "Removed the old '$legacy' task (the app now runs the search itself)."
}
if ($Remove) {
    if (Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue) {
        Stop-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $name -Confirm:$false
    }
    "Removed '$name'. Start the app by hand with start-dashboard.bat."
    return
}

$root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$python = (& python -c "import sys, requests, bs4, lxml, openpyxl; print(sys.executable)").Trim()
if (-not $python -or -not (Test-Path $python)) { throw "Python with requests, bs4, lxml and openpyxl was not found." }
$pythonw = Join-Path (Split-Path $python) "pythonw.exe"      # no console window
if (-not (Test-Path $pythonw)) { $pythonw = $python }

$action = New-ScheduledTaskAction -Execute $pythonw -Argument "-X utf8 -m outreach serve --no-browser" -WorkingDirectory $root
$trigger = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Settings $settings -Principal $principal `
    -Description "Sheetal Aromatics outreach app: dashboard at http://localhost:8765 and the daily lead search." -Force | Out-Null
Start-ScheduledTask -TaskName $name
"Installed '$name': starts at every sign-in ($pythonw). Running now at http://localhost:8765"
