use serde::Deserialize;
use sha2::{Digest, Sha256};
use std::env;
use std::fs::{self, File, OpenOptions};
use std::io::{Read, Write};
use std::os::unix::fs::PermissionsExt;
use std::os::unix::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::thread;
use std::time::{Duration, Instant, UNIX_EPOCH};

#[derive(Deserialize)]
struct PythonRuntimeProfile {
    version: String,
    framework_version: String,
    url: String,
    sha256: String,
    installer_identity: String,
}

fn user_home() -> PathBuf {
    if let Ok(raw) = env::var("PHOTO_STEWARD_USER_HOME") {
        if !raw.trim().is_empty() {
            return PathBuf::from(raw);
        }
    }
    if let Ok(raw) = env::var("HOME") {
        if let Some(idx) = raw.find("/.gemini") {
            let prefix = &raw[..idx];
            if prefix.starts_with("/Users/") || prefix.starts_with("/home/") {
                return PathBuf::from(prefix);
            }
        }
        if !raw.trim().is_empty() {
            return PathBuf::from(raw);
        }
    }
    PathBuf::from("/tmp")
}

fn is_executable_file(path: &Path) -> bool {
    match fs::metadata(path) {
        Ok(meta) => meta.is_file() && (meta.permissions().mode() & 0o111 != 0),
        Err(_) => false,
    }
}

fn file_stamp(path: &Path) -> Option<String> {
    let canonical = fs::canonicalize(path).ok()?;
    let meta = fs::metadata(&canonical).ok()?;
    let mtime = meta
        .modified()
        .ok()?
        .duration_since(UNIX_EPOCH)
        .ok()?
        .as_secs();
    Some(format!("{}:{}:{}", canonical.display(), meta.len(), mtime))
}

fn cache_file_path(home: &Path) -> PathBuf {
    home.join(".opl")
        .join("toolchain")
        .join(".photo-steward-python-v1.cache")
}

fn load_cached_python(home: &Path) -> Option<PathBuf> {
    if env::var("PHOTO_STEWARD_MANAGED_PYTHON").is_ok() {
        return None;
    }
    let cache_path = cache_file_path(home);
    let text = fs::read_to_string(cache_path).ok()?;
    let mut lines = text.lines();
    let cand_str = lines.next()?.trim();
    let expected_stamp = lines.next()?.trim();
    let cand = PathBuf::from(cand_str);
    if !is_executable_file(&cand) {
        return None;
    }
    let actual_stamp = file_stamp(&cand)?;
    if actual_stamp == expected_stamp {
        Some(cand)
    } else {
        None
    }
}

fn save_cached_python(home: &Path, cand: &Path) {
    if env::var("PHOTO_STEWARD_MANAGED_PYTHON").is_ok() {
        return;
    }
    let Some(stamp) = file_stamp(cand) else {
        return;
    };
    let cache_path = cache_file_path(home);
    if let Some(parent) = cache_path.parent() {
        let _ = fs::create_dir_all(parent);
    }
    let tmp = cache_path.with_extension(format!("tmp.{}", std::process::id()));
    if let Ok(mut f) = OpenOptions::new()
        .create(true)
        .write(true)
        .truncate(true)
        .open(&tmp)
    {
        if writeln!(f, "{}\n{}", cand.display(), stamp).is_ok() && f.sync_all().is_ok() {
            let _ = fs::rename(&tmp, &cache_path);
            return;
        }
    }
    let _ = fs::remove_file(&tmp);
}

fn run_with_timeout(mut cmd: Command, timeout: Duration) -> Result<bool, String> {
    cmd.stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null());
    let mut child = cmd.spawn().map_err(|e| e.to_string())?;
    let start = Instant::now();
    loop {
        match child.try_wait() {
            Ok(Some(status)) => return Ok(status.success()),
            Ok(None) => {
                if start.elapsed() >= timeout {
                    let _ = child.kill();
                    let _ = child.wait();
                    return Ok(false);
                }
                thread::sleep(Duration::from_millis(15));
            }
            Err(e) => return Err(e.to_string()),
        }
    }
}

fn verify_python_candidate(cand: &Path) -> bool {
    if !is_executable_file(cand) {
        return false;
    }
    let mut cmd = Command::new(cand);
    cmd.env("PYTHONNOUSERSITE", "1")
        .env("PYTHONDONTWRITEBYTECODE", "1")
        .args([
            "-c",
            "import sys, sqlite3, tomllib; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)",
        ]);
    matches!(run_with_timeout(cmd, Duration::from_secs(5)), Ok(true))
}

fn candidate_python_paths(home: &Path) -> Vec<PathBuf> {
    if let Ok(explicit) = env::var("PHOTO_STEWARD_MANAGED_PYTHON") {
        let trimmed = explicit.trim();
        if !trimmed.is_empty() {
            return vec![PathBuf::from(trimmed)];
        }
    }

    let mut cands = vec![
        home.join("Library/Application Support/OPL/runtime/current/python/bin/python3"),
        home.join("Library/Application Support/opl-studio/runtime/current/python/bin/python3"),
        home.join(".opl/toolchain/python-3.13/Python.framework/Versions/3.13/bin/python3.13"),
        home.join(".opl/toolchain/python-3.13/Python.framework/Versions/3.13/bin/python3"),
    ];

    let toolchain_dir = home.join(".opl/toolchain");
    if let Ok(entries) = fs::read_dir(&toolchain_dir) {
        let mut names: Vec<String> = entries
            .flatten()
            .filter_map(|e| e.file_name().into_string().ok())
            .filter(|n| n.starts_with("python-"))
            .collect();
        names.sort_by(|a, b| b.cmp(a));
        for name in names {
            cands.push(toolchain_dir.join(&name).join("bin/python3"));
        }
    }

    cands.extend([
        PathBuf::from("/opt/homebrew/bin/python3"),
        PathBuf::from("/usr/local/bin/python3"),
        PathBuf::from("/Library/Frameworks/Python.framework/Versions/3.13/bin/python3"),
        PathBuf::from("/Library/Frameworks/Python.framework/Versions/3.12/bin/python3"),
        PathBuf::from("/Library/Frameworks/Python.framework/Versions/3.11/bin/python3"),
        // Probe the real Xcode Command Line Tools framework binary directly rather than /usr/bin/python3
        // so clean consumer Macs without CLT never see a macOS developer-tools install prompt.
        PathBuf::from(
            "/Library/Developer/CommandLineTools/Library/Frameworks/Python3.framework/Versions/Current/bin/python3",
        ),
    ]);
    cands
}

fn resolve_existing_python(home: &Path) -> Option<PathBuf> {
    if let Some(cached) = load_cached_python(home) {
        return Some(cached);
    }
    for cand in candidate_python_paths(home) {
        if verify_python_candidate(&cand) {
            save_cached_python(home, &cand);
            return Some(cand);
        }
    }
    None
}

fn sha256_file(path: &Path) -> Result<String, String> {
    let mut file = File::open(path).map_err(|e| format!("open {}: {e}", path.display()))?;
    let mut hasher = Sha256::new();
    let mut buf = [0u8; 65536];
    loop {
        let n = file.read(&mut buf).map_err(|e| e.to_string())?;
        if n == 0 {
            break;
        }
        hasher.update(&buf[..n]);
    }
    Ok(format!("{:x}", hasher.finalize()))
}

struct FlockGuard {
    _file: File,
}

impl FlockGuard {
    fn acquire(lock_path: &Path) -> Result<Self, String> {
        if let Some(parent) = lock_path.parent() {
            fs::create_dir_all(parent).map_err(|e| e.to_string())?;
        }
        let file = OpenOptions::new()
            .create(true)
            .read(true)
            .write(true)
            .truncate(false)
            .open(lock_path)
            .map_err(|e| format!("open lock {}: {e}", lock_path.display()))?;
        #[cfg(unix)]
        {
            use std::os::unix::io::AsRawFd;
            let rc = unsafe { libc::flock(file.as_raw_fd(), libc::LOCK_EX) };
            if rc != 0 {
                return Err("failed to acquire toolchain flock".to_string());
            }
        }
        Ok(Self { _file: file })
    }
}

fn is_macho(path: &Path) -> bool {
    let Ok(meta) = fs::symlink_metadata(path) else {
        return false;
    };
    if !meta.is_file() || meta.file_type().is_symlink() {
        return false;
    }
    let Ok(mut f) = File::open(path) else {
        return false;
    };
    let mut magic = [0u8; 4];
    if f.read_exact(&mut magic).is_err() {
        return false;
    }
    matches!(
        &magic,
        b"\xfe\xed\xfa\xce"
            | b"\xce\xfa\xed\xfe"
            | b"\xfe\xed\xfa\xcf"
            | b"\xcf\xfa\xed\xfe"
            | b"\xca\xfe\xba\xbe"
            | b"\xbe\xba\xfe\xca"
            | b"\xca\xfe\xba\xbf"
            | b"\xbf\xba\xfe\xca"
    )
}

fn relocate_macho_tree(root: &Path) -> Result<(), String> {
    let prefix = "/Library/Frameworks/Python.framework/";
    let mut stack = vec![root.to_path_buf()];
    while let Some(dir) = stack.pop() {
        let Ok(entries) = fs::read_dir(&dir) else {
            continue;
        };
        for entry in entries.flatten() {
            let p = entry.path();
            let Ok(meta) = fs::symlink_metadata(&p) else {
                continue;
            };
            if meta.file_type().is_symlink() {
                continue;
            }
            if meta.is_dir() {
                stack.push(p);
                continue;
            }
            if !is_macho(&p) {
                continue;
            }
            let out = Command::new("/usr/bin/otool")
                .arg("-L")
                .arg(&p)
                .output()
                .map_err(|e| format!("otool failed: {e}"))?;
            let stdout = String::from_utf8_lossy(&out.stdout);
            let parent = p.parent().unwrap_or(root);
            for line in stdout.lines() {
                let trimmed = line.trim();
                if let Some(rest) = trimmed.strip_prefix(prefix) {
                    if let Some(rel_part) = rest.split_whitespace().next() {
                        let old_ref = format!("{prefix}{rel_part}");
                        let target = root.join(rel_part);
                        if let Some(rel_to_parent) = diff_paths(&target, parent) {
                            let new_ref = format!("@loader_path/{}", rel_to_parent.display());
                            let _ = Command::new("/usr/bin/install_name_tool")
                                .args(["-change", &old_ref, &new_ref])
                                .arg(&p)
                                .stdout(Stdio::null())
                                .stderr(Stdio::null())
                                .status();
                        }
                    }
                }
            }
            let _ = Command::new("/usr/bin/codesign")
                .args(["--force", "--sign", "-"])
                .arg(&p)
                .stdout(Stdio::null())
                .stderr(Stdio::null())
                .status();
        }
    }
    Ok(())
}

fn diff_paths(path: &Path, base: &Path) -> Option<PathBuf> {
    let path_comps: Vec<_> = path.components().collect();
    let base_comps: Vec<_> = base.components().collect();
    let common = path_comps
        .iter()
        .zip(base_comps.iter())
        .take_while(|(a, b)| a == b)
        .count();
    if common == 0 {
        return None;
    }
    let mut result = PathBuf::new();
    for _ in common..base_comps.len() {
        result.push("..");
    }
    for comp in &path_comps[common..] {
        result.push(comp.as_os_str());
    }
    Some(result)
}

fn bootstrap_official_python(home: &Path, runtime_root: &Path) -> Result<PathBuf, String> {
    if env::var("PHOTO_STEWARD_NO_BOOTSTRAP")
        .map(|v| v == "1" || v.eq_ignore_ascii_case("true"))
        .unwrap_or(false)
    {
        return Err("Python 3.11+ runtime not found and bootstrap is disabled".to_string());
    }
    let profile_path = runtime_root.join("python-runtime.json");
    let raw = fs::read_to_string(&profile_path)
        .map_err(|e| format!("cannot read {}: {e}", profile_path.display()))?;
    let profile: PythonRuntimeProfile =
        serde_json::from_str(&raw).map_err(|e| format!("invalid python-runtime.json: {e}"))?;

    let toolchain_root = home.join(".opl/toolchain");
    let lock_path = toolchain_root.join(".photo-steward-python.lock");
    let _lock = FlockGuard::acquire(&lock_path)?;

    if let Some(found) = resolve_existing_python(home) {
        return Ok(found);
    }

    let install_dir = toolchain_root.join(format!("python-{}", profile.framework_version));
    let staging = toolchain_root.join(format!(
        ".staging-python-{}-{}",
        profile.framework_version,
        std::process::id()
    ));
    let _ = fs::remove_dir_all(&staging);
    fs::create_dir_all(&staging).map_err(|e| e.to_string())?;

    let pkg_path = staging.join("python-official.pkg");
    let curl_status = Command::new("/usr/bin/curl")
        .args([
            "-fLSs",
            "--proto",
            "=https",
            "--connect-timeout",
            "15",
            "--max-time",
            "300",
            "--retry",
            "2",
            &profile.url,
            "-o",
        ])
        .arg(&pkg_path)
        .status()
        .map_err(|e| format!("curl failed: {e}"))?;
    if !curl_status.success() {
        let _ = fs::remove_dir_all(&staging);
        return Err("failed to download official Python runtime package".to_string());
    }

    let digest = sha256_file(&pkg_path)?;
    if !digest.eq_ignore_ascii_case(&profile.sha256) {
        let _ = fs::remove_dir_all(&staging);
        return Err(format!(
            "official Python package SHA-256 mismatch: expected {}, got {}",
            profile.sha256, digest
        ));
    }

    let sig_out = Command::new("/usr/sbin/pkgutil")
        .args(["--check-signature"])
        .arg(&pkg_path)
        .output()
        .map_err(|e| format!("pkgutil signature check failed: {e}"))?;
    let sig_text = String::from_utf8_lossy(&sig_out.stdout);
    if !sig_text.contains(&profile.installer_identity)
        || !sig_text.contains("trusted by the Apple notary service")
    {
        let _ = fs::remove_dir_all(&staging);
        return Err("official Python installer signature verification failed".to_string());
    }

    let expanded = staging.join("expanded");
    let expand_status = Command::new("/usr/sbin/pkgutil")
        .arg("--expand-full")
        .arg(&pkg_path)
        .arg(&expanded)
        .status()
        .map_err(|e| format!("pkgutil expand failed: {e}"))?;
    if !expand_status.success() {
        let _ = fs::remove_dir_all(&staging);
        return Err("failed to expand official Python package".to_string());
    }
    let _ = fs::remove_file(&pkg_path);

    let payload = expanded.join("Python_Framework.pkg/Payload");
    let staged_final = staging.join("install");
    fs::create_dir_all(&staged_final).map_err(|e| e.to_string())?;
    let dest_fw = staged_final.join("Python.framework");
    let ditto_status = Command::new("/usr/bin/ditto")
        .arg(&payload)
        .arg(&dest_fw)
        .status()
        .map_err(|e| format!("ditto failed: {e}"))?;
    if !ditto_status.success() {
        let _ = fs::remove_dir_all(&staging);
        return Err("failed to stage Python.framework".to_string());
    }
    let _ = fs::remove_dir_all(&expanded);

    let ver_root = dest_fw.join("Versions").join(&profile.framework_version);
    let py_lib = ver_root
        .join("lib")
        .join(format!("python{}", profile.framework_version));
    for prune in [
        ver_root.join("Headers"),
        ver_root.join("include"),
        ver_root.join("Frameworks"),
        ver_root.join("share"),
        py_lib.join("test"),
        py_lib.join("idlelib"),
        py_lib.join("tkinter"),
        py_lib.join("ensurepip"),
        py_lib.join("turtledemo"),
        py_lib.join("site-packages"),
    ] {
        let _ = fs::remove_file(&prune);
        let _ = fs::remove_dir_all(&prune);
    }
    let _ = fs::create_dir_all(py_lib.join("site-packages"));
    relocate_macho_tree(&dest_fw)?;

    let staged_bin = dest_fw
        .join("Versions")
        .join(&profile.framework_version)
        .join("bin")
        .join(format!("python{}", profile.framework_version));
    if !verify_python_candidate(&staged_bin) {
        let _ = fs::remove_dir_all(&staging);
        return Err(format!(
            "hydrated Python {} failed self-check",
            profile.version
        ));
    }

    if install_dir.exists() {
        let _ = fs::remove_dir_all(&install_dir);
    }
    fs::rename(&staged_final, &install_dir).map_err(|e| e.to_string())?;
    let _ = fs::remove_dir_all(&staging);

    let final_bin = install_dir
        .join("Python.framework/Versions")
        .join(&profile.framework_version)
        .join("bin")
        .join(format!("python{}", profile.framework_version));
    if !verify_python_candidate(&final_bin) {
        return Err("activated Python runtime failed post-rename readback".to_string());
    }
    save_cached_python(home, &final_bin);
    Ok(final_bin)
}

fn resolve_runtime_root() -> PathBuf {
    if let Ok(raw) = env::var("PHOTO_STEWARD_RUNTIME_ROOT") {
        let trimmed = raw.trim();
        if !trimmed.is_empty() {
            return PathBuf::from(trimmed);
        }
    }
    if let Ok(exe) = env::current_exe() {
        let real = fs::canonicalize(&exe).unwrap_or(exe);
        if let Some(bin_dir) = real.parent() {
            if let Some(root) = bin_dir.parent() {
                return root.to_path_buf();
            }
        }
    }
    env::current_dir().unwrap_or_else(|_| PathBuf::from("."))
}

fn main() {
    let args: Vec<String> = env::args().skip(1).collect();
    let runtime_root = resolve_runtime_root();
    let home = user_home();

    if args.len() == 1 && args[0] == "--opl-print-resolved-python" {
        match resolve_existing_python(&home) {
            Some(p) => {
                println!("{}", p.display());
                std::process::exit(0);
            }
            None => {
                eprintln!("no local Python 3.11+ interpreter resolved");
                std::process::exit(127);
            }
        }
    }

    let python = match resolve_existing_python(&home) {
        Some(p) => p,
        None => match bootstrap_official_python(&home, &runtime_root) {
            Ok(p) => p,
            Err(err) => {
                eprintln!("photo-steward-python: {err}");
                std::process::exit(127);
            }
        },
    };

    let next_pythonpath = match env::var("PYTHONPATH") {
        Ok(existing) if !existing.trim().is_empty() => {
            format!("{}:{}", runtime_root.display(), existing)
        }
        _ => runtime_root.display().to_string(),
    };

    let mut cmd = Command::new(&python);
    cmd.args(&args)
        .env("PHOTO_STEWARD_RUNTIME_ROOT", &runtime_root)
        .env("PYTHONPATH", next_pythonpath)
        .env("PYTHONNOUSERSITE", "1")
        .env("PYTHONDONTWRITEBYTECODE", "1");
    if env::var_os("SSL_CERT_FILE").is_none() && Path::new("/etc/ssl/cert.pem").exists() {
        cmd.env("SSL_CERT_FILE", "/etc/ssl/cert.pem");
    }
    // If hydrated into ~/.opl/toolchain/python-3.13/Python.framework, bind PYTHONHOME cleanly.
    if let Some(bin_dir) = python.parent() {
        if let Some(ver_dir) = bin_dir.parent() {
            if ver_dir
                .parent()
                .and_then(|p| p.parent())
                .and_then(|fw| fw.file_name())
                .and_then(|n| n.to_str())
                == Some("Python.framework")
                && ver_dir.to_string_lossy().contains("/.opl/toolchain/")
            {
                cmd.env("PYTHONHOME", ver_dir);
            }
        }
    }

    let err = cmd.exec();
    eprintln!("photo-steward-python: exec {} failed: {err}", python.display());
    std::process::exit(127);
}
