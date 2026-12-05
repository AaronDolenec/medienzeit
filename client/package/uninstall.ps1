# Removes the Medienzeit client completely.
#Requires -RunAsAdministrator
$ErrorActionPreference = 'Continue'

Write-Host 'Medienzeit wird entfernt ...'
Unregister-ScheduledTask -TaskName 'Medienzeit' -Confirm:$false -ErrorAction SilentlyContinue
Get-Process -Name 'medienzeit' -ErrorAction SilentlyContinue | Stop-Process -Force
Start-Sleep -Seconds 1
Remove-Item -Recurse -Force (Join-Path $env:ProgramData 'Medienzeit') -ErrorAction SilentlyContinue
Get-CimInstance Win32_UserProfile -ErrorAction SilentlyContinue | Where-Object { -not $_.Special } | ForEach-Object {
    Remove-Item -Recurse -Force (Join-Path $_.LocalPath 'AppData\Local\Medienzeit') -ErrorAction SilentlyContinue
}
# Last step: this script may itself live in the program folder.
Remove-Item -Recurse -Force (Join-Path $env:ProgramFiles 'Medienzeit') -ErrorAction SilentlyContinue
Write-Host 'Medienzeit wurde entfernt.' -ForegroundColor Green
