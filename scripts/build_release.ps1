param(
    [string]$Python = ".\.venv\Scripts\python.exe"
)

$ErrorActionPreference = "Stop"
$env:PYTHONUTF8 = "1"
$root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $root
$userBase = Join-Path $root ".build_tools\pyuserbase"
New-Item -ItemType Directory -Force -Path (Join-Path $userBase "Python312\site-packages") | Out-Null
$env:PYTHONUSERBASE = $userBase

& $Python "scripts\build_icon.py"
if ($LASTEXITCODE -ne 0) { throw "icon generation failed" }

& $Python -m PyInstaller --noconfirm --clean "packaging\windows\FileManager.spec"
if ($LASTEXITCODE -ne 0) { throw "PyInstaller build failed" }

$iscc = $env:INNO_SETUP_ISCC
if (-not $iscc) {
    $local = Join-Path $root ".build_tools\InnoSetup6\ISCC.exe"
    if (Test-Path -LiteralPath $local) { $iscc = $local }
}
if (-not $iscc) {
    $cmd = Get-Command ISCC.exe -ErrorAction SilentlyContinue
    if ($cmd) { $iscc = $cmd.Source }
}
if (-not $iscc) { throw "ISCC.exe not found. Install Inno Setup 6 or set INNO_SETUP_ISCC." }

& $iscc "packaging\windows\FileManager.iss"
if ($LASTEXITCODE -ne 0) { throw "Inno Setup compilation failed" }

$installer = Join-Path $root "release\FileManager-1.4.3-Setup.exe"
if (-not (Test-Path -LiteralPath $installer)) { throw "installer was not produced" }
$hash = (Get-FileHash -LiteralPath $installer -Algorithm SHA256).Hash
$size = (Get-Item -LiteralPath $installer).Length
Write-Output "Installer: $installer"
Write-Output "Size: $size bytes"
Write-Output "SHA256: $hash"

# 构建产物同步一份到仓库根目录「安装包」文件夹，便于直接取用/分发
$drop = Join-Path $root "安装包"
New-Item -ItemType Directory -Force -Path $drop | Out-Null
$dropTarget = Join-Path $drop (Split-Path -Leaf $installer)
Copy-Item -LiteralPath $installer -Destination $dropTarget -Force
Write-Output "Copied to: $dropTarget"
