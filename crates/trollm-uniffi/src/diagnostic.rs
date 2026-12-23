//! Device-owner observations. They do not participate in execution or recovery.

use crate::{
    diagnostic_segments::{self, Archive, DiagnosticArchiveBudget, Stream},
    hardware_profile::{DiagnosticHardwareSample, HardwareProfile},
    hardware_timeline::{self, HardwareReading, Timeline},
    history, run,
    setup::{DiagnosticEvaluation, DiagnosticLevel},
    TrollmError, TrollmRuntime,
};
use anyhow::{ensure, Context, Result};
use serde::{Deserialize, Serialize};
use serde_json::{json, Map, Value};
use std::{
    fs,
    io::{ErrorKind, Read},
    path::{Path, PathBuf},
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc, Mutex, OnceLock,
    },
    time::Instant,
};
use trollm_core::{evidence::ModelCallCapture, plan::hex_sha256};

const ANDROID_APPLICATIONS: &[&str] = &[
    "com.trollm.app",
    "com.trollm.app.diagnostic.rc",
    #[cfg(feature = "handset-preview")]
    "com.trollm.app.preview",
];

#[derive(Clone)]
pub(crate) struct AndroidStorage {
    application_id: &'static str,
    #[cfg_attr(
        not(any(feature = "llama", test, target_os = "android")),
        allow(dead_code)
    )]
    pub(crate) external_models: Option<PathBuf>,
}

impl AndroidStorage {
    pub(crate) fn owns(&self, value: &Value) -> bool {
        value.as_str() == Some(self.application_id)
    }

    pub(crate) fn new(files_dir: &Path, external_models: Option<&Path>) -> Result<Self> {
        let application_id = files_dir.parent().and_then(Path::file_name);
        let application_id = ANDROID_APPLICATIONS
            .iter()
            .copied()
            .find(|id| application_id == Some(std::ffi::OsStr::new(id)))
            .filter(|_| files_dir.ends_with("files"))
            .context("invalid Android private files directory")?;
        let external_models = external_models
            .map(|path| -> Result<PathBuf> {
                let path = path.canonicalize()?;
                ensure!(
                    path.is_dir()
                        && path.ends_with(
                            Path::new("Android/data")
                                .join(application_id)
                                .join("files/models")
                        ),
                    "invalid Android external model directory"
                );
                Ok(path)
            })
            .transpose()?;
        Ok(Self {
            application_id,
            external_models,
        })
    }
}

const MAX_RECEIPTS: usize = 128;
const MAX_CONTENT_CALLS: usize = 32;
const MAX_CONTENT_TEXT: usize = 256 * 1024;
const MAX_SAMPLES: usize = 300;
const MAX_BYTES: usize = 4 * 1024 * 1024;
const STREAMS: [(&str, &str); 2] = [("main", "events.jsonl"), ("proxy", "proxy.events.jsonl")];
const MAX_REPORTS: usize = 12;
static STORE: Mutex<()> = Mutex::new(());

/// Build metadata captured by the APK at explicit diagnostic admission.
/// This private presentation identity is deliberately outside the exported
/// android-diagnostic.v1 device and receipt contracts.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize, uniffi::Record)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct DiagnosticBuildIdentity {
    pub app_version: String,
    pub app_version_code: u32,
    pub editor_revision: Option<String>,
    pub perfetto_revision: Option<String>,
}

impl DiagnosticBuildIdentity {
    fn product_version(&self, application_id: &str) -> Result<&str> {
        ensure!(
            (1..=80).contains(&self.app_version.len())
                && self
                    .app_version
                    .bytes()
                    .all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'.' | b'-' | b'+'))
                && (1..=2_100_000_000).contains(&self.app_version_code),
            "invalid diagnostic build version"
        );
        let product = if application_id == "com.trollm.app.preview" {
            let (product, suffix) = self
                .app_version
                .rsplit_once("-preview.")
                .context("handset preview version must identify its iteration")?;
            let iteration: u32 = suffix.parse()?;
            ensure!(
                (1..=99).contains(&iteration)
                    && suffix == iteration.to_string()
                    && self.app_version_code / 100 > 0
                    && self.app_version_code % 100 == iteration,
                "handset preview version and update code differ"
            );
            product
        } else {
            self.app_version.as_str()
        };
        // The native writer checks the exact compiled workspace version.
        // Reading an earlier checkpoint after an upgrade cannot require
        // equality with today's version, but still checks its bounded shape.
        ensure!(
            valid_product_version(product),
            "invalid diagnostic product version"
        );
        Ok(product)
    }

    fn validate(&self, application_id: &str, current: bool) -> Result<()> {
        let product = self.product_version(application_id)?;
        ensure!(
            !current || product == env!("CARGO_PKG_VERSION"),
            "APK product version differs from native runtime"
        );
        ensure!(
            self.editor_revision.is_some() == self.perfetto_revision.is_some()
                && self
                    .editor_revision
                    .as_deref()
                    .is_none_or(|revision| is_hex(revision, 64))
                && self
                    .perfetto_revision
                    .as_deref()
                    .is_none_or(perfetto_revision),
            "invalid embedded browser asset identity"
        );
        Ok(())
    }
}

fn valid_product_version(value: &str) -> bool {
    fn identifiers(value: &str, prerelease: bool) -> bool {
        value.split('.').all(|part| {
            !part.is_empty()
                && part
                    .bytes()
                    .all(|byte| byte.is_ascii_alphanumeric() || byte == b'-')
                && !(prerelease
                    && part.len() > 1
                    && part.starts_with('0')
                    && part.bytes().all(|byte| byte.is_ascii_digit()))
        })
    }

    let (version, build) = value
        .split_once('+')
        .map_or((value, None), |(v, b)| (v, Some(b)));
    let (core, prerelease) = version
        .split_once('-')
        .map_or((version, None), |(v, p)| (v, Some(p)));
    let parts: Vec<_> = core.split('.').collect();
    parts.len() == 3
        && parts.iter().all(|part| {
            !part.is_empty()
                && part.bytes().all(|byte| byte.is_ascii_digit())
                && (part.len() == 1 || !part.starts_with('0'))
        })
        && prerelease.is_none_or(|part| identifiers(part, true))
        && build.is_none_or(|part| identifiers(part, false))
}

fn perfetto_revision(value: &str) -> bool {
    if value.len() > 64 {
        return false;
    }
    let Some((version, hash)) = value
        .strip_prefix('v')
        .and_then(|value| value.split_once('-'))
    else {
        return false;
    };
    version.contains('.')
        && version
            .split('.')
            .all(|part| !part.is_empty() && part.bytes().all(|byte| byte.is_ascii_digit()))
        && (7..=64).contains(&hash.len())
        && is_hex(hash, hash.len())
}

const BUILD_IDENTITY_FORMAT: &str = "trollm.android-build-identity.v1";

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct SavedBuildIdentity {
    format: String,
    run_id: String,
    worker_id: String,
    application_id: String,
    apk_sha256: String,
    source_revision: String,
    identity: DiagnosticBuildIdentity,
}

#[derive(Clone, uniffi::Record)]
pub struct DiagnosticOverview {
    pub receipts_json: String,
    pub build_identity: Option<DiagnosticBuildIdentity>,
}

#[derive(Clone, Serialize, uniffi::Record)]
#[serde(rename_all = "camelCase")]
pub struct DiagnosticDevice {
    pub manufacturer: String,
    pub model: String,
    pub soc_manufacturer: String,
    pub soc_model: String,
    pub android_sdk: u32,
    pub firmware_build: String,
    pub abi: String,
    pub application_id: String,
    pub apk_sha256: String,
    pub revision: String,
    #[serde(skip_serializing)]
    pub build_identity: Option<DiagnosticBuildIdentity>,
}

impl DiagnosticDevice {
    fn validate(&self, android_storage: Option<&AndroidStorage>) -> Result<()> {
        for value in [
            &self.manufacturer,
            &self.model,
            &self.soc_manufacturer,
            &self.soc_model,
            &self.firmware_build,
            &self.abi,
            &self.application_id,
        ] {
            ensure!(
                value.len() <= 256 && !value.chars().any(char::is_control),
                "invalid device identity"
            );
        }
        ensure!(
            self.android_sdk >= 33
                && match android_storage {
                    Some(storage) => self.application_id == storage.application_id,
                    None =>
                        !cfg!(target_os = "android")
                            && ANDROID_APPLICATIONS.contains(&self.application_id.as_str()),
                },
            "invalid diagnostic application"
        );
        ensure!(
            is_hex(&self.apk_sha256, 64) && is_hex(&self.revision, 40),
            "invalid build digest"
        );
        if let Some(identity) = &self.build_identity {
            identity.validate(&self.application_id, true)?;
        }
        Ok(())
    }
}

impl TrollmRuntime {
    pub(crate) fn validate_diagnostic_device(
        &self,
        device: &DiagnosticDevice,
    ) -> Result<(), TrollmError> {
        device
            .validate(self.android_storage.as_ref())
            .map_err(TrollmError::run)
    }
}

fn is_hex(text: &str, len: usize) -> bool {
    text.len() == len
        && text
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

pub(crate) struct Consent {
    pub(crate) level: DiagnosticLevel,
    pub(crate) device: DiagnosticDevice,
    pub(crate) budget: DiagnosticArchiveBudget,
}

pub(crate) struct WorkerDiagnostic {
    pub(crate) level: DiagnosticLevel,
    pub(crate) id: String,
    run_id: String,
    flow_sha: String,
    installation_sha256: String,
    contents: Mutex<Evidence>,
    device: DiagnosticDevice,
    resumed: bool,
    start: Instant,
    pub(crate) timeline: OnceLock<Arc<Timeline>>,
    checkpointed: AtomicBool,
    checkpoint_failed: AtomicBool,
    evaluation: Option<DiagnosticEvaluation>,
    model_check: bool,
    journal_start: Option<[Option<u64>; 2]>,
    archive_starts: [Option<u64>; 2],
    pub(crate) archive_budget: DiagnosticArchiveBudget,
    archive: Mutex<Option<Archive>>,
    archive_failed: AtomicBool,
}

#[derive(Default)]
struct Evidence {
    receipts: Vec<Value>,
    samples: Vec<Value>,
    hardware_profile: Option<HardwareProfile>,
    models: Vec<Value>,
    model_check_size_bytes: Option<u64>,
    omitted_receipts: u64,
    omitted_samples: u64,
}

impl WorkerDiagnostic {
    #[allow(clippy::too_many_arguments)]
    pub(crate) fn new(
        consent: Consent,
        run_id: String,
        flow_sha: String,
        installation_sha256: String,
        resumed: bool,
        evaluation: Option<DiagnosticEvaluation>,
        model_check: bool,
        run_dir: &Path,
    ) -> Self {
        let starts = STREAMS.map(|(stream, file)| {
            if stream == "proxy" && consent.level != DiagnosticLevel::Content {
                return None;
            }
            if !resumed {
                return Some(0);
            }
            let path = run_dir.join(file);
            match trollm_core::events::EventLog::visit(&path, Some(&run_id), |_, _| {}) {
                Ok(last) => Some(last),
                Err(error) if stream == "proxy" && error.kind() == ErrorKind::NotFound => Some(0),
                Err(_) => None,
            }
        });
        let journal_start = (consent.level == DiagnosticLevel::Content).then_some(starts);
        Self {
            level: consent.level,
            id: uuid::Uuid::new_v4().to_string(),
            run_id,
            flow_sha,
            installation_sha256,
            contents: Mutex::new(Evidence::default()),
            device: consent.device,
            resumed,
            start: Instant::now(),
            timeline: OnceLock::new(),
            checkpointed: AtomicBool::new(false),
            checkpoint_failed: AtomicBool::new(false),
            evaluation,
            model_check,
            journal_start,
            archive_starts: starts,
            archive_budget: consent.budget,
            archive: Mutex::new(None),
            archive_failed: AtomicBool::new(false),
        }
    }

    pub(crate) fn start_archive(&self, base: &Path, run_dir: &Path) {
        if run_dir != base.join("runs").join(&self.run_id)
            || !fs::symlink_metadata(run_dir.join("events.jsonl")).is_ok_and(|meta| meta.is_file())
        {
            self.archive_failed.store(true, Ordering::Relaxed);
            return;
        }
        match Archive::create(
            base,
            &self.run_id,
            &self.id,
            &self.flow_sha,
            &self.installation_sha256,
            self.level,
            self.archive_budget,
            self.archive_starts,
        ) {
            Ok(archive) => *self.archive.lock().unwrap() = Some(archive),
            Err(_) => self.archive_failed.store(true, Ordering::Relaxed),
        }
    }

    pub(crate) fn mark_archive_active(&self) {
        if let Some(archive) = self.archive.lock().unwrap().as_mut() {
            if archive.mark_active().is_err() {
                self.archive_failed.store(true, Ordering::Relaxed);
            }
        }
    }

    fn archive_record(
        &self,
        stream: Stream,
        seq: u64,
        source: &str,
        redactions: u64,
        data: Option<Value>,
    ) {
        if let Some(archive) = self.archive.lock().unwrap().as_mut() {
            if archive
                .record(stream, seq, source, redactions, data)
                .is_err()
            {
                self.archive_failed.store(true, Ordering::Relaxed);
            }
        }
    }

    fn observe_journal(&self, stream: Stream, event: &Value, original: &str) {
        if self.level != DiagnosticLevel::Content {
            return;
        }
        let Some(seq) = event["seq"].as_u64() else {
            return;
        };
        let source = hex_sha256(original.as_bytes());
        if original.len() > diagnostic_segments::MAX_PART_BYTES {
            self.archive_record(stream, seq, &source, 0, None);
        } else {
            let mut copied = event.clone();
            let redactions = redact(&mut copied);
            self.archive_record(stream, seq, &source, redactions, Some(copied));
        }
    }

    pub(crate) fn observe_proxy(&self, event: &Value, original: &str) {
        self.observe_journal(Stream::Proxy, event, original);
    }

    pub(crate) fn seed_main(&self, run_dir: &Path) {
        if self.level != DiagnosticLevel::Content || self.archive_starts[0].is_none() {
            return;
        }
        let start = self.archive_starts[0].unwrap();
        let path = run_dir.join("events.jsonl");
        let scanned = trollm_core::events::EventLog::visit(&path, Some(&self.run_id), |_, _| {});
        if let Ok(last) = scanned {
            if last > start
                && trollm_core::events::EventLog::visit(
                    &path,
                    Some(&self.run_id),
                    |event, original| {
                        if event["seq"]
                            .as_u64()
                            .is_some_and(|seq| seq > start && seq <= last)
                        {
                            self.observe_journal(Stream::Main, event, original);
                        }
                    },
                )
                .is_err()
            {
                self.archive_failed.store(true, Ordering::Relaxed);
            }
        }
    }

    fn observe_request(
        &self,
        seq: u64,
        request: &trollm_models::GenerateRequest,
        response: Option<&str>,
    ) {
        let size = request
            .stop
            .iter()
            .fold(request.prompt.len(), |n, stop| n.saturating_add(stop.len()));
        if request.stop.len() > 64
            || size
                .saturating_add(request.grammar_gbnf.as_deref().map_or(0, str::len))
                .saturating_add(response.map_or(0, str::len))
                > diagnostic_segments::MAX_PART_BYTES
        {
            let source = hex_sha256(request.prompt.as_bytes());
            self.archive_record(Stream::Requests, seq, &source, 0, None);
            return;
        }
        let mut capture = json!({"eventSeq":seq, "request":request, "responseText":response});
        capture.sort_all_objects();
        let source = hex_sha256(capture.to_string().as_bytes());
        let redactions = redact(&mut capture);
        self.archive_record(Stream::Requests, seq, &source, redactions, Some(capture));
    }

    pub(crate) fn configure(
        self: &std::sync::Arc<Self>,
        exec: &mut trollm_core::Executor<
            impl trollm_models::ModelSlot,
            impl trollm_mcp::ToolGateway,
        >,
        configuration: Option<&crate::configuration::RunConfiguration>,
    ) {
        if let Some(settings) = configuration {
            let mut evidence = self.contents.lock().unwrap();
            evidence.models = settings
                .models
                .iter()
                .filter(|(_, model)| is_hex(&model.sha256, 64))
                .map(|(slot, model)| {
                    json!({
                        "slotSha256": hex_sha256(slot.as_bytes()), "modelSha256": model.sha256,
                        "engine": model.engine, "contextTokens": model.ctx,
                        "temperature": model.temperature, "topP": model.top_p,
                    })
                })
                .collect();
            if self.model_check {
                evidence.model_check_size_bytes = crate::model_check::model_size(settings);
            }
        }
        if let Some(archive) = self.archive.lock().unwrap().as_mut() {
            let models = self.contents.lock().unwrap().models.clone();
            let case_pack = self
                .evaluation
                .as_ref()
                .filter(|_| !self.model_check)
                .map(|evaluation| evaluation.case_pack_sha256.as_str());
            if archive.provenance(case_pack, models).is_err() {
                self.archive_failed.store(true, Ordering::Relaxed);
            }
        }
        exec.set_model_call_receipts(true);
        if self.level == DiagnosticLevel::Content {
            // Fresh executor; these are static, valid limits.
            let _ = exec.start_model_call_capture(MAX_CONTENT_CALLS, MAX_CONTENT_TEXT);
            if self.archive.lock().unwrap().is_some() {
                let archive = self.clone();
                exec.set_model_call_sink(std::sync::Arc::new(move |seq, request, response| {
                    archive.observe_request(seq, request, response);
                }));
            }
        }
    }

    pub(crate) fn observe(&self, event: &Value, original: &str) {
        self.observe_journal(Stream::Main, event, original);
        if event["type"] != "model_call" || event["modelIo"]["format"] != "trollm.model-io.v1" {
            return;
        }
        let Some(seq) = event["seq"].as_u64() else {
            return;
        };
        let source = hex_sha256(original.as_bytes());
        let mut record = receipt(event);
        record["eventSha256"] = json!(source);
        if let Some(case) = self
            .evaluation
            .as_ref()
            .and_then(|evaluation| evaluation.cases_by_task.get(event["taskRef"].as_str()?))
        {
            record["caseId"] = json!(case);
            record["trialOutcome"] = json!(match (
                event["finishReason"].as_str(),
                event["modelIo"]["response"].is_object()
            ) {
                (Some("stop"), true) => "response",
                (Some("timeout"), _) => "timeout",
                _ => "error",
            });
        }
        self.archive_record(Stream::Receipts, seq, &source, 0, Some(record.clone()));
        let mut evidence = self.contents.lock().unwrap();
        if evidence.receipts.len() == MAX_RECEIPTS {
            evidence.omitted_receipts = evidence.omitted_receipts.saturating_add(1);
        } else {
            evidence.receipts.push(record);
        }
    }

    fn sample(
        &self,
        pss_kib: Option<u32>,
        thermal_status: Option<u32>,
        hardware: Option<DiagnosticHardwareSample>,
    ) {
        let mut evidence = self.contents.lock().unwrap();
        if evidence.sample_limit_reached() {
            return;
        }
        let offset_ms = self.elapsed_ms();
        let mut row = json!({
            "offsetMs": offset_ms,
            "processPssKiB": pss_kib.filter(|n| *n > 0),
            "thermalStatus": thermal_status.filter(|n| *n <= 6),
        });
        if let Some(sample) = hardware {
            if let Some(sensors) = sample.sensors() {
                row["sensors"] = sensors;
            }
            evidence
                .hardware_profile
                .get_or_insert_with(|| HardwareProfile::new(offset_ms))
                .record(offset_ms, sample);
        }
        evidence.samples.push(row);
    }

    fn elapsed_ms(&self) -> u64 {
        self.start.elapsed().as_millis().min(u64::MAX as u128) as u64
    }

    pub(crate) fn save_initial_error(&self, base: &Path) -> Result<()> {
        if self.checkpointed.load(Ordering::Relaxed) {
            return Ok(());
        }
        self.save(base, "worker-error", None)
    }

    pub(crate) fn save(
        &self,
        base: &Path,
        state: &str,
        content: Option<&ModelCallCapture>,
    ) -> Result<()> {
        if let Some(archive) = self.archive.lock().unwrap().as_mut() {
            if archive.checkpoint(state).is_err() {
                self.archive_failed.store(true, Ordering::Relaxed);
            }
        }
        let result = self.save_checkpoint(base, state, content);
        self.checkpoint_failed
            .store(result.is_err(), Ordering::Relaxed);
        result
    }

    fn save_checkpoint(
        &self,
        base: &Path,
        state: &str,
        content: Option<&ModelCallCapture>,
    ) -> Result<()> {
        let evidence = self.contents.lock().unwrap();
        let mut summary = json!({
            "format": "trollm.android-diagnostic.v1",
            "runId": self.run_id, "workerId": self.id, "flowSha256": self.flow_sha,
            "installationSha256": self.installation_sha256,
            "resumedWorker": self.resumed, "level": self.level, "workerState": state,
            "nativeRuntime": "trollm-uniffi",
            "workerElapsedMs": self.elapsed_ms(),
            "device": self.device,
            "models": evidence.models,
            "modelCalls": evidence.receipts,
            "omittedReceipts": evidence.omitted_receipts,
            "contentCalls": content.map_or(0, ModelCallCapture::retained_calls),
            "omittedContentCalls": content.map_or(0, ModelCallCapture::omitted_calls),
            "deviceSamples": evidence.samples,
            "omittedDeviceSamples": evidence.omitted_samples,
            "deviceSampling": {
                "nominalIntervalMs": 1000,
                "memory": "Debug.getMemoryInfo totalPss, app process, KiB",
                "thermal": "PowerManager.currentThermalStatus ordinal"
            }
        });
        if let Some(hardware_profile) = &evidence.hardware_profile {
            summary["hardwareProfile"] = serde_json::to_value(hardware_profile)?;
        }
        let model_check_size_bytes = evidence.model_check_size_bytes;
        drop(evidence);
        if let Some(evaluation) = &self.evaluation {
            summary["casePackSha256"] = json!(evaluation.case_pack_sha256);
            summary["evaluationCaseIds"] =
                json!(evaluation.cases_by_task.values().collect::<Vec<_>>());
        }
        if self.model_check {
            crate::model_check::annotate_report(&mut summary, model_check_size_bytes);
            let saved = summary
                .as_object_mut()
                .expect("diagnostic summary is an object");
            saved.remove("casePackSha256");
            saved.remove("evaluationCaseIds");
        }
        let content = content.map(serde_json::to_value).transpose()?.map(|mut value| {
            let original_sha256 = hex_sha256(value.to_string().as_bytes());
            let redactions = redact(&mut value);
            json!({"capture": value, "canonicalOriginalSha256": original_sha256, "redactedFields": redactions})
        });
        let journals = self.journal_start.map(|starts| {
            let run_dir = base.join("runs").join(&self.run_id);
            STREAMS
                .into_iter()
                .zip(starts)
                .map(|((name, file), start)| {
                    (
                        name.to_owned(),
                        journal(&run_dir.join(file), &self.run_id, start),
                    )
                })
                .collect::<Map<String, Value>>()
        });
        // Freeze both sequences at this worker's checkpoint. Later workers
        // can append without changing the scope of this saved consent.
        let mut checkpoint = json!({
            "receipts": summary, "content": content, "journals": journals,
        });
        if let Some(identity) = &self.device.build_identity {
            checkpoint["buildIdentity"] = serde_json::to_value(SavedBuildIdentity {
                format: BUILD_IDENTITY_FORMAT.into(),
                run_id: self.run_id.clone(),
                worker_id: self.id.clone(),
                application_id: self.device.application_id.clone(),
                apk_sha256: self.device.apk_sha256.clone(),
                source_revision: self.device.revision.clone(),
                identity: identity.clone(),
            })?;
        }
        let bytes = serde_json::to_vec(&checkpoint)?;
        ensure!(bytes.len() <= MAX_BYTES, "diagnostic report exceeds bound");
        let _lock = STORE.lock().unwrap();
        let dir = directory(base);
        let name = format!("{}.json", self.run_id);
        fs::create_dir_all(&dir)?;
        for entry in fs::read_dir(&dir)?.filter_map(Result::ok) {
            let name = entry.file_name();
            if name
                .to_str()
                .and_then(|part| part.strip_prefix('.'))
                .and_then(|part| part.strip_suffix(".json.tmp"))
                .is_some_and(|id| history::validate_run_id(id).is_ok())
            {
                fs::remove_file(entry.path())?;
            }
        }
        let _written = trollm_core::artifacts::write_private_atomic(&dir, &name, &bytes)?;
        self.checkpointed.store(true, Ordering::Relaxed);
        let mut reports = fs::read_dir(&dir)?
            .filter_map(Result::ok)
            .filter(|entry| {
                entry
                    .file_name()
                    .to_str()
                    .and_then(|name| name.strip_suffix(".json"))
                    .is_some_and(|id| history::validate_run_id(id).is_ok())
            })
            .filter_map(|entry| Some((entry.metadata().ok()?.modified().ok()?, entry.path())))
            .collect::<Vec<_>>();
        reports.sort_unstable();
        let excess = reports.len().saturating_sub(MAX_REPORTS);
        for (_, path) in reports
            .into_iter()
            .filter(|(_, path)| *path != dir.join(&name))
            .take(excess)
        {
            fs::remove_file(path)?;
        }
        Ok(())
    }
}

fn receipt(event: &Value) -> Value {
    fn hash(value: &Value) -> Value {
        value
            .as_str()
            .filter(|s| is_hex(s, 64))
            .map_or(Value::Null, |s| json!(s))
    }

    fn numbers(value: &Value, fields: &[&str]) -> Map<String, Value> {
        fields
            .iter()
            .map(|key| ((*key).into(), json!(value[*key].as_u64())))
            .collect()
    }

    let mut data = numbers(
        event,
        &[
            "seq",
            "modelCallOrdinal",
            "tokensIn",
            "tokensOut",
            "ms",
            "requestPromptUtf8Bytes",
        ],
    );
    for (key, id) in [
        ("slotSha256", "slot"),
        ("taskRefSha256", "taskRef"),
        ("nodeSha256", "node"),
    ] {
        data.insert(
            key.into(),
            json!(event[id].as_str().map(|text| hex_sha256(text.as_bytes()))),
        );
    }
    data.insert("failed".into(), json!(event["failed"].as_bool()));
    data.insert(
        "finishReason".into(),
        json!(event["finishReason"].as_str().filter(|value| {
            matches!(*value, "stop" | "length" | "timeout" | "grammar-reject")
        })),
    );
    data.insert(
        "requestPromptSha256".into(),
        hash(&event["requestPromptSha256"]),
    );
    data.insert("grammarSha256".into(), hash(&event["grammarSha256"]));
    let io = &event["modelIo"];
    let stop_hashes = io["stopSha256"]
        .as_array()
        .map(|items| items.iter().take(64).map(hash).collect::<Vec<_>>());
    data.insert(
        "modelIo".into(),
        json!({
            "maxTokens": io["maxTokens"].as_u64(),
            "maxDuration": numbers(&io["maxDuration"], &["secs", "nanos"]),
            "response": {
                "utf8Bytes": io["response"]["utf8Bytes"].as_u64(),
                "sha256": hash(&io["response"]["sha256"])
            },
            "stopSha256": stop_hashes,
            "firstSampledTokenMs": io["firstSampledTokenMs"].as_u64()
        }),
    );
    let diagnostics = &event["diagnostics"];
    let mut times = numbers(
        diagnostics,
        &[
            "totalMs",
            "weightVerifyMs",
            "loadMs",
            "preparationWaitMs",
            "prepareMs",
            "prefillMs",
            "generationMs",
        ],
    );
    times.insert(
        "preparationAsync".into(),
        json!(diagnostics["preparationAsync"].as_bool()),
    );
    for key in ["traceCallId", "tracePreparationId"] {
        if let Some(id) = diagnostics[key].as_str().filter(|id| is_hex(id, 32)) {
            times.insert(key.into(), json!(id));
        }
    }
    let raw = &diagnostics["settings"];
    let mut settings = numbers(
        raw,
        &[
            "configuredContextTokens",
            "configuredThreads",
            "configuredBatchThreads",
            "batchTokens",
            "microBatchTokens",
        ],
    );
    settings.insert(
        "engine".into(),
        json!(raw["engine"]
            .as_str()
            .filter(|s| matches!(*s, "llama.cpp" | "bitnet-i2s"))),
    );
    settings.insert(
        "backend".into(),
        json!(raw["backend"].as_str().filter(|s| *s == "cpu")),
    );
    times.insert("settings".into(), Value::Object(settings));
    if event["capacity"].is_object() {
        let capacity = numbers(
            &event["capacity"],
            &["contextTokens", "contextRemaining", "effectiveMaxTokens"],
        );
        data.insert("capacity".into(), Value::Object(capacity));
    }
    data.insert("diagnostics".into(), Value::Object(times));
    Value::Object(data)
}

#[cfg(test)]
mod receipt_tests {
    use super::*;

    #[test]
    fn receipt_keeps_only_valid_transient_trace_ids() {
        let id = "0123456789abcdef0123456789abcdef";
        let event = json!({"diagnostics": {"traceCallId": id, "tracePreparationId": id}});
        let captured = receipt(&event);
        assert_eq!(captured["diagnostics"]["traceCallId"], id);
        assert_eq!(captured["diagnostics"]["tracePreparationId"], id);

        let uppercase = id.to_uppercase();
        for event in [
            json!({}),
            json!({"diagnostics": {"traceCallId": uppercase, "tracePreparationId": "short"}}),
            json!({"diagnostics": {"traceCallId": 42, "tracePreparationId": null}}),
        ] {
            let captured = receipt(&event);
            assert!(captured["diagnostics"].get("traceCallId").is_none());
            assert!(captured["diagnostics"].get("tracePreparationId").is_none());
        }
    }
}

fn credential_key(name: &str) -> bool {
    let normalized: String = name
        .chars()
        .filter(char::is_ascii_alphanumeric)
        .map(|c| c.to_ascii_lowercase())
        .collect();
    matches!(
        normalized.as_str(),
        "authorization"
            | "proxyauthorization"
            | "password"
            | "passwd"
            | "passphrase"
            | "token"
            | "bearertoken"
            | "accesstoken"
            | "refreshtoken"
            | "idtoken"
            | "secret"
            | "sessiontoken"
            | "privatekey"
            | "apikey"
            | "clientsecret"
            | "cookie"
            | "setcookie"
            | "credential"
            | "credentials"
    )
}

fn credential_text(text: &str) -> bool {
    let lower = text.to_ascii_lowercase();
    if [
        "bearer ",
        "basic ",
        "authorization:",
        "authorization =",
        "set-cookie:",
        "access_token=",
        "token=",
        "password=",
        "client_secret=",
        "api_key=",
        "-----begin private key",
        "-----begin rsa private key",
        "-----begin openssh private key",
        "ghp_",
        "github_pat_",
        "akia",
    ]
    .iter()
    .any(|marker| lower.contains(marker))
    {
        return true;
    }
    // Detect embedded userinfo in a URL or the header of an opaque JWT.
    text.split_whitespace().any(|part| {
        part.starts_with("eyJ") && part.split('.').count() == 3
            || part.split_once("://").is_some_and(|(_, tail)| {
                tail.split('/')
                    .next()
                    .is_some_and(|authority| authority.contains('@'))
            })
    })
}

fn redact(value: &mut Value) -> u64 {
    match value {
        Value::Object(fields) => fields
            .iter_mut()
            .map(|(key, value)| {
                if credential_key(key) {
                    *value = json!("[credential withheld]");
                    1
                } else {
                    redact(value)
                }
            })
            .sum(),
        Value::Array(items) => items.iter_mut().map(redact).sum(),
        Value::String(text) if credential_text(text) => {
            *text = "[possible credential withheld]".into();
            1
        }
        _ => 0,
    }
}

fn journal(path: &Path, run_id: &str, start: Option<u64>) -> Value {
    let unavailable = || json!({"state": "unavailable", "records": []});
    let Some(start) = start else {
        return unavailable();
    };
    // Both journals share the event envelope. Keep the physical source
    // original, and omit whole events once the retained-record limit is hit.
    const MAX_JOURNAL_RETAINED: usize = 512 * 1024;
    const MAX_RECORDS: usize = 512;
    let mut records = Vec::new();
    let mut total_bytes = 0;
    let mut omitted = 0u64;
    let mut found_start = start == 0;
    let scan = trollm_core::events::EventLog::visit(path, Some(run_id), |event, original| {
        let seq = event["seq"].as_u64().expect("validated journal sequence");
        found_start |= seq == start;
        if seq <= start {
            return;
        }
        if total_bytes + original.len() > MAX_JOURNAL_RETAINED || records.len() == MAX_RECORDS {
            omitted += 1;
            return;
        }
        let mut value = event.clone();
        let changed = redact(&mut value);
        let record = json!({
            "originalSha256": hex_sha256(original.as_bytes()),
            "redactedFields": changed,
            "event": value,
        });
        let size = record.to_string().len();
        if total_bytes + size > MAX_JOURNAL_RETAINED {
            omitted += 1;
            return;
        }
        total_bytes += size;
        records.push(record);
    });
    match scan {
        Ok(last) if found_start && last >= start => json!({
            "state": if omitted == 0 { "complete" } else { "bounded" },
            "firstSequenceExclusive": start, "sourceLastSeq": last,
            "omittedRecords": omitted, "records": records
        }),
        Err(error) if start == 0 && error.kind() == ErrorKind::NotFound => {
            json!({"state": "absent", "records": []})
        }
        _ => unavailable(),
    }
}

fn directory(base: &Path) -> PathBuf {
    base.join("diagnostics")
}

/// Both presentation and export use the same bounded private checkpoint.
/// Callers serialize access to the latest completed worker under STORE.
fn read_checkpoint(base: &Path, run_id: &str) -> Result<Option<Value>, TrollmError> {
    let path = directory(base).join(format!("{run_id}.json"));
    let file = match fs::File::open(path) {
        Ok(file) => file,
        Err(error) if error.kind() == ErrorKind::NotFound => return Ok(None),
        Err(error) => return Err(TrollmError::Io(error.to_string())),
    };
    let mut bytes = Vec::new();
    file.take((MAX_BYTES + 1) as u64)
        .read_to_end(&mut bytes)
        .map_err(|e| TrollmError::Io(e.to_string()))?;
    if bytes.len() > MAX_BYTES {
        return Err(TrollmError::Run("saved diagnostic exceeds bound".into()));
    }
    serde_json::from_slice(&bytes)
        .map(Some)
        .map_err(|_| TrollmError::Run("invalid saved diagnostic".into()))
}

fn saved_build_identity(checkpoint: &Value, run_id: &str) -> Option<DiagnosticBuildIdentity> {
    let saved: SavedBuildIdentity =
        serde_json::from_value(checkpoint.get("buildIdentity")?.clone()).ok()?;
    let receipt = &checkpoint["receipts"];
    let device = &receipt["device"];
    if saved.format != BUILD_IDENTITY_FORMAT
        || saved.run_id != run_id
        || receipt["format"] != "trollm.android-diagnostic.v1"
        || receipt["runId"] != run_id
        || receipt["workerId"] != saved.worker_id
        || history::validate_run_id(&saved.worker_id).is_err()
        || device["applicationId"] != saved.application_id
        || device["apkSha256"] != saved.apk_sha256
        || device["revision"] != saved.source_revision
        || !is_hex(&saved.apk_sha256, 64)
        || !is_hex(&saved.source_revision, 40)
        || !ANDROID_APPLICATIONS.contains(&saved.application_id.as_str())
        || saved
            .identity
            .validate(&saved.application_id, false)
            .is_err()
    {
        return None;
    }
    Some(saved.identity)
}

#[uniffi::export]
impl TrollmRuntime {
    /// For a cordoned diagnostic APK. Each explicit action makes its own choice.
    #[allow(clippy::too_many_arguments)]
    pub fn start_diagnostic_run(
        &self,
        flow_sha256: String,
        user_input: String,
        configuration_json: Option<String>,
        ceiling: DiagnosticLevel,
        device: DiagnosticDevice,
        installation_sha256: Option<String>,
        association_json: Option<String>,
    ) -> Result<String, TrollmError> {
        self.start_diagnostic_run_with_archive_budget(
            flow_sha256,
            user_input,
            configuration_json,
            ceiling,
            device,
            installation_sha256,
            association_json,
            DiagnosticArchiveBudget::Compact,
        )
    }

    #[allow(clippy::too_many_arguments)]
    pub fn start_diagnostic_run_with_archive_budget(
        &self,
        flow_sha256: String,
        user_input: String,
        configuration_json: Option<String>,
        ceiling: DiagnosticLevel,
        device: DiagnosticDevice,
        installation_sha256: Option<String>,
        association_json: Option<String>,
        budget: DiagnosticArchiveBudget,
    ) -> Result<String, TrollmError> {
        self.validate_diagnostic_device(&device)?;
        let configuration = configuration_json
            .as_deref()
            .map(serde_json::from_str)
            .transpose()
            .map_err(|_| TrollmError::Run("invalid run configuration".into()))?;
        let source = match (installation_sha256, association_json) {
            (Some(installation), Some(association)) => {
                let value = serde_json::from_str(&association)
                    .map_err(|_| TrollmError::Bundle("invalid source association".into()))?;
                Some((installation, value))
            }
            (None, None) => None,
            _ => return Err(TrollmError::Bundle("incomplete source association".into())),
        };
        let _start = self.resume_lock.lock().unwrap();
        self.check_model_check_overlap(false)?;
        let provider = self.token_provider.lock().unwrap().clone();
        let spawned = run::spawn_diagnostic_run(
            self.base.clone(),
            flow_sha256,
            user_input,
            provider,
            None,
            configuration,
            source,
            Consent {
                level: ceiling,
                device,
                budget,
            },
        )
        .map_err(TrollmError::run)?;
        self.runs.insert(spawned.run_id.clone(), spawned.handle);
        Ok(spawned.run_id)
    }

    /// A live held worker keeps its existing consent. Only reconstruction uses
    /// the new ceiling. Recovery never reads consent from disk or from a flow.
    pub fn resume_diagnostic_run(
        &self,
        run_id: String,
        ceiling: DiagnosticLevel,
        device: DiagnosticDevice,
    ) -> Result<(), TrollmError> {
        self.resume_diagnostic_run_with_archive_budget(
            run_id,
            ceiling,
            device,
            DiagnosticArchiveBudget::Compact,
        )
    }

    pub fn resume_diagnostic_run_with_archive_budget(
        &self,
        run_id: String,
        ceiling: DiagnosticLevel,
        device: DiagnosticDevice,
        budget: DiagnosticArchiveBudget,
    ) -> Result<(), TrollmError> {
        self.resume_diagnostic_foreground_with_archive_budget(run_id, ceiling, device, budget)
            .map(|_| ())
    }

    pub fn resume_diagnostic_foreground_with_archive_budget(
        &self,
        run_id: String,
        ceiling: DiagnosticLevel,
        device: DiagnosticDevice,
        budget: DiagnosticArchiveBudget,
    ) -> Result<Option<u64>, TrollmError> {
        self.validate_diagnostic_device(&device)?;
        history::validate_run_id(&run_id)?;
        let provider = self.token_provider.lock().unwrap().clone();
        self.resume_or_reconstruct(run_id.clone(), || {
            let directory = self.base.join("runs").join(&run_id);
            let flow_sha = run::plan_sha_of_run(&self.base, &run_id).map_err(TrollmError::run)?;
            let user_input =
                fs::read_to_string(directory.join("user_input.txt")).unwrap_or_default();
            let spawned = run::spawn_diagnostic_run(
                self.base.clone(),
                flow_sha,
                user_input,
                provider,
                Some(run_id),
                None,
                None,
                Consent {
                    level: ceiling,
                    device,
                    budget,
                },
            )
            .map_err(TrollmError::run)?;
            Ok(spawned.handle)
        })
    }

    pub fn active_diagnostic_worker(&self, run_id: String) -> Option<String> {
        self.diagnostic_worker(&run_id)
            .map(|worker| worker.id.clone())
    }

    /// Checks the sampling quota before collecting device readings. Calls made
    /// after the quota is exhausted count toward omittedDeviceSamples.
    pub fn diagnostic_sampling_worker(&self, run_id: String) -> Option<String> {
        let Some(worker) = self.diagnostic_worker(&run_id) else {
            return self.frozen_sampling_worker(&run_id);
        };
        let limit_reached = worker.contents.lock().unwrap().sample_limit_reached();
        (!limit_reached).then(|| worker.id.clone())
    }

    pub fn hardware_timeline_sampling_worker(&self, run_id: String) -> Option<String> {
        let Some(worker) = self.diagnostic_worker(&run_id) else {
            return self.frozen_timeline_sampling_worker(&run_id);
        };
        worker
            .timeline
            .get()?
            .wants_poll()
            .then(|| worker.id.clone())
    }

    pub fn diagnostic_checkpoint_failed(&self, run_id: String) -> bool {
        self.runs
            .get(&run_id)
            .and_then(|handle| {
                handle
                    .diagnostic
                    .as_ref()
                    .map(|worker| worker.checkpoint_failed.load(Ordering::Relaxed))
            })
            .unwrap_or(false)
    }

    pub fn record_diagnostic_sample(
        &self,
        run_id: String,
        worker_id: String,
        pss_kib: Option<u32>,
        thermal_status: Option<u32>,
    ) {
        if let Some(worker) = self
            .diagnostic_worker(&run_id)
            .filter(|worker| worker.id == worker_id)
        {
            worker.sample(pss_kib, thermal_status, None);
        }
    }

    pub fn record_diagnostic_hardware_sample(
        &self,
        run_id: String,
        worker_id: String,
        sample: DiagnosticHardwareSample,
    ) {
        if let Some(worker) = self
            .diagnostic_worker(&run_id)
            .filter(|worker| worker.id == worker_id)
        {
            worker.sample(sample.process_pss_kib, sample.thermal_status, Some(sample));
        } else {
            self.record_frozen_sample(&run_id, &worker_id, sample);
        }
    }

    /// Accept a single Android poll only from the worker that authorized it.
    pub fn record_hardware_timeline_poll(
        &self,
        run_id: String,
        worker_id: String,
        started_ns: u64,
        readings: Vec<HardwareReading>,
    ) {
        if let Some(worker) = self.diagnostic_worker(&run_id) {
            if let Some(timeline) = worker.timeline.get().filter(|_| worker.id == worker_id) {
                timeline.poll(started_ns, readings);
            }
        } else {
            self.record_frozen_timeline_poll(&run_id, &worker_id, started_ns, readings);
        }
    }

    pub fn list_run_hardware_timelines(&self, run_id: String) -> Result<Vec<String>, TrollmError> {
        history::validate_run_id(&run_id)?;
        let _resume = self.resume_lock.lock().unwrap();
        if self.run_worker_active(&run_id) {
            return Ok(Vec::new());
        }
        hardware_timeline::worker_ids(&self.base.join("runs").join(run_id))
            .map_err(|_| TrollmError::Run("hardware timeline unavailable".into()))
    }

    pub fn read_run_hardware_timeline(
        &self,
        run_id: String,
        worker_id: String,
    ) -> Result<Vec<u8>, TrollmError> {
        history::validate_run_id(&run_id)?;
        let _resume = self.resume_lock.lock().unwrap();
        if self.run_worker_active(&run_id) {
            return Err(TrollmError::Run("diagnostic worker still active".into()));
        }
        hardware_timeline::read(&self.base.join("runs").join(run_id), &worker_id)
            .map_err(|_| TrollmError::Run("hardware timeline unavailable".into()))
    }

    /// The caller previews the requested projection before explicit export.
    pub fn read_run_diagnostic(
        &self,
        run_id: String,
        private_content: bool,
    ) -> Result<Option<String>, TrollmError> {
        history::validate_run_id(&run_id)?;
        let _lock = STORE.lock().unwrap();
        let Some(mut data) = read_checkpoint(&self.base, &run_id)? else {
            return Ok(None);
        };
        let mut report = data["receipts"].take();
        if report.is_null() {
            return Ok(None);
        }
        if private_content {
            if report["level"] != "content" || self.run_worker_active(&run_id) {
                return Ok(None);
            }
            let content = data["content"].take();
            report["content"] = content["capture"].clone();
            report["contentProvenance"] = json!({
                "canonicalOriginalSha256": content["canonicalOriginalSha256"],
                "redactedFields": content["redactedFields"],
                "exactReplay": content["redactedFields"].as_u64() == Some(0),
            });
            // Older reports without frozen stream boundaries cannot safely
            // claim journal content, even if the source still exists.
            report["journals"] = data["journals"].take();
            if report["journals"].is_null() {
                report["journals"] = json!({
                    "main": {"state": "unavailable", "records": []},
                    "proxy": {"state": "unavailable", "records": []},
                });
            }
        }
        Ok(Some(report.to_string()))
    }

    /// Historical display only. The build identity is bound to this exact
    /// checkpoint and excluded from the exported diagnostic v1 projection.
    pub fn read_run_diagnostic_overview(
        &self,
        run_id: String,
    ) -> Result<Option<DiagnosticOverview>, TrollmError> {
        history::validate_run_id(&run_id)?;
        let _lock = STORE.lock().unwrap();
        let Some(data) = read_checkpoint(&self.base, &run_id)? else {
            return Ok(None);
        };
        let report = &data["receipts"];
        if report.is_null() {
            return Ok(None);
        }
        Ok(Some(DiagnosticOverview {
            receipts_json: report.to_string(),
            build_identity: saved_build_identity(&data, &run_id),
        }))
    }

    pub fn diagnostic_archive_failed(&self, run_id: String) -> bool {
        self.runs
            .get(&run_id)
            .and_then(|handle| {
                handle
                    .diagnostic
                    .as_ref()
                    .map(|worker| worker.archive_failed.load(Ordering::Relaxed))
            })
            .unwrap_or(false)
    }

    pub fn list_diagnostic_archives(&self, run_id: String) -> Result<String, TrollmError> {
        history::validate_run_id(&run_id)?;
        let _resume = self.resume_lock.lock().unwrap();
        if self.run_worker_active(&run_id) {
            return Err(TrollmError::Run("diagnostic worker still active".into()));
        }
        diagnostic_segments::list(&self.base, &run_id)
            .map_err(|_| TrollmError::Run("diagnostic archive unavailable".into()))
    }

    pub fn read_diagnostic_archive_manifest(
        &self,
        run_id: String,
        worker_id: String,
    ) -> Result<String, TrollmError> {
        history::validate_run_id(&run_id)?;
        let _resume = self.resume_lock.lock().unwrap();
        if self.run_worker_active(&run_id) {
            return Err(TrollmError::Run("diagnostic worker still active".into()));
        }
        diagnostic_segments::manifest(&self.base, &run_id, &worker_id)
            .map_err(|_| TrollmError::Run("diagnostic archive manifest unavailable".into()))
    }

    pub fn read_diagnostic_archive_part(
        &self,
        run_id: String,
        worker_id: String,
        name: String,
    ) -> Result<String, TrollmError> {
        history::validate_run_id(&run_id)?;
        let _resume = self.resume_lock.lock().unwrap();
        if self.run_worker_active(&run_id) {
            return Err(TrollmError::Run("diagnostic worker still active".into()));
        }
        diagnostic_segments::part(&self.base, &run_id, &worker_id, &name)
            .map_err(|_| TrollmError::Run("diagnostic archive part is missing or corrupt".into()))
    }

    pub fn delete_run_diagnostic(&self, run_id: String) -> Result<(), TrollmError> {
        history::validate_run_id(&run_id)?;
        let _resume = self.resume_lock.lock().unwrap();
        let _lock = STORE.lock().unwrap();
        if self.run_worker_active(&run_id) {
            return Err(TrollmError::Run("diagnostic worker still active".into()));
        }
        diagnostic_segments::delete(&self.base, &run_id)
            .map_err(|_| TrollmError::Run("unable to delete diagnostic archive".into()))?;
        hardware_timeline::delete(&self.base.join("runs").join(&run_id))
            .map_err(|_| TrollmError::Run("unable to delete hardware timeline".into()))?;
        let dir = directory(&self.base);
        for name in [format!("{run_id}.json"), format!(".{run_id}.json.tmp")] {
            match fs::remove_file(dir.join(name)) {
                Ok(()) => {}
                Err(error) if error.kind() == ErrorKind::NotFound => {}
                Err(error) => return Err(TrollmError::Io(error.to_string())),
            }
        }
        Ok(())
    }
}

impl TrollmRuntime {
    fn diagnostic_worker(&self, run_id: &str) -> Option<std::sync::Arc<WorkerDiagnostic>> {
        self.runs
            .get(run_id)
            .filter(|handle| handle.control.worker_active())
            .and_then(|handle| handle.diagnostic.clone())
    }
}

impl Evidence {
    fn sample_limit_reached(&mut self) -> bool {
        if self.samples.len() < MAX_SAMPLES {
            return false;
        }
        self.omitted_samples = self.omitted_samples.saturating_add(1);
        true
    }
}

#[cfg(test)]
mod handset_identity_tests {
    use super::AndroidStorage;
    use std::path::Path;

    #[test]
    fn handset_preview_owns_only_its_exact_package_directory_when_built_in() {
        let preview =
            AndroidStorage::new(Path::new("/data/user/0/com.trollm.app.preview/files"), None);
        assert_eq!(preview.is_ok(), cfg!(feature = "handset-preview"));
        assert!(AndroidStorage::new(
            Path::new("/data/user/0/com.trollm.app.preview.extra/files"),
            None
        )
        .is_err());
    }
}

#[cfg(test)]
mod build_identity_tests {
    use super::*;

    fn identity() -> DiagnosticBuildIdentity {
        DiagnosticBuildIdentity {
            app_version: env!("CARGO_PKG_VERSION").into(),
            app_version_code: 92,
            editor_revision: Some("a".repeat(64)),
            perfetto_revision: Some("v59.1-1e9c61e98".into()),
        }
    }

    fn device() -> DiagnosticDevice {
        DiagnosticDevice {
            manufacturer: "synthetic".into(),
            model: "stub".into(),
            soc_manufacturer: String::new(),
            soc_model: String::new(),
            android_sdk: 33,
            firmware_build: "fixture".into(),
            abi: "x86_64".into(),
            application_id: "com.trollm.app".into(),
            apk_sha256: "b".repeat(64),
            revision: "c".repeat(40),
            build_identity: Some(identity()),
        }
    }

    #[test]
    fn only_native_matching_bounded_current_versions_are_admitted() {
        let valid = identity();
        assert!(valid.validate("com.trollm.app", true).is_ok());
        assert!(device().validate(None).is_ok());
        let old = DiagnosticBuildIdentity {
            app_version: "1.1.0".into(),
            ..valid.clone()
        };
        assert!(old.validate("com.trollm.app", true).is_err());
        assert!(old.validate("com.trollm.app", false).is_ok());
        for version in [
            "1.1.0-",
            "1.1.0+.",
            "1.1.0-01",
            "01.1.0",
            "1.2.3\n",
            "not a version",
        ] {
            assert!(!valid_product_version(version));
            let invalid = DiagnosticBuildIdentity {
                app_version: version.into(),
                ..valid.clone()
            };
            assert!(invalid.validate("com.trollm.app", false).is_err());
        }
        let preview = DiagnosticBuildIdentity {
            app_version: format!("{}-preview.7", env!("CARGO_PKG_VERSION")),
            app_version_code: 9207,
            ..valid.clone()
        };
        assert!(preview.validate("com.trollm.app.preview", true).is_ok());
        assert!(preview.validate("com.trollm.app", true).is_err());
        let preview_device = DiagnosticDevice {
            application_id: "com.trollm.app.preview".into(),
            build_identity: Some(preview.clone()),
            ..device()
        };
        assert_eq!(
            preview_device.validate(None).is_ok(),
            cfg!(feature = "handset-preview")
        );
        assert!(DiagnosticBuildIdentity {
            app_version_code: 9208,
            ..preview.clone()
        }
        .validate("com.trollm.app.preview", true)
        .is_err());
        assert!(DiagnosticBuildIdentity {
            app_version_code: 0,
            ..valid.clone()
        }
        .validate("com.trollm.app", true)
        .is_err());
        assert!(DiagnosticBuildIdentity {
            editor_revision: Some("A".repeat(64)),
            ..valid.clone()
        }
        .validate("com.trollm.app", true)
        .is_err());
        assert!(DiagnosticBuildIdentity {
            perfetto_revision: Some("v59.1-unreviewed".into()),
            ..valid.clone()
        }
        .validate("com.trollm.app", true)
        .is_err());
        assert!(DiagnosticBuildIdentity {
            perfetto_revision: None,
            ..valid.clone()
        }
        .validate("com.trollm.app", true)
        .is_err());
        assert!(DiagnosticBuildIdentity {
            editor_revision: None,
            perfetto_revision: None,
            ..valid
        }
        .validate("com.trollm.app", true)
        .is_ok());
    }

    #[test]
    fn private_checkpoint_identity_is_atomic_historical_and_independent_of_export() {
        let root = std::env::temp_dir().join(format!("trollm-build-id-{}", uuid::Uuid::new_v4()));
        let runtime = TrollmRuntime::new(root.to_string_lossy().into_owned(), None).unwrap();
        let run_id = uuid::Uuid::new_v4().to_string();
        let run_dir = runtime.base.join("runs").join(&run_id);
        fs::create_dir_all(&run_dir).unwrap();
        let worker = WorkerDiagnostic::new(
            Consent {
                level: DiagnosticLevel::Receipts,
                device: device(),
                budget: DiagnosticArchiveBudget::Compact,
            },
            run_id.clone(),
            "d".repeat(64),
            "e".repeat(64),
            false,
            None,
            false,
            &run_dir,
        );
        worker.save(&runtime.base, "succeeded", None).unwrap();
        let original = runtime
            .read_run_diagnostic(run_id.clone(), false)
            .unwrap()
            .unwrap();
        let reopened = TrollmRuntime::new(root.to_string_lossy().into_owned(), None).unwrap();
        let overview = reopened
            .read_run_diagnostic_overview(run_id.clone())
            .unwrap()
            .unwrap();
        assert_eq!(overview.receipts_json, original);
        assert_eq!(overview.build_identity, Some(identity()));
        let report: Value = serde_json::from_str(&original).unwrap();
        assert!(report.get("buildIdentity").is_none());
        assert!(report.get("appVersion").is_none());
        assert!(report["device"].get("buildIdentity").is_none());

        let path = directory(&runtime.base).join(format!("{run_id}.json"));
        let checkpoint: Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
        assert_eq!(checkpoint["buildIdentity"]["format"], BUILD_IDENTITY_FORMAT);
        let mut legacy = checkpoint.clone();
        legacy.as_object_mut().unwrap().remove("buildIdentity");
        // Emulate an older saved worker that never captured build metadata.
        let mut old = checkpoint.clone();
        old["buildIdentity"]["identity"]["appVersion"] = json!("1.9.0");
        old["buildIdentity"]["identity"]["appVersionCode"] = json!(80);
        fs::write(&path, serde_json::to_vec(&old).unwrap()).unwrap();
        let prior = reopened
            .read_run_diagnostic_overview(run_id.clone())
            .unwrap()
            .unwrap();
        assert_eq!(prior.build_identity.unwrap().app_version, "1.9.0");

        let mut mismatched_worker = checkpoint.clone();
        mismatched_worker["buildIdentity"]["workerId"] = json!(uuid::Uuid::new_v4().to_string());
        let mut mismatched_apk = checkpoint.clone();
        mismatched_apk["buildIdentity"]["apkSha256"] = json!("f".repeat(64));
        let mut invalid_format = checkpoint.clone();
        invalid_format["buildIdentity"]["format"] = json!("unknown");
        let mut invalid_value = checkpoint.clone();
        invalid_value["buildIdentity"]["identity"]["appVersion"] = json!("untrusted string");
        for invalid in [
            legacy,
            mismatched_worker,
            mismatched_apk,
            invalid_format,
            invalid_value,
        ] {
            fs::write(&path, serde_json::to_vec(&invalid).unwrap()).unwrap();
            let display = reopened
                .read_run_diagnostic_overview(run_id.clone())
                .unwrap()
                .unwrap();
            assert!(display.build_identity.is_none());
            assert_eq!(display.receipts_json, original);
            assert_eq!(
                reopened
                    .read_run_diagnostic(run_id.clone(), false)
                    .unwrap()
                    .unwrap(),
                original
            );
        }
        fs::remove_dir_all(&root).unwrap();
    }
}
