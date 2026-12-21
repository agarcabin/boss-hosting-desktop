use crate::engine_digest::source_digest;
use serde::Deserialize;
use std::{
    fs, io,
    path::{Path, PathBuf},
    time::{Duration, Instant},
};

const ENGINE_FILES: &[(&str, [u8; 32])] = include!(concat!(env!("OUT_DIR"), "/engine_pair.rs"));
const UPDATE_BUSY: &str = "更新文件正被占用。请关闭此提示，保留 .portable-update 中的备份，等待更新或恢复脚本结束后再启动。";
const INTERRUPTED: &str = "检测到未完成的便携更新。请保留 .portable-update 目录、其中的备份和更新包；关闭此提示后，按 RECOVERY.txt（如有）或原更新脚本的说明完成恢复。";
const MISMATCH: &str = "宿主与安装目录中的托管内核不匹配，或安装文件不完整。请保留原目录、备份与更新包；关闭此提示后，使用同一版本的完整安装包修复，或将完整便携包解压至新目录后启动。";
const UNREADABLE: &str = "无法核实安装目录的更新状态。请保留原目录及备份，确认可读取安装文件后再启动。";

pub(crate) fn executable_directory() -> Option<PathBuf> {
    std::env::current_exe().ok()?.parent().map(Path::to_owned)
}

pub(crate) fn is_development_output(root: &Path) -> bool {
    #[cfg(debug_assertions)]
    {
        // Tauri's debug host runs from <workspace>/target/debug.  Relying only on OUT_DIR
        // ancestry is brittle on Windows when Cargo uses a relocated or canonicalized target
        // directory, and can incorrectly apply the installed-bundle digest check to dev runs.
        if root
            .file_name()
            .is_some_and(|name| name.eq_ignore_ascii_case("debug"))
            && root
                .parent()
                .and_then(Path::file_name)
                .is_some_and(|name| name.eq_ignore_ascii_case("target"))
        {
            return true;
        }
        // Cargo's OUT_DIR is <profile>/build/<crate>/out. Moving a debug host to an
        // installation must not let it search the working directory for a different engine.
        let profile = Path::new(env!("OUT_DIR")).ancestors().nth(3);
        root.canonicalize().ok().is_some_and(|actual| {
            profile.and_then(|dir| dir.canonicalize().ok()).as_ref() == Some(&actual)
        })
    }
    #[cfg(not(debug_assertions))]
    {
        let _ = root;
        false
    }
}

fn marker_exists(path: &Path) -> Result<bool, &'static str> {
    match fs::symlink_metadata(path) {
        Ok(_) => Ok(true),
        Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(false),
        Err(_) => Err(UNREADABLE),
    }
}

fn check_update(root: &Path, timeout: Duration) -> Result<Option<fs::File>, &'static str> {
    let work = root.join(".portable-update");
    let lock = root.join(".portable-update.lock");
    let deadline = Instant::now() + timeout;
    loop {
        if marker_exists(&work.join("RECOVERY.txt"))? {
            return Err(INTERRUPTED);
        }
        let guard = match fs::File::open(&lock) {
            Ok(file) => Some(file),
            Err(e) if e.kind() == io::ErrorKind::NotFound => None,
            // Older updaters asynchronously launch the host before removing pending and
            // releasing their exclusive handle. Never wait on a marker left by a dead script.
            #[cfg(windows)]
            Err(e) if matches!(e.raw_os_error(), Some(32 | 33)) => {
                if Instant::now() >= deadline {
                    return Err(UPDATE_BUSY);
                }
                std::thread::sleep(Duration::from_millis(50));
                continue;
            }
            Err(_) => return Err(UNREADABLE),
        };
        if marker_exists(&work.join("pending"))? || marker_exists(&work.join("RECOVERY.txt"))? {
            return Err(INTERRUPTED);
        }
        return Ok(guard);
    }
}

#[derive(Deserialize)]
struct EngineVersion {
    name: String,
    version: String,
    channel: String,
    epoch: u32,
}

fn packaged_channel() -> &'static str {
    option_env!("BOSS_HOSTING_RELEASE_CHANNEL").unwrap_or(if env!("CARGO_PKG_VERSION").contains('-') {
        "beta"
    } else {
        "stable"
    })
}

fn verify_bundle(root: &Path) -> Result<(), &'static str> {
    #[cfg(all(not(debug_assertions), dev))]
    {
        let _ = root;
        return Err(MISMATCH);
    }
    let engine = root.join("engine");
    let data = fs::read(engine.join("version.json")).map_err(|_| MISMATCH)?;
    let data = data.strip_prefix(b"\xef\xbb\xbf").unwrap_or(&data);
    let info: EngineVersion = serde_json::from_slice(data).map_err(|_| MISMATCH)?;
    if info.name != "boss-hosting-desktop"
        || info.version != env!("CARGO_PKG_VERSION")
        || info.channel != packaged_channel()
        || info.epoch != 2
        || !root.join("runtime/python/python.exe").is_file()
    {
        return Err(MISMATCH);
    }
    for (relative, expected) in ENGINE_FILES {
        if source_digest(&engine.join(relative)).map_err(|_| MISMATCH)? != *expected {
            return Err(MISMATCH);
        }
    }
    Ok(())
}

pub(crate) fn launch(verify_only: bool, start: impl FnOnce()) -> Result<(), &'static str> {
    let root = executable_directory().ok_or(UNREADABLE)?;
    let development = !verify_only && is_development_output(&root);
    launch_from(&root, development, verify_only, start)
}

fn launch_from(
    root: &Path,
    development: bool,
    verify_only: bool,
    start: impl FnOnce(),
) -> Result<(), &'static str> {
    {
        let _update_guard = check_update(root, Duration::from_secs(10))?;
        if !development {
            verify_bundle(root)?;
        }
    }
    if !verify_only {
        start();
    }
    Ok(())
}

pub(crate) fn show_recovery(message: &str) {
    #[cfg(windows)]
    {
        use windows::core::{w, PCWSTR};
        use windows::Win32::UI::WindowsAndMessaging::{MessageBoxW, MB_ICONERROR, MB_OK};
        let text: Vec<u16> = message.encode_utf16().chain(Some(0)).collect();
        unsafe {
            MessageBoxW(
                None,
                PCWSTR(text.as_ptr()),
                w!("招呼托管桌面端已停止启动"),
                MB_OK | MB_ICONERROR,
            );
        }
    }
    #[cfg(not(windows))]
    eprintln!("{message}");
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::cell::Cell;

    struct Install(PathBuf);

    impl Install {
        fn empty() -> Self {
            let dir = std::env::temp_dir().join(format!("host-pair-{:016x}", rand::random::<u64>()));
            fs::create_dir(&dir).unwrap();
            Self(dir)
        }

        fn put(&self, path: &str, bytes: &[u8]) {
            let dest = self.0.join(path);
            fs::create_dir_all(dest.parent().unwrap()).unwrap();
            fs::write(dest, bytes).unwrap();
        }

        fn paired() -> Self {
            let install = Self::empty();
            let source = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../engine");
            for (relative, _) in ENGINE_FILES {
                install.put(&format!("engine/{relative}"), &fs::read(source.join(relative)).unwrap());
            }
            let version = env!("CARGO_PKG_VERSION");
            let metadata = serde_json::json!({
                "name": "boss-hosting-desktop", "version": version, "channel": packaged_channel(), "epoch": 2
            });
            install.put("engine/version.json", format!("\u{feff}{metadata}").as_bytes());
            install.put("runtime/python/python.exe", b"synthetic interpreter");
            install
        }

        // This is the same callback boundary that contains the entire production Tauri,
        // business and sidecar startup. Test files are never executed.
        fn direct_launch(&self) -> Result<(), &'static str> {
            let entered = Cell::new(false);
            let result = launch_from(&self.0, false, false, || entered.set(true));
            assert_eq!(entered.get(), result.is_ok());
            result
        }
    }

    impl Drop for Install {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    #[test]
    fn both_layouts_accept_staged_metadata_newlines_and_runtime_caches() {
        let install = Install::paired();
        install.put(".portable-update.lock", b"");
        install.put("engine/__pycache__/updater.mock.pyc", b"generated");
        install.put("engine/_vendor/comtypes/gen/local.py", b"generated");
        let server = "engine/hosting_sidecar/server.py";
        let text = fs::read_to_string(install.0.join(server)).unwrap();
        install.put(server, text.replace("\r\n", "\n").as_bytes());
        assert_eq!(install.direct_launch(), Ok(()));
        install.put("uninstall.exe", b"synthetic NSIS layout");
        assert_eq!(install.direct_launch(), Ok(()));
        launch_from(&install.0, false, true, || panic!("probe started the app")).unwrap();
    }

    #[test]
    fn direct_launch_rejects_mixed_engine_with_and_without_a_current_manifest() {
        let install = Install::paired();
        let manifest = fs::read(install.0.join("engine/version.json")).unwrap();
        let old = String::from_utf8(manifest.clone()).unwrap().replace(env!("CARGO_PKG_VERSION"), "0.0.2-beta.20");
        install.put("engine/version.json", old.as_bytes());
        assert_eq!(install.direct_launch(), Err(MISMATCH));
        install.put("engine/version.json", &manifest);
        install.put("engine/adapters/boss_electron.py", b"# synthetic older business module\n");
        assert_eq!(install.direct_launch(), Err(MISMATCH));
    }

    #[test]
    fn a_stale_pending_or_recovery_alone_blocks_and_preserves_backups() {
        let install = Install::paired();
        install.put(".portable-update/previous.exe", b"old host");
        install.put(".portable-update/previous-engine/hosting_sidecar/server.py", b"old engine");
        for marker in ["pending", "RECOVERY.txt"] {
            let relative = format!(".portable-update/{marker}");
            install.put(&relative, b"");
            assert_eq!(install.direct_launch(), Err(INTERRUPTED));
            assert!(install.0.join(&relative).exists());
            assert_eq!(fs::read(install.0.join(".portable-update/previous.exe")).unwrap(), b"old host");
            assert_eq!(fs::read(install.0.join(".portable-update/previous-engine/hosting_sidecar/server.py")).unwrap(), b"old engine");
            fs::remove_file(install.0.join(relative)).unwrap();
        }
    }

    #[test]
    fn only_the_development_output_may_start_without_a_bundle() {
        let install = Install::empty();
        assert!(!is_development_output(&install.0));
        assert_eq!(install.direct_launch(), Err(MISMATCH));
        #[cfg(debug_assertions)]
        assert!(is_development_output(Path::new(env!("OUT_DIR")).ancestors().nth(3).unwrap()));
        let entered = Cell::new(false);
        launch_from(&install.0, true, false, || entered.set(true)).unwrap();
        assert!(entered.get());
        install.put(".portable-update/pending", b"");
        assert_eq!(launch_from(&install.0, true, false, || panic!("started in recovery")), Err(INTERRUPTED));
    }

    #[cfg(windows)]
    #[test]
    fn waits_for_both_async_relaunch_orders_and_rechecks_after_a_failed_handoff() {
        use std::os::windows::fs::OpenOptionsExt;
        use std::thread;
        let install = Install::paired();
        for (pending_at_launch, recovery_on_unlock) in [(true, false), (false, false), (false, true)] {
            let lock = fs::OpenOptions::new().write(true).create(true).truncate(false).share_mode(0)
                .open(install.0.join(".portable-update.lock")).unwrap();
            if pending_at_launch {
                install.put(".portable-update/pending", b"");
            }
            assert_eq!(check_update(&install.0, Duration::ZERO).unwrap_err(), UPDATE_BUSY);
            thread::scope(|scope| {
                let root = &install.0;
                scope.spawn(move || {
                    thread::sleep(Duration::from_millis(100));
                    if pending_at_launch {
                        fs::remove_file(root.join(".portable-update/pending")).unwrap();
                    }
                    if recovery_on_unlock {
                        fs::write(root.join(".portable-update/RECOVERY.txt"), b"keep backups").unwrap();
                    }
                    drop(lock);
                });
                let expected = if recovery_on_unlock { Err(INTERRUPTED) } else { Ok(()) };
                assert_eq!(install.direct_launch(), expected);
            });
        }
    }
}
