# Windows end-to-end test on a GitHub runner (administrator):
# real install via Installieren.cmd, permissions, heartbeat over HTTPS, single instance, uninstall.
$ErrorActionPreference = 'Stop'
$root    = Resolve-Path "$PSScriptRoot\..\.."
$package = Join-Path $root 'client\package'
$work    = Join-Path $env:RUNNER_TEMP 'e2e'
$prog    = Join-Path $env:ProgramFiles 'Medienzeit'
$data    = Join-Path $env:ProgramData 'Medienzeit'
$failed  = 0

function Check([string]$name, [scriptblock]$test) {
    try {
        if (& $test) { Write-Host "PASS  $name" } else { Write-Host "FAIL  $name"; $script:failed++ }
    } catch { Write-Host "FAIL  $name ($($_.Exception.Message))"; $script:failed++ }
}

Write-Host '--- server with trusted self-signed certificate'
python "$root\.github\ci\e2e_setup.py" $work $package
Import-Certificate -FilePath "$work\cert.cer" -CertStoreLocation Cert:\LocalMachine\Root | Out-Null
$env:BASE_URL = 'https://localhost:8443'; $env:FRITZ_ADDRESS = '192.0.2.1'; $env:FRITZ_USER = 'x'; $env:FRITZ_PASSWORD = 'x'
$env:OIDC_ISSUER = 'https://auth.example.org/application/o/x/'; $env:OIDC_CLIENT_ID = 'x'; $env:OIDC_CLIENT_SECRET = 'x'
$env:OIDC_ALLOWED_GROUP = 'x'; $env:SESSION_SECRET = 's' * 32; $env:TZ = 'Europe/Berlin'; $env:RETENTION_DAYS = '90'
$env:DB_PATH = "$work\e2e.db"; $env:CLIENT_DIR = $package
$server = Start-Process python -PassThru -WorkingDirectory "$root\server" -RedirectStandardError "$work\server.log" `
    -ArgumentList '-m', 'uvicorn', 'app.main:create_app', '--factory', '--port', '8443', '--ssl-keyfile', "$work\key.pem", '--ssl-certfile', "$work\cert.pem"
for ($i = 0; $i -lt 30; $i++) { try { if ((Invoke-WebRequest https://localhost:8443/healthz -UseBasicParsing).StatusCode -eq 200) { break } } catch { Start-Sleep 1 } }

Write-Host '--- install via Installieren.cmd'
cmd /c "echo.| `"$package\Installieren.cmd`""
Check 'installer exit code 0' { $LASTEXITCODE -eq 0 }
Check 'program installed' { Test-Path "$prog\medienzeit.exe" }
Check 'config installed' { Test-Path "$data\config.json" }

$task = Get-ScheduledTask -TaskName 'Medienzeit'
$usersName = (New-Object System.Security.Principal.SecurityIdentifier('S-1-5-32-545')).Translate([System.Security.Principal.NTAccount]).Value
Check 'task runs for the Users group' { $task.Principal.GroupId -and ($usersName -like "*$($task.Principal.GroupId)") }
Check 'task run level limited' { $task.Principal.RunLevel -eq 'Limited' }
Check 'task at logon, every 5 min' { $task.Triggers[0].CimClass.CimClassName -eq 'MSFT_TaskLogonTrigger' -and $task.Triggers[0].Repetition.Interval -eq 'PT5M' }
Check 'task settings' { $task.Settings.MultipleInstances -eq 'Parallel' -and $task.Settings.ExecutionTimeLimit -eq 'PT0S' -and -not $task.Settings.DisallowStartIfOnBatteries -and -not $task.Settings.StopIfGoingOnBatteries -and $task.Settings.StartWhenAvailable }
Check 'users may only read the config' {
    $rules = (Get-Acl "$data\config.json").Access | Where-Object { $_.IdentityReference.Translate([System.Security.Principal.SecurityIdentifier]).Value -eq 'S-1-5-32-545' }
    $rules -and -not ($rules | Where-Object { $_.FileSystemRights -match 'Write|Modify|FullControl|Delete' })
}

Write-Host '--- a standard user cannot change program, config or task'
$pw = ConvertTo-SecureString ('Kd9!' + [guid]::NewGuid().ToString('N')) -AsPlainText -Force
New-LocalUser -Name 'mzkind' -Password $pw -AccountNeverExpires | Out-Null
Add-LocalGroupMember -SID 'S-1-5-32-545' -Member 'mzkind'
$cred = New-Object System.Management.Automation.PSCredential('mzkind', $pw)
$attack = @"
`$r = 0
try { Add-Content '$data\config.json' 'x' -ErrorAction Stop; `$r += 1 } catch {}
try { Copy-Item `$env:ComSpec '$prog\medienzeit.exe' -Force -ErrorAction Stop; `$r += 2 } catch {}
try { Unregister-ScheduledTask -TaskName Medienzeit -Confirm:`$false -ErrorAction Stop; `$r += 4 } catch {}
try { Get-Content '$data\config.json' -ErrorAction Stop | Out-Null } catch { `$r += 8 }
exit `$r
"@
$p = Start-Process powershell -Credential $cred -WorkingDirectory $env:SystemRoot -PassThru -Wait -WindowStyle Hidden `
    -ArgumentList '-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command', $attack
Write-Host "standard user result code: $($p.ExitCode) (0 = blocked everywhere, can read config)"
Check 'standard user blocked, config readable' { $p.ExitCode -eq 0 }

Write-Host '--- client sends a heartbeat over HTTPS'
Start-Process "$prog\medienzeit.exe"
python "$root\.github\ci\e2e_check.py" $work
Check 'heartbeat received by the server' { $LASTEXITCODE -eq 0 }
Start-Process "$prog\medienzeit.exe"; Start-Sleep 3
Check 'only one instance per session' { @(Get-Process medienzeit).Count -eq 1 }
$log = Join-Path $env:LOCALAPPDATA 'Medienzeit\client.log'
Check 'client log written' { (Test-Path $log) -and (Select-String -Path $log -Pattern 'gestartet' -Quiet) }
if (Test-Path $log) { Get-Content $log | Write-Host }

Write-Host '--- uninstall via Deinstallieren.cmd'
cmd /c "echo.| `"$package\Deinstallieren.cmd`""
Start-Sleep 2
Check 'task removed' { -not (Get-ScheduledTask -TaskName 'Medienzeit' -ErrorAction SilentlyContinue) }
Check 'program removed' { -not (Test-Path $prog) }
Check 'config removed' { -not (Test-Path $data) }
Check 'client stopped' { -not (Get-Process medienzeit -ErrorAction SilentlyContinue) }

Stop-Process -Id $server.Id -Force -ErrorAction SilentlyContinue
if ($failed) { Write-Host "--- server log"; Get-Content "$work\server.log" -Tail 30 | Write-Host; throw "$failed check(s) failed" }
Write-Host 'All Windows end-to-end checks passed.'
