# Installs the Medienzeit client for all users of this computer.
# Started by Installieren.cmd (requests administrator rights).
#Requires -RunAsAdministrator
$ErrorActionPreference = 'Stop'

$src      = $PSScriptRoot
$prog     = Join-Path $env:ProgramFiles 'Medienzeit'
$data     = Join-Path $env:ProgramData 'Medienzeit'
$taskName = 'Medienzeit'

function Get-Account([string]$sid) {
    (New-Object System.Security.Principal.SecurityIdentifier($sid)).Translate([System.Security.Principal.NTAccount]).Value
}

function Protect-Folder([string]$path) {
    # Administrators and SYSTEM: full control, users: read only. No inherited rights.
    $acl = New-Object System.Security.AccessControl.DirectorySecurity
    $acl.SetAccessRuleProtection($true, $false)
    $inherit = [System.Security.AccessControl.InheritanceFlags]'ContainerInherit, ObjectInherit'
    foreach ($entry in @(@('S-1-5-32-544', 'FullControl'), @('S-1-5-18', 'FullControl'), @('S-1-5-32-545', 'ReadAndExecute'))) {
        $sid  = New-Object System.Security.Principal.SecurityIdentifier($entry[0])
        $rule = New-Object System.Security.AccessControl.FileSystemAccessRule($sid, $entry[1], $inherit, 'None', 'Allow')
        $acl.AddAccessRule($rule)
    }
    Set-Acl -Path $path -AclObject $acl
}

try {
    Write-Host 'Medienzeit wird installiert ...'
    foreach ($f in 'medienzeit.exe', 'config.json', 'uninstall.ps1') {
        if (-not (Test-Path (Join-Path $src $f))) {
            throw "Datei fehlt: $f. Bitte die ZIP-Datei zuerst vollständig entpacken (Rechtsklick > Alle extrahieren)."
        }
    }
    $cfg = Get-Content (Join-Path $src 'config.json') -Raw | ConvertFrom-Json
    if (-not ("$($cfg.server_url)".StartsWith('https://')) -or -not $cfg.token) {
        throw 'Die Datei config.json ist ungültig. Bitte ein neues Installationspaket herunterladen.'
    }

    # Stop a running client so the program file can be replaced.
    Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue | Stop-ScheduledTask -ErrorAction SilentlyContinue
    Get-Process -Name 'medienzeit' -ErrorAction SilentlyContinue | Stop-Process -Force
    Start-Sleep -Seconds 1

    New-Item -ItemType Directory -Force -Path $prog, $data | Out-Null
    Copy-Item (Join-Path $src 'medienzeit.exe') $prog -Force
    Copy-Item (Join-Path $src 'uninstall.ps1') $prog -Force
    Get-ChildItem $prog | Unblock-File

    Protect-Folder $data
    Remove-Item (Join-Path $data 'config.json') -Force -ErrorAction SilentlyContinue
    Copy-Item (Join-Path $src 'config.json') $data   # new file inherits the protected rights

    # Scheduled task for every user: at logon and every 5 minutes (restarts the client if it was closed).
    # Several instances may start; the client itself keeps only one per user session.
    $action    = New-ScheduledTaskAction -Execute (Join-Path $prog 'medienzeit.exe')
    $trigger   = New-ScheduledTaskTrigger -AtLogOn
    $trigger.Repetition = (New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 5)).Repetition
    $principal = New-ScheduledTaskPrincipal -GroupId (Get-Account 'S-1-5-32-545') -RunLevel Limited
    $settings  = New-ScheduledTaskSettingsSet -MultipleInstances Parallel -ExecutionTimeLimit ([TimeSpan]::Zero) `
                     -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable
    Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Principal $principal `
        -Settings $settings -Description 'Medienzeit: erfasst, welches Programm aktiv genutzt wird.' -Force | Out-Null
    Start-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue

    Write-Host ''
    Write-Host 'Fertig! Medienzeit ist installiert und startet bei jeder Anmeldung automatisch.' -ForegroundColor Green
    try {
        $admins = @(Get-LocalGroupMember -SID 'S-1-5-32-544' -ErrorAction Stop | ForEach-Object { $_.Name })
        if ($admins.Count -gt 0) {
            Write-Host ''
            Write-Host 'Hinweis: Diese Konten sind Administratoren und könnten Medienzeit beenden oder entfernen:'
            $admins | ForEach-Object { Write-Host "  - $_" }
            Write-Host 'Das Kind sollte ein Standardkonto (ohne Administratorrechte) verwenden.'
        }
    } catch { }
} catch {
    Write-Host ''
    Write-Host "Die Installation ist fehlgeschlagen: $($_.Exception.Message)" -ForegroundColor Red
    exit 1
}
