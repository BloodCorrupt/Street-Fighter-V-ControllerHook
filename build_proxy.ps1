$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

if (-not (Get-Command rustc -ErrorAction SilentlyContinue)) {
    throw "rustc not found in PATH. Install Rust from https://rustup.rs/"
}

Write-Host "[Build] Compiling xinput_proxy.rs -> sfv_xinput_proxy.dll..."
rustc --crate-type cdylib -O -C target-feature=+crt-static -C "link-arg=/DEF:$PSScriptRoot\xinput_proxy.def" -o "$PSScriptRoot\sfv_xinput_proxy.dll" "$PSScriptRoot\xinput_proxy.rs"
if ($LASTEXITCODE -ne 0) {
    throw "rustc failed with exit code $LASTEXITCODE"
}
Write-Host "[OK] Built sfv_xinput_proxy.dll"
