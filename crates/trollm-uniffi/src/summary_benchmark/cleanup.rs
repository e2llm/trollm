//! Explicit cache cleanup is limited to benchmark-owned hash-named files.
//! Existing flow revisions and saved run/replay references retain their weights.

use super::{workload, Model};
use crate::{TrollmError, TrollmRuntime};
use anyhow::{ensure, Context, Result};
use serde_json::Value;
use std::collections::{BTreeSet, HashMap};
use std::fs;
use std::io::{ErrorKind, Read};
use std::path::{Path, PathBuf};

const MAX_REFERENCE_ENTRIES: usize = 4096;
const MAX_CONFIGURATION_BYTES: usize = 1024 * 1024;
const MAX_REPLAY_RECEIPT_BYTES: usize = 4 * 1024 * 1024;

#[derive(Debug, PartialEq, Eq, uniffi::Enum)]
pub enum SummaryBenchmarkCleanupReason {
    Available,
    NoOwnedFiles,
    Referenced,
    ReferenceInventoryUnavailable,
    Busy,
    StorageError,
}

#[derive(uniffi::Record)]
pub struct SummaryBenchmarkCleanup {
    pub eligible_config_ids: Vec<String>,
    pub retained_config_ids: Vec<String>,
    pub removed_config_ids: Vec<String>,
    pub reason: SummaryBenchmarkCleanupReason,
}

impl SummaryBenchmarkCleanup {
    fn empty(reason: SummaryBenchmarkCleanupReason) -> Self {
        Self {
            eligible_config_ids: vec![],
            retained_config_ids: vec![],
            removed_config_ids: vec![],
            reason,
        }
    }
}

fn digest(value: &str) -> bool {
    value.len() == 64
        && value
            .bytes()
            .all(|byte| matches!(byte, b'0'..=b'9' | b'a'..=b'f'))
}

/// Inspect only known app-owned reference stores. An unexpected, malformed or
/// unreadable directory prevents eviction instead of implying it has no pins.
fn entries(root: &Path) -> Result<Vec<fs::DirEntry>> {
    match fs::symlink_metadata(root) {
        Ok(metadata) => ensure!(metadata.is_dir(), "invalid reference store"),
        Err(error) if error.kind() == ErrorKind::NotFound => return Ok(vec![]),
        Err(error) => return Err(error.into()),
    }
    let mut output = Vec::new();
    for entry in fs::read_dir(root)? {
        ensure!(
            output.len() < MAX_REFERENCE_ENTRIES,
            "reference store exceeds bound"
        );
        output.push(entry?);
    }
    Ok(output)
}

fn bounded_read(path: &Path, limit: usize) -> Result<Vec<u8>> {
    ensure!(
        fs::symlink_metadata(path)?.is_file(),
        "invalid reference file"
    );
    let mut bytes = Vec::new();
    fs::File::open(path)?
        .take((limit + 1) as u64)
        .read_to_end(&mut bytes)?;
    ensure!(bytes.len() <= limit, "reference file exceeds bound");
    Ok(bytes)
}

fn protect(pins: &mut BTreeSet<String>, hash: String) -> Result<()> {
    ensure!(digest(&hash), "invalid saved model pin");
    pins.insert(hash);
    Ok(())
}

fn protect_model_links(
    pins: &mut BTreeSet<String>,
    directory: &Path,
    external: &Path,
) -> Result<()> {
    for entry in entries(directory)? {
        if entry.file_type()?.is_symlink() {
            let target = entry.path().canonicalize()?;
            ensure!(target.is_file(), "unexpected model directory link");
            if target.parent() == Some(external) {
                let hash = target
                    .file_stem()
                    .and_then(|stem| stem.to_str())
                    .context("invalid linked model")?;
                ensure!(
                    target.extension().is_some_and(|ext| ext == "gguf"),
                    "invalid linked model"
                );
                protect(pins, hash.to_owned())?;
            }
        }
    }
    Ok(())
}

fn protected_pins(base: &Path, external: &Path) -> Result<BTreeSet<String>> {
    let mut pins = BTreeSet::new();
    // Staged personal reviews and confirmed but unreconciled installation
    // archives can refer to a model before its setup has been materialized.
    for directory in [
        "personal-review",
        "personal-installs",
        "diagnostic-archives",
        "selected-installations",
    ] {
        ensure!(
            entries(&base.join(directory))?.is_empty(),
            "unresolved local references"
        );
    }
    let mut known_flow_pins = BTreeSet::new();
    // Scan both native installation stores, including all retained revisions.
    for directory in ["bundles", "bundle-revisions"] {
        for entry in entries(&base.join(directory))? {
            let address = entry
                .file_name()
                .into_string()
                .map_err(|_| anyhow::anyhow!("invalid bundle address"))?;
            ensure!(
                entry.file_type()?.is_dir() && digest(&address),
                "unresolved bundle reference"
            );
            let setup = if directory == "bundles" {
                crate::bundle::installed_flow_setup(base, &address)?
            } else {
                crate::bundle::revision_setup(base, &address)?
            };
            if let Some(setup) = setup {
                for model in setup.models.into_values() {
                    protect(&mut pins, model.sha256)?;
                }
            }
            // Child flow discovery pins also belong to this verified bundle.
            let manifest: trollm_flow::archive::BundleManifest =
                serde_json::from_slice(&bounded_read(
                    &entry.path().join(crate::bundle::MANIFEST_NAME),
                    MAX_CONFIGURATION_BYTES,
                )?)?;
            for member in manifest
                .files
                .into_iter()
                .filter(|file| file.path.ends_with(".flow.yaml"))
            {
                known_flow_pins.insert(member.sha256);
            }
        }
    }
    // A flow discovery pin with no materialized bundle leaves its setup unknown.
    for entry in entries(&base.join("flows"))? {
        let name = entry
            .file_name()
            .into_string()
            .map_err(|_| anyhow::anyhow!("invalid flow reference"))?;
        let hash = name
            .strip_suffix(".flow.yaml")
            .or_else(|| name.strip_suffix(".flow.yaml.sig"))
            .filter(|value| digest(value))
            .context("invalid flow pin")?;
        ensure!(
            entry.file_type()?.is_file() && known_flow_pins.contains(hash),
            "unresolved flow setup reference"
        );
        if name.ends_with(".flow.yaml") {
            ensure!(
                trollm_core::plan::hex_sha256(&bounded_read(
                    &entry.path(),
                    MAX_CONFIGURATION_BYTES
                )?) == hash,
                "flow discovery pin changed"
            );
        }
    }
    for entry in entries(&base.join("runs"))? {
        let id = entry
            .file_name()
            .into_string()
            .map_err(|_| anyhow::anyhow!("invalid run reference"))?;
        ensure!(entry.file_type()?.is_dir(), "invalid run reference");
        crate::history::validate_run_id(&id)?;
        // Android persists its effective configuration. A missing configuration
        // could be a legacy or interrupted run, so keep weights conservatively.
        let bytes = bounded_read(
            &entry.path().join(crate::configuration::CONFIGURATION_FILE),
            MAX_CONFIGURATION_BYTES,
        )?;
        let configuration: crate::configuration::RunConfiguration = serde_json::from_slice(&bytes)?;
        ensure!(configuration.version == 1, "unknown run configuration");
        for model in configuration.models.into_values() {
            protect(&mut pins, model.sha256)?;
            if let Some(name) = Path::new(&model.path)
                .file_name()
                .and_then(|name| name.to_str())
            {
                if let Some(hash) = name.strip_suffix(".gguf").filter(|value| digest(value)) {
                    protect(&mut pins, hash.to_owned())?;
                }
            }
        }
    }
    for entry in entries(&base.join("frozen-replays"))? {
        let id = entry
            .file_name()
            .into_string()
            .map_err(|_| anyhow::anyhow!("invalid replay reference"))?;
        if id == "worker.lock" && entry.file_type()?.is_file() {
            continue;
        }
        ensure!(entry.file_type()?.is_dir(), "invalid replay reference");
        crate::history::validate_run_id(&id)?;
        let bytes = bounded_read(&entry.path().join("results.json"), MAX_REPLAY_RECEIPT_BYTES)?;
        let receipt: Value = serde_json::from_slice(&bytes)?;
        ensure!(
            receipt["format"] == "trollm.frozen-call-results.v1" && receipt["runId"] == id,
            "invalid replay reference"
        );
        let hash = receipt["modelSha256"]
            .as_str()
            .context("missing replay model pin")?;
        protect(&mut pins, hash.to_owned())?;
    }
    protect_model_links(&mut pins, &base.join("models"), external)?;
    protect_model_links(&mut pins, external, external)?;
    Ok(pins)
}

/// A same-length replacement at the same path is a different cleanup
/// candidate. Compare identity and both timestamps under the admission and
/// installation locks, immediately before removing any reviewed file.
#[derive(Debug, PartialEq, Eq)]
struct CleanupFile {
    path: PathBuf,
    // The opaque stamp is captured when Android verifies the download.
    // Match Android Os.lstat's signed long decimal representation and
    // retain nanosecond timestamps on both sides of the bridge.
    identity: String,
}

fn eligible_file(root: &Path, hash: &str, bytes: u64) -> Result<Option<CleanupFile>> {
    ensure!(digest(hash), "invalid model pin");
    let path = root.join(format!("{hash}.gguf"));
    let metadata = match fs::symlink_metadata(&path) {
        Ok(metadata) => metadata,
        Err(error) if error.kind() == ErrorKind::NotFound => return Ok(None),
        Err(error) => return Err(error.into()),
    };
    if !metadata.is_file() || metadata.len() != bytes || path.canonicalize()? != path {
        return Ok(None);
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        if metadata.nlink() != 1 {
            return Ok(None);
        }
        Ok(Some(CleanupFile {
            path,
            identity: format!(
                "{}.{}.{}.{}.{}.{}.{}",
                metadata.dev() as i64,
                metadata.ino() as i64,
                metadata.len(),
                metadata.mtime(),
                metadata.mtime_nsec(),
                metadata.ctime(),
                metadata.ctime_nsec(),
            ),
        }))
    }
    #[cfg(not(unix))]
    Ok(None)
}

#[uniffi::export]
impl TrollmRuntime {
    /// Preview or remove only verified cache pins that Android's download
    /// coordinator recorded as acquired solely by Summary-30. The caller
    /// supplies the saved file identity for each owned hash, override hashes
    /// and a fail-closed signal for opaque editor/draft or replay storage.
    /// No caller-supplied path is used. Recheck the original identity after
    /// inventory, then recheck it again just before unlinking.
    pub fn summary_benchmark_cleanup(
        &self,
        owned_pins: HashMap<String, String>,
        protected_overrides: Vec<String>,
        opaque_references: bool,
        remove: bool,
    ) -> Result<SummaryBenchmarkCleanup, TrollmError> {
        use SummaryBenchmarkCleanupReason as Reason;
        let _admission = self.resume_lock.lock().unwrap();
        let _install = self.install_lock.lock().unwrap();
        if self.runs.has_active()
            || self.has_active_summary_benchmark()
            || self.has_active_frozen_replay().unwrap_or(true)
        {
            return Ok(SummaryBenchmarkCleanup::empty(Reason::Busy));
        }
        let selected: Vec<&Model> = workload()?
            .profile
            .models
            .iter()
            .filter(|model| owned_pins.contains_key(&model.sha256))
            .collect();
        if selected.is_empty() {
            return Ok(SummaryBenchmarkCleanup::empty(Reason::NoOwnedFiles));
        }
        let retained: Vec<String> = selected
            .iter()
            .map(|model| model.config_id.clone())
            .collect();
        let unavailable = || SummaryBenchmarkCleanup {
            retained_config_ids: retained.clone(),
            ..SummaryBenchmarkCleanup::empty(Reason::ReferenceInventoryUnavailable)
        };
        if opaque_references
            || protected_overrides.len() > MAX_REFERENCE_ENTRIES
            || protected_overrides.iter().any(|hash| !digest(hash))
        {
            return Ok(unavailable());
        }
        let Some(external) = self
            .android_storage
            .as_ref()
            .and_then(|storage| storage.external_models.as_ref())
        else {
            return Ok(unavailable());
        };
        let root = external
            .canonicalize()
            .ok()
            .filter(|path| path == external && path.is_dir());
        let Some(root) = root else {
            return Ok(unavailable());
        };
        if self.verify_saved_personal_references().is_err() {
            return Ok(unavailable());
        }
        let Ok(mut references) = protected_pins(&self.base, &root) else {
            return Ok(unavailable());
        };
        references.extend(protected_overrides);
        let mut result = SummaryBenchmarkCleanup::empty(Reason::NoOwnedFiles);
        let mut files = Vec::new();
        for model in selected {
            if references.contains(&model.sha256) {
                result.retained_config_ids.push(model.config_id.clone());
                continue;
            }
            match eligible_file(&root, &model.sha256, model.size_bytes) {
                Ok(Some(candidate)) if candidate.identity == owned_pins[&model.sha256] => {
                    result.eligible_config_ids.push(model.config_id.clone());
                    files.push((model, candidate));
                }
                Ok(_) => result.retained_config_ids.push(model.config_id.clone()),
                Err(_) => return Ok(unavailable()),
            }
        }
        result.reason = if !files.is_empty() {
            Reason::Available
        } else if !result.retained_config_ids.is_empty() {
            Reason::Referenced
        } else {
            Reason::NoOwnedFiles
        };
        if remove {
            for (model, candidate) in files {
                // Recheck exact eligibility immediately before unlinking. The
                // Android download coordinator also holds its transfer lock.
                if eligible_file(&root, &model.sha256, model.size_bytes)
                    .ok()
                    .flatten()
                    .as_ref()
                    == Some(&candidate)
                    && fs::remove_file(&candidate.path).is_ok()
                {
                    result.removed_config_ids.push(model.config_id.clone());
                } else {
                    result.retained_config_ids.push(model.config_id.clone());
                    result.reason = Reason::StorageError;
                }
            }
        }
        Ok(result)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    struct TestDirectory(PathBuf);
    impl TestDirectory {
        fn new() -> Self {
            let root = std::env::temp_dir()
                .join(format!("trollm-summary-cleanup-{}", uuid::Uuid::new_v4()));
            fs::create_dir_all(&root).unwrap();
            Self(root.canonicalize().unwrap())
        }
    }
    impl Drop for TestDirectory {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    #[test]
    fn preserves_run_and_replay_references_and_rejects_damaged_inventory() {
        let root = TestDirectory::new();
        let external = root.0.join("external");
        fs::create_dir(&external).unwrap();
        let run_id = uuid::Uuid::new_v4().to_string();
        let run = root.0.join("runs").join(&run_id);
        fs::create_dir_all(&run).unwrap();
        let a = "a".repeat(64);
        let b = "b".repeat(64);
        let c = "c".repeat(64);
        fs::write(run.join(crate::configuration::CONFIGURATION_FILE), serde_json::json!({
            "version":1,"models":{"coder":{"path":format!("/models/{b}.gguf"),"sha256":a,"ctx":4096,"temperature":0.2,"topP":0.95}},"connections":{}
        }).to_string()).unwrap();
        let replay_id = uuid::Uuid::new_v4().to_string();
        let replay = root.0.join("frozen-replays").join(&replay_id);
        fs::create_dir_all(&replay).unwrap();
        fs::write(replay.join("results.json"), serde_json::json!({"format":"trollm.frozen-call-results.v1","runId":replay_id,"modelSha256":c}).to_string()).unwrap();
        assert_eq!(
            protected_pins(&root.0, &external).unwrap(),
            [a, b, c].into_iter().collect()
        );
        fs::write(replay.join("results.json"), "damaged").unwrap();
        assert!(protected_pins(&root.0, &external).is_err());
    }

    #[test]
    fn installed_setup_and_unresolved_personal_candidate_protect_weights() {
        let root = TestDirectory::new();
        let runtime = TrollmRuntime::new(root.0.to_str().unwrap().into(), None).unwrap();
        let external = root.0.join("external");
        fs::create_dir(&external).unwrap();
        let bundle =
            include_bytes!("../../../../apps/android/app/src/main/assets/flows/text-summary.tar");
        let installed = runtime.install_flow_bundle(bundle.to_vec()).unwrap();
        let setup = crate::bundle::installed_flow_setup(&runtime.base, &installed.flow_sha256)
            .unwrap()
            .unwrap();
        let expected: BTreeSet<_> = setup
            .models
            .into_values()
            .map(|model| model.sha256)
            .collect();
        assert_eq!(protected_pins(&runtime.base, &external).unwrap(), expected);
        let review = runtime.base.join("personal-review");
        fs::create_dir_all(&review).unwrap();
        fs::write(review.join("candidate.tar"), b"unknown pending candidate").unwrap();
        assert!(protected_pins(&runtime.base, &external).is_err());
    }

    #[cfg(unix)]
    #[test]
    fn preview_and_confirm_recheck_protected_pins_before_removing_only_selected_files() {
        let root = TestDirectory::new();
        let private = root.0.join("com.trollm.app/files");
        let external = root.0.join("Android/data/com.trollm.app/files/models");
        fs::create_dir_all(&private).unwrap();
        fs::create_dir_all(&external).unwrap();
        let runtime = TrollmRuntime::android(
            private.to_str().unwrap().into(),
            Some(external.to_str().unwrap().into()),
            None,
        )
        .unwrap();
        // Sparse size-only cache fixtures. No model weight bytes are loaded or transferred.
        let work = workload().unwrap();
        let first = &work.profile.models[0];
        let second = &work.profile.models[1];
        let first_path = external.join(format!("{}.gguf", first.sha256));
        let second_path = external.join(format!("{}.gguf", second.sha256));
        fs::File::create(&first_path)
            .unwrap()
            .set_len(first.size_bytes)
            .unwrap();
        fs::File::create(&second_path)
            .unwrap()
            .set_len(second.size_bytes)
            .unwrap();
        let unrelated = external.join("other.gguf");
        fs::write(&unrelated, b"other").unwrap();
        let ownership = |model: &Model| {
            let stamp = eligible_file(&external, &model.sha256, model.size_bytes)
                .unwrap()
                .unwrap()
                .identity;
            (model.sha256.clone(), stamp)
        };
        let mut owned = HashMap::from([
            ownership(first),
            ownership(second),
            ("../other.gguf".into(), "invalid".into()),
        ]);
        let preview = runtime
            .summary_benchmark_cleanup(owned.clone(), vec![second.sha256.clone()], false, false)
            .unwrap();
        assert_eq!(
            preview.eligible_config_ids,
            std::slice::from_ref(&first.config_id)
        );
        assert_eq!(
            preview.retained_config_ids,
            std::slice::from_ref(&second.config_id)
        );
        assert!(first_path.is_file() && second_path.is_file());
        let blocked = runtime
            .summary_benchmark_cleanup(owned.clone(), vec![], true, true)
            .unwrap();
        assert_eq!(
            blocked.reason,
            SummaryBenchmarkCleanupReason::ReferenceInventoryUnavailable
        );
        assert!(first_path.is_file() && second_path.is_file());
        let changed = runtime
            .summary_benchmark_cleanup(
                owned.clone(),
                vec![first.sha256.clone(), second.sha256.clone()],
                false,
                true,
            )
            .unwrap();
        assert!(changed.removed_config_ids.is_empty());
        // Replace the file after Android supplied its original stamp but
        // before Rust's first eligibility check. Two native observations of
        // the same replacement alone must never confer deletion authority.
        let replacement = external.join("replacement");
        fs::File::create(&replacement)
            .unwrap()
            .set_len(first.size_bytes)
            .unwrap();
        fs::rename(replacement, &first_path).unwrap();
        for remove in [false, true] {
            let stale = runtime
                .summary_benchmark_cleanup(
                    owned.clone(),
                    vec![second.sha256.clone()],
                    false,
                    remove,
                )
                .unwrap();
            assert!(stale.eligible_config_ids.is_empty());
            assert!(stale.removed_config_ids.is_empty());
            assert!(stale.retained_config_ids.contains(&first.config_id));
            assert!(first_path.is_file());
        }
        // A separately verified new acquisition has its own receipt.
        owned.extend([ownership(first)]);
        let confirmed = runtime
            .summary_benchmark_cleanup(owned, vec![second.sha256.clone()], false, true)
            .unwrap();
        assert_eq!(
            confirmed.removed_config_ids,
            std::slice::from_ref(&first.config_id)
        );
        assert!(!first_path.exists());
        assert!(second_path.is_file());
        assert_eq!(fs::read(unrelated).unwrap(), b"other");
    }

    #[cfg(unix)]
    #[test]
    fn only_exact_regular_unlinked_files_can_be_removed() {
        let root = TestDirectory::new();
        let a = "a".repeat(64);
        let b = "b".repeat(64);
        let file = root.0.join(format!("{a}.gguf"));
        fs::write(&file, b"model").unwrap();
        let reviewed = eligible_file(&root.0, &a, 5).unwrap().unwrap();
        assert_eq!(reviewed.path, file);
        let replacement = root.0.join("replacement");
        fs::write(&replacement, b"other").unwrap();
        fs::rename(&replacement, &file).unwrap();
        assert_ne!(eligible_file(&root.0, &a, 5).unwrap(), Some(reviewed));
        assert_eq!(fs::read(&file).unwrap(), b"other");
        assert!(eligible_file(&root.0, &a, 6).unwrap().is_none());
        assert!(eligible_file(&root.0, "../../arbitrary", 5).is_err());
        let alias = root.0.join(format!("{b}.gguf"));
        std::os::unix::fs::symlink(&file, &alias).unwrap();
        assert!(eligible_file(&root.0, &b, 5).unwrap().is_none());
        let mut pins = BTreeSet::new();
        protect_model_links(&mut pins, &root.0, &root.0).unwrap();
        assert!(pins.contains(&a));
        fs::remove_file(alias).unwrap();
        fs::hard_link(&file, root.0.join("another-link")).unwrap();
        assert!(eligible_file(&root.0, &a, 5).unwrap().is_none());
        assert_eq!(fs::read(file).unwrap(), b"other");
    }
}
