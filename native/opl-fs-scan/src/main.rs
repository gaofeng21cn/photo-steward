use rayon::prelude::*;
use regex::Regex;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, BTreeSet};
use std::env;
use std::ffi::CString;
use std::fs::{self, File};
use std::io::{self, Read};
use std::os::unix::ffi::OsStrExt;
use std::os::unix::fs::MetadataExt;
use std::os::unix::io::FromRawFd;
use std::path::{Component, Path, PathBuf};
use std::process;
use std::sync::OnceLock;
use unicode_normalization::UnicodeNormalization;

fn open_nofollow_sha256(path: &Path) -> io::Result<(String, u64)> {
    let c_path = CString::new(path.as_os_str().as_bytes())
        .map_err(|_| io::Error::new(io::ErrorKind::InvalidInput, "path contains NUL"))?;
    let fd = unsafe { libc::open(c_path.as_ptr(), libc::O_RDONLY | libc::O_NOFOLLOW) };
    if fd < 0 {
        return Err(io::Error::last_os_error());
    }
    let mut st: libc::stat = unsafe { std::mem::zeroed() };
    if unsafe { libc::fstat(fd, &mut st) } != 0 {
        let err = io::Error::last_os_error();
        unsafe {
            libc::close(fd);
        }
        return Err(err);
    }
    if (st.st_mode as u32 & libc::S_IFMT as u32) != (libc::S_IFREG as u32) {
        unsafe {
            libc::close(fd);
        }
        return Err(io::Error::new(io::ErrorKind::InvalidInput, "not a regular file"));
    }

    let mut file = unsafe { File::from_raw_fd(fd) };
    let mut hasher = Sha256::new();
    let mut buf = vec![0u8; 256 * 1024];
    let mut total: u64 = 0;
    loop {
        let n = file.read(&mut buf)?;
        if n == 0 {
            break;
        }
        hasher.update(&buf[..n]);
        total += n as u64;
    }
    let hex = format!("{:x}", hasher.finalize());
    Ok((hex, total))
}

fn resolve_path_non_strict(raw: &Path) -> PathBuf {
    let abs = if raw.is_absolute() {
        raw.to_path_buf()
    } else {
        env::current_dir()
            .unwrap_or_else(|_| PathBuf::from("/"))
            .join(raw)
    };
    let mut acc = PathBuf::new();
    for comp in abs.components() {
        match comp {
            Component::RootDir => acc.push("/"),
            Component::CurDir => {}
            Component::ParentDir => {
                acc.pop();
            }
            Component::Normal(seg) => {
                let next = acc.join(seg);
                if let Ok(canon) = fs::canonicalize(&next) {
                    acc = canon;
                } else {
                    acc = next;
                }
            }
            other => acc.push(other.as_os_str()),
        }
    }
    acc
}

fn symlink_escapes_root(link_path: &Path, link_target: &Path, resolved_root: &Path) -> bool {
    let target_candidate = if link_target.is_absolute() {
        link_target.to_path_buf()
    } else {
        link_path
            .parent()
            .unwrap_or_else(|| Path::new("/"))
            .join(link_target)
    };
    let resolved_target = resolve_path_non_strict(&target_candidate);
    !(resolved_target == resolved_root || resolved_target.starts_with(resolved_root))
}

fn normalize_nfc_posix(rel: &Path) -> (String, String) {
    let posix = rel
        .components()
        .filter_map(|c| match c {
            Component::Normal(s) => Some(s.to_string_lossy().to_string()),
            _ => None,
        })
        .collect::<Vec<_>>()
        .join("/");
    let nfc: String = posix.nfc().collect();
    (posix, nfc)
}

fn py_error_type(err: &io::Error) -> &'static str {
    match err.kind() {
        io::ErrorKind::NotFound => "FileNotFoundError",
        io::ErrorKind::PermissionDenied => "PermissionError",
        _ => "OSError",
    }
}

#[derive(Clone)]
struct PendingEntry {
    relative_path: String,
    normalized_relative_path: String,
    absolute_path: PathBuf,
    size: u64,
    link_target: Option<String>,
    is_symlink: bool,
}

fn collect_tree(root: &Path) -> Value {
    let resolved_root = resolve_path_non_strict(root);
    let mut directories: BTreeSet<String> = BTreeSet::new();
    let mut unresolved: Vec<Value> = Vec::new();
    let mut ordered_entries: Vec<PendingEntry> = Vec::new();
    let mut seen_norm: BTreeMap<String, String> = BTreeMap::new();
    let mut pending_dirs: Vec<PathBuf> = vec![root.to_path_buf()];

    while let Some(current_root) = pending_dirs.pop() {
        let rd = match fs::read_dir(&current_root) {
            Ok(it) => it,
            Err(e) => {
                if e.kind() == io::ErrorKind::NotFound && current_root == root {
                    continue;
                }
                let rel = if current_root == root {
                    ".".to_string()
                } else {
                    current_root
                        .strip_prefix(root)
                        .map(|r| normalize_nfc_posix(r).0)
                        .unwrap_or_else(|_| current_root.to_string_lossy().to_string())
                };
                if e.kind() == io::ErrorKind::NotFound {
                    unresolved.push(json!({
                        "path": rel,
                        "reason": "scan_error",
                        "error_type": "FileNotFoundError",
                    }));
                } else {
                    unresolved.push(json!({
                        "path": rel,
                        "reason": "scan_error",
                        "error_type": py_error_type(&e),
                        "errno": e.raw_os_error(),
                        "message": e.to_string(),
                    }));
                }
                continue;
            }
        };

        let mut dir_items: Vec<fs::DirEntry> = Vec::new();
        for item in rd {
            match item {
                Ok(de) => dir_items.push(de),
                Err(e) => {
                    let rel = if current_root == root {
                        ".".to_string()
                    } else {
                        current_root
                            .strip_prefix(root)
                            .map(|r| normalize_nfc_posix(r).0)
                            .unwrap_or_else(|_| ".".to_string())
                    };
                    unresolved.push(json!({
                        "path": rel,
                        "reason": "scan_error",
                        "error_type": py_error_type(&e),
                        "errno": e.raw_os_error(),
                        "message": e.to_string(),
                    }));
                }
            }
        }
        dir_items.sort_by(|a, b| a.file_name().cmp(&b.file_name()));

        for de in dir_items {
            if de.file_name() == ".DS_Store" {
                continue;
            }
            let path = de.path();
            let Ok(rel_raw) = path.strip_prefix(root) else {
                continue;
            };
            let (relative_path, normalized_path) = normalize_nfc_posix(rel_raw);

            let meta = match fs::symlink_metadata(&path) {
                Ok(m) => m,
                Err(e) => {
                    unresolved.push(json!({
                        "path": relative_path,
                        "reason": "scan_error",
                        "error_type": py_error_type(&e),
                        "errno": e.raw_os_error(),
                        "message": e.to_string(),
                    }));
                    continue;
                }
            };
            let ft = meta.file_type();
            if ft.is_symlink() {
                let target_pb = match fs::read_link(&path) {
                    Ok(t) => t,
                    Err(e) => {
                        unresolved.push(json!({
                            "path": relative_path,
                            "reason": "scan_error",
                            "error_type": py_error_type(&e),
                            "errno": e.raw_os_error(),
                            "message": e.to_string(),
                        }));
                        continue;
                    }
                };
                if symlink_escapes_root(&path, &target_pb, &resolved_root) {
                    unresolved.push(json!({
                        "path": relative_path,
                        "reason": "symlink_escapes_root",
                    }));
                    continue;
                }
                if let Some(existing) = seen_norm.get(&normalized_path) {
                    unresolved.push(json!({
                        "path": relative_path,
                        "reason": "duplicate_normalized_path",
                        "existing_path": existing,
                    }));
                    continue;
                }
                let link_str = target_pb.to_string_lossy().to_string();
                let sz = link_str.as_bytes().len() as u64;
                seen_norm.insert(normalized_path.clone(), relative_path.clone());
                ordered_entries.push(PendingEntry {
                    relative_path,
                    normalized_relative_path: normalized_path,
                    absolute_path: path,
                    size: sz,
                    link_target: Some(link_str),
                    is_symlink: true,
                });
            } else if ft.is_dir() {
                directories.insert(normalized_path);
                pending_dirs.push(path);
            } else if ft.is_file() {
                if let Some(existing) = seen_norm.get(&normalized_path) {
                    unresolved.push(json!({
                        "path": relative_path,
                        "reason": "duplicate_normalized_path",
                        "existing_path": existing,
                    }));
                    continue;
                }
                seen_norm.insert(normalized_path.clone(), relative_path.clone());
                ordered_entries.push(PendingEntry {
                    relative_path,
                    normalized_relative_path: normalized_path,
                    absolute_path: path,
                    size: meta.size(),
                    link_target: None,
                    is_symlink: false,
                });
            } else {
                unresolved.push(json!({
                    "path": relative_path,
                    "reason": "unsupported_entry_type",
                }));
            }
        }
    }

    let hashed_outcomes: Vec<Result<Value, Value>> = ordered_entries
        .par_iter()
        .map(|entry| {
            if entry.is_symlink {
                let lt = entry.link_target.clone().unwrap_or_default();
                let sig = format!("symlink:{lt}");
                Ok(json!({
                    "relative_path": entry.relative_path,
                    "normalized_relative_path": entry.normalized_relative_path,
                    "absolute_path": entry.absolute_path.to_string_lossy(),
                    "size": entry.size,
                    "sha256": Value::Null,
                    "link_target": lt,
                    "signature": sig,
                    "entry_type": "symlink",
                }))
            } else {
                match open_nofollow_sha256(&entry.absolute_path) {
                    Ok((digest, _bytes_read)) => Ok(json!({
                        "relative_path": entry.relative_path,
                        "normalized_relative_path": entry.normalized_relative_path,
                        "absolute_path": entry.absolute_path.to_string_lossy(),
                        "size": entry.size,
                        "sha256": digest,
                        "link_target": Value::Null,
                        "signature": digest,
                        "entry_type": "file",
                    })),
                    Err(e) => Err(json!({
                        "path": entry.relative_path,
                        "reason": "scan_error",
                        "error_type": py_error_type(&e),
                        "errno": e.raw_os_error(),
                        "message": e.to_string(),
                    })),
                }
            }
        })
        .collect();

    let mut files_list: Vec<Value> = Vec::with_capacity(hashed_outcomes.len());
    for res in hashed_outcomes {
        match res {
            Ok(v) => files_list.push(v),
            Err(err_v) => unresolved.push(err_v),
        }
    }

    json!({
        "files_list": files_list,
        "directories": directories.into_iter().collect::<Vec<_>>(),
        "unresolved": unresolved,
    })
}

#[derive(Deserialize)]
struct HashBatchRequest {
    paths: Vec<String>,
}

fn hash_batch(req: HashBatchRequest) -> Value {
    let results: Vec<Value> = req
        .paths
        .par_iter()
        .map(|p| match open_nofollow_sha256(Path::new(p)) {
            Ok((sha, size)) => json!({
                "path": p,
                "sha256": sha,
                "size": size,
                "error": Value::Null,
            }),
            Err(e) => json!({
                "path": p,
                "sha256": Value::Null,
                "size": 0,
                "error": e.to_string(),
            }),
        })
        .collect();
    json!({ "results": results })
}

const MAX_FRONTMATTER_BYTES: usize = 8192;

fn trim_trailing_cr(line: &[u8]) -> &[u8] {
    let mut end = line.len();
    while end > 0 && line[end - 1] == b'\r' {
        end -= 1;
    }
    &line[..end]
}

fn strip_markdown_frontmatter(data: &[u8]) -> (&[u8], &[u8]) {
    static KEY_RE: OnceLock<Regex> = OnceLock::new();
    static LIST_RE: OnceLock<Regex> = OnceLock::new();
    static CONT_RE: OnceLock<Regex> = OnceLock::new();

    let key_re =
        KEY_RE.get_or_init(|| Regex::new(r"^[A-Za-z0-9_.-]+:[ \t]*(?:.*)?$").unwrap());
    let list_re = LIST_RE.get_or_init(|| Regex::new(r"^[ \t]*-[ \t]+.*$").unwrap());
    let cont_re = CONT_RE.get_or_init(|| Regex::new(r"^[ \t]+\S.*$").unwrap());

    let Some(first_nl) = data.iter().position(|&b| b == b'\n') else {
        return (&[], data);
    };
    if trim_trailing_cr(&data[..first_nl]) != b"---" {
        return (&[], data);
    }

    let limit = data.len().min(MAX_FRONTMATTER_BYTES);
    let mut pos = first_nl + 1;
    let mut close_after_nl: Option<usize> = None;
    let mut lines_raw: Vec<&[u8]> = Vec::new();

    while pos < limit {
        let (line_end, after) = match data[pos..].iter().position(|&b| b == b'\n') {
            Some(rel) => (pos + rel, pos + rel + 1),
            None => (data.len(), data.len()),
        };
        if after > MAX_FRONTMATTER_BYTES {
            return (&[], data);
        }
        let raw_line = trim_trailing_cr(&data[pos..line_end]);
        if raw_line == b"---" {
            close_after_nl = Some(after);
            break;
        }
        lines_raw.push(raw_line);
        pos = after;
    }

    let Some(close_pos) = close_after_nl else {
        return (&[], data);
    };

    let mut has_key = false;
    for raw_line in lines_raw {
        let Ok(text_line) = std::str::from_utf8(raw_line) else {
            return (&[], data);
        };
        let stripped = text_line.trim();
        if stripped.is_empty() || stripped.starts_with('#') {
            continue;
        }
        if key_re.is_match(text_line) {
            has_key = true;
        } else if has_key && (list_re.is_match(text_line) || cont_re.is_match(text_line)) {
            continue;
        } else {
            return (&[], data);
        }
    }
    if !has_key {
        return (&[], data);
    }

    let mut body_start = close_pos;
    if data.get(body_start..body_start + 2) == Some(b"\r\n") {
        body_start += 2;
    } else if data.get(body_start..body_start + 1) == Some(b"\n") {
        body_start += 1;
    }
    (&data[..body_start], &data[body_start..])
}

fn sha256_prefixed(bytes: &[u8]) -> String {
    let mut h = Sha256::new();
    h.update(bytes);
    format!("sha256:{:x}", h.finalize())
}

fn is_valid_sha256_prefixed(s: &str) -> bool {
    let Some(hex) = s.strip_prefix("sha256:") else {
        return false;
    };
    hex.len() == 64 && hex.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

#[derive(Deserialize)]
struct VerifyMdItem {
    id: String,
    path: String,
    expected_sha256: Option<String>,
}

#[derive(Deserialize)]
struct VerifyMdRequest {
    items: Vec<VerifyMdItem>,
}

fn verify_markdown_batch(req: VerifyMdRequest) -> Value {
    let results: Vec<Value> = req
        .items
        .par_iter()
        .map(|it| {
            let Ok(raw_bytes) = fs::read(&it.path) else {
                return json!({
                    "id": it.id,
                    "ok": false,
                });
            };
            let (prefix, body) = strip_markdown_frontmatter(&raw_bytes);
            let effective_body = if !prefix.is_empty() { body } else { &raw_bytes };
            let canonical_sha = sha256_prefixed(effective_body);
            let raw_sha = sha256_prefixed(&raw_bytes);

            let (matched, effective_sha) = match it.expected_sha256.as_deref() {
                Some(exp) if is_valid_sha256_prefixed(exp) => {
                    if raw_sha == exp {
                        (true, raw_sha.clone())
                    } else if canonical_sha == exp {
                        (true, canonical_sha.clone())
                    } else {
                        (false, canonical_sha.clone())
                    }
                }
                _ => (false, canonical_sha.clone()),
            };

            json!({
                "id": it.id,
                "ok": true,
                "matched": matched,
                "effective_sha256": effective_sha,
                "raw_sha256": raw_sha,
                "canonical_sha256": canonical_sha,
            })
        })
        .collect();
    json!({ "results": results })
}

#[derive(Deserialize)]
struct ExtractVaultRequest {
    vault: String,
    rel_files: Vec<String>,
}

#[derive(Serialize)]
struct ExtractedVaultNote {
    rel: String,
    ok: bool,
    frontmatter_issues: Vec<Value>,
    is_index_style: bool,
    head_backlink: Option<String>,
    is_literature_suspect: bool,
    wikilinks: Vec<String>,
}

fn check_frontmatter_properties(text: &str, rel: &str, iso_re: &Regex) -> Vec<Value> {
    let mut issues = Vec::new();
    if !text.starts_with("---\n") {
        return issues;
    }
    let end_opt = text[4..].find("\n---\n").map(|i| i + 4);
    if end_opt.is_none() && !text.ends_with("\n---") {
        issues.push(json!({
            "note": rel,
            "reason": "unclosed_frontmatter",
        }));
        return issues;
    }
    let block = if let Some(end_idx) = end_opt {
        &text[4..end_idx]
    } else {
        &text[4..text.len() - 4]
    };
    for raw_line in block.lines() {
        let stripped = raw_line.trim();
        if stripped.is_empty()
            || stripped.starts_with('#')
            || stripped.starts_with('-')
            || !stripped.contains(':')
        {
            continue;
        }
        if raw_line.starts_with(' ') || raw_line.starts_with('\t') {
            continue;
        }
        let Some((k_raw, v_raw)) = stripped.split_once(':') else {
            continue;
        };
        let key = k_raw.trim();
        let mut val = v_raw.trim();
        val = val.trim_matches('"');
        val = val.trim_matches('\'');
        if matches!(
            key,
            "created_at" | "reviewed_at" | "next_review_at" | "reviewed_on"
        ) && !val.is_empty()
            && !iso_re.is_match(val)
        {
            let truncated: String = val.chars().take(40).collect();
            issues.push(json!({
                "note": rel,
                "property": key,
                "value": truncated,
                "reason": "invalid_iso_date",
            }));
        }
    }
    issues
}

fn extract_vault_notes(req: ExtractVaultRequest) -> Value {
    static ISO_RE: OnceLock<Regex> = OnceLock::new();
    static HEAD_SOURCE_RE: OnceLock<Regex> = OnceLock::new();
    static EXCERPT_RE: OnceLock<Regex> = OnceLock::new();
    static QUOTE_SRC_RE: OnceLock<Regex> = OnceLock::new();
    static BACKLINK_RE: OnceLock<Regex> = OnceLock::new();
    static QUOTE_LINE_RE: OnceLock<Regex> = OnceLock::new();
    static LIT_BODY_RE: OnceLock<Regex> = OnceLock::new();
    static LIT_REF_RE: OnceLock<Regex> = OnceLock::new();
    static WIKILINK_RE: OnceLock<Regex> = OnceLock::new();

    let iso_re = ISO_RE.get_or_init(|| Regex::new(r"^\d{4}-\d{2}-\d{2}").unwrap());
    let head_source_re = HEAD_SOURCE_RE.get_or_init(|| Regex::new(r"^> 来源原件[：:]").unwrap());
    let excerpt_re = EXCERPT_RE.get_or_init(|| Regex::new(r"(?m)^#{1,4}\s*内容摘录\s*$").unwrap());
    let quote_src_re =
        QUOTE_SRC_RE.get_or_init(|| Regex::new(r"(?m)^>\s*(来源|资料时间)").unwrap());
    let backlink_re = BACKLINK_RE.get_or_init(|| Regex::new(r"原件：`([^`]+)`").unwrap());
    let quote_line_re = QUOTE_LINE_RE.get_or_init(|| Regex::new(r"(?m)^>.*$").unwrap());
    let lit_body_re = LIT_BODY_RE.get_or_init(|| {
        Regex::new(r"(?i)(doi\.org/10\.|received\s*[:：].{0,40}accepted|original (article|research))")
            .unwrap()
    });
    let lit_ref_re =
        LIT_REF_RE.get_or_init(|| Regex::new(r"(?im)^#{0,4}\s*(references|参考文献)\s*$").unwrap());
    let wikilink_re = WIKILINK_RE.get_or_init(|| Regex::new(r"\[\[([^\]|#]+)").unwrap());

    let vault_root = Path::new(&req.vault);
    let notes: Vec<ExtractedVaultNote> = req
        .rel_files
        .par_iter()
        .map(|rel| {
            let full = vault_root.join(rel);
            let Ok(bytes) = fs::read(&full) else {
                return ExtractedVaultNote {
                    rel: rel.clone(),
                    ok: false,
                    frontmatter_issues: Vec::new(),
                    is_index_style: false,
                    head_backlink: None,
                    is_literature_suspect: false,
                    wikilinks: Vec::new(),
                };
            };
            let text = String::from_utf8_lossy(&bytes);
            let frontmatter_issues = if !rel.starts_with("90_原始快照/") {
                check_frontmatter_properties(&text, rel, iso_re)
            } else {
                Vec::new()
            };
            let head = text.split('\n').next().unwrap_or("");
            let is_index_style = head_source_re.is_match(head)
                || (excerpt_re.is_match(&text) && quote_src_re.is_match(&text));
            let head_backlink = backlink_re.captures(head).map(|c| c[1].to_string());

            let stripped = quote_line_re.replace_all(&text, "");
            let body_head: String = stripped.chars().take(4000).collect();
            let is_literature_suspect =
                lit_body_re.is_match(&body_head) && lit_ref_re.is_match(&stripped);

            let wikilinks: Vec<String> = wikilink_re
                .captures_iter(&text)
                .map(|c| c[1].to_string())
                .collect();

            ExtractedVaultNote {
                rel: rel.clone(),
                ok: true,
                frontmatter_issues,
                is_index_style,
                head_backlink,
                is_literature_suspect,
                wikilinks,
            }
        })
        .collect();

    json!({ "notes": notes })
}

fn main() {
    let args: Vec<String> = env::args().collect();
    if args.len() < 2 {
        eprintln!(
            "Usage: opl-fs-scan <collect-tree|hash-batch|verify-markdown-batch|extract-vault-notes> ..."
        );
        process::exit(2);
    }

    match args[1].as_str() {
        "collect-tree" => {
            let mut root_opt: Option<String> = None;
            let mut i = 2;
            while i < args.len() {
                if args[i] == "--root" && i + 1 < args.len() {
                    root_opt = Some(args[i + 1].clone());
                    i += 2;
                } else {
                    eprintln!("unknown argument: {}", args[i]);
                    process::exit(2);
                }
            }
            let Some(root_str) = root_opt else {
                eprintln!("missing --root <dir>");
                process::exit(2);
            };
            let out = collect_tree(Path::new(&root_str));
            println!("{}", serde_json::to_string(&out).unwrap());
        }
        "hash-batch" => {
            let mut input = String::new();
            io::stdin().read_to_string(&mut input).unwrap_or_default();
            let req: HashBatchRequest = serde_json::from_str(&input).unwrap_or_else(|e| {
                eprintln!("invalid hash-batch JSON: {e}");
                process::exit(2);
            });
            println!("{}", serde_json::to_string(&hash_batch(req)).unwrap());
        }
        "verify-markdown-batch" => {
            let mut input = String::new();
            io::stdin().read_to_string(&mut input).unwrap_or_default();
            let req: VerifyMdRequest = serde_json::from_str(&input).unwrap_or_else(|e| {
                eprintln!("invalid verify-markdown-batch JSON: {e}");
                process::exit(2);
            });
            println!(
                "{}",
                serde_json::to_string(&verify_markdown_batch(req)).unwrap()
            );
        }
        "extract-vault-notes" => {
            let mut input = String::new();
            io::stdin().read_to_string(&mut input).unwrap_or_default();
            let req: ExtractVaultRequest = serde_json::from_str(&input).unwrap_or_else(|e| {
                eprintln!("invalid extract-vault-notes JSON: {e}");
                process::exit(2);
            });
            println!(
                "{}",
                serde_json::to_string(&extract_vault_notes(req)).unwrap()
            );
        }
        other => {
            eprintln!("Unknown subcommand: {other}");
            process::exit(2);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::symlink;

    #[test]
    fn test_strip_frontmatter_parity() {
        let md = b"---\ntitle: Demo Note\nreviewed_at: 2026-12-20\ntags:\n  - opl\n---\n\n# Heading\nBody line.\n";
        let (prefix, body) = strip_markdown_frontmatter(md);
        assert!(!prefix.is_empty());
        assert_eq!(body, b"# Heading\nBody line.\n");

        // Horizontal rule without YAML key must NOT be stripped
        let hr = b"---\nNot yaml\n---\nBody\n";
        let (p2, b2) = strip_markdown_frontmatter(hr);
        assert!(p2.is_empty());
        assert_eq!(b2, hr.as_slice());
    }

    #[test]
    fn test_collect_tree_nfc_and_symlink_escape() {
        let base = fs::canonicalize(env::temp_dir())
            .unwrap_or_else(|_| env::temp_dir())
            .join(format!("opl-fs-scan-test-{}", process::id()));
        let _ = fs::remove_dir_all(&base);
        let root = base.join("root");
        fs::create_dir_all(root.join("sub")).unwrap();
        fs::write(root.join("sub/photo.jpg"), b"jpeg-bytes-123").unwrap();
        symlink("photo.jpg", root.join("sub/local_link.jpg")).unwrap();
        symlink("../../outside_secret", root.join("sub/escape_link")).unwrap();

        let res = collect_tree(&root);
        let files = res["files_list"].as_array().unwrap();
        assert_eq!(files.len(), 2);
        let unres = res["unresolved"].as_array().unwrap();
        assert_eq!(unres.len(), 1);
        assert_eq!(unres[0]["reason"], "symlink_escapes_root");
        let _ = fs::remove_dir_all(&base);
    }
}
