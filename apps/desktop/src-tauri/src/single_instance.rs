//! Single-instance mutex guard and legacy Skill/Runner mutex conflict detection.

pub const PRIMARY_MUTEX_NAME: &str = "Local\\BossHostingDesktop_SingleInstance";
/// Named auto-reset event signaled by a second launch so the running primary instance
/// immediately restores, clamps, and focuses its main/login window.
pub const ACTIVATE_EVENT_NAME: &str = "Local\\BossHostingDesktop_ActivateWindow";

/// Known legacy mutex names from earlier recruiting / boss-hosting tooling.
pub const LEGACY_MUTEX_NAMES: &[&str] = &[
    "Local\\BossHosting_SingleInstance",
    "Local\\BossHosting_Runner",
    "Local\\BossHosting_AutoReply",
    "Local\\Recruiting_Greetings",
    "Local\\Recruiting_Runner",
    "Local\\Recruiting_AutoReply",
];

#[cfg(windows)]
mod imp {
    use super::{ACTIVATE_EVENT_NAME, LEGACY_MUTEX_NAMES, PRIMARY_MUTEX_NAME};
    use std::ffi::c_void;
    use std::sync::Mutex;
    use std::thread::JoinHandle;
    use std::time::Duration;
    use windows::core::PCWSTR;
    use windows::Win32::Foundation::{
        CloseHandle, GetLastError, ERROR_ALREADY_EXISTS, HANDLE, WAIT_EVENT, WAIT_OBJECT_0,
    };
    use windows::Win32::System::Threading::{
        CreateEventW, CreateMutexW, OpenEventW, OpenMutexW, ReleaseMutex, SetEvent,
        WaitForMultipleObjects, EVENT_MODIFY_STATE, INFINITE, SYNCHRONIZATION_ACCESS_RIGHTS,
    };
    use windows::Win32::UI::WindowsAndMessaging::{AllowSetForegroundWindow, ASFW_ANY};

    const SYNCHRONIZE_ACCESS: SYNCHRONIZATION_ACCESS_RIGHTS =
        SYNCHRONIZATION_ACCESS_RIGHTS(0x0010_0000);

    fn to_wide_null(s: &str) -> Vec<u16> {
        s.encode_utf16().chain(std::iter::once(0)).collect()
    }

    pub fn signal_existing_instance_activate_named(event_name: &str) -> bool {
        let wide = to_wide_null(event_name);
        unsafe {
            let _ = AllowSetForegroundWindow(ASFW_ANY);
            for attempt in 0..2 {
                if let Ok(ev) = OpenEventW(EVENT_MODIFY_STATE, false, PCWSTR(wide.as_ptr())) {
                    let signaled = SetEvent(ev).is_ok();
                    let _ = CloseHandle(ev);
                    if signaled {
                        return true;
                    }
                }
                if attempt == 0 {
                    std::thread::sleep(Duration::from_millis(120));
                }
            }
        }
        false
    }

    pub struct SingleInstanceGuard {
        handle: HANDLE,
        activate_event: Option<HANDLE>,
        stop_event: Option<HANDLE>,
        listener: Mutex<Option<JoinHandle<()>>>,
    }

    // SAFETY: Win32 mutex/event handles are process-global kernel handles safe to hold across threads.
    unsafe impl Send for SingleInstanceGuard {}
    unsafe impl Sync for SingleInstanceGuard {}

    impl SingleInstanceGuard {
        /// Acquire the primary single-instance named mutex.
        /// Returns `Ok(Some(guard))` if we are the primary instance, or `Ok(None)` if another
        /// instance of Boss Hosting Desktop is already running (after signaling it to wake).
        pub fn acquire() -> Result<Option<Self>, String> {
            Self::acquire_named(PRIMARY_MUTEX_NAME, ACTIVATE_EVENT_NAME)
        }

        pub(crate) fn acquire_named(mutex_name: &str, event_name: &str) -> Result<Option<Self>, String> {
            let wide = to_wide_null(mutex_name);
            unsafe {
                let handle = CreateMutexW(None, false, PCWSTR(wide.as_ptr()))
                    .map_err(|e| format!("CreateMutexW failed: {e}"))?;
                if GetLastError() == ERROR_ALREADY_EXISTS {
                    let _ = CloseHandle(handle);
                    let _ = signal_existing_instance_activate_named(event_name);
                    return Ok(None);
                }
                let ev_wide = to_wide_null(event_name);
                let activate_event = CreateEventW(None, false, false, PCWSTR(ev_wide.as_ptr())).ok();
                let stop_event = CreateEventW(None, true, false, PCWSTR::null()).ok();
                Ok(Some(Self {
                    handle,
                    activate_event,
                    stop_event,
                    listener: Mutex::new(None),
                }))
            }
        }

        /// Spawn a background listener that invokes `on_activate` whenever a second launch
        /// signals the named activation event.
        pub fn start_activation_listener<F>(&self, on_activate: F)
        where
            F: Fn() + Send + 'static,
        {
            let (Some(act), Some(stop)) = (self.activate_event, self.stop_event) else {
                return;
            };
            let Ok(mut slot) = self.listener.lock() else {
                return;
            };
            if slot.is_some() {
                return;
            }
            let act_raw = act.0 as isize;
            let stop_raw = stop.0 as isize;
            let handle = std::thread::Builder::new()
                .name("boss-single-instance-activate".to_string())
                .spawn(move || unsafe {
                    let handles = [
                        HANDLE(act_raw as *mut c_void),
                        HANDLE(stop_raw as *mut c_void),
                    ];
                    let stop_signaled = WAIT_EVENT(WAIT_OBJECT_0.0 + 1);
                    loop {
                        let wait = WaitForMultipleObjects(&handles, false, INFINITE);
                        if wait == WAIT_OBJECT_0 {
                            on_activate();
                        } else if wait == stop_signaled {
                            break;
                        } else {
                            break;
                        }
                    }
                })
                .ok();
            *slot = handle;
        }
    }

    impl Drop for SingleInstanceGuard {
        fn drop(&mut self) {
            if let Some(stop) = self.stop_event {
                unsafe {
                    let _ = SetEvent(stop);
                }
            }
            if let Ok(mut slot) = self.listener.lock() {
                if let Some(join) = slot.take() {
                    let _ = join.join();
                }
            }
            if let Some(ev) = self.activate_event.take() {
                unsafe {
                    let _ = CloseHandle(ev);
                }
            }
            if let Some(stop) = self.stop_event.take() {
                unsafe {
                    let _ = CloseHandle(stop);
                }
            }
            if !self.handle.is_invalid() {
                unsafe {
                    let _ = ReleaseMutex(self.handle);
                    let _ = CloseHandle(self.handle);
                }
            }
        }
    }

    /// Probe whether any legacy `Local\Recruiting_*` or `Local\BossHosting_*` mutex is
    /// currently held by another process so the UI can warn and block concurrent automation.
    pub fn detect_legacy_conflicts() -> Vec<String> {
        let mut active = Vec::new();
        for &name in LEGACY_MUTEX_NAMES {
            let wide = to_wide_null(name);
            unsafe {
                if let Ok(handle) = OpenMutexW(SYNCHRONIZE_ACCESS, false, PCWSTR(wide.as_ptr())) {
                    let _ = CloseHandle(handle);
                    active.push(name.to_string());
                }
            }
        }
        active
    }
}

#[cfg(not(windows))]
mod imp {
    pub struct SingleInstanceGuard;

    impl SingleInstanceGuard {
        pub fn acquire() -> Result<Option<Self>, String> {
            Ok(Some(Self))
        }

        pub fn start_activation_listener<F>(&self, _on_activate: F)
        where
            F: Fn() + Send + 'static,
        {
        }
    }

    pub fn detect_legacy_conflicts() -> Vec<String> {
        Vec::new()
    }
}

pub use imp::{detect_legacy_conflicts, SingleInstanceGuard};

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_mutex_constants_well_formed() {
        assert!(PRIMARY_MUTEX_NAME.starts_with("Local\\"));
        assert!(ACTIVATE_EVENT_NAME.starts_with("Local\\"));
        assert_ne!(PRIMARY_MUTEX_NAME, ACTIVATE_EVENT_NAME);
        assert!(!LEGACY_MUTEX_NAMES.contains(&PRIMARY_MUTEX_NAME));
        assert!(LEGACY_MUTEX_NAMES
            .iter()
            .all(|name| name.starts_with("Local\\Recruiting_")
                || name.starts_with("Local\\BossHosting_")));
    }

    #[cfg(windows)]
    #[test]
    fn test_second_instance_signals_primary_activation_listener() {
        use std::sync::{mpsc, Arc};
        use std::time::Duration;

        let nonce = rand::random::<u64>();
        let mutex_name = format!("Local\\BossHostingDesktop_TestMutex_{nonce:016x}");
        let event_name = format!("Local\\BossHostingDesktop_TestActivate_{nonce:016x}");

        let primary = SingleInstanceGuard::acquire_named(&mutex_name, &event_name)
            .expect("primary acquire should succeed")
            .expect("first instance must hold mutex");

        let (tx, rx) = mpsc::channel();
        let tx = Arc::new(std::sync::Mutex::new(tx));
        primary.start_activation_listener(move || {
            if let Ok(sender) = tx.lock() {
                let _ = sender.send(());
            }
        });

        let second = SingleInstanceGuard::acquire_named(&mutex_name, &event_name)
            .expect("second acquire should not error");
        assert!(second.is_none(), "second instance must detect existing mutex");
        rx.recv_timeout(Duration::from_secs(2))
            .expect("second instance must wake primary activation listener");

        drop(primary);
    }
}
