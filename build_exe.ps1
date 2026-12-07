param([switch]$SignRelease)
﻿$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $projectRoot
$artifactVersion =  "v$(python -c 'from offvox_update import VERSION;print(VERSION)')"
python -m PyInstaller -F -w --distpath build/helper --workpath build/helper-work --specpath build --noconfirm update_helper.py
if ($LASTEXITCODE) { throw "Helper failed" }
python tools/bundle_ui.py
if ($LASTEXITCODE) { throw "UI bundle failed" }

python tools/prepare_tts_model.py
if ($LASTEXITCODE -ne 0) { throw "Offline voice model preparation failed" }

python -m PyInstaller --noconfirm --workpath build/webview --distpath dist/webview OffVox.spec
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed with exit code $LASTEXITCODE" }

$packageRoot = Join-Path $projectRoot "build\package\OffVox-$artifactVersion"
$releaseRoot = Join-Path $projectRoot 'release'
$licenseTarget = Join-Path $packageRoot 'licenses'
if (Test-Path -LiteralPath $packageRoot) { $packageRoot += "-" + [guid]::NewGuid().ToString("N") }
$licenseTarget = Join-Path $packageRoot 'licenses'
New-Item -ItemType Directory -Force -Path $packageRoot, $licenseTarget, $releaseRoot | Out-Null
Copy-Item '.\dist\webview\OffVox\OffVox.exe' $packageRoot
Copy-Item '.\dist\webview\OffVox\_internal' $packageRoot -Recurse -Force
Copy-Item '.\LICENSE', '.\README.md', '.\THIRD_PARTY_NOTICES.md' $packageRoot
Copy-Item '.\packaging\licenses\*' $licenseTarget -Force

Copy-Item 'build/melo-zh-en/LICENSE' (Join-Path $licenseTarget 'MeloTTS-LICENSE.txt')
$edgeLicense = python -c "import importlib.metadata as m; print(m.distribution('edge-tts').locate_file('edge_tts-7.3.1.dist-info/licenses/LICENSE'))"
if (-not (Test-Path -LiteralPath $edgeLicense)) { throw 'edge-tts license file was not found.' }
Copy-Item -LiteralPath $edgeLicense -Destination (Join-Path $licenseTarget 'edge-tts-LICENSE.txt')

$ffmpegLicense = python -c "from importlib.metadata import distribution; d=distribution('imageio-ffmpeg'); print(d.locate_file(next(f for f in d.files if '.dist-info/' in str(f) and f.name.lower() in ('license','license.txt'))))"
Copy-Item -LiteralPath $ffmpegLicense -Destination (Join-Path $licenseTarget 'imageio-ffmpeg-LICENSE.txt')

$artifact = Join-Path $releaseRoot "OffVox-$artifactVersion-Windows-x64.zip"
$checksum = "$artifact.sha256"
Remove-Item -LiteralPath $artifact, $checksum -Force -ErrorAction SilentlyContinue
python -c "import shutil,sys;shutil.make_archive(sys.argv[1][:-4],'zip',sys.argv[2])" $artifact $packageRoot
if ($LASTEXITCODE) { throw "Archive failed" }
$hash = (Get-FileHash -LiteralPath $artifact -Algorithm SHA256).Hash
Set-Content -LiteralPath $checksum -Value "$hash  $([IO.Path]::GetFileName($artifact))" -Encoding ascii
Write-Host "Completed: $artifact"
Write-Host "SHA-256: $hash"

if ($SignRelease) {
    python release_offvox.py $packageRoot
    if ($LASTEXITCODE) { throw "Signing failed" }
}
