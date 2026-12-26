@echo off
setlocal
cd /d "%~dp0"

where rustc >nul 2>&1
if errorlevel 1 (
    echo [ERROR] rustc not found in PATH. Install Rust from https://rustup.rs/
    exit /b 1
)

echo [Build] Compiling xinput_proxy.rs -> sfv_xinput_proxy.dll...
rustc --crate-type cdylib -O -C target-feature=+crt-static -C "link-arg=/DEF:%~dp0xinput_proxy.def" -o "%~dp0sfv_xinput_proxy.dll" "%~dp0xinput_proxy.rs"
if errorlevel 1 (
    echo [ERROR] Rust build failed.
    exit /b 1
)

echo [OK] Built sfv_xinput_proxy.dll
exit /b 0
