//! Single-instance mutex guard and legacy Skill/Runner mutex conflict detection.

pub const PRIMARY_MUTEX_NAME: &str = "Local\\BossHostingDesktop_SingleInstance";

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
    use super::{LEGACY_MUTEX_NAMES, PRIMARY_MUTEX_NAME};
    use windows::core::PCWSTR;
    use windows::Win32::Foundation::{CloseHandle, GetLastError, ERROR_ALREADY_EXISTS, HANDLE};
    use windows::Win32::System::Threading::{
        CreateMutexW, OpenMutexW, ReleaseMutex, SYNCHRONIZATION_ACCESS_RIGHTS,
    };

    const SYNCHRONIZE_ACCESS: SYNCHRONIZATION_ACCESS_RIGHTS =
        SYNCHRONIZATION_ACCESS_RIGHTS(0x0010_0000);

    fn to_wide_null(s: &str) -> Vec<u16> {
        s.encode_utf16().chain(std::iter::once(0)).collect()
    }

    pub struct SingleInstanceGuard {
        handle: HANDLE,
    }

    // SAFETY: Win32 mutex handles are process-global kernel handles safe to hold across threads.
    unsafe impl Send for SingleInstanceGuard {}
    unsafe impl Sync for SingleInstanceGuard {}

    impl SingleInstanceGuard {
        /// Acquire the primary single-instance named mutex.
        /// Returns `Ok(Some(guard))` if we are the primary instance, or `Ok(None)` if another
        /// instance of Boss Hosting Desktop is already running.
        pub fn acquire() -> Result<Option<Self>, String> {
            let wide = to_wide_null(PRIMARY_MUTEX_NAME);
            unsafe {
                let handle = CreateMutexW(None, false, PCWSTR(wide.as_ptr()))
                    .map_err(|e| format!("CreateMutexW failed: {e}"))?;
                if GetLastError() == ERROR_ALREADY_EXISTS {
                    let _ = CloseHandle(handle);
                    return Ok(None);
                }
                Ok(Some(Self { handle }))
            }
        }
    }

    impl Drop for SingleInstanceGuard {
        fn drop(&mut self) {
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
        assert!(!LEGACY_MUTEX_NAMES.contains(&PRIMARY_MUTEX_NAME));
        assert!(LEGACY_MUTEX_NAMES
            .iter()
            .all(|name| name.starts_with("Local\\Recruiting_")
                || name.starts_with("Local\\BossHosting_")));
    }
}
