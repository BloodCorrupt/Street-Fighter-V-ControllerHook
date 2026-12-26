"""
Builds the fully self-contained Windows .exe installer:
  1. Compiles xinput_proxy.rs -> sfv_xinput_proxy.dll (static CRT, exact ordinals)
  2. Packages sfv.py -> dist/SFVControllerHooker.exe (PySide6 + Frida + psutil)
  3. Packages installer.py + SFVControllerHooker.exe + sfv_xinput_proxy.dll
     -> dist/SFV_ControllerHooker_Setup.exe (single self-contained setup.exe)
"""

import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
DIST = os.path.join(ROOT, "dist")


def run(cmd: list[str]) -> None:
    print("+", " ".join(cmd))
    res = subprocess.run(cmd, cwd=ROOT)
    if res.returncode != 0:
        sys.exit(res.returncode)


def main() -> None:
    if shutil.which("rustc"):
        run([
            "rustc",
            "--crate-type",
            "cdylib",
            "-O",
            "-C",
            "target-feature=+crt-static",
            "-C",
            f"link-arg=/DEF:{os.path.join(ROOT, 'xinput_proxy.def')}",
            "-o",
            os.path.join(ROOT, "sfv_xinput_proxy.dll"),
            os.path.join(ROOT, "xinput_proxy.rs"),
        ])
    else:
        print("rustc not found; using existing sfv_xinput_proxy.dll")

    # 1. Build standalone SFVControllerHooker.exe
    run([
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onefile",
        "--windowed",
        "--uac-admin",
        "--name",
        "SFVControllerHooker",
        os.path.join(ROOT, "sfv.py"),
    ])

    hooker_exe = os.path.join(DIST, "SFVControllerHooker.exe")
    proxy_dll = os.path.join(ROOT, "sfv_xinput_proxy.dll")
    sf5dinput_dll = os.path.join(ROOT, "sf5dinput_xinput.dll")

    # 2. Build self-contained SFV_ControllerHooker_Setup.exe bundling all payloads
    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onefile",
        "--windowed",
        "--uac-admin",
        "--name",
        "SFV_ControllerHooker_Setup",
        "--add-data",
        f"{hooker_exe};.",
        "--add-data",
        f"{proxy_dll};.",
    ]
    if os.path.isfile(sf5dinput_dll):
        cmd.extend(["--add-data", f"{sf5dinput_dll};."])
    cmd.append(os.path.join(ROOT, "installer.py"))
    run(cmd)

    setup_exe = os.path.join(DIST, "SFV_ControllerHooker_Setup.exe")
    print(f"\nBUILD COMPLETE:\n  {hooker_exe}\n  {setup_exe}")


if __name__ == "__main__":
    main()
