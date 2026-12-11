//! Run-owned files use fixed names and a checked manifest. No call may supply a path.

use anyhow::{bail, ensure, Context, Result};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::fs::{self, File};
use std::io::Read;
use std::path::{Path, PathBuf};

pub const MAX_BYTES: u64 = 8 * 1024 * 1024;
pub const MAX_ITEMS: usize = 8;
pub const MANIFEST_BYTES: u64 = 16 * 1024;
pub const ORIGINAL_ARTIFACT: &str = "shared-original";

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct ShareManifest {
    pub version: u32,
    pub flow_sha256: String,
    pub installation_sha256: String,
    pub input: String,
    pub items: Vec<ShareFile>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct ShareFile {
    pub mime_type: String,
    pub size_bytes: u64,
    pub sha256: String,
}

pub fn digest(bytes: &[u8]) -> String {
    format!("{:x}", Sha256::digest(bytes))
}

pub fn valid_digest(value: &str) -> bool {
    value.len() == 64
        && value
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

pub fn file_path(directory: &Path, index: usize) -> PathBuf {
    directory.join(format!("{index}.bin"))
}

pub fn require_directory(path: &Path) -> Result<()> {
    ensure!(
        fs::symlink_metadata(path)?.file_type().is_dir(),
        "share directory unavailable"
    );
    Ok(())
}

pub fn read_regular(path: &Path, bound: u64) -> Result<Vec<u8>> {
    let mut options = fs::OpenOptions::new();
    options.read(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK);
    }
    ensure!(
        fs::symlink_metadata(path)?.file_type().is_file(),
        "share file unavailable"
    );
    let file: File = options.open(path)?;
    let metadata = file.metadata()?;
    ensure!(
        metadata.is_file() && metadata.len() <= bound,
        "share file exceeds limit"
    );
    let mut bytes = Vec::new();
    file.take(bound + 1).read_to_end(&mut bytes)?;
    ensure!(
        bytes.len() as u64 == metadata.len(),
        "share file changed during read"
    );
    Ok(bytes)
}

pub fn read_manifest(directory: &Path) -> Result<(ShareManifest, Vec<u8>)> {
    require_directory(directory)?;
    let bytes = read_regular(&directory.join("manifest.json"), MANIFEST_BYTES)?;
    let manifest: ShareManifest = serde_json::from_slice(&bytes)
        .map_err(|_| anyhow::anyhow!("invalid share file manifest"))?;
    ensure!(
        manifest.version == 1
            && (1..=MAX_ITEMS).contains(&manifest.items.len())
            && valid_digest(&manifest.flow_sha256)
            && valid_digest(&manifest.installation_sha256),
        "invalid share file manifest"
    );
    let mut total = 0u64;
    for item in &manifest.items {
        ensure!(
            valid_digest(&item.sha256)
                && (1..=MAX_BYTES).contains(&item.size_bytes)
                && concrete_mime(&item.mime_type),
            "invalid share file metadata"
        );
        total = total
            .checked_add(item.size_bytes)
            .context("share size overflow")?;
    }
    ensure!(total <= MAX_BYTES, "share exceeds total file limit");
    Ok((manifest, bytes))
}

pub fn concrete_mime(mime: &str) -> bool {
    fn token(value: &str) -> bool {
        !value.is_empty()
            && value
                .bytes()
                .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b"!#$&^_.+-".contains(&b))
    }
    mime.len() <= 127
        && mime
            .split_once('/')
            .is_some_and(|(major, minor)| token(major) && token(minor))
}

pub fn read_item(directory: &Path, index: usize, item: &ShareFile) -> Result<Vec<u8>> {
    let bytes = read_regular(&file_path(directory, index), item.size_bytes)?;
    ensure!(
        bytes.len() as u64 == item.size_bytes && digest(&bytes) == item.sha256,
        "shared file differs from its reviewed digest"
    );
    ensure!(
        signature_matches(&item.mime_type, &bytes),
        "shared file does not match its MIME type"
    );
    Ok(bytes)
}

/// Verify recognizable headers without decoding sender-controlled documents or media.
fn signature_matches(mime: &str, bytes: &[u8]) -> bool {
    let starts = |prefix: &[u8]| bytes.starts_with(prefix);
    let chunk = |offset, tag: &[u8]| bytes.get(offset..offset + tag.len()) == Some(tag);
    match mime {
        "application/pdf" => starts(b"%PDF-"),
        "image/jpeg" => starts(&[0xff, 0xd8, 0xff]),
        "image/png" => starts(b"\x89PNG\r\n\x1a\n"),
        "image/gif" => starts(b"GIF87a") || starts(b"GIF89a"),
        "image/webp" => starts(b"RIFF") && chunk(8, b"WEBP"),
        "image/bmp" => starts(b"BM"),
        "image/tiff" => starts(b"II*\0") || starts(b"MM\0*"),
        "audio/wav" | "audio/wave" | "audio/x-wav" => starts(b"RIFF") && chunk(8, b"WAVE"),
        "audio/ogg" | "audio/opus" | "application/ogg" => starts(b"OggS"),
        "audio/flac" | "audio/x-flac" => starts(b"fLaC"),
        "audio/mpeg" => {
            starts(b"ID3")
                || bytes.get(..2).is_some_and(|header| {
                    header[0] == 0xff && header[1] & 0xe0 == 0xe0 && header[1] & 0x06 != 0
                })
        }
        "audio/mp4" | "audio/x-m4a" => chunk(4, b"ftyp"),
        "audio/amr" => starts(b"#!AMR"),
        _ => true,
    }
}

pub fn supported_mime(mime: &str) -> bool {
    const SUPPORTED: &[&str] = &[
        "image/jpeg",
        "image/png",
        "image/gif",
        "image/webp",
        "image/bmp",
        "image/tiff",
        "audio/wav",
        "audio/wave",
        "audio/x-wav",
        "audio/ogg",
        "audio/opus",
        "audio/flac",
        "audio/x-flac",
        "audio/mpeg",
        "audio/mp4",
        "audio/x-m4a",
        "audio/amr",
    ];
    !(mime.starts_with("image/") || mime.starts_with("audio/")) || SUPPORTED.contains(&mime)
}

pub(crate) fn inspect(args: &Value, artifact_dir: &Path) -> Result<(Value, Option<Vec<u8>>)> {
    let input = args["inputKey"]
        .as_str()
        .context("missing attachment field binding")?;
    let reference = args["reference"]
        .as_str()
        .context("missing attachment reference")?;
    let export_original = args["exportOriginal"]
        .as_bool()
        .context("missing attachment output choice")?;
    let directory = artifact_dir
        .parent()
        .context("run has no attachment directory")?
        .join("share-inputs");
    let (manifest, bytes) = read_manifest(&directory)?;
    ensure!(
        manifest.input == input && digest(&bytes) == reference,
        "attachment reference mismatch"
    );
    if export_original && manifest.items.len() != 1 {
        bail!("sharing an original file requires exactly one inspected attachment");
    }
    let mut original = None;
    for (index, item) in manifest.items.iter().enumerate() {
        let verified = read_item(&directory, index, item)?;
        if export_original {
            original = Some(verified);
        }
    }
    Ok((
        json!({"items": manifest.items, "count": manifest.items.len()}),
        original,
    ))
}
