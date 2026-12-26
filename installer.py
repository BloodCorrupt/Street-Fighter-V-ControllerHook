"""
SFV Controller Hooker — Builder & Installer GUI (PySide6)
Selects the Street Fighter V game directory, optionally rebuilds
sfv_xinput_proxy.dll from xinput_proxy.rs (if rustc is installed),
installs XInput DLLs into StreetFighterV\\Binaries\\Win64\\ (with safe
.sfv_orig backups), copies sfv.py, creates a launcher .bat & optional
Desktop shortcut.
"""

import os
import shutil
import subprocess
import sys
from typing import List, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

SOURCE_DIR = os.path.dirname(os.path.abspath(__file__))
RESOURCE_DIR = getattr(sys, "_MEIPASS", SOURCE_DIR)
IS_FROZEN = getattr(sys, "frozen", False)

APP_QSS = """
QMainWindow, QWidget {
    background-color: #0F1117;
    color: #E5E7EB;
    font-family: "Segoe UI", Arial, sans-serif;
}
QGroupBox {
    background-color: #161922;
    border: 1px solid #262B3A;
    border-radius: 10px;
    margin-top: 10px;
    padding: 12px;
    font-size: 12px;
    font-weight: 700;
    color: #D1D5DB;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 12px;
    padding: 0 6px;
    color: #F3F4F6;
}
QLineEdit {
    background: #1E2230;
    border: 1px solid #353C52;
    border-radius: 6px;
    padding: 7px 10px;
    color: #F3F4F6;
    font-size: 12px;
}
QCheckBox {
    font-size: 12px;
    color: #D1D5DB;
    spacing: 8px;
}
QPlainTextEdit {
    background: #0B0D12;
    border: 1px solid #262B3A;
    border-radius: 8px;
    color: #B4BDD0;
    font-family: Consolas, monospace;
    font-size: 11px;
    padding: 6px;
}
"""


def find_default_sfv_dir() -> str:
    candidates = [
        SOURCE_DIR,
        r"C:\Program Files (x86)\Steam\steamapps\common\StreetFighterV",
        r"D:\SteamLibrary\steamapps\common\StreetFighterV",
        r"E:\SteamLibrary\steamapps\common\StreetFighterV",
        r"F:\Games\Street Fighter V Champion Edition",
    ]
    for c in candidates:
        if os.path.isfile(os.path.join(c, "StreetFighterV", "Binaries", "Win64", "StreetFighterV.exe")):
            return c
    return ""


def find_rustc() -> Optional[str]:
    return shutil.which("rustc")


class InstallerWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("SFV Controller Hooker — Builder & Installer")
        self.resize(740, 560)
        self.setMinimumSize(660, 500)
        self.setStyleSheet(APP_QSS)

        self._build_ui()
        default_dir = find_default_sfv_dir()
        if default_dir:
            self.ed_dir.setText(default_dir)
            self.log(f"Auto-detected SFV directory: {default_dir}")
        else:
            self.log("Select your Street Fighter V root game folder to begin.")

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(12)

        lbl_title = QLabel("SFV CONTROLLER HOOKER — BUILDER & INSTALLER")
        lbl_title.setStyleSheet("font-size: 18px; font-weight: 800; color: #FFFFFF;")
        lbl_sub = QLabel(
            "Builds & installs the Native XInput Proxy DLL, sfv.py GUI, and launcher into your Street Fighter V folder."
        )
        lbl_sub.setStyleSheet("font-size: 11px; color: #9CA3AF;")
        root.addWidget(lbl_title)
        root.addWidget(lbl_sub)

        # Target Directory Group
        dir_grp = QGroupBox("1. SELECT STREET FIGHTER V GAME DIRECTORY")
        dlay = QHBoxLayout(dir_grp)
        self.ed_dir = QLineEdit()
        self.ed_dir.setPlaceholderText(r"e.g. F:\Games\Street Fighter V Champion Edition")
        btn_browse = QPushButton("Browse...")
        btn_browse.setFixedHeight(32)
        btn_browse.setCursor(Qt.PointingHandCursor)
        btn_browse.setStyleSheet(
            "QPushButton { background: #262C3D; color: #F3F4F6; border: 1px solid #3B4257; "
            "border-radius: 6px; padding: 0 14px; font-weight: 600; }"
            "QPushButton:hover { background: #363E55; }"
        )
        btn_browse.clicked.connect(self._browse_dir)
        dlay.addWidget(self.ed_dir, 1)
        dlay.addWidget(btn_browse)
        root.addWidget(dir_grp)

        # Build & Install Options
        opt_grp = QGroupBox("2. BUILD & INSTALL OPTIONS")
        olay = QVBoxLayout(opt_grp)
        olay.setSpacing(8)

        rustc_path = find_rustc()
        self.chk_rebuild = QCheckBox(
            f"Rebuild sfv_xinput_proxy.dll from xinput_proxy.rs ({'rustc found' if rustc_path else 'rustc not found — will use bundled DLL'})"
        )
        self.chk_rebuild.setChecked(bool(rustc_path) and not IS_FROZEN)
        self.chk_rebuild.setEnabled(bool(rustc_path) and not IS_FROZEN)
        olay.addWidget(self.chk_rebuild)

        self.chk_install_dlls = QCheckBox(
            "Install XInput Proxy DLLs (xinput1_3.dll & xinput1_4.dll) into StreetFighterV\\Binaries\\Win64\\"
        )
        self.chk_install_dlls.setChecked(True)
        olay.addWidget(self.chk_install_dlls)

        self.chk_sf5dinput = QCheckBox(
            "Bundle SF5DInput (MIT, dantarion/SF5DInput) for DirectInput restore / fallback"
        )
        self.chk_sf5dinput.setChecked(True)
        olay.addWidget(self.chk_sf5dinput)

        self.chk_install_app = QCheckBox(
            "Install SFVControllerHooker.exe (or sfv.py + launcher) into game folder"
        )
        self.chk_install_app.setChecked(True)
        olay.addWidget(self.chk_install_app)

        self.chk_pip = QCheckBox("Install/Verify Python dependencies (only needed if running sfv.py from source)")
        self.chk_pip.setChecked(False)
        self.chk_pip.setEnabled(not IS_FROZEN)
        olay.addWidget(self.chk_pip)

        self.chk_shortcut = QCheckBox("Create Desktop shortcut (SFV Controller Hooker)")
        self.chk_shortcut.setChecked(True)
        olay.addWidget(self.chk_shortcut)

        root.addWidget(opt_grp)

        # Action buttons
        btns = QHBoxLayout()
        btns.setSpacing(10)

        self.btn_install = QPushButton("BUILD & INSTALL")
        self.btn_install.setFixedHeight(42)
        self.btn_install.setCursor(Qt.PointingHandCursor)
        self.btn_install.setStyleSheet(
            "QPushButton { background: #E63946; color: white; border: none; "
            "border-radius: 8px; font-size: 13px; font-weight: 800; }"
            "QPushButton:hover { background: #F04E5A; }"
        )
        self.btn_install.clicked.connect(self._run_install)

        self.btn_restore = QPushButton("Restore Original Game DLLs")
        self.btn_restore.setFixedHeight(42)
        self.btn_restore.setCursor(Qt.PointingHandCursor)
        self.btn_restore.setStyleSheet(
            "QPushButton { background: #232838; color: #F3F4F6; border: 1px solid #3B4257; "
            "border-radius: 8px; padding: 0 16px; font-size: 12px; font-weight: 700; }"
            "QPushButton:hover { background: #2F364C; }"
        )
        self.btn_restore.clicked.connect(self._restore_originals)

        btns.addWidget(self.btn_install, 2)
        btns.addWidget(self.btn_restore, 1)
        root.addLayout(btns)

        self.txt_log = QPlainTextEdit()
        self.txt_log.setReadOnly(True)
        root.addWidget(self.txt_log, 1)

    def log(self, msg: str) -> None:
        self.txt_log.appendPlainText(msg)
        QApplication.processEvents()

    def _browse_dir(self) -> None:
        chosen = QFileDialog.getExistingDirectory(
            self,
            "Select Street Fighter V Root Directory",
            self.ed_dir.text().strip() or SOURCE_DIR,
        )
        if chosen:
            self.ed_dir.setText(os.path.normpath(chosen))

    def _validate_target(self) -> Optional[str]:
        target = os.path.normpath(self.ed_dir.text().strip())
        if not target or not os.path.isdir(target):
            QMessageBox.warning(self, "Invalid Folder", "Please select an existing Street Fighter V folder.")
            return None
        win64_exe = os.path.join(target, "StreetFighterV", "Binaries", "Win64", "StreetFighterV.exe")
        if not os.path.isfile(win64_exe):
            QMessageBox.warning(
                self,
                "Street Fighter V Not Found",
                f"Could not find:\n{win64_exe}\n\nPlease select the root Street Fighter V game directory.",
            )
            return None
        return target

    def _run_install(self) -> None:
        target = self._validate_target()
        if not target:
            return

        win64_dir = os.path.join(target, "StreetFighterV", "Binaries", "Win64")
        proxy_dll = os.path.join(RESOURCE_DIR, "sfv_xinput_proxy.dll")
        if not os.path.isfile(proxy_dll):
            proxy_dll = os.path.join(SOURCE_DIR, "sfv_xinput_proxy.dll")
        sf5dinput_dll = os.path.join(RESOURCE_DIR, "sf5dinput_xinput.dll")
        if not os.path.isfile(sf5dinput_dll):
            sf5dinput_dll = os.path.join(SOURCE_DIR, "sf5dinput_xinput.dll")

        # 1. Optional Rust rebuild
        if self.chk_rebuild.isChecked():
            rs_path = os.path.join(SOURCE_DIR, "xinput_proxy.rs")
            def_path = os.path.join(SOURCE_DIR, "xinput_proxy.def")
            self.log("[Build] Compiling sfv_xinput_proxy.dll via rustc...")
            res = subprocess.run(
                [
                    "rustc",
                    "--crate-type",
                    "cdylib",
                    "-O",
                    "-C",
                    "target-feature=+crt-static",
                    "-C",
                    f"link-arg=/DEF:{def_path}",
                    "-o",
                    proxy_dll,
                    rs_path,
                ],
                capture_output=True,
                text=True,
                cwd=SOURCE_DIR,
            )
            if res.returncode != 0:
                self.log(f"[ERROR] rustc failed:\n{res.stderr}")
                QMessageBox.critical(self, "Build Failed", res.stderr or "rustc returned non-zero.")
                return
            self.log("[Build] Compiled sfv_xinput_proxy.dll successfully.")

        if not os.path.isfile(proxy_dll):
            QMessageBox.critical(self, "Missing DLL", f"Proxy DLL not found:\n{proxy_dll}")
            return

        # 2. Optional pip dependencies
        if self.chk_pip.isChecked():
            req_path = os.path.join(SOURCE_DIR, "requirements.txt")
            if os.path.isfile(req_path):
                self.log("[Pip] Installing dependencies from requirements.txt...")
                res = subprocess.run(
                    [sys.executable, "-m", "pip", "install", "-r", req_path],
                    capture_output=True,
                    text=True,
                )
                self.log(res.stdout.strip() or res.stderr.strip() or "pip finished.")

        # 3. Install SFVControllerHooker.exe (if bundled) or sfv.py + launcher into game root
        launch_target = None
        if self.chk_install_app.isChecked():
            bundled_exe = os.path.join(RESOURCE_DIR, "SFVControllerHooker.exe")
            if not os.path.isfile(bundled_exe):
                bundled_exe = os.path.join(SOURCE_DIR, "dist", "SFVControllerHooker.exe")

            if os.path.isfile(bundled_exe):
                dst_exe = os.path.join(target, "SFVControllerHooker.exe")
                shutil.copy2(bundled_exe, dst_exe)
                self.log(f"[Install] Installed standalone {dst_exe}")
                dst_dll = os.path.join(target, "sfv_xinput_proxy.dll")
                if os.path.abspath(proxy_dll).lower() != os.path.abspath(dst_dll).lower():
                    shutil.copy2(proxy_dll, dst_dll)
                if self.chk_sf5dinput.isChecked() and os.path.isfile(sf5dinput_dll):
                    dst_dinput = os.path.join(target, "sf5dinput_xinput.dll")
                    if os.path.abspath(sf5dinput_dll).lower() != os.path.abspath(dst_dinput).lower():
                        shutil.copy2(sf5dinput_dll, dst_dinput)
                self.log(f"[Install] Copied sfv_xinput_proxy.dll -> {target}")
                launch_target = dst_exe
            else:
                files_to_copy: List[str] = [
                    "sfv.py",
                    "sfv_xinput_proxy.dll",
                    "xinput_proxy.rs",
                    "xinput_proxy.def",
                    "requirements.txt",
                ]
                for fname in files_to_copy:
                    src = os.path.join(SOURCE_DIR, fname)
                    dst = os.path.join(target, fname)
                    if os.path.isfile(src) and os.path.abspath(src).lower() != os.path.abspath(dst).lower():
                        shutil.copy2(src, dst)
                        self.log(f"[Install] Copied {fname} -> {target}")

                bat_path = os.path.join(target, "Launch SFV Controller Hooker.bat")
                bat_content = (
                    "@echo off\r\n"
                    f'cd /d "{target}"\r\n'
                    f'"{sys.executable}" "{os.path.join(target, "sfv.py")}"\r\n'
                )
                with open(bat_path, "w", encoding="utf-8") as f:
                    f.write(bat_content)
                self.log(f"[Install] Created launcher: {bat_path}")
                launch_target = bat_path

            if self.chk_shortcut.isChecked() and os.name == "nt" and launch_target:
                self._create_desktop_shortcut(target, launch_target)

        # 4. Install XInput DLLs into StreetFighterV\Binaries\Win64\
        if self.chk_install_dlls.isChecked():
            for dll_name in ("xinput1_3.dll", "xinput1_4.dll"):
                dst = os.path.join(win64_dir, dll_name)
                bak = dst + ".sfv_orig"
                if os.path.isfile(dst) and not os.path.isfile(bak):
                    shutil.copy2(dst, bak)
                    self.log(f"[DLL] Backed up {dll_name} -> {dll_name}.sfv_orig")
                elif not os.path.isfile(bak) and self.chk_sf5dinput.isChecked() and os.path.isfile(sf5dinput_dll):
                    shutil.copy2(sf5dinput_dll, bak)
                    self.log(f"[DLL] Seeded SF5DInput -> {dll_name}.sfv_orig")
                shutil.copy2(proxy_dll, dst)
                self.log(f"[DLL] Installed proxy -> {dst}")

            map_ini = os.path.join(win64_dir, "sfv_xinput_map.ini")
            if not os.path.isfile(map_ini):
                with open(map_ini, "w", encoding="utf-8") as f:
                    f.write("0=0\n1=1\n2=2\n3=3\n")
                self.log(f"[DLL] Created default {map_ini}")
        elif self.chk_sf5dinput.isChecked() and os.path.isfile(sf5dinput_dll):
            for dll_name in ("xinput1_3.dll", "xinput1_4.dll"):
                dst = os.path.join(win64_dir, dll_name)
                shutil.copy2(sf5dinput_dll, dst)
                self.log(f"[DLL] Installed SF5DInput -> {dst}")

        self.log("[Done] Installation complete! Run 'Launch SFV Controller Hooker.bat' to play.")
        QMessageBox.information(
            self,
            "Installation Complete",
            f"SFV Controller Hooker has been installed to:\n{target}\n\n"
            "Use 'Launch SFV Controller Hooker.bat' (or sfv.py) to test and pick Player 1.",
        )

    def _create_desktop_shortcut(self, target_dir: str, bat_path: str) -> None:
        desktop = os.path.join(os.path.expanduser("~"), "Desktop")
        lnk_path = os.path.join(desktop, "SFV Controller Hooker.lnk")
        ps = (
            '$ws = New-Object -ComObject WScript.Shell; '
            f'$s = $ws.CreateShortcut("{lnk_path}"); '
            f'$s.TargetPath = "{bat_path}"; '
            f'$s.WorkingDirectory = "{target_dir}"; '
            f'$s.IconLocation = "{os.path.join(target_dir, "StreetFighterV.exe")},0"; '
            '$s.Save()'
        )
        res = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True)
        if res.returncode == 0:
            self.log(f"[Shortcut] Created Desktop shortcut: {lnk_path}")
        else:
            self.log(f"[WARN] Could not create Desktop shortcut: {res.stderr.strip()}")

    def _restore_originals(self) -> None:
        target = self._validate_target()
        if not target:
            return
        win64_dir = os.path.join(target, "StreetFighterV", "Binaries", "Win64")
        restored = 0
        for dll_name in ("xinput1_3.dll", "xinput1_4.dll"):
            dst = os.path.join(win64_dir, dll_name)
            bak = dst + ".sfv_orig"
            if os.path.isfile(bak):
                shutil.move(bak, dst)
                self.log(f"[Restore] Restored {dll_name} from {dll_name}.sfv_orig")
                restored += 1
        ini = os.path.join(win64_dir, "sfv_xinput_map.ini")
        if os.path.isfile(ini):
            os.remove(ini)
            self.log(f"[Restore] Removed {ini}")
        if restored == 0:
            self.log("[Restore] No .sfv_orig backups found in Binaries\\Win64.")


def main() -> None:
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    win = InstallerWindow()
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
