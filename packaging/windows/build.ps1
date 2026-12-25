# Builds dist\LuxLocal-Setup-<version>.exe. Needs Windows, Inno Setup 6 and any Python 3.14 with pip (only to fetch the libraries).
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$here = $PSScriptRoot
$repo = (Resolve-Path "$here\..\..").Path
$work = "$repo\build\windows"
$stage = "$work\stage"

# Downloads are pinned: another file under the same address stops the build.
$python = @{ url = 'https://www.python.org/ftp/python/3.14.11/python-3.14.11-embed-amd64.zip'
             sha = '52b9775fe08eb7344068fb2ea161482cd78fdccbbe921603271cd60aaaec5964'; file = "$work\python-3.14.11.zip" }
$winsw = @{ url = 'https://github.com/winsw/winsw/releases/download/v2.12.0/WinSW-x64.exe'
            sha = '05b82d46ad331cc16bdc00de5c6332c1ef818df8ceefcd49c726553209b3a0da'; file = "$work\WinSW-2.12.0.exe" }

function Run([string]$exe) {
    & $exe @args
    if ($LASTEXITCODE) { throw "$exe failed: $LASTEXITCODE" }
}

if (Test-Path $stage) { Remove-Item $stage -Recurse -Force }
New-Item $stage -ItemType Directory -Force | Out-Null
foreach ($d in $python, $winsw) {
    if (-not (Test-Path $d.file)) { Invoke-WebRequest $d.url -OutFile $d.file -UseBasicParsing }
    $got = (Get-FileHash $d.file -Algorithm SHA256).Hash
    if ($got -ne $d.sha) { Remove-Item $d.file; throw "wrong checksum of $($d.url): $got" }
}

Expand-Archive $python.file "$stage\python"
# the only folders this Python looks in: nothing from the user's own Python gets in
Set-Content "$stage\python\python314._pth" "python314.zip", ".", "Lib\site-packages", "..\app" -Encoding ascii
Run python -m pip install --quiet --disable-pip-version-check --target "$stage\python\Lib\site-packages" `
    --only-binary=:all: --platform win_amd64 --python-version 3.14 --implementation cp -r "$repo\gateway\requirements.txt"

New-Item "$stage\app" -ItemType Directory | Out-Null
Copy-Item "$repo\gateway\luxlocal" "$stage\app\luxlocal" -Recurse
Copy-Item "$repo\gateway\web" "$stage\app\web" -Recurse
Copy-Item "$repo\NOTICE" "$stage\NOTICE.txt"
Copy-Item "$repo\LICENSE" "$stage\LICENSE.txt"
Copy-Item $winsw.file "$stage\LuxLocal.exe"
Copy-Item "$here\LuxLocal.xml" "$stage\LuxLocal.xml"
Get-ChildItem $stage -Recurse -Directory -Filter __pycache__ | Remove-Item -Recurse -Force
# the service may not write into Program Files, so the compiled files come with the installer
Run "$stage\python\python.exe" -m compileall -q --invalidation-mode unchecked-hash "$stage\app\luxlocal" "$stage\python\Lib\site-packages"

$version = (& "$stage\python\python.exe" -c "import luxlocal, pylxpweb, aiohttp, cryptography, ssl; assert ssl.HAS_PSK; print(luxlocal.__version__)")
if ($LASTEXITCODE -or -not $version) { throw 'the bundled Python cannot load the gateway' }

$iscc = @("${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe", "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
          "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) { throw 'Inno Setup 6 is not installed: https://jrsoftware.org/isdl.php' }
Run $iscc /Qp "/DAppVersion=$version" "/DStage=$stage" "/O$repo\dist" "$here\LuxLocal.iss"
Get-Item "$repo\dist\LuxLocal-Setup-$version.exe"
