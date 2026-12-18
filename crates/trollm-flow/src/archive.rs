//! Host-independent manifest and content integrity checks for portable v1 bundles.
use crate::{
    plan::{hex_sha256, ExecutionPlan},
    tar::TarEntry,
};
use anyhow::{anyhow, bail, ensure, Context, Result};
use serde::Deserialize;
use std::{collections::BTreeMap, path::Path};

pub const BUNDLE_FORMAT: &str = "trollm.flow-bundle.v1";
pub const MANIFEST_NAME: &str = "manifest.json";

#[derive(Debug, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct BundleManifest {
    pub format: String,
    /// Bundle-relative path of the entry (root) flow, `<id>.flow.yaml`.
    pub entry_flow: String,
    /// Bundle-relative path of the task registry, `<id>.tasks.yaml`.
    pub task_registry: String,
    /// Every file in the bundle (except the manifest itself) with its sha256.
    pub files: Vec<ManifestFile>,
}

#[derive(Debug, Deserialize)]
pub struct ManifestFile {
    pub path: String,
    pub sha256: String,
}

pub type Files<'a> = BTreeMap<String, &'a [u8]>;

pub fn verify(entries: &[TarEntry]) -> Result<(BundleManifest, Files<'_>)> {
    let by_path: BTreeMap<String, &[u8]> = entries
        .iter()
        .map(|e| (e.path.clone(), e.data.as_slice()))
        .collect();

    ensure!(by_path.len() == entries.len(), "duplicate archive path");
    let manifest_bytes = by_path
        .get(MANIFEST_NAME)
        .ok_or_else(|| anyhow!("bundle has no {MANIFEST_NAME}"))?;
    let manifest: BundleManifest =
        serde_json::from_slice(manifest_bytes).context("parsing bundle manifest")?;
    if manifest.format != BUNDLE_FORMAT {
        bail!(
            "bundle format must be '{BUNDLE_FORMAT}', got '{}'",
            manifest.format
        );
    }

    // --- Hash verification, fail closed in both directions. ---
    let mut declared: BTreeMap<String, String> = BTreeMap::new();
    for f in &manifest.files {
        if declared.insert(f.path.clone(), f.sha256.clone()).is_some() {
            bail!("manifest lists '{}' twice", f.path);
        }
    }
    for (path, expected) in &declared {
        let data = by_path
            .get(path)
            .ok_or_else(|| anyhow!("manifest file '{path}' missing from archive"))?;
        let actual = hex_sha256(data);
        if !actual.eq_ignore_ascii_case(expected) {
            bail!("sha256 mismatch for '{path}': manifest {expected}, actual {actual}");
        }
    }
    for path in by_path.keys() {
        if path != MANIFEST_NAME && !declared.contains_key(path) {
            bail!("archive member '{path}' is not listed in the manifest");
        }
    }

    let _entry_bytes = *by_path
        .get(&manifest.entry_flow)
        .ok_or_else(|| anyhow!("entryFlow '{}' not in bundle", manifest.entry_flow))?;
    let _registry_bytes = *by_path
        .get(&manifest.task_registry)
        .ok_or_else(|| anyhow!("taskRegistry '{}' not in bundle", manifest.task_registry))?;

    // Flow files must be named `<planId>.flow.yaml`: core's loader resolves
    // `flowRef` siblings by plan id.
    for (path, data) in &by_path {
        if path.ends_with(".flow.yaml") {
            let plan = ExecutionPlan::from_yaml_str(std::str::from_utf8(data)?)
                .with_context(|| format!("parsing flow '{path}'"))?;
            let stem = Path::new(path)
                .file_stem()
                .and_then(|s| s.to_str())
                .unwrap_or("")
                .trim_end_matches(".flow");
            if plan.id != stem {
                bail!("flow file '{path}' contains plan id '{}' — file must be named '<id>.flow.yaml'", plan.id);
            }
        }
    }

    Ok((manifest, by_path))
}

/// Encode ordinary v1 source files in stable order with the same bytes as the
/// Android starter generator. Callers supply the root and registry by path.
pub fn pack(files: &Files<'_>, entry: &str, registry: &str) -> Result<Vec<u8>> {
    ensure!(
        files.len() < crate::tar::MAX_BUNDLE_ENTRIES && !files.contains_key(MANIFEST_NAME),
        "invalid bundle inventory"
    );
    ensure!(
        files.contains_key(entry) && files.contains_key(registry),
        "entry or registry file missing"
    );
    let mut members = Vec::new();
    for (path, data) in files {
        ensure!(
            crate::tar::sanitize_path(path)? == *path && path.is_ascii(),
            "use a portable bundle filename"
        );
        members.push(serde_json::json!({"path":path,"sha256":hex_sha256(data)}));
    }
    let mut manifest = serde_json::to_vec_pretty(&serde_json::json!({
        "entryFlow":entry, "files":members, "format":BUNDLE_FORMAT, "taskRegistry":registry
    }))?;
    manifest.push(b'\n');
    let mut ordered: Vec<_> = files.iter().map(|(p, b)| (p.as_str(), *b)).collect();
    ordered.push((MANIFEST_NAME, manifest.as_slice()));
    ordered.sort_unstable_by_key(|(path, _)| *path);
    crate::tar::encode(&ordered)
}

/// Repack verified materialized members while retaining the original manifest
/// bytes. The archive digest may differ from the transferred archive's digest,
/// but the complete installation identity remains unchanged.
pub fn repack(files: &BTreeMap<String, Vec<u8>>) -> Result<Vec<u8>> {
    ensure!(
        files.len() <= crate::tar::MAX_BUNDLE_ENTRIES,
        "invalid bundle inventory"
    );
    for path in files.keys() {
        ensure!(
            crate::tar::sanitize_path(path)? == *path && path.is_ascii(),
            "use a portable bundle filename"
        );
    }
    let ordered: Vec<_> = files
        .iter()
        .map(|(p, b)| (p.as_str(), b.as_slice()))
        .collect();
    crate::tar::encode(&ordered)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn matches_all_shipped_starters() {
        for source in [
            include_bytes!("../../../apps/android/app/src/main/assets/flows/text-summary.tar")
                .as_slice(),
            include_bytes!("../../../apps/android/app/src/main/assets/flows/browser-summary.tar")
                .as_slice(),
            include_bytes!("../../../apps/android/app/src/main/assets/flows/check-total.tar")
                .as_slice(),
        ] {
            let entries = crate::tar::extract(source).unwrap();
            let (m, mut files) = verify(&entries).unwrap();
            files.remove(MANIFEST_NAME);
            let rebuilt = pack(&files, &m.entry_flow, &m.task_registry).unwrap();
            assert_eq!(hex_sha256(source), hex_sha256(&rebuilt));
            assert!(source == rebuilt);
        }
    }

    #[test]
    fn conflicting_archive_names_are_rejected_before_materialization() {
        let tar = crate::tar::encode(&[("x", b"a"), ("./x", b"b")]).unwrap();
        let entries = crate::tar::extract(&tar).unwrap();
        assert_eq!(
            verify(&entries).unwrap_err().to_string(),
            "duplicate archive path"
        );
    }
}
