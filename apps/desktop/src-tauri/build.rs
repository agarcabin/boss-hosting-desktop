#[path = "src/engine_digest.rs"]
mod engine_digest;

use std::{env, fmt::Write, fs, io, path::Path};

fn collect_engine_sources(root: &Path, dir: &Path, entries: &mut Vec<String>) -> io::Result<()> {
    for entry in fs::read_dir(dir)? {
        let entry = entry?;
        let path = entry.path();
        let kind = entry.file_type()?;
        if kind.is_dir() {
            // comtypes may regenerate its wrappers. User and interpreter caches are mutable.
            if !matches!(
                entry.file_name().to_str(),
                Some("_vendor" | "__pycache__" | ".pytest_cache")
            ) {
                collect_engine_sources(root, &path, entries)?;
            }
        } else if kind.is_file()
            && matches!(
                path.extension().and_then(|s| s.to_str()),
                Some("py" | "ps1" | "json" | "txt")
            )
        {
            let relative = path.strip_prefix(root).unwrap().to_str().unwrap().replace('\\', "/");
            // Packaging rewrites this metadata; startup validates its fields separately.
            if relative != "version.json" {
                entries.push(relative);
            }
        }
    }
    Ok(())
}

fn embed_engine_pair() -> io::Result<()> {
    let root = Path::new("../../../engine");
    println!("cargo:rerun-if-changed={}", root.display());
    println!("cargo:rerun-if-changed=src/engine_digest.rs");
    println!("cargo:rerun-if-changed=build.rs");
    let mut entries = Vec::new();
    collect_engine_sources(root, root, &mut entries)?;
    entries.sort();
    for required in ["hosting_sidecar/server.py", "updater.py"] {
        assert!(
            entries.iter().any(|entry| entry == required),
            "missing {required}"
        );
    }
    let mut source = String::from("&[\n");
    for relative in entries {
        let digest = engine_digest::source_digest(&root.join(&relative))?;
        writeln!(&mut source, "({relative:?}, {digest:?}),").unwrap();
    }
    source.push(']');
    let out = env::var_os("OUT_DIR").unwrap();
    fs::write(Path::new(&out).join("engine_pair.rs"), source)
}

fn verify_release_frontend_bundle() {
    let is_release = env::var("PROFILE").as_deref() == Ok("release");
    let is_dev_protocol = env::var("DEP_TAURI_DEV").as_deref() == Ok("true");
    if is_release && is_dev_protocol {
        panic!(
            "Release builds MUST enable `--features custom-protocol` (or `tauri/custom-protocol` / `npx tauri build`) so frontend assets from ../dist are embedded instead of pointing WebView2 at http://localhost:1420"
        );
    }
    if !is_dev_protocol {
        let dist = Path::new("../dist");
        let index_html = dist.join("index.html");
        let assets_dir = dist.join("assets");
        println!("cargo:rerun-if-changed={}", index_html.display());
        println!("cargo:rerun-if-changed={}", assets_dir.display());
        assert!(
            index_html.is_file(),
            "custom-protocol build requires built frontend index at {}",
            index_html.display()
        );
        let has_js_bundle = fs::read_dir(&assets_dir)
            .ok()
            .into_iter()
            .flatten()
            .flatten()
            .any(|entry| {
                let p = entry.path();
                p.is_file()
                    && p.extension().and_then(|e| e.to_str()) == Some("js")
                    && entry.metadata().map(|m| m.len() > 0).unwrap_or(false)
            });
        assert!(
            has_js_bundle,
            "custom-protocol build requires non-empty JS bundle under {}",
            assets_dir.display()
        );
    }
}

fn main() {
    embed_engine_pair().expect("could not bind host to its engine sources");
    verify_release_frontend_bundle();
    #[cfg(target_os = "windows")]
    {
        let windows = tauri_build::WindowsAttributes::new()
            .app_manifest(include_str!("app.manifest"));
        let attrs = tauri_build::Attributes::new().windows_attributes(windows);
        tauri_build::try_build(attrs).expect("failed to run tauri-build");
    }

    #[cfg(not(target_os = "windows"))]
    {
        tauri_build::build();
    }
}
