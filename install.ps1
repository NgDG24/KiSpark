$ErrorActionPreference = "Stop"
$RepoDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Write-Host "==> Installing KiSpark from: $RepoDir"

# 1. Create Python virtualenv
$VenvDir = Join-Path $RepoDir ".venv"
if (-not (Test-Path $VenvDir)) {
    Write-Host "==> Creating Python virtualenv (.venv)..."
    python -m venv $VenvDir
}
$VenvPy = Join-Path $VenvDir "Scripts\python.exe"
& $VenvPy -m pip install --upgrade pip | Out-Null
Write-Host "==> Installing Python dependencies..."
& $VenvPy -m pip install -r (Join-Path $RepoDir "requirements.txt")

# 2. Write ~/.kispark/config.json WITHOUT UTF-8 BOM (safe for all Python versions)
$CfgDir = Join-Path $env:USERPROFILE ".kispark"
New-Item -ItemType Directory -Force -Path $CfgDir | Out-Null
$CfgPath = Join-Path $CfgDir "config.json"
& $VenvPy -c "import json; json.dump({'install_dir': r'$RepoDir', 'python': r'$VenvPy'}, open(r'$CfgPath', 'w', encoding='utf-8'), indent=2)"
Write-Host "==> Wrote UTF-8 (no BOM) config -> $CfgPath"

# 3. Install KiCad 10.0 / 9.0 plugin
$PluginSrc = Join-Path $RepoDir "plugin\kispark_plugin.py"
$DocsDir = [Environment]::GetFolderPath("MyDocuments")
$InstalledAny = $false
foreach ($ver in @("10.0", "9.0")) {
    $KicadVerDir = Join-Path $DocsDir "KiCad\$ver"
    if (Test-Path $KicadVerDir) {
        $DestDir = Join-Path $KicadVerDir "scripting\plugins"
        New-Item -ItemType Directory -Force -Path $DestDir | Out-Null
        Copy-Item $PluginSrc (Join-Path $DestDir "kispark_plugin.py") -Force
        Write-Host "==> Installed KiSpark plugin -> $DestDir\kispark_plugin.py"
        $InstalledAny = $true
    }
}
if (-not $InstalledAny) {
    Write-Host "NOTE: Copy $PluginSrc into Documents\KiCad\10.0\scripting\plugins\ manually."
}

Write-Host ""
Write-Host "KiSpark is ready! Launch from KiCad -> PCB Editor -> Tools -> External Plugins -> KiSpark."
