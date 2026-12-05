//! App-private diagnostic copies. The runtime's journals remain authoritative.

use crate::setup::DiagnosticLevel;
use anyhow::{ensure, Context, Result};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
#[cfg(unix)]
use std::os::unix::fs::OpenOptionsExt;
use std::{
    collections::BTreeMap,
    fs::{self, File, OpenOptions},
    io::{ErrorKind, Read, Write},
    path::{Path, PathBuf},
    sync::Mutex,
};
use trollm_core::plan::hex_sha256;

const FORMAT: &str = "trollm.android-segmented-diagnostic.v1";
const MAX_WORKERS: usize = 12;
pub(super) const MAX_PART_BYTES: usize = 256 * 1024;
const MAX_MANIFEST_BYTES: usize = 256 * 1024;
const MIB: usize = 1024 * 1024;
const MAX_RESERVED_BYTES: usize = 192 * MIB;
const ROOT: &str = "diagnostic-archives";
static ADM: Mutex<()> = Mutex::new(());

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Serialize, Deserialize, uniffi::Enum)]
#[serde(rename_all = "lowercase")]
pub enum DiagnosticArchiveBudget {
    #[default]
    Compact,
    Extended,
}

impl DiagnosticArchiveBudget {
    fn capacity(self, stream: Stream) -> usize {
        match (self, stream) {
            (Self::Compact, Stream::Requests) => 2 * MIB,
            (Self::Compact, _) => MIB,
            (Self::Extended, Stream::Receipts) => 4 * MIB,
            (Self::Extended, Stream::Requests) => 32 * MIB,
            (Self::Extended, Stream::Main) => 16 * MIB,
            (Self::Extended, Stream::Proxy) => 12 * MIB,
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Ord, PartialOrd, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub(super) enum Stream {
    Receipts,
    Requests,
    Main,
    Proxy,
}

impl Stream {
    fn name(self) -> &'static str {
        match self {
            Self::Receipts => "receipts",
            Self::Requests => "requests",
            Self::Main => "main",
            Self::Proxy => "proxy",
        }
    }

    fn filename(self, index: usize) -> String {
        format!("{}-{index:03}.jsonl", self.name())
    }
}

#[derive(Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Part {
    file: String,
    bytes: usize,
    sha256: String,
    records: u64,
    first_seq: u64,
    last_seq: u64,
}

#[derive(Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Coverage {
    first_sequence_exclusive: Option<u64>,
    last_observed_seq: Option<u64>,
    omitted: u64,
    bytes: usize,
    quota_bytes: usize,
    parts: Vec<Part>,
}

impl Coverage {
    fn start(boundary: Option<u64>, quota_bytes: usize) -> Self {
        Self {
            first_sequence_exclusive: boundary,
            last_observed_seq: boundary,
            omitted: 0,
            bytes: 0,
            quota_bytes,
            parts: Vec::new(),
        }
    }
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Manifest {
    format: String,
    run_id: String,
    worker_id: String,
    flow_sha256: String,
    installation_sha256: String,
    level: DiagnosticLevel,
    budget: DiagnosticArchiveBudget,
    case_pack_sha256: Option<String>,
    models: Vec<Value>,
    worker_state: String,
    streams: BTreeMap<Stream, Coverage>,
}

pub(super) struct Archive {
    dir: PathBuf,
    manifest: Manifest,
    tail_hash: BTreeMap<Stream, Sha256>,
    storage_failed: bool,
}

fn valid_id(value: &str) -> bool {
    uuid::Uuid::parse_str(value).is_ok_and(|id| id.to_string() == value)
}

fn digest(value: &str) -> bool {
    value.len() == 64
        && value
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

impl Archive {
    #[allow(clippy::too_many_arguments)]
    pub(super) fn create(
        base: &Path,
        run_id: &str,
        worker_id: &str,
        flow_sha: &str,
        installation_sha: &str,
        level: DiagnosticLevel,
        budget: DiagnosticArchiveBudget,
        starts: [Option<u64>; 2],
    ) -> Result<Self> {
        ensure!(
            valid_id(run_id) && valid_id(worker_id),
            "invalid diagnostic archive identity"
        );
        ensure!(
            level != DiagnosticLevel::Off,
            "diagnostic archive requires consent"
        );
        let _admission = ADM.lock().unwrap();
        let root = base.join(ROOT);
        fs::create_dir_all(&root)?;
        for entry in fs::read_dir(&root)? {
            let entry = entry?;
            let name = entry.file_name();
            if name
                .to_str()
                .and_then(|name| name.strip_prefix('.'))
                .and_then(|name| name.strip_suffix(".creating"))
                .is_some_and(valid_id)
                && entry.file_type()?.is_dir()
            {
                fs::remove_dir_all(entry.path())?;
            }
        }
        ensure!(
            fs::read_dir(&root)?.take(MAX_WORKERS).count() < MAX_WORKERS,
            "diagnostic archive quota exhausted"
        );
        let dir = root.join(format!(".{worker_id}.creating"));
        let [main, proxy] = starts;
        let mut streams = BTreeMap::from([(
            Stream::Receipts,
            Coverage::start(main, budget.capacity(Stream::Receipts)),
        )]);
        if level == DiagnosticLevel::Content {
            streams.extend([
                (
                    Stream::Requests,
                    Coverage::start(main, budget.capacity(Stream::Requests)),
                ),
                (
                    Stream::Main,
                    Coverage::start(main, budget.capacity(Stream::Main)),
                ),
                (
                    Stream::Proxy,
                    Coverage::start(proxy, budget.capacity(Stream::Proxy)),
                ),
            ]);
        }
        let mut reserved = streams
            .values()
            .map(|scope| scope.quota_bytes)
            .sum::<usize>();
        for entry in fs::read_dir(&root)?.take(MAX_WORKERS) {
            let entry = entry?;
            if entry.file_name().to_str().is_some_and(valid_id) && entry.file_type()?.is_dir() {
                let current = read_manifest(&entry.path().join("manifest.json"))?;
                reserved += current
                    .streams
                    .values()
                    .map(|scope| scope.quota_bytes)
                    .sum::<usize>();
            }
        }
        ensure!(
            reserved <= MAX_RESERVED_BYTES,
            "diagnostic archive disk reservation exhausted"
        );
        fs::create_dir(&dir)?;
        let mut archive = Self {
            dir,
            manifest: Manifest {
                format: FORMAT.into(),
                run_id: run_id.into(),
                worker_id: worker_id.into(),
                flow_sha256: flow_sha.into(),
                installation_sha256: installation_sha.into(),
                level,
                budget,
                case_pack_sha256: None,
                models: Vec::new(),
                worker_state: "active".into(),
                streams,
            },
            tail_hash: BTreeMap::new(),
            storage_failed: false,
        };
        let ready = root.join(worker_id);
        if let Err(error) = archive.persist().and_then(|()| {
            fs::rename(&archive.dir, &ready)?;
            Ok(())
        }) {
            let _ = fs::remove_dir_all(&archive.dir);
            return Err(error);
        }
        archive.dir = ready;
        File::open(root)?.sync_all()?;
        Ok(archive)
    }

    fn persist(&self) -> Result<()> {
        let bytes = serde_json::to_vec(&self.manifest)?;
        ensure!(
            bytes.len() <= MAX_MANIFEST_BYTES,
            "diagnostic manifest exceeds bound"
        );
        trollm_core::artifacts::write_private_atomic(&self.dir, "manifest.json", &bytes)?;
        Ok(())
    }

    pub(super) fn provenance(&mut self, case_pack: Option<&str>, models: Vec<Value>) -> Result<()> {
        ensure!(
            case_pack.is_none_or(digest) && models.len() <= 128,
            "diagnostic provenance exceeds bound"
        );
        self.manifest.case_pack_sha256 = case_pack.map(str::to_owned);
        self.manifest.models = models;
        self.persist().inspect_err(|_| self.storage_failed = true)
    }

    pub(super) fn mark_active(&mut self) -> Result<()> {
        if self.manifest.worker_state != "active" {
            self.checkpoint("active")?;
        }
        Ok(())
    }

    pub(super) fn checkpoint(&mut self, state: &str) -> Result<()> {
        ensure!(
            !self.storage_failed,
            "diagnostic archive storage unavailable"
        );
        self.manifest.worker_state = state.into();
        self.persist().inspect_err(|_| self.storage_failed = true)
    }

    pub(super) fn record(
        &mut self,
        stream: Stream,
        seq: u64,
        original_sha256: &str,
        redacted_fields: u64,
        data: Option<Value>,
    ) -> Result<()> {
        if self.storage_failed {
            anyhow::bail!("diagnostic archive storage unavailable");
        }
        let Some(coverage) = self.manifest.streams.get_mut(&stream) else {
            return Ok(());
        };
        // A failed historical scan or a stale/out-of-order event cannot grant scope.
        let Some(previous) = coverage.last_observed_seq else {
            return Ok(());
        };
        ensure!(seq > previous, "diagnostic stream sequence did not advance");
        ensure!(
            digest(original_sha256),
            "diagnostic source digest unavailable"
        );
        coverage.last_observed_seq = Some(seq);
        self.manifest.worker_state = "active".into();
        let bytes = data
            .map(|data| {
                let mut line = serde_json::to_vec(&json!({
                    "stream": stream, "seq": seq, "originalSha256": original_sha256,
                    "redactedFields": redacted_fields, "data": data,
                }))?;
                line.push(b'\n');
                Ok::<_, serde_json::Error>(line)
            })
            .transpose()?;
        let Some(bytes) = bytes.filter(|bytes| {
            bytes.len() <= MAX_PART_BYTES && coverage.bytes + bytes.len() <= coverage.quota_bytes
        }) else {
            coverage.omitted = coverage.omitted.saturating_add(1);
            return self.persist().inspect_err(|_| self.storage_failed = true);
        };
        let result = (|| -> Result<()> {
            let use_tail = coverage
                .parts
                .last()
                .is_some_and(|part| part.bytes + bytes.len() <= MAX_PART_BYTES);
            if !use_tail {
                coverage.parts.push(Part {
                    file: stream.filename(coverage.parts.len() + 1),
                    bytes: 0,
                    sha256: String::new(),
                    records: 0,
                    first_seq: seq,
                    last_seq: seq,
                });
                self.tail_hash.insert(stream, Sha256::new());
            }
            let part = coverage.parts.last_mut().expect("archive part selected");
            let mut options = OpenOptions::new();
            options.append(use_tail).write(true).create_new(!use_tail);
            #[cfg(unix)]
            options.mode(0o600);
            let mut file = options.open(self.dir.join(&part.file))?;
            ensure!(
                file.metadata()?.len() == part.bytes as u64,
                "diagnostic segment changed"
            );
            file.write_all(&bytes)?;
            file.sync_data()?;
            let hasher = self
                .tail_hash
                .get_mut(&stream)
                .context("diagnostic part hash missing")?;
            hasher.update(&bytes);
            part.sha256 = format!("{:x}", hasher.clone().finalize());
            part.bytes += bytes.len();
            part.records += 1;
            part.last_seq = seq;
            coverage.bytes += bytes.len();
            Ok(())
        })();
        result
            .and_then(|()| self.persist())
            .inspect_err(|_| self.storage_failed = true)
    }
}

fn bounded_file(path: &Path, length: usize) -> Result<File> {
    let metadata = fs::symlink_metadata(path)?;
    ensure!(
        metadata.is_file() && metadata.len() <= length as u64,
        "invalid diagnostic file"
    );
    Ok(File::open(path)?)
}

fn read_manifest(path: &Path) -> Result<Manifest> {
    let mut data = Vec::new();
    bounded_file(path, MAX_MANIFEST_BYTES)?
        .take(MAX_MANIFEST_BYTES as u64 + 1)
        .read_to_end(&mut data)?;
    ensure!(
        data.len() <= MAX_MANIFEST_BYTES,
        "diagnostic manifest exceeds bound"
    );
    let mut manifest: Manifest = serde_json::from_slice(&data)?;
    ensure!(
        manifest.format == FORMAT
            && valid_id(&manifest.run_id)
            && valid_id(&manifest.worker_id)
            && digest(&manifest.flow_sha256)
            && digest(&manifest.installation_sha256)
            && manifest.case_pack_sha256.as_deref().is_none_or(digest)
            && manifest.models.len() <= 128,
        "invalid diagnostic manifest identity"
    );
    let streams = match manifest.level {
        DiagnosticLevel::Receipts => &[Stream::Receipts][..],
        DiagnosticLevel::Content => &[
            Stream::Receipts,
            Stream::Requests,
            Stream::Main,
            Stream::Proxy,
        ][..],
        DiagnosticLevel::Off => anyhow::bail!("diagnostic manifest lacks consent"),
    };
    ensure!(
        manifest.streams.keys().copied().eq(streams.iter().copied()),
        "invalid diagnostic stream scope"
    );
    for (&stream, coverage) in &manifest.streams {
        ensure!(
            coverage.quota_bytes == manifest.budget.capacity(stream)
                && coverage.bytes <= coverage.quota_bytes,
            "diagnostic stream exceeds quota"
        );
        if coverage.first_sequence_exclusive.is_none() {
            ensure!(
                coverage.last_observed_seq.is_none()
                    && coverage.parts.is_empty()
                    && coverage.bytes == 0
                    && coverage.omitted == 0,
                "unverified diagnostic scope"
            );
            continue;
        }
        let mut previous = coverage.first_sequence_exclusive.unwrap();
        let mut bytes = 0usize;
        for (index, part) in coverage.parts.iter().enumerate() {
            ensure!(
                part.file == stream.filename(index + 1)
                    && (1..=MAX_PART_BYTES).contains(&part.bytes)
                    && digest(&part.sha256)
                    && part.records > 0
                    && part.first_seq > previous
                    && part.last_seq >= part.first_seq
                    && part.records <= part.last_seq - part.first_seq + 1,
                "invalid diagnostic part metadata"
            );
            previous = part.last_seq;
            bytes += part.bytes;
        }
        ensure!(
            bytes == coverage.bytes
                && coverage
                    .last_observed_seq
                    .is_some_and(|seq| seq >= previous),
            "diagnostic stream totals differ"
        );
    }
    match manifest.worker_state.as_str() {
        "active" => manifest.worker_state = "interrupted".into(),
        "running" | "paused" | "succeeded" | "failed" | "cancelled" | "worker-error" => {}
        _ => anyhow::bail!("invalid diagnostic worker state"),
    }
    Ok(manifest)
}

fn directory(base: &Path, worker_id: &str) -> Result<PathBuf> {
    ensure!(valid_id(worker_id), "invalid diagnostic worker identity");
    let path = base.join(ROOT).join(worker_id);
    ensure!(
        fs::symlink_metadata(&path)?.is_dir(),
        "invalid diagnostic worker directory"
    );
    Ok(path)
}

pub(super) fn list(base: &Path, run_id: &str) -> Result<String> {
    let entries = match fs::read_dir(base.join(ROOT)) {
        Ok(entries) => entries,
        Err(error) if error.kind() == ErrorKind::NotFound => return Ok("[]".into()),
        Err(error) => return Err(error.into()),
    };
    let mut manifests = Vec::new();
    for entry in entries.take(MAX_WORKERS) {
        let entry = entry?;
        let Some(name) = entry
            .file_name()
            .into_string()
            .ok()
            .filter(|name| valid_id(name))
        else {
            continue;
        };
        let dir = directory(base, &name)?;
        let manifest = read_manifest(&dir.join("manifest.json"))?;
        ensure!(
            manifest.worker_id == name,
            "diagnostic archive worker mismatch"
        );
        if manifest.run_id == run_id {
            manifests.push(manifest);
        }
    }
    manifests.sort_by(|left, right| left.worker_id.cmp(&right.worker_id));
    Ok(serde_json::to_string(&manifests)?)
}

pub(super) fn manifest(base: &Path, run_id: &str, worker_id: &str) -> Result<String> {
    let dir = directory(base, worker_id)?;
    let manifest = read_manifest(&dir.join("manifest.json"))?;
    ensure!(
        manifest.run_id == run_id && manifest.worker_id == worker_id,
        "diagnostic archive scope differs"
    );
    Ok(serde_json::to_string(&manifest)?)
}

pub(super) fn part(base: &Path, run_id: &str, worker_id: &str, name: &str) -> Result<String> {
    let dir = directory(base, worker_id)?;
    let manifest = read_manifest(&dir.join("manifest.json"))?;
    ensure!(
        manifest.run_id == run_id && manifest.worker_id == worker_id,
        "diagnostic archive scope differs"
    );
    let part = manifest
        .streams
        .values()
        .flat_map(|coverage| &coverage.parts)
        .find(|part| part.file == name)
        .context("diagnostic part unavailable")?;
    // An interruption can leave an uncommitted suffix after the last manifest
    // replacement. Export only the completely verified prefix.
    let mut raw = Vec::with_capacity(part.bytes);
    bounded_file(&dir.join(name), MAX_PART_BYTES)?
        .take(part.bytes as u64)
        .read_to_end(&mut raw)?;
    ensure!(
        raw.len() == part.bytes && raw.ends_with(b"\n") && hex_sha256(&raw) == part.sha256,
        "diagnostic part is missing or corrupt"
    );
    Ok(String::from_utf8(raw)?)
}

pub(super) fn delete(base: &Path, run_id: &str) -> Result<()> {
    let _admission = ADM.lock().unwrap();
    let entries = match fs::read_dir(base.join(ROOT)) {
        Ok(entries) => entries,
        Err(error) if error.kind() == ErrorKind::NotFound => return Ok(()),
        Err(error) => return Err(error.into()),
    };
    for entry in entries.take(MAX_WORKERS) {
        let entry = entry?;
        let Some(name) = entry
            .file_name()
            .into_string()
            .ok()
            .filter(|name| valid_id(name))
        else {
            continue;
        };
        let dir = directory(base, &name)?;
        let saved = read_manifest(&dir.join("manifest.json"))?;
        if saved.worker_id == name && saved.run_id == run_id {
            fs::remove_dir_all(dir)?;
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use uuid::Uuid;

    const SOURCE: &str = "1234567890abcdef1234567890abcdef1234567890abcdef1234567890abcdef";

    struct Scratch(PathBuf);
    impl Scratch {
        fn new() -> Self {
            let path = std::env::temp_dir().join(format!("trollm-segments-{}", Uuid::new_v4()));
            fs::create_dir(&path).unwrap();
            Self(path)
        }
    }
    impl Drop for Scratch {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    fn archive(base: &Path, level: DiagnosticLevel, start: [Option<u64>; 2]) -> Archive {
        Archive::create(
            base,
            &Uuid::new_v4().to_string(),
            &Uuid::new_v4().to_string(),
            SOURCE,
            SOURCE,
            level,
            DiagnosticArchiveBudget::Compact,
            start,
        )
        .unwrap()
    }

    #[test]
    fn extended_budget_captures_v342_scale_and_fills_multiple_parts() {
        let base = Scratch::new();
        let mut capture = Archive::create(
            &base.0,
            &Uuid::new_v4().to_string(),
            &Uuid::new_v4().to_string(),
            SOURCE,
            SOURCE,
            DiagnosticLevel::Content,
            DiagnosticArchiveBudget::Extended,
            [Some(0), Some(0)],
        )
        .unwrap();
        for seq in 1..=620 {
            capture
                .record(Stream::Receipts, seq, SOURCE, 0, Some(json!({"seq":seq})))
                .unwrap();
            capture
                .record(
                    Stream::Main,
                    seq,
                    SOURCE,
                    0,
                    Some(json!({"detail":"x".repeat(2048)})),
                )
                .unwrap();
            if seq <= 96 {
                capture
                    .record(
                        Stream::Requests,
                        seq,
                        SOURCE,
                        0,
                        Some(json!({"prompt":"x".repeat(96 * 1024)})),
                    )
                    .unwrap();
            }
        }
        capture.checkpoint("succeeded").unwrap();
        let saved = read_manifest(&capture.dir.join("manifest.json")).unwrap();
        assert_eq!(
            saved.streams[&Stream::Receipts]
                .parts
                .iter()
                .map(|part| part.records)
                .sum::<u64>(),
            620
        );
        let requests = &saved.streams[&Stream::Requests];
        assert_eq!(
            requests.parts.iter().map(|part| part.records).sum::<u64>(),
            96
        );
        assert!(requests.bytes > 8 * MIB);
        assert!(requests.parts.len() > 1);
        assert!(saved.streams[&Stream::Main].bytes > MIB);
        assert!(saved.streams.values().all(|scope| scope.omitted == 0));
        for record in &requests.parts {
            assert!(part(&base.0, &saved.run_id, &saved.worker_id, &record.file).is_ok());
            assert!(part(
                &base.0,
                &Uuid::new_v4().to_string(),
                &saved.worker_id,
                &record.file
            )
            .is_err());
        }
    }

    #[test]
    fn cold_watermarks_and_missing_historical_boundary_are_independent() {
        let base = Scratch::new();
        let mut capture = archive(&base.0, DiagnosticLevel::Content, [Some(120), None]);
        assert!(capture
            .record(Stream::Main, 119, SOURCE, 0, Some(json!({"private":"old"})))
            .is_err());
        capture
            .record(Stream::Main, 121, SOURCE, 0, Some(json!({"safe":"new"})))
            .unwrap();
        capture
            .record(
                Stream::Proxy,
                1,
                SOURCE,
                0,
                Some(json!({"private":"unverified"})),
            )
            .unwrap();
        let saved = read_manifest(&capture.dir.join("manifest.json")).unwrap();
        assert_eq!(saved.streams[&Stream::Main].parts[0].first_seq, 121);
        assert!(saved.streams[&Stream::Proxy].parts.is_empty());
        let visible = part(&base.0, &saved.run_id, &saved.worker_id, "main-001.jsonl").unwrap();
        assert!(visible.contains("new"));
        assert!(!visible.contains("old"));
        assert_eq!(saved.worker_state, "interrupted");
        let mut receipt_only = archive(&base.0, DiagnosticLevel::Receipts, [Some(121), None]);
        receipt_only
            .record(
                Stream::Requests,
                122,
                SOURCE,
                0,
                Some(json!({"private":true})),
            )
            .unwrap();
        assert!(!receipt_only.dir.join("requests-001.jsonl").exists());
    }

    #[test]
    fn verifies_durable_prefix_and_rejects_corrupted_or_missing_part() {
        let base = Scratch::new();
        let mut capture = archive(&base.0, DiagnosticLevel::Receipts, [Some(0), None]);
        capture
            .record(Stream::Receipts, 1, SOURCE, 0, Some(json!({"seq":1})))
            .unwrap();
        let run = &capture.manifest.run_id;
        let worker = &capture.manifest.worker_id;
        let name = "receipts-001.jsonl";
        let path = capture.dir.join(name);
        let original = part(&base.0, run, worker, name).unwrap();
        OpenOptions::new()
            .append(true)
            .open(&path)
            .unwrap()
            .write_all(br#"{"torn":"#)
            .unwrap();
        assert_eq!(part(&base.0, run, worker, name).unwrap(), original);
        fs::write(&path, b"corrupted").unwrap();
        assert!(part(&base.0, run, worker, name).is_err());
        fs::remove_file(path).unwrap();
        assert!(part(&base.0, run, worker, name).is_err());
    }

    #[test]
    fn quotas_record_omissions_and_delete_a_single_run() {
        let base = Scratch::new();
        let mut capture = archive(&base.0, DiagnosticLevel::Content, [Some(0), Some(0)]);
        for seq in 1..=10 {
            capture
                .record(
                    Stream::Main,
                    seq,
                    SOURCE,
                    0,
                    Some(json!({"data":"x".repeat(192 * 1024)})),
                )
                .unwrap();
        }
        let saved = read_manifest(&capture.dir.join("manifest.json")).unwrap();
        let main = &saved.streams[&Stream::Main];
        assert_eq!(main.omitted, 5);
        assert_eq!(main.last_observed_seq, Some(10));
        assert_eq!(main.parts.len(), 5);
        assert!(main.bytes <= main.quota_bytes);
        for _ in 1..MAX_WORKERS {
            archive(&base.0, DiagnosticLevel::Receipts, [Some(0), None]);
        }
        assert!(Archive::create(
            &base.0,
            &Uuid::new_v4().to_string(),
            &Uuid::new_v4().to_string(),
            SOURCE,
            SOURCE,
            DiagnosticLevel::Receipts,
            DiagnosticArchiveBudget::Compact,
            [Some(0), None]
        )
        .is_err());
        delete(&base.0, &saved.run_id).unwrap();
        assert_eq!(
            fs::read_dir(base.0.join(ROOT)).unwrap().count(),
            MAX_WORKERS - 1
        );
        archive(&base.0, DiagnosticLevel::Receipts, [Some(0), None]);
    }

    #[test]
    fn global_reservations_bound_concurrent_extended_workers() {
        let base = Scratch::new();
        let create = || {
            Archive::create(
                &base.0,
                &Uuid::new_v4().to_string(),
                &Uuid::new_v4().to_string(),
                SOURCE,
                SOURCE,
                DiagnosticLevel::Content,
                DiagnosticArchiveBudget::Extended,
                [Some(0), Some(0)],
            )
        };
        let first = create().unwrap();
        create().unwrap();
        create().unwrap();
        assert!(create().is_err());
        delete(&base.0, &first.manifest.run_id).unwrap();
        assert!(create().is_ok());
    }

    #[test]
    fn warm_resume_persists_active_state_before_a_new_receipt() {
        let base = Scratch::new();
        let mut capture = archive(&base.0, DiagnosticLevel::Receipts, [Some(0), None]);
        capture.checkpoint("paused").unwrap();
        let path = capture.dir.join("manifest.json");
        assert_eq!(read_manifest(&path).unwrap().worker_state, "paused");
        capture.mark_active().unwrap();
        // A lost process reads the persisted active marker as interrupted,
        // even before the next receipt could be committed.
        let saved = read_manifest(&path).unwrap();
        assert_eq!(saved.worker_state, "interrupted");
        assert!(saved.streams[&Stream::Receipts].parts.is_empty());
    }
}
