use crate::plan::hex_sha256;
use anyhow::{bail, Context, Result};
use serde::{Deserialize, Serialize};
use std::{
    collections::BTreeMap,
    path::{Component, Path},
};

pub const MAX_BYTES: usize = 64 * 1024 * 1024;
pub const MAX_MEMBER: usize = 32 * 1024 * 1024;
pub const MAX_FILES: usize = 1024;

#[derive(Debug, Clone, Deserialize, Serialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct SourceFile {
    pub path: String,
    pub content: String,
}
#[derive(Debug, Default, Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct SourceRequest {
    pub files: Vec<SourceFile>,
    pub entry_flow: Option<String>,
    pub task_registry: Option<String>,
}

pub fn safe_path(value: &str) -> Result<String> {
    if value.is_empty()
        || value.len() > 1024
        || value.contains(['\\', '\0', ':'])
        || value.chars().any(char::is_control)
        || value.starts_with('/')
    {
        bail!("unsafe package-relative path");
    }
    let parts: Vec<_> = value.split('/').collect();
    if parts.len() > 32
        || parts
            .iter()
            .any(|p| p.is_empty() || *p == "." || *p == "..")
        || Path::new(value)
            .components()
            .any(|c| !matches!(c, Component::Normal(_)))
    {
        bail!("unsafe package-relative path");
    }
    Ok(value.into())
}

pub fn normalize(files: Vec<SourceFile>) -> Result<BTreeMap<String, String>> {
    if files.len() > MAX_FILES {
        bail!("package exceeds 1024 files");
    }
    let mut out = BTreeMap::new();
    let mut total = 0usize;
    for file in files {
        let path = safe_path(&file.path)?;
        total = total
            .checked_add(file.content.len())
            .context("package too large")?;
        if file.content.len() > MAX_MEMBER || total > MAX_BYTES {
            bail!("package exceeds size limit");
        }
        if out.insert(path, file.content).is_some() {
            bail!("duplicate package path");
        }
    }
    Ok(out)
}

pub fn identity(files: &BTreeMap<String, String>) -> String {
    // Length-delimited identities prevent path/content concatenation collisions.
    let mut bytes = Vec::new();
    for (path, content) in files {
        bytes.extend_from_slice(&(path.len() as u64).to_be_bytes());
        bytes.extend_from_slice(path.as_bytes());
        bytes.extend_from_slice(hex_sha256(content.as_bytes()).as_bytes());
    }
    hex_sha256(&bytes)
}
