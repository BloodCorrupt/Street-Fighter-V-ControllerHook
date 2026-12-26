# Street Fighter V Controller Hooker

A PySide6 GUI controller tester, Player 1 picker, and native XInput proxy DLL for **Street Fighter V**, allowing you to keep all controllers connected while choosing any controller (e.g. Slot 2 / 8BitDo) as **Player 1**.

## Features
- **Live Controller Tester (`QPainter`):** Real-time visualization for sticks, D-Pad, face buttons, bumpers, triggers (`LT`/`RT`), `BACK`/`START`, and **Test Rumble (L+R)**.
- **Auto-Detect P1:** Press any button/trigger on your desired controller to assign it as Player 1.
- **Native XInput Proxy DLL (`xinput_proxy.rs` → `sfv_xinput_proxy.dll`):**
  - Zero process injection / zero anti-tamper crashes.
  - Matches exact Microsoft `xinput1_3.dll` ordinals (`@2`–`@9`, `@100` `XInputGetStateEx`).
  - Reads `sfv_xinput_map.ini` live (500ms refresh) so slot changes apply without restarting the game.
  - Automatically backs up original `xinput1_3.dll` / `xinput1_4.dll` to `.sfv_orig` and restores them when SFV exits.
- **Builder & Installer GUI (`installer.py`):** Select your Street Fighter V directory, optionally rebuild `sfv_xinput_proxy.dll` with `rustc`, install the DLLs into `StreetFighterV\Binaries\Win64\`, and create a launcher `.bat` + Desktop shortcut.
- **Additional Fallback Modes:** Frida Process Hook, PnP Slot Reorder, and PnP Device Isolation.

## Quick Start
1. Install Python dependencies:
   ```powershell
   pip install -r requirements.txt
   ```
2. Run the Builder & Installer GUI (select your SFV folder):
   ```powershell
   python installer.py
   ```
3. Run the Controller Hooker (via `Launch SFV Controller Hooker.bat` or `python sfv.py`):
   - Test your controllers and click **Set as P1** (or **Auto-Detect P1**).
   - Click **LAUNCH STREET FIGHTER V WITH HOOK**.

## Build from Source
- **Build only the Rust XInput Proxy DLL (`sfv_xinput_proxy.dll`):**
  ```powershell
  .\build_proxy.bat
  # or .\build_proxy.ps1
  ```
- **Build everything (`sfv_xinput_proxy.dll`, `SFVControllerHooker.exe`, and `SFV_ControllerHooker_Setup.exe`):**
  ```powershell
  .\build_all.bat
  # or .\build_all.ps1
  ```

## Credits & License
- Compatible with setups using [dantarion/SF5DInput](https://github.com/dantarion/SF5DInput) (MIT Licensed).
- Licensed under the [MIT License](LICENSE).
