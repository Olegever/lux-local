# Installs the built installer on THIS computer, checks the service against a fake dongle, updates and removes it.
# For a throwaway Windows (GitHub Actions). Run as administrator; needs python with gateway\requirements.txt.
$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path "$PSScriptRoot\..\..").Path
$setup = (Get-Item "$repo\dist\LuxLocal-Setup-*.exe").FullName
$data = "$env:ProgramData\LuxLocal"
if ((Test-Path $data) -or (Get-Service LuxLocal -ErrorAction SilentlyContinue)) { throw "LuxLocal is already on this computer: this test is only for a clean one" }
$out = New-Item "$repo\build\smoke" -ItemType Directory -Force

function Wait-For([string]$what, [scriptblock]$test, [int]$seconds = 60) {
    for ($i = 0; $i -lt $seconds; $i++) { if (& $test) { Write-Host "ok: $what"; return }; Start-Sleep 1 }
    throw "FAILED: $what"
}
function Install([string]$log) {
    $p = Start-Process $setup "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /LOG=`"$out\$log`"" -PassThru -Wait
    return $p.ExitCode
}
function Count([string]$word) { @(Select-String -Path "$out\dongle.txt" -Pattern "^$word" -ErrorAction SilentlyContinue).Count }
function Page { try { (Invoke-WebRequest http://127.0.0.1:48890/login -UseBasicParsing).StatusCode -eq 200 } catch { $false } }

$fake = Start-Process python "`"$repo\gateway\tests\fake_dongle.py`" 18000" -PassThru -NoNewWindow -RedirectStandardOutput "$out\dongle.txt"
$busy = $null
try {
    Wait-For 'fake dongle' { (Count 'port') -eq 1 }

    # a gateway started by hand must stop the installation, not fight for the dongle
    $busy = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, 48890); $busy.Start()
    if ((Install 'busy.log') -eq 0 -or (Get-Service LuxLocal -ErrorAction SilentlyContinue)) { throw 'FAILED: installed over a busy port' }
    $busy.Stop(); $busy = $null
    Write-Host 'ok: refuses a busy port'

    if (Install 'install.log') { throw 'FAILED: installation' }
    Wait-For 'service serves the page' { Page }
    $svc = Get-CimInstance Win32_Service -Filter "Name='LuxLocal'"
    if ($svc.StartName -ne 'NT SERVICE\LuxLocal' -or $svc.StartMode -ne 'Auto') { throw "FAILED: service account $($svc.StartName), $($svc.StartMode)" }
    $who = (Get-Acl $data).Access.IdentityReference.Value | Sort-Object -Unique
    if ($who.Count -ne 3 -or $who -match 'Users|Everyone') { throw "FAILED: access to ${data}: $who" }
    if (-not (Get-NetFirewallRule -DisplayName LuxLocal)) { throw 'FAILED: firewall rule' }

    Stop-Service LuxLocal
    '{"dongle_host": "127.0.0.1", "dongle_port": 18000, "dongle_serial": "XX00000000", "inverter_serial": "0000A00000"}' |
        Set-Content "$data\config.json" -Encoding ascii
    Start-Service LuxLocal
    Wait-For 'reads the dongle' { (Count 'open') -eq 1 }
    Wait-For 'page again' { Page }
    Stop-Service LuxLocal
    Wait-For 'stop frees the dongle' { (Count 'closed') -eq 1 } 10
    if (-not (Select-String "$data\data\luxlocal.log" -Pattern 'dongle link closed' -Quiet)) { throw 'FAILED: the gateway was killed, not stopped' }
    Start-Service LuxLocal
    Wait-For 'reads again' { (Count 'open') -eq 2 }

    $before = @(Select-String "$data\data\luxlocal.log" -Pattern 'dongle link closed').Count
    if (Install 'update.log') { throw 'FAILED: update over a running service' }
    Wait-For 'update keeps the settings' { (Count 'open') -eq 3 }
    if (@(Select-String "$data\data\luxlocal.log" -Pattern 'dongle link closed').Count -ne $before + 1) { throw 'FAILED: the update killed the gateway' }
    Write-Host 'ok: update stops the gateway cleanly'

    Start-Process "$env:ProgramFiles\LuxLocal\unins000.exe" '/VERYSILENT /SUPPRESSMSGBOXES /NORESTART' -Wait
    Wait-For 'removed' { -not (Get-Service LuxLocal -ErrorAction SilentlyContinue) -and -not (Test-Path "$env:ProgramFiles\LuxLocal") }
    if (Get-NetFirewallRule -DisplayName LuxLocal -ErrorAction SilentlyContinue) { throw 'FAILED: firewall rule left behind' }
    if ((Count 'closed') -ne 3 -or -not (Test-Path "$data\config.json")) { throw 'FAILED: removal must stop cleanly and keep the settings' }
    Write-Host 'windows installer: all good'
}
catch {
    Write-Host $_
    Get-Content "$out\*.log", "$out\dongle.txt", "$data\service-log\*", "$data\data\luxlocal.log" -ErrorAction SilentlyContinue | Select-Object -Last 300
    throw
}
finally {
    if ($busy) { $busy.Stop() }
    Stop-Process $fake.Id -ErrorAction SilentlyContinue
}
