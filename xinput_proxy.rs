#![allow(non_snake_case, non_camel_case_types, dead_code)]

use std::ffi::c_void;
use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, AtomicI32, AtomicPtr, AtomicU64, Ordering};

type HMODULE = *mut c_void;
type FARPROC = *mut c_void;
type BOOL = i32;
type DWORD = u32;
type BYTE = u8;

const DLL_PROCESS_ATTACH: DWORD = 1;
const ERROR_DEVICE_NOT_CONNECTED: DWORD = 1167;

static OUR_MODULE: AtomicPtr<c_void> = AtomicPtr::new(std::ptr::null_mut());
static REAL_DLL: AtomicPtr<c_void> = AtomicPtr::new(std::ptr::null_mut());

static SLOT_0: AtomicI32 = AtomicI32::new(0);
static SLOT_1: AtomicI32 = AtomicI32::new(1);
static SLOT_2: AtomicI32 = AtomicI32::new(2);
static SLOT_3: AtomicI32 = AtomicI32::new(3);
static LAST_RELOAD_MS: AtomicU64 = AtomicU64::new(0);
static LOGGED_INIT: AtomicBool = AtomicBool::new(false);

static FN_GET_STATE: AtomicPtr<c_void> = AtomicPtr::new(std::ptr::null_mut());
static FN_GET_STATE_EX: AtomicPtr<c_void> = AtomicPtr::new(std::ptr::null_mut());
static FN_SET_STATE: AtomicPtr<c_void> = AtomicPtr::new(std::ptr::null_mut());
static FN_GET_CAPS: AtomicPtr<c_void> = AtomicPtr::new(std::ptr::null_mut());
static FN_GET_BATT: AtomicPtr<c_void> = AtomicPtr::new(std::ptr::null_mut());
static FN_GET_KEYS: AtomicPtr<c_void> = AtomicPtr::new(std::ptr::null_mut());
static FN_ENABLE: AtomicPtr<c_void> = AtomicPtr::new(std::ptr::null_mut());
static FN_GET_DSOUND: AtomicPtr<c_void> = AtomicPtr::new(std::ptr::null_mut());
static FN_GET_AUDIO: AtomicPtr<c_void> = AtomicPtr::new(std::ptr::null_mut());

#[link(name = "kernel32")]
extern "system" {
    fn LoadLibraryW(lpLibFileName: *const u16) -> HMODULE;
    fn GetProcAddress(hModule: HMODULE, lpProcName: *const u8) -> FARPROC;
    fn GetModuleFileNameW(hModule: HMODULE, lpFilename: *mut u16, nSize: DWORD) -> DWORD;
    fn GetTickCount64() -> u64;
}

fn wide_str(s: &str) -> Vec<u16> {
    s.encode_utf16().chain(std::iter::once(0)).collect()
}

fn ensure_backend() {
    if !REAL_DLL.load(Ordering::Acquire).is_null() {
        return;
    }
    unsafe {
        let mut h = LoadLibraryW(wide_str(r"C:\Windows\System32\xinput1_4.dll").as_ptr());
        if h.is_null() {
            h = LoadLibraryW(wide_str(r"C:\Windows\System32\xinput1_3.dll").as_ptr());
        }
        if h.is_null() {
            return;
        }
        FN_GET_STATE.store(GetProcAddress(h, b"XInputGetState\0".as_ptr()), Ordering::Release);
        let ord100 = GetProcAddress(h, 100usize as *const u8);
        FN_GET_STATE_EX.store(
            if ord100.is_null() { FN_GET_STATE.load(Ordering::Acquire) } else { ord100 },
            Ordering::Release,
        );
        FN_SET_STATE.store(GetProcAddress(h, b"XInputSetState\0".as_ptr()), Ordering::Release);
        FN_GET_CAPS.store(GetProcAddress(h, b"XInputGetCapabilities\0".as_ptr()), Ordering::Release);
        FN_GET_BATT.store(GetProcAddress(h, b"XInputGetBatteryInformation\0".as_ptr()), Ordering::Release);
        FN_GET_KEYS.store(GetProcAddress(h, b"XInputGetKeystroke\0".as_ptr()), Ordering::Release);
        FN_ENABLE.store(GetProcAddress(h, b"XInputEnable\0".as_ptr()), Ordering::Release);
        FN_GET_DSOUND.store(GetProcAddress(h, b"XInputGetDSoundAudioDeviceGuids\0".as_ptr()), Ordering::Release);
        FN_GET_AUDIO.store(GetProcAddress(h, b"XInputGetAudioDeviceIds\0".as_ptr()), Ordering::Release);
        REAL_DLL.store(h, Ordering::Release);
    }
}

fn proxy_dir() -> Option<PathBuf> {
    let hmod = OUR_MODULE.load(Ordering::Acquire);
    if hmod.is_null() {
        return None;
    }
    let mut buf = [0u16; 1024];
    let len = unsafe { GetModuleFileNameW(hmod, buf.as_mut_ptr(), buf.len() as DWORD) } as usize;
    if len == 0 || len >= buf.len() {
        return None;
    }
    let dll_path = String::from_utf16_lossy(&buf[..len]);
    let mut p = PathBuf::from(dll_path);
    p.pop();
    Some(p)
}

fn log_proxy(msg: &str) {
    if let Some(mut p) = proxy_dir() {
        p.push("sfv_proxy_debug.log");
        if let Ok(mut f) = OpenOptions::new().create(true).append(true).open(p) {
            let _ = writeln!(f, "{}", msg);
        }
    }
}

fn reload_map_if_needed() {
    let now = unsafe { GetTickCount64() };
    let prev = LAST_RELOAD_MS.load(Ordering::Relaxed);
    if now.saturating_sub(prev) < 500 {
        return;
    }
    if LAST_RELOAD_MS.compare_exchange(prev, now, Ordering::AcqRel, Ordering::Relaxed).is_err() {
        return;
    }

    let Some(mut ini_path) = proxy_dir() else {
        return;
    };
    ini_path.push("sfv_xinput_map.ini");

    if let Ok(text) = fs::read_to_string(&ini_path) {
        for line in text.lines() {
            let line = line.trim();
            if line.is_empty() || line.starts_with('#') || line.starts_with('[') {
                continue;
            }
            if let Some((k, v)) = line.split_once('=') {
                if let (Ok(slot), Ok(val)) = (k.trim().parse::<u32>(), v.trim().parse::<i32>()) {
                    let clamped = if (-1..=3).contains(&val) { val } else { -1 };
                    match slot {
                        0 => SLOT_0.store(clamped, Ordering::Relaxed),
                        1 => SLOT_1.store(clamped, Ordering::Relaxed),
                        2 => SLOT_2.store(clamped, Ordering::Relaxed),
                        3 => SLOT_3.store(clamped, Ordering::Relaxed),
                        _ => {}
                    }
                }
            }
        }
    }
}

#[inline]
fn map_slot(orig: DWORD) -> i32 {
    ensure_backend();
    reload_map_if_needed();
    let mapped = match orig {
        0 => SLOT_0.load(Ordering::Relaxed),
        1 => SLOT_1.load(Ordering::Relaxed),
        2 => SLOT_2.load(Ordering::Relaxed),
        3 => SLOT_3.load(Ordering::Relaxed),
        _ => -1,
    };
    if !LOGGED_INIT.swap(true, Ordering::AcqRel) {
        log_proxy(&format!(
            "First XInput call: orig={} -> mapped={} (map=[{},{},{},{}])",
            orig,
            mapped,
            SLOT_0.load(Ordering::Relaxed),
            SLOT_1.load(Ordering::Relaxed),
            SLOT_2.load(Ordering::Relaxed),
            SLOT_3.load(Ordering::Relaxed),
        ));
    }
    mapped
}

#[no_mangle]
pub extern "system" fn DllMain(hinst: HMODULE, reason: DWORD, _reserved: *mut c_void) -> BOOL {
    if reason == DLL_PROCESS_ATTACH {
        OUR_MODULE.store(hinst, Ordering::Release);
    }
    1
}

#[no_mangle]
pub extern "system" fn XInputGetState(dwUserIndex: DWORD, pState: *mut c_void) -> DWORD {
    let mapped = map_slot(dwUserIndex);
    if mapped < 0 {
        if !pState.is_null() {
            unsafe { std::ptr::write_bytes(pState as *mut u8, 0, 16) };
        }
        return ERROR_DEVICE_NOT_CONNECTED;
    }
    let p = FN_GET_STATE.load(Ordering::Acquire);
    if p.is_null() {
        return ERROR_DEVICE_NOT_CONNECTED;
    }
    let f: extern "system" fn(DWORD, *mut c_void) -> DWORD = unsafe { std::mem::transmute(p) };
    f(mapped as DWORD, pState)
}

#[no_mangle]
pub extern "system" fn XInputGetStateEx(dwUserIndex: DWORD, pState: *mut c_void) -> DWORD {
    let mapped = map_slot(dwUserIndex);
    if mapped < 0 {
        if !pState.is_null() {
            unsafe { std::ptr::write_bytes(pState as *mut u8, 0, 16) };
        }
        return ERROR_DEVICE_NOT_CONNECTED;
    }
    let p = FN_GET_STATE_EX.load(Ordering::Acquire);
    if p.is_null() {
        return ERROR_DEVICE_NOT_CONNECTED;
    }
    let f: extern "system" fn(DWORD, *mut c_void) -> DWORD = unsafe { std::mem::transmute(p) };
    f(mapped as DWORD, pState)
}

#[no_mangle]
pub extern "system" fn XInputSetState(dwUserIndex: DWORD, pVibration: *mut c_void) -> DWORD {
    let mapped = map_slot(dwUserIndex);
    if mapped < 0 {
        return ERROR_DEVICE_NOT_CONNECTED;
    }
    let p = FN_SET_STATE.load(Ordering::Acquire);
    if p.is_null() {
        return ERROR_DEVICE_NOT_CONNECTED;
    }
    let f: extern "system" fn(DWORD, *mut c_void) -> DWORD = unsafe { std::mem::transmute(p) };
    f(mapped as DWORD, pVibration)
}

#[no_mangle]
pub extern "system" fn XInputGetCapabilities(
    dwUserIndex: DWORD,
    dwFlags: DWORD,
    pCapabilities: *mut c_void,
) -> DWORD {
    let mapped = map_slot(dwUserIndex);
    if mapped < 0 {
        if !pCapabilities.is_null() {
            unsafe { std::ptr::write_bytes(pCapabilities as *mut u8, 0, 20) };
        }
        return ERROR_DEVICE_NOT_CONNECTED;
    }
    let p = FN_GET_CAPS.load(Ordering::Acquire);
    if p.is_null() {
        return ERROR_DEVICE_NOT_CONNECTED;
    }
    let f: extern "system" fn(DWORD, DWORD, *mut c_void) -> DWORD = unsafe { std::mem::transmute(p) };
    f(mapped as DWORD, dwFlags, pCapabilities)
}

#[no_mangle]
pub extern "system" fn XInputGetBatteryInformation(
    dwUserIndex: DWORD,
    devType: BYTE,
    pBatteryInformation: *mut c_void,
) -> DWORD {
    let mapped = map_slot(dwUserIndex);
    if mapped < 0 {
        return ERROR_DEVICE_NOT_CONNECTED;
    }
    let p = FN_GET_BATT.load(Ordering::Acquire);
    if p.is_null() {
        return ERROR_DEVICE_NOT_CONNECTED;
    }
    let f: extern "system" fn(DWORD, BYTE, *mut c_void) -> DWORD = unsafe { std::mem::transmute(p) };
    f(mapped as DWORD, devType, pBatteryInformation)
}

#[no_mangle]
pub extern "system" fn XInputGetKeystroke(
    dwUserIndex: DWORD,
    dwReserved: DWORD,
    pKeystroke: *mut c_void,
) -> DWORD {
    let mapped = map_slot(dwUserIndex);
    if mapped < 0 {
        return ERROR_DEVICE_NOT_CONNECTED;
    }
    let p = FN_GET_KEYS.load(Ordering::Acquire);
    if p.is_null() {
        return ERROR_DEVICE_NOT_CONNECTED;
    }
    let f: extern "system" fn(DWORD, DWORD, *mut c_void) -> DWORD = unsafe { std::mem::transmute(p) };
    f(mapped as DWORD, dwReserved, pKeystroke)
}

#[no_mangle]
pub extern "system" fn XInputEnable(enable: BOOL) {
    ensure_backend();
    let p = FN_ENABLE.load(Ordering::Acquire);
    if !p.is_null() {
        let f: extern "system" fn(BOOL) = unsafe { std::mem::transmute(p) };
        f(enable);
    }
}

#[no_mangle]
pub extern "system" fn XInputGetDSoundAudioDeviceGuids(
    dwUserIndex: DWORD,
    pDSoundRenderGuid: *mut c_void,
    pDSoundCaptureGuid: *mut c_void,
) -> DWORD {
    let mapped = map_slot(dwUserIndex);
    if mapped < 0 {
        return ERROR_DEVICE_NOT_CONNECTED;
    }
    let p = FN_GET_DSOUND.load(Ordering::Acquire);
    if p.is_null() {
        return ERROR_DEVICE_NOT_CONNECTED;
    }
    let f: extern "system" fn(DWORD, *mut c_void, *mut c_void) -> DWORD =
        unsafe { std::mem::transmute(p) };
    f(mapped as DWORD, pDSoundRenderGuid, pDSoundCaptureGuid)
}

#[no_mangle]
pub extern "system" fn XInputGetAudioDeviceIds(
    dwUserIndex: DWORD,
    pRenderDeviceId: *mut c_void,
    pRenderCount: *mut c_void,
    pCaptureDeviceId: *mut c_void,
    pCaptureCount: *mut c_void,
) -> DWORD {
    let mapped = map_slot(dwUserIndex);
    if mapped < 0 {
        return ERROR_DEVICE_NOT_CONNECTED;
    }
    let p = FN_GET_AUDIO.load(Ordering::Acquire);
    if p.is_null() {
        return ERROR_DEVICE_NOT_CONNECTED;
    }
    let f: extern "system" fn(DWORD, *mut c_void, *mut c_void, *mut c_void, *mut c_void) -> DWORD =
        unsafe { std::mem::transmute(p) };
    f(
        mapped as DWORD,
        pRenderDeviceId,
        pRenderCount,
        pCaptureDeviceId,
        pCaptureCount,
    )
}
