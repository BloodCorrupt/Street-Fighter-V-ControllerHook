$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

& "$PSScriptRoot\build_proxy.ps1"

if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
    throw "python not found in PATH."
}

python -m PyInstaller --version *> $null
if ($LASTEXITCODE -ne 0) {
    Write-Host "[Setup] Installing PyInstaller and requirements..."
    python -m pip install -r requirements.txt pyinstaller
    if ($LASTEXITCODE -ne 0) { throw "pip install failed" }
}

Write-Host "[Build] Packaging SFVControllerHooker.exe and SFV_ControllerHooker_Setup.exe..."
python "$PSScriptRoot\build_exe.py"
if ($LASTEXITCODE -ne 0) { throw "build_exe.py failed" }

Write-Host "[OK] Build complete! Check dist\SFV_ControllerHooker_Setup.exe"
