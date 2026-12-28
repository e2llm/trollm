//! Local generation of verified frozen application requests.

use crate::hardware_timeline::{self, Timeline};
use crate::{
    DiagnosticDevice, DiagnosticHardwareSample, HardwareReading, PerfettoExport, TrollmError,
    TrollmRuntime,
};
use anyhow::{ensure, Context, Result};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::HashSet;
use std::fs;
use std::io::Read;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};
use trollm_core::coder_replay::{authored_grammar, Mode};
use trollm_core::hardware_timeline as trace;
use trollm_core::plan::hex_sha256;
#[cfg(any(feature = "llama", test))]
use trollm_models::GenerateRequest;
use trollm_models::ModelEngine;

const PACK_FORMAT: &str = "trollm.frozen-calls.v1";
const CAPTURED_FORMAT: &str = "trollm.local-captured-call.v1";
const REPORT_FORMAT: &str = "trollm.frozen-call-results.v1";
const PACK_LIMIT: usize = 1024 * 1024;
const REPORT_LIMIT: usize = 4 * 1024 * 1024;
const SAMPLE_LIMIT: u64 = 300;
#[cfg(feature = "llama")]
const SESSION_LIMIT: usize = 12;
const STORE: &str = "frozen-replays";
const RECEIPT: &str = "results.json";
const WORKER_LEASE: &str = "worker.lock";

#[derive(Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Pack {
    format: String,
    case_pack_sha256: String,
    source_sha256: String,
    model_sha256: String,
    engine: ModelEngine,
    settings: Sampling,
    cases: Vec<Case>,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Sampling {
    context_tokens: u32,
    temperature: f64,
    top_p: f64,
    seed: u32,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Case {
    id: String,
    source_event_seq: u64,
    source_link_sha256: String,
    request_sha256: String,
    request: Request,
    contract: Option<Contract>,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Request {
    prompt: String,
    grammar_gbnf: Option<String>,
    max_tokens: u32,
    max_duration: Limit,
    stop: Vec<String>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Limit {
    secs: u64,
    nanos: u32,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Contract {
    mode: Mode,
    model_fields: Option<Vec<String>>,
    tools: Option<Vec<String>>,
    routes: Option<Vec<String>>,
    grammar_sha256: Option<String>,
}

struct VerifiedPack {
    pack: Pack,
    sha256: String,
    settings: Value,
    captured_source: Option<Value>,
}

/// An app-private replay handle. It contains no request text or model path.
#[derive(Deserialize, Serialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct CapturedSource {
    format: String,
    run_id: String,
    event_seq: u64,
    checkpoint_sha256: String,
}

#[derive(uniffi::Record)]
pub struct CapturedReplayPreparation {
    pub pack_json: String,
    pub configuration_json: String,
    pub expected_size_bytes: u64,
}

fn digest(value: &str) -> bool {
    value.len() == 64 && lower_hex(value)
}

fn lower_hex(value: &str) -> bool {
    value
        .bytes()
        .all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
}

fn case_id(value: &str) -> bool {
    let mut bytes = value.bytes();
    value.len() <= 128
        && bytes.next().is_some_and(|b| b.is_ascii_alphanumeric())
        && bytes.all(|b| b.is_ascii_alphanumeric() || b"_.:-".contains(&b))
}

fn text_ok(value: &str, max: usize) -> bool {
    !value.is_empty() && value.len() <= max && !value.contains('\0')
}

impl Request {
    fn duration(&self) -> Duration {
        Duration::new(self.max_duration.secs, self.max_duration.nanos)
    }

    fn check_bounds(&self) -> Result<()> {
        ensure!(
            text_ok(&self.prompt, 65_536)
                && !self.prompt.trim().is_empty()
                && self
                    .grammar_gbnf
                    .as_deref()
                    .is_none_or(|grammar| text_ok(grammar, 65_536))
                && (1..=2048).contains(&self.max_tokens)
                && self.max_duration.secs <= 600
                && self.max_duration.nanos < 1_000_000_000
                && !self.duration().is_zero()
                && self.duration() <= Duration::from_secs(600)
                && self.stop.len() <= 16
                && self.stop.iter().all(|stop| text_ok(stop, 1024)),
            "invalid frozen request bounds"
        );
        Ok(())
    }

    #[cfg(any(feature = "llama", test))]
    fn into_native(self) -> GenerateRequest {
        let max_duration = Some(self.duration());
        GenerateRequest {
            prompt: self.prompt,
            grammar_gbnf: self.grammar_gbnf,
            max_tokens: self.max_tokens,
            max_duration,
            stop: self.stop,
        }
    }
}

impl VerifiedPack {
    fn parse(raw: &str) -> Result<Self> {
        ensure!(raw.len() <= PACK_LIMIT, "frozen request pack exceeds 1 MiB");
        // Parsing into structs detects duplicate known fields as well as unknown fields.
        // The raw Value additionally checks for required nullable members and hashes the
        // integer-only request object using the host's canonical field order.
        let pack: Pack = serde_json::from_str(raw)
            .map_err(|_| anyhow::anyhow!("invalid frozen request pack"))?;
        let wire: Value = serde_json::from_str(raw).context("invalid frozen request pack")?;
        ensure!(
            pack.format == PACK_FORMAT,
            "unsupported frozen request pack"
        );
        ensure!(
            [
                &pack.model_sha256,
                &pack.case_pack_sha256,
                &pack.source_sha256
            ]
            .into_iter()
            .all(|value| digest(value)),
            "invalid frozen pack fingerprint"
        );
        let sampling = &pack.settings;
        ensure!(
            (1..=32768).contains(&sampling.context_tokens)
                && (0.0..=2.0).contains(&sampling.temperature)
                && (0.0 < sampling.top_p && sampling.top_p <= 1.0)
                && sampling.top_p as f32 > 0.0
                && sampling.seed != u32::MAX,
            "invalid frozen native sampling settings"
        );
        pack.engine
            .validate_asset(&pack.model_sha256, sampling.context_tokens, None)?;
        ensure!(
            (1..=16).contains(&pack.cases.len()),
            "frozen request pack requires 1 to 16 cases"
        );
        let mut ids = HashSet::new();
        let mut source_links = HashSet::new();
        let mut duration = Duration::ZERO;
        for (case, row) in pack.cases.iter().zip(wire["cases"].as_array().unwrap()) {
            ensure!(
                case_id(&case.id)
                    && ids.insert(&case.id)
                    && case.source_event_seq > 0
                    && digest(&case.source_link_sha256)
                    && source_links.insert(&case.source_link_sha256)
                    && digest(&case.request_sha256),
                "invalid or duplicate frozen case identity"
            );
            let req = &case.request;
            ensure!(
                row["request"].get("grammarGbnf").is_some(),
                "missing frozen grammar field"
            );
            req.check_bounds()?;
            duration += req.duration();
            let mut request = row["request"].clone();
            request.sort_all_objects();
            ensure!(
                hex_sha256(&serde_json::to_vec(&request)?) == case.request_sha256,
                "frozen request fingerprint differs"
            );
            let contract = case
                .contract
                .as_ref()
                .context("missing frozen request contract")?;
            let contract_wire = &row["contract"];
            ensure!(
                contract_wire.get("modelFields").is_some(),
                "missing model field contract"
            );
            let tools = if contract.mode.grants_route() {
                ensure!(
                    contract.routes.is_some() && contract.grammar_sha256.is_some(),
                    "incomplete routed contract"
                );
                contract
                    .tools
                    .clone()
                    .context("missing ordered tool grants")?
            } else {
                ensure!(
                    ["tools", "routes", "grammarSha256"]
                        .into_iter()
                        .all(|key| contract_wire.get(key).is_none()),
                    "routed fields require a routed contract"
                );
                if contract.mode.grants_calculate() {
                    vec!["local.calculate".into()]
                } else {
                    Vec::new()
                }
            };
            let authored = authored_grammar(
                contract.mode,
                &tools,
                contract.routes.as_deref(),
                contract.model_fields.as_deref(),
            )?;
            ensure!(
                authored == req.grammar_gbnf,
                "frozen grammar differs from native authored grammar"
            );
            if let Some(grammar_sha256) = &contract.grammar_sha256 {
                ensure!(
                    authored
                        .as_ref()
                        .is_some_and(|grammar| hex_sha256(grammar.as_bytes()) == *grammar_sha256),
                    "routed grammar fingerprint differs"
                );
            }
        }
        ensure!(
            duration <= Duration::from_secs(600),
            "frozen pack generation allowances exceed 600 seconds"
        );
        Ok(Self {
            pack,
            sha256: hex_sha256(raw.as_bytes()),
            settings: wire["settings"].clone(),
            captured_source: None,
        })
    }

    fn preview(&self) -> Value {
        json!({"packSha256":self.sha256,"modelSha256":self.pack.model_sha256,
            "engine":self.pack.engine,"caseCount":self.pack.cases.len(),"settings":self.settings,
            "capturedSource": self.captured_source.is_some()})
    }
}

pub(crate) struct ReplaySession {
    directory: PathBuf,
    id: String,
    started: Instant,
    timeline: Option<Arc<Timeline>>,
    cancel_requested: AtomicBool,
    state: Mutex<SessionState>,
}

struct SessionState {
    receipt: Value,
    hardware: Option<crate::hardware_profile::HardwareProfile>,
    #[cfg(any(feature = "llama", test))]
    leases: Option<[fs::File; 2]>,
}

fn elapsed_ms(start: Instant) -> u64 {
    start.elapsed().as_millis() as u64
}

enum LeaseMode {
    Exclusive,
    Shared,
}

#[cfg(any(target_os = "android", target_os = "linux"))]
fn try_file_lock(file: &fs::File, mode: LeaseMode) -> std::io::Result<bool> {
    use rustix::fs::{flock, FlockOperation};
    use rustix::io::Errno;

    // Rust 1.90 does not implement File locking on Android. Use the same
    // open-file-description lock on both Linux and Android.
    let operation = match mode {
        LeaseMode::Exclusive => FlockOperation::NonBlockingLockExclusive,
        LeaseMode::Shared => FlockOperation::NonBlockingLockShared,
    };
    match flock(file, operation) {
        Ok(()) => Ok(true),
        Err(Errno::WOULDBLOCK) => Ok(false),
        Err(error) => Err(error.into()),
    }
}

#[cfg(not(any(target_os = "android", target_os = "linux")))]
fn try_file_lock(file: &fs::File, mode: LeaseMode) -> std::io::Result<bool> {
    let result = match mode {
        LeaseMode::Exclusive => file.try_lock(),
        LeaseMode::Shared => file.try_lock_shared(),
    };
    match result {
        Ok(()) => Ok(true),
        Err(fs::TryLockError::WouldBlock) => Ok(false),
        Err(fs::TryLockError::Error(error)) => Err(error),
    }
}

/// The file persists as an anchor; only the open file description owns the lease.
/// Process death closes it even if the writer left an unfinished temporary receipt.
fn try_lease(path: &Path) -> std::io::Result<Option<fs::File>> {
    let mut options = fs::OpenOptions::new();
    options.read(true).write(true).create(true).truncate(false);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }
    let file = options.open(path)?;
    Ok(try_file_lock(&file, LeaseMode::Exclusive)?.then_some(file))
}

fn persist(directory: &Path, receipt: &Value) -> Result<()> {
    let raw = serde_json::to_vec(receipt)?;
    ensure!(
        raw.len() <= REPORT_LIMIT,
        "frozen replay report exceeds 4 MiB"
    );
    trollm_core::artifacts::write_private_atomic(directory, RECEIPT, &raw)?;
    Ok(())
}

impl ReplaySession {
    fn is_active(&self) -> bool {
        self.state.lock().unwrap().receipt["state"] == "running"
    }

    fn cancelled(&self) -> bool {
        self.cancel_requested.load(Ordering::SeqCst)
    }

    #[cfg(feature = "llama")]
    fn update(&self, update: impl FnOnce(&mut Value)) -> Result<()> {
        let _phase = self.timeline.as_ref().and_then(|timeline| {
            trace::Span::phase(
                &timeline.sink(),
                "storage",
                "Save replay checkpoint",
                trace::Identity::default(),
            )
        });
        let mut state = self.state.lock().unwrap();
        let mut receipt = state.receipt.clone();
        update(&mut receipt);
        receipt["cancelRequested"] = json!(self.cancelled());
        persist(&self.directory, &receipt)?;
        state.receipt = receipt;
        Ok(())
    }

    #[cfg(any(feature = "llama", test))]
    fn finish(&self, result: Result<(), &'static str>) {
        let mut state = self.state.lock().unwrap();
        let (terminal, failure) = match result {
            Err(failure @ ("receipt_write_failed" | "model_file_changed")) => {
                ("failed", Some(failure))
            }
            _ if self.cancelled() => ("cancelled", None),
            Ok(()) => ("succeeded", None),
            Err(failure) => ("failed", Some(failure)),
        };
        state.receipt["state"] = json!(terminal);
        state.receipt["cancelRequested"] = json!(self.cancelled());
        state.receipt["failure"] = json!(failure);
        state.receipt["elapsedMs"] = json!(elapsed_ms(self.started));
        if persist(&self.directory, &state.receipt).is_err() {
            state.receipt["state"] = json!("failed");
            state.receipt["failure"] = json!("receipt_write_failed");
        }
        if let Some(timeline) = &self.timeline {
            let outcome = if state.receipt["state"] == "failed" {
                "failed"
            } else {
                terminal
            };
            trace::instant(
                &timeline.sink(),
                "worker",
                "Replay ended",
                trace::Identity::default(),
                trace::Details {
                    outcome: Some(outcome),
                    ..trace::Details::default()
                },
            );
            timeline.close(true);
        }
        state.leases.take();
    }

    fn sampling_worker(&self) -> Option<String> {
        let mut state = self.state.lock().unwrap();
        if state.receipt["state"] != "running" {
            return None;
        }
        if state.receipt["deviceSamples"].as_array().unwrap().len() as u64 >= SAMPLE_LIMIT {
            let omitted = state.receipt["omittedDeviceSamples"].as_u64().unwrap();
            state.receipt["omittedDeviceSamples"] = json!(omitted.saturating_add(1));
            return None;
        }
        Some(self.id.clone())
    }

    fn sample(&self, sample: DiagnosticHardwareSample) {
        let mut state = self.state.lock().unwrap();
        if state.receipt["state"] != "running" {
            return;
        }
        let samples = state.receipt["deviceSamples"].as_array_mut().unwrap();
        if samples.len() as u64 >= SAMPLE_LIMIT {
            return;
        }
        let offset = elapsed_ms(self.started);
        let mut row = json!({"offsetMs":offset,"processPssKiB":sample.process_pss_kib.filter(|value| *value > 0),
            "thermalStatus":sample.thermal_status.filter(|value| *value <= 6)});
        if let Some(sensors) = sample.sensors() {
            row["sensors"] = sensors;
        }
        samples.push(row);
        let hardware = state
            .hardware
            .get_or_insert_with(|| crate::hardware_profile::HardwareProfile::new(offset));
        hardware.record(offset, sample);
        state.receipt["hardwareProfile"] = json!(hardware);
    }
}

#[cfg(any(feature = "llama", test))]
fn runtime_name(engine: ModelEngine) -> &'static str {
    match engine {
        ModelEngine::LlamaCpp => "llama.cpp",
        ModelEngine::BitNet => "bitnet-i2s",
    }
}

#[cfg(any(feature = "llama", test))]
fn start_receipt(
    pack: &VerifiedPack,
    run_id: &str,
    bytes: u64,
    device: Value,
    content: bool,
) -> Value {
    let mut receipt = json!({"format":REPORT_FORMAT,"runId":run_id,"state":"running","planned":pack.pack.cases.len(),
        "completed":0,"pendingCase":null,"packSha256":pack.sha256,"casePackSha256":pack.captured_source.is_none().then_some(&pack.pack.case_pack_sha256),
        "sourceSha256":pack.pack.source_sha256,"modelSha256":pack.pack.model_sha256,"modelBytes":bytes,
        "engine":pack.pack.engine,"runtime":runtime_name(pack.pack.engine),"settings":pack.settings,
        "executionPlatform":std::env::consts::OS,"elapsedMs":null,
        "device":device,"contentCaptured":content,"contentOmissions":0,"cancelRequested":false,
        "toolDispatches":0,"cases":[],"deviceSamples":[],"omittedDeviceSamples":0,"hardwareProfile":null,
        "preparation":{"weightVerifyMs":null,"loadMs":null,"tracePreparationId":null},"failure":null});
    if let Some(source) = &pack.captured_source {
        receipt["capturedSource"] = source.clone();
    }
    receipt
}

impl TrollmRuntime {
    fn live_replay(&self, id: &str) -> Option<Arc<ReplaySession>> {
        self.frozen_replay
            .lock()
            .unwrap()
            .as_ref()
            .filter(|session| session.id == id)
            .cloned()
    }

    /// A frozen replay has one immutable session ID. Use only live ownership
    /// and try-locks here; the worker retains cancellation with its next checkpoint.
    pub(crate) fn frozen_foreground_status(
        &self,
        id: &str,
        recover: bool,
    ) -> crate::ForegroundWorkerStatus {
        use crate::{ForegroundWorkerState as State, ForegroundWorkerStatus};
        let result = |state| ForegroundWorkerStatus {
            state,
            generation: None,
        };
        let Ok(replay) = self.frozen_replay.try_lock() else {
            return result(State::Unknown);
        };
        let Some(session) = replay.as_ref().filter(|session| session.id == id).cloned() else {
            return result(State::Inactive);
        };
        drop(replay);
        // The immutable session ID fences cancellation. Latch the request
        // independently of a checkpoint or observation holding the state.
        if recover && !session.cancelled() {
            session.cancel_requested.store(true, Ordering::SeqCst);
        }
        let Ok(state) = session.state.try_lock() else {
            return result(State::Unknown);
        };
        if state.receipt["state"] != "running" {
            return result(State::Inactive);
        }
        result(State::Active)
    }

    pub(crate) fn has_active_frozen_replay(&self) -> std::io::Result<bool> {
        if self
            .frozen_replay
            .lock()
            .unwrap()
            .as_ref()
            .is_some_and(|session| session.is_active())
        {
            return Ok(true);
        }
        match fs::File::open(self.base.join(STORE).join(WORKER_LEASE)) {
            Ok(file) => Ok(!try_file_lock(&file, LeaseMode::Shared)?),
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(false),
            Err(error) => Err(error),
        }
    }

    pub(crate) fn frozen_sampling_worker(&self, id: &str) -> Option<String> {
        self.live_replay(id)?.sampling_worker()
    }

    pub(crate) fn frozen_timeline_sampling_worker(&self, id: &str) -> Option<String> {
        let session = self.live_replay(id)?;
        session
            .timeline
            .as_ref()?
            .wants_poll()
            .then(|| id.to_owned())
    }

    pub(crate) fn record_frozen_timeline_poll(
        &self,
        id: &str,
        worker_id: &str,
        started_ns: u64,
        readings: Vec<HardwareReading>,
    ) {
        if id == worker_id {
            if let Some(session) = self.live_replay(id) {
                if let Some(timeline) = &session.timeline {
                    timeline.poll(started_ns, readings);
                }
            }
        }
    }

    pub(crate) fn record_frozen_sample(
        &self,
        id: &str,
        worker_id: &str,
        sample: DiagnosticHardwareSample,
    ) {
        if id == worker_id {
            if let Some(session) = self.live_replay(id) {
                session.sample(sample);
            }
        }
    }

    fn stored_replay(&self, id: &str, terminal_only: bool) -> Result<Value, TrollmError> {
        crate::history::validate_run_id(id)?;
        let _admission = self.resume_lock.lock().unwrap();
        let active =
            || anyhow::anyhow!("finish or cancel the active frozen replay before exporting");
        if let Some(session) = self.live_replay(id) {
            let state = session.state.lock().unwrap();
            if terminal_only && state.receipt["state"] == "running" {
                return Err(TrollmError::run(active()));
            }
            if state.receipt["state"] == "running" || session.directory.is_dir() {
                return Ok(state.receipt.clone());
            }
        }
        let directory = self.base.join(STORE).join(id);
        let read = || -> Result<Value> {
            let lease = try_lease(&directory.join(WORKER_LEASE))?;
            let mut bytes = Vec::new();
            fs::File::open(directory.join(RECEIPT))?
                .take((REPORT_LIMIT + 1) as u64)
                .read_to_end(&mut bytes)?;
            ensure!(
                bytes.len() <= REPORT_LIMIT,
                "frozen replay receipt exceeds bound"
            );
            let mut receipt: Value = serde_json::from_slice(&bytes)?;
            ensure!(
                receipt["format"] == REPORT_FORMAT
                    && receipt["runId"] == id
                    && matches!(
                        receipt["state"].as_str(),
                        Some("running" | "succeeded" | "failed" | "cancelled" | "interrupted")
                    )
                    && receipt["planned"]
                        .as_u64()
                        .is_some_and(|value| (1..=16).contains(&value))
                    && receipt["completed"]
                        .as_u64()
                        .is_some_and(|value| value <= receipt["planned"].as_u64().unwrap())
                    && receipt["contentCaptured"].is_boolean()
                    && receipt["cases"].is_array(),
                "invalid frozen replay receipt"
            );
            if receipt["state"] == "running" {
                if lease.is_some() {
                    receipt["state"] = json!("interrupted");
                    receipt["failure"] = json!("worker_interrupted");
                    // A process can die after creating the private atomic temporary.
                    let _ = fs::remove_file(directory.join(format!(".{RECEIPT}.tmp")));
                    persist(&directory, &receipt)?;
                } else if terminal_only {
                    return Err(active());
                }
            }
            Ok(receipt)
        };
        read().map_err(TrollmError::run)
    }
}

impl TrollmRuntime {
    fn verified_replay(
        &self,
        raw: &str,
    ) -> Result<(VerifiedPack, Option<CapturedReplayPreparation>)> {
        ensure!(raw.len() <= PACK_LIMIT, "frozen request pack exceeds 1 MiB");
        if let Ok(source) = serde_json::from_str::<CapturedSource>(raw) {
            ensure!(
                source.format == CAPTURED_FORMAT && digest(&source.checkpoint_sha256),
                "invalid local captured replay handle"
            );
            let (pack, prepared) = self.captured_replay(
                &source.run_id,
                source.event_seq,
                Some(&source.checkpoint_sha256),
            )?;
            ensure!(
                prepared.pack_json == raw,
                "local captured replay handle differs"
            );
            Ok((pack, Some(prepared)))
        } else {
            Ok((VerifiedPack::parse(raw)?, None))
        }
    }

    fn captured_replay(
        &self,
        run_id: &str,
        event_seq: u64,
        expected_checkpoint: Option<&str>,
    ) -> Result<(VerifiedPack, CapturedReplayPreparation)> {
        let _admission = self.resume_lock.lock().unwrap();
        let storage = self
            .android_storage
            .as_ref()
            .context("captured replay requires Android app storage")?;
        crate::history::validate_run_id(run_id)?;
        ensure!(
            !self.run_worker_active(run_id),
            "finish or pause the worker before preparing replay"
        );
        let raw = self
            .read_run_diagnostic(run_id.to_owned(), true)?
            .context("original content capture unavailable")?;
        let checkpoint_sha256 = hex_sha256(raw.as_bytes());
        ensure!(
            expected_checkpoint.is_none_or(|pin| pin == checkpoint_sha256),
            "original content checkpoint changed"
        );
        let report: Value = serde_json::from_str(&raw)?;
        ensure!(
            report["format"] == "trollm.android-diagnostic.v1"
                && report["nativeRuntime"] == "trollm-uniffi"
                && report["runId"] == run_id
                && report.get("modelCheck").is_none()
                && storage.owns(&report["device"]["applicationId"])
                && report["device"]["apkSha256"].as_str().is_some_and(digest)
                && report["device"]["revision"]
                    .as_str()
                    .is_some_and(|pin| pin.len() == 40 && lower_hex(pin)),
            "original capture belongs to a different run or Android app"
        );
        let capture = &report["content"];
        ensure!(
            capture["format"] == "trollm.model-call-capture.v1"
                && capture["runId"] == run_id
                && report["contentProvenance"]["exactReplay"] == true
                && report["contentProvenance"]["redactedFields"] == 0
                && report["contentProvenance"]["canonicalOriginalSha256"]
                    == hex_sha256(capture.to_string().as_bytes()),
            "original content capture is incomplete or redacted"
        );
        let call = one_row(&capture["calls"], "eventSeq", event_seq)?;
        let receipt = one_row(&report["modelCalls"], "seq", event_seq)?;
        let main = &report["journals"]["main"];
        ensure!(
            matches!(main["state"].as_str(), Some("complete" | "bounded"))
                && main["firstSequenceExclusive"]
                    .as_u64()
                    .is_some_and(|seq| seq < event_seq)
                && main["sourceLastSeq"]
                    .as_u64()
                    .is_some_and(|seq| seq >= event_seq),
            "original journal does not cover this captured call"
        );
        let mut projections = main["records"]
            .as_array()
            .context("original journal unavailable")?
            .iter()
            .filter(|row| row["event"]["seq"].as_u64() == Some(event_seq));
        let projection = projections.next().context("missing original model event")?;
        let event = &projection["event"];
        ensure!(
            projections.next().is_none()
                && projection["redactedFields"] == 0
                && event["type"] == "model_call"
                && event["runId"] == run_id
                && receipt["eventSha256"] == projection["originalSha256"],
            "model call is incomplete, redacted or inconsistent"
        );
        let run_dir = self.base.join("runs").join(run_id);
        let journal = run_dir.join("events.jsonl");
        ensure!(
            fs::metadata(&journal)?.len() <= 32 * 1024 * 1024,
            "original journal exceeds replay limit"
        );
        let mut matched = false;
        trollm_core::EventLog::visit(&journal, Some(run_id), |original, line| {
            if original["seq"].as_u64() == Some(event_seq) {
                matched = original == event
                    && projection["originalSha256"] == hex_sha256(line.as_bytes());
            }
        })?;
        ensure!(
            matched,
            "original journal event differs from the captured model receipt"
        );

        let req = &call["request"];
        ensure!(
            req.get("grammarGbnf").is_some(),
            "missing original grammar field"
        );
        let request: Request =
            serde_json::from_value(req.clone()).context("incomplete original request")?;
        request.check_bounds()?;
        let original_reply_present = verify_original_response(call, event, receipt)?;
        let prompt_sha = hex_sha256(request.prompt.as_bytes());
        let grammar_sha = request
            .grammar_gbnf
            .as_ref()
            .map(|grammar| hex_sha256(grammar.as_bytes()));
        let stop_pins = json!(request
            .stop
            .iter()
            .map(|stop| hex_sha256(stop.as_bytes()))
            .collect::<Vec<_>>());
        for record in [event, receipt] {
            ensure!(
                record.get("grammarSha256") == Some(&json!(grammar_sha))
                    && record["requestPromptSha256"] == prompt_sha
                    && record["requestPromptUtf8Bytes"] == request.prompt.len() as u64
                    && record["modelIo"]["maxTokens"] == req["maxTokens"]
                    && record["modelIo"]["maxDuration"] == req["maxDuration"]
                    && record["modelIo"]["stopSha256"] == stop_pins,
                "original request differs from model evidence"
            );
        }
        let flow = report["flowSha256"]
            .as_str()
            .filter(|pin| digest(pin))
            .context("missing original flow pin")?;
        let installation = report["installationSha256"]
            .as_str()
            .filter(|pin| digest(pin))
            .context("missing original installation pin")?;
        crate::run::verify_captured_replay_task(
            &self.base,
            run_id,
            flow,
            installation,
            event,
            grammar_sha.is_some(),
        )?;
        let slot = event["slot"]
            .as_str()
            .context("missing original model slot")?;
        let slot_sha = hex_sha256(slot.as_bytes());
        ensure!(
            receipt["slotSha256"] == slot_sha
                && event["taskRef"]
                    .as_str()
                    .is_some_and(|task| receipt["taskRefSha256"] == hex_sha256(task.as_bytes()))
                && event["node"]
                    .as_str()
                    .is_some_and(|node| receipt["nodeSha256"] == hex_sha256(node.as_bytes())),
            "model receipt differs from the original task or slot"
        );
        let config = crate::configuration::RunConfiguration::load(&run_dir)?
            .context("saved model configuration unavailable")?;
        let model = config
            .models
            .get(slot)
            .context("original local model slot unavailable")?;
        let mut inventory = report["models"]
            .as_array()
            .context("original model inventory unavailable")?
            .iter()
            .filter(|row| row["slotSha256"] == slot_sha);
        let saved = inventory
            .next()
            .context("original model slot pin unavailable")?;
        ensure!(
            config.version == 1
                && inventory.next().is_none()
                && saved["modelSha256"] == model.sha256
                && saved["engine"] == json!(model.engine)
                && saved["contextTokens"] == model.ctx
                && saved["temperature"] == model.temperature
                && saved["topP"] == model.top_p
                && (model.engine == ModelEngine::LlamaCpp || grammar_sha.is_none()),
            "original model or sampling settings differ from the saved slot pin"
        );
        let model_path = Path::new(&model.path);
        let size = fs::symlink_metadata(model_path)
            .context("original model file is missing")?
            .len();
        selected_model_path(&self.base, Some(storage), model_path, size)?;
        model
            .engine
            .validate_asset(&model.sha256, model.ctx, Some(size))?;

        let source = CapturedSource {
            format: CAPTURED_FORMAT.into(),
            run_id: run_id.into(),
            event_seq,
            checkpoint_sha256,
        };
        let pack_json = serde_json::to_string(&source)?;
        let configuration_json = json!({"version":1,"models":{"reasoner":model}}).to_string();
        let settings = json!({"contextTokens":model.ctx,"temperature":model.temperature,"topP":model.top_p,"seed":0});
        let sampling: Sampling = serde_json::from_value(settings.clone())?;
        ensure!(
            (1..=32768).contains(&sampling.context_tokens)
                && (0.0..=2.0).contains(&sampling.temperature)
                && (0.0 < sampling.top_p && sampling.top_p <= 1.0)
                && sampling.top_p as f32 > 0.0,
            "original model settings exceed replay limits"
        );
        let mut captured_source = json!({
            "checkpointSha256":source.checkpoint_sha256,
            "runSha256":hex_sha256(run_id.as_bytes()),
            "eventSha256":projection["originalSha256"],
            "installationSha256":installation,
            "slotSha256":slot_sha,
            "taskRefSha256":receipt["taskRefSha256"],
            "originalReplyPresent":original_reply_present,
        });
        captured_source.sort_all_objects();
        let mut request_bytes = req.clone();
        request_bytes.sort_all_objects();
        let case = Case {
            id: format!("captured-{event_seq}"),
            source_event_seq: event_seq,
            source_link_sha256: hex_sha256(captured_source.to_string().as_bytes()),
            request_sha256: hex_sha256(request_bytes.to_string().as_bytes()),
            request,
            contract: None,
        };
        let pack = VerifiedPack {
            pack: Pack {
                format: CAPTURED_FORMAT.into(),
                case_pack_sha256: String::new(),
                source_sha256: source.checkpoint_sha256,
                model_sha256: model.sha256.clone(),
                engine: model.engine,
                settings: sampling,
                cases: vec![case],
            },
            sha256: hex_sha256(pack_json.as_bytes()),
            settings,
            captured_source: Some(captured_source),
        };
        Ok((
            pack,
            CapturedReplayPreparation {
                pack_json,
                configuration_json,
                expected_size_bytes: size,
            },
        ))
    }
}

fn verify_original_response(call: &Value, event: &Value, receipt: &Value) -> Result<bool> {
    let failed = event["failed"]
        .as_bool()
        .context("missing original model outcome")?;
    let finish = event
        .get("finishReason")
        .context("missing original finish reason")?;
    let response = call
        .get("responseText")
        .context("missing original reply field")?;
    ensure!(
        receipt["failed"] == failed && receipt.get("finishReason") == Some(finish),
        "original model outcome differs from its receipt"
    );
    let (event_pin, receipt_pin) = if failed {
        ensure!(
            finish.is_null() && response.is_null(),
            "failed call claims an original reply"
        );
        (Value::Null, json!({"sha256":null,"utf8Bytes":null}))
    } else {
        ensure!(
            matches!(
                finish.as_str(),
                Some("stop" | "length" | "timeout" | "grammar-reject")
            ),
            "unknown original model finish"
        );
        let text = response.as_str().context("missing original model reply")?;
        let pin = json!({"sha256":hex_sha256(text.as_bytes()),"utf8Bytes":text.len()});
        (pin.clone(), pin)
    };
    ensure!(
        event["modelIo"].get("response") == Some(&event_pin)
            && receipt["modelIo"].get("response") == Some(&receipt_pin),
        "original reply differs from model evidence"
    );
    Ok(!failed)
}

fn one_row<'a>(rows: &'a Value, key: &str, seq: u64) -> Result<&'a Value> {
    let mut matches = rows
        .as_array()
        .context("original model calls unavailable")?
        .iter()
        .filter(|row| row[key].as_u64() == Some(seq));
    let row = matches
        .next()
        .context("selected original model call was omitted")?;
    ensure!(
        matches.next().is_none(),
        "selected original model call is duplicated"
    );
    Ok(row)
}

#[uniffi::export]
impl TrollmRuntime {
    /// Prepare one retained, app-private request for explicit local replay.
    pub fn prepare_captured_replay(
        &self,
        run_id: String,
        event_seq: u64,
    ) -> Result<CapturedReplayPreparation, TrollmError> {
        self.captured_replay(&run_id, event_seq, None)
            .map(|(_, prepared)| prepared)
            .map_err(TrollmError::run)
    }

    pub fn preview_frozen_replay(&self, pack_json: String) -> Result<String, TrollmError> {
        Ok(self
            .verified_replay(&pack_json)
            .map_err(TrollmError::run)?
            .0
            .preview()
            .to_string())
    }

    pub fn start_frozen_replay(
        &self,
        pack_json: String,
        configuration_json: String,
        expected_size_bytes: u64,
        device: DiagnosticDevice,
        include_content: bool,
    ) -> Result<String, TrollmError> {
        self.start_frozen_replay_with_id(
            uuid::Uuid::new_v4().to_string(),
            pack_json,
            configuration_json,
            expected_size_bytes,
            device,
            include_content,
        )
    }

    /// Identifies the one session an Android foreground-service ticket may
    /// create so startup uncertainty can be reconciled without redispatch.
    pub fn start_frozen_replay_with_id(
        &self,
        run_id: String,
        pack_json: String,
        configuration_json: String,
        expected_size_bytes: u64,
        device: DiagnosticDevice,
        include_content: bool,
    ) -> Result<String, TrollmError> {
        crate::history::validate_run_id(&run_id)?;
        if !cfg!(all(target_os = "android", feature = "llama")) {
            return Err(TrollmError::ModelUnavailable(
                "frozen replay requires the Android llama.cpp runtime".into(),
            ));
        }
        #[cfg(feature = "llama")]
        {
            self.validate_diagnostic_device(&device)?;
            self.start_native_frozen_replay(
                run_id,
                pack_json,
                configuration_json,
                expected_size_bytes,
                json!(device),
                include_content,
            )
        }
        #[cfg(not(feature = "llama"))]
        {
            let _ = (
                pack_json,
                configuration_json,
                expected_size_bytes,
                device,
                include_content,
            );
            unreachable!("the platform check requires the llama feature")
        }
    }

    pub fn list_frozen_replays(&self) -> Result<Vec<String>, TrollmError> {
        let _admission = self.resume_lock.lock().unwrap();
        list(&self.base).map_err(TrollmError::run)
    }

    pub fn frozen_replay_status(&self, run_id: String) -> Result<String, TrollmError> {
        crate::history::validate_run_id(&run_id)?;
        let status = |receipt: &Value| {
            let perfetto = if receipt["state"] == "running" {
                None
            } else {
                hardware_timeline::info(&self.base.join(STORE).join(&run_id), false)
                    .ok()
                    .and_then(|info| serde_json::from_str::<Value>(&info).ok())
            };
            json!({"runId":run_id,"state":receipt["state"],"workerActive":receipt["state"] == "running",
            "perfetto":perfetto,
            "planned":receipt["planned"],"completed":receipt["completed"],"contentCaptured":receipt["contentCaptured"],
            "pendingCase":receipt["pendingCase"],"capturedSource":receipt.get("capturedSource").is_some()}).to_string()
        };
        if let Some(session) = self.live_replay(&run_id) {
            let state = session.state.lock().unwrap();
            if state.receipt["state"] == "running" || session.directory.is_dir() {
                return Ok(status(&state.receipt));
            }
        }
        Ok(status(&self.stored_replay(&run_id, false)?))
    }

    pub fn cancel_frozen_replay(&self, run_id: String) -> Result<(), TrollmError> {
        crate::history::validate_run_id(&run_id)?;
        let admission = self.resume_lock.lock().unwrap();
        let Some(session) = self.live_replay(&run_id) else {
            drop(admission);
            if self.stored_replay(&run_id, false)?["state"] == "running" {
                return Err(TrollmError::Run(
                    "cancel the active frozen replay from the runtime that started it".into(),
                ));
            }
            return Ok(());
        };
        let mut state = session.state.lock().unwrap();
        if state.receipt["state"] == "running" && state.receipt["cancelRequested"] != true {
            if let Some(timeline) = &session.timeline {
                trace::instant(
                    &timeline.sink(),
                    "control",
                    "Cancel requested",
                    trace::Identity::default(),
                    trace::Details::default(),
                );
            }
            session.cancel_requested.store(true, Ordering::SeqCst);
            state.receipt["cancelRequested"] = json!(true);
            persist(&session.directory, &state.receipt).map_err(TrollmError::run)?;
        }
        Ok(())
    }

    pub fn frozen_timeline_summary(&self, session_id: String) -> Result<String, TrollmError> {
        let workers = self.frozen_workers(session_id)?;
        crate::perfetto::compact(workers)
            .map_err(|_| TrollmError::Run("replay timeline unavailable".into()))
    }

    /// Open the session files under the same lease as report deletion. The
    /// exporter owns its file handles before this method releases the lease.
    pub fn open_frozen_perfetto(
        &self,
        session_id: String,
    ) -> Result<Arc<PerfettoExport>, TrollmError> {
        let workers = self.frozen_workers(session_id)?;
        PerfettoExport::stream(move |out| crate::perfetto::export(workers, out))
    }

    pub fn frozen_replay_report(
        &self,
        run_id: String,
        include_content: bool,
    ) -> Result<String, TrollmError> {
        let mut receipt = self.stored_replay(&run_id, true)?;
        let export_content = include_content && receipt["contentCaptured"] == true;
        if !export_content {
            for row in receipt["cases"]
                .as_array_mut()
                .context("invalid replay cases")
                .map_err(TrollmError::run)?
            {
                row.as_object_mut()
                    .context("invalid replay case")
                    .map_err(TrollmError::run)?
                    .remove("responseText");
            }
        }
        receipt["includeContent"] = json!(export_content);
        let report = receipt.to_string();
        if report.len() > REPORT_LIMIT {
            return Err(TrollmError::Run(
                "frozen replay export exceeds 4 MiB".into(),
            ));
        }
        Ok(report)
    }

    pub fn delete_frozen_replay(&self, run_id: String) -> Result<(), TrollmError> {
        crate::history::validate_run_id(&run_id)?;
        let _admission = self.resume_lock.lock().unwrap();
        let mut live = self.frozen_replay.lock().unwrap();
        let matching = live.as_ref().filter(|session| session.id == run_id);
        if matching.is_some_and(|session| session.is_active()) {
            return Err(TrollmError::Run(
                "finish or cancel the frozen replay before deleting it".into(),
            ));
        }
        let directory = self.base.join(STORE).join(&run_id);
        let _lease = match try_lease(&directory.join(WORKER_LEASE)) {
            Ok(Some(lease)) => lease,
            Ok(None) => {
                return Err(TrollmError::Run(
                    "finish or cancel the frozen replay before deleting it".into(),
                ))
            }
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => return Ok(()),
            Err(error) => return Err(TrollmError::run(error.into())),
        };
        match fs::remove_dir_all(directory) {
            Ok(()) => {}
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => {}
            Err(error) => return Err(TrollmError::run(error.into())),
        }
        if matching.is_some() {
            *live = None;
        }
        Ok(())
    }
}

fn list(base: &Path) -> Result<Vec<String>> {
    let mut sessions = Vec::new();
    let entries = match fs::read_dir(base.join(STORE)) {
        Ok(entries) => entries,
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => return Ok(Vec::new()),
        Err(error) => return Err(error.into()),
    };
    for entry in entries.flatten() {
        if !entry.file_type().is_ok_and(|kind| kind.is_dir()) {
            continue;
        }
        let Some(id) = entry.file_name().into_string().ok() else {
            continue;
        };
        if crate::history::validate_run_id(&id).is_err() {
            continue;
        }
        // Leave damaged/incomplete sessions visible so the operator can delete them.
        let modified = fs::symlink_metadata(entry.path().join(RECEIPT))
            .or_else(|_| entry.metadata())
            .and_then(|metadata| metadata.modified())
            .ok();
        sessions.push((modified, id));
    }
    sessions.sort_unstable_by(|a, b| b.cmp(a));
    Ok(sessions.into_iter().map(|(_, id)| id).collect())
}

#[cfg(all(target_os = "linux", feature = "llama"))]
impl TrollmRuntime {
    /// Local qualification entry point for the same worker on a Linux host.
    pub fn start_host_frozen_replay(
        &self,
        pack_json: String,
        configuration_json: String,
        expected_size_bytes: u64,
        build_sha256: String,
        revision: String,
        include_content: bool,
    ) -> Result<String, TrollmError> {
        if !digest(&build_sha256) || revision.len() != 40 || !lower_hex(&revision) {
            return Err(TrollmError::Run("invalid host build identity".into()));
        }
        let device = json!({"buildSha256":build_sha256,"revision":revision,"architecture":std::env::consts::ARCH});
        self.start_native_frozen_replay(
            uuid::Uuid::new_v4().to_string(),
            pack_json,
            configuration_json,
            expected_size_bytes,
            device,
            include_content,
        )
    }
}

#[cfg(feature = "llama")]
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct LocalConfiguration {
    version: u32,
    models: LocalModel,
    #[serde(default, rename = "connections")]
    _connections: NoConnections,
}

#[cfg(feature = "llama")]
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct LocalModel {
    reasoner: crate::configuration::ResolvedModel,
}

#[cfg(feature = "llama")]
#[derive(Default, Deserialize)]
#[serde(deny_unknown_fields)]
struct NoConnections {}

#[cfg(feature = "llama")]
impl TrollmRuntime {
    fn start_native_frozen_replay(
        &self,
        id: String,
        pack_json: String,
        configuration_json: String,
        model_size: u64,
        device: Value,
        content: bool,
    ) -> Result<String, TrollmError> {
        let requested_at = trace::boottime_ns();
        let prepare = || -> Result<_> {
            let (pack, captured) = self.verified_replay(&pack_json)?;
            if let Some(captured) = captured {
                ensure!(
                    cfg!(target_os = "android"),
                    "local captured replay requires Android"
                );
                ensure!(
                    captured.configuration_json == configuration_json
                        && captured.expected_size_bytes == model_size,
                    "selected model differs from the original captured model"
                );
            }
            ensure!(
                configuration_json.len() <= 4096,
                "invalid local model selection"
            );
            let config: LocalConfiguration = serde_json::from_str(&configuration_json)
                .map_err(|_| anyhow::anyhow!("invalid local model selection"))?;
            let model = config.models.reasoner;
            ensure!(
                config.version == 1
                    && model.sha256 == pack.pack.model_sha256
                    && model.engine == pack.pack.engine,
                "selected model differs from the pinned frozen replay model"
            );
            pack.pack.engine.validate_asset(
                &pack.pack.model_sha256,
                pack.pack.settings.context_tokens,
                Some(model_size),
            )?;
            if let Some(reason) = crate::configuration::unavailable_engine_reason(pack.pack.engine)
            {
                anyhow::bail!(reason);
            }
            let path = selected_model_path(
                &self.base,
                self.android_storage.as_ref(),
                Path::new(&model.path),
                model_size,
            )?;
            Ok((pack, path))
        };
        let (pack, path) = prepare().map_err(TrollmError::run)?;
        let _admission = self.resume_lock.lock().unwrap();
        crate::run::collect_disposable_cache(&self.base);
        if self
            .has_active_frozen_replay()
            .map_err(|error| TrollmError::run(error.into()))?
            || self.runs.has_overlapping_model_check_worker(true)
            || self.has_active_summary_benchmark()
        {
            return Err(TrollmError::Run(
                "finish the active worker before starting frozen replay".into(),
            ));
        }
        let store = self.base.join(STORE);
        fs::create_dir_all(&store).map_err(|error| TrollmError::run(error.into()))?;
        let store_lease = try_lease(&store.join(WORKER_LEASE))
            .and_then(|lease| {
                lease.ok_or_else(|| {
                    std::io::Error::other("another frozen replay owns the model worker")
                })
            })
            .map_err(|error| TrollmError::run(error.into()))?;
        clear_abandoned_staging(&store).map_err(TrollmError::run)?;
        if list(&self.base).map_err(TrollmError::run)?.len() >= SESSION_LIMIT {
            return Err(TrollmError::Run(
                "delete a saved frozen replay before starting another".into(),
            ));
        }
        let directory = store.join(&id);
        match fs::symlink_metadata(&directory) {
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => {}
            Err(error) => return Err(TrollmError::run(error.into())),
            Ok(_) => {
                return Err(TrollmError::Run(
                    "frozen replay start ID already exists".into(),
                ))
            }
        }
        let staging = store.join(format!(".{id}.staging"));
        fs::create_dir(&staging).map_err(|error| TrollmError::run(error.into()))?;
        let receipt = start_receipt(&pack, &id, model_size, device, content);
        let initialize = || -> Result<fs::File> {
            let lease = try_lease(&staging.join(WORKER_LEASE))?
                .context("the new frozen session is already locked")?;
            persist(&staging, &receipt)?;
            Ok(lease)
        };
        let session_lease = match initialize() {
            Ok(lease) => lease,
            Err(error) => {
                let _ = fs::remove_dir_all(&staging);
                return Err(TrollmError::run(error));
            }
        };
        if let Err(error) = fs::rename(&staging, &directory) {
            let _ = fs::remove_dir_all(&staging);
            return Err(TrollmError::run(error.into()));
        }
        #[cfg(unix)]
        if let Err(error) = fs::File::open(&store).and_then(|directory| directory.sync_all()) {
            let _ = fs::remove_dir_all(&directory);
            return Err(TrollmError::run(error.into()));
        }
        let timeline = Timeline::create_frozen(&directory, &id, &pack.sha256, requested_at)
            .map(Arc::new)
            .ok();
        if let (Some(timeline), Some(start)) = (&timeline, requested_at) {
            trace::instant_at(
                &timeline.sink(),
                start,
                "worker",
                "Replay requested",
                trace::Identity::default(),
                trace::Details::default(),
            );
        } else {
            let _ = fs::write(directory.join("trace-unavailable"), []);
        }
        let session = Arc::new(ReplaySession {
            timeline,
            directory,
            id: id.clone(),
            started: Instant::now(),
            cancel_requested: AtomicBool::new(false),
            state: Mutex::new(SessionState {
                receipt,
                hardware: None,
                leases: Some([store_lease, session_lease]),
            }),
        });
        let worker = session.clone();
        if let Err(error) = std::thread::Builder::new()
            .name("frozen-replay".into())
            .spawn(move || {
                let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
                    run_native(&worker, pack.pack, &path, model_size)
                }))
                .unwrap_or(Err("worker_failed"));
                worker.finish(result);
            })
        {
            let _ = fs::remove_dir_all(&session.directory);
            return Err(TrollmError::run(error.into()));
        }
        *self.frozen_replay.lock().unwrap() = Some(session);
        Ok(id)
    }
}

/// Only called under the store lease, so no live worker can be staging a new session.
#[cfg(feature = "llama")]
fn clear_abandoned_staging(store: &Path) -> Result<()> {
    for entry in fs::read_dir(store)?.flatten() {
        let name = entry.file_name();
        let id = name
            .to_str()
            .and_then(|name| name.strip_prefix('.'))
            .and_then(|name| name.strip_suffix(".staging"));
        if id.is_some_and(|id| crate::history::validate_run_id(id).is_ok())
            && entry.file_type().is_ok_and(|kind| kind.is_dir())
        {
            fs::remove_dir_all(entry.path())?;
        }
    }
    Ok(())
}

pub(crate) fn selected_model_path(
    base: &Path,
    android_storage: Option<&crate::diagnostic::AndroidStorage>,
    path: &Path,
    size: u64,
) -> Result<PathBuf> {
    ensure!(
        path.is_absolute()
            && path.extension().is_some_and(|ext| ext == "gguf")
            && (4..=32 * 1024_u64.pow(3)).contains(&size)
            && fs::symlink_metadata(path).is_ok_and(|info| info.is_file() && info.len() == size),
        "selected local GGUF is missing or its size changed"
    );
    let path = path
        .canonicalize()
        .context("cannot resolve selected local GGUF")?;
    let parent = path.parent().context("missing local model directory")?;
    let internal_models = base.join("models");
    let internal = fs::symlink_metadata(&internal_models).is_ok_and(|info| info.is_dir())
        && internal_models
            .canonicalize()
            .is_ok_and(|models| models == parent);
    let external =
        android_storage.and_then(|storage| storage.external_models.as_deref()) == Some(parent);
    ensure!(
        internal || external,
        "selected model is outside the app model store"
    );
    Ok(path)
}

#[cfg(feature = "llama")]
const PREPARATION_LIMIT: Duration = Duration::from_secs(150);
#[cfg(any(feature = "llama", test))]
const REPLY_LIMIT: usize = 24 * 1024;

#[cfg(feature = "llama")]
fn run_native(
    session: &ReplaySession,
    pack: Pack,
    path: &Path,
    model_size: u64,
) -> Result<(), &'static str> {
    use trollm_models::android_trace::{Operation, Phase};
    use trollm_models::llama::LlamaCppOptions;

    let sink = session.timeline.as_ref().map(Timeline::sink);
    let _worker = sink.as_ref().and_then(|sink| {
        trace::Span::phase(
            sink,
            "worker",
            "Replay saved prompts",
            trace::Identity::default(),
        )
    });
    let preparation = |kind| {
        trace::Span::begin(
            sink.as_ref()?.clone(),
            kind,
            trace::Identity {
                slot: Some("replay".into()),
                ..trace::Identity::default()
            },
            trace::Details::default(),
        )
    };
    let content = session.state.lock().unwrap().receipt["contentCaptured"] == true;
    let needs_model = pack.engine == ModelEngine::LlamaCpp
        || pack
            .cases
            .iter()
            .any(|case| case.request.grammar_gbnf.is_none());
    let started = Instant::now();
    let checkpoint = || -> Result<()> {
        ensure!(!session.cancelled(), "frozen replay cancelled");
        ensure!(
            started.elapsed() < PREPARATION_LIMIT,
            "frozen replay preparation timeout"
        );
        Ok(())
    };
    let mut trace = Operation::new(true);
    let verification = preparation(trace::Kind::Verify);
    trace.begin(Phase::Verify);
    let verify_started = Instant::now();
    let verified = crate::run::verify_weights_with_checkpoint(
        path,
        &pack.model_sha256,
        "frozen-replay",
        &checkpoint,
    );
    trace.end();
    let verify_ms = elapsed_ms(verify_started);
    crate::run::finish_preparation_span(
        verification,
        &trace,
        verified.is_ok().then_some(pack.model_sha256.as_str()),
        verified.is_ok(),
    );
    session
        .update(|receipt| {
            receipt["preparation"]["weightVerifyMs"] = json!(verify_ms);
            receipt["preparation"]["tracePreparationId"] = json!(trace.id());
        })
        .map_err(|_| "receipt_write_failed")?;
    let prepare_error = |failure| {
        if session.cancelled() {
            "cancelled"
        } else if started.elapsed() >= PREPARATION_LIMIT {
            "preparation_timeout"
        } else {
            failure
        }
    };
    let weights = verified.map_err(|_| prepare_error("weight_verification_failed"))?;
    weights
        .check_path_after("frozen-replay", checkpoint)
        .map_err(|_| prepare_error("weight_verification_failed"))?;
    if !fs::metadata(path).is_ok_and(|meta| meta.len() == model_size) {
        return Err("weight_verification_failed");
    }
    let mut model = if needs_model {
        let sampling = pack.settings;
        let loading = preparation(trace::Kind::Load);
        let load_started = Instant::now();
        trace.begin(Phase::Load);
        let model = crate::run::load_native_model(
            path,
            sampling.context_tokens,
            LlamaCppOptions {
                temperature: sampling.temperature as f32,
                top_p: sampling.top_p as f32,
                seed: sampling.seed,
            },
            pack.engine,
            Some(&pack.model_sha256),
            true,
            None,
        );
        trace.end();
        let load_ms = elapsed_ms(load_started);
        crate::run::finish_preparation_span(
            loading,
            &trace,
            Some(&pack.model_sha256),
            model.is_ok(),
        );
        session
            .update(|receipt| {
                receipt["preparation"]["loadMs"] = json!(load_ms);
                receipt["preparation"]["tracePreparationId"] = json!(trace.id());
            })
            .map_err(|_| "receipt_write_failed")?;
        weights
            .check_path_after("frozen-replay", checkpoint)
            .map_err(|_| prepare_error("load_error"))?;
        Some(model.map_err(|_| prepare_error("load_error"))?)
    } else {
        None
    };
    let mut used_model = false;
    for (index, case) in pack.cases.into_iter().enumerate() {
        if session.cancelled() {
            break;
        }
        let observed = sink.as_ref().map(|sink| ReplayCaseTrace {
            sink,
            session: &session.id,
            index,
            verified_digest: &pack.model_sha256,
        });
        let _case = observed.as_ref().and_then(|obs| {
            trace::Span::phase(obs.sink, "executor", "Saved prompt", obs.identity())
        });
        weights
            .check_path_after("frozen-replay", || Ok(()))
            .map_err(|_| "model_file_changed")?;
        let grammar_sha256 = case
            .request
            .grammar_gbnf
            .as_ref()
            .map(|grammar| hex_sha256(grammar.as_bytes()));
        let mut row = json!({"id":case.id,"sourceEventSeq":case.source_event_seq,"sourceLinkSha256":case.source_link_sha256,
            "requestSha256":case.request_sha256,"grammarSha256":grammar_sha256,"modelState":null,
            "finish":"unsupported-bitnet-grammar","rawReplySha256":null,"replyBytes":null,"contentOmitted":false,"metrics":{}});
        if pack.engine == ModelEngine::LlamaCpp || grammar_sha256.is_none() {
            row["modelState"] = json!(if used_model {
                "reused-model"
            } else {
                "fresh-model"
            });
            let model = model
                .as_mut()
                .expect("a compatible request has a loaded model");
            session
                .update(|receipt| {
                    receipt["pendingCase"] =
                        json!({"id":case.id,"requestSha256":case.request_sha256});
                })
                .map_err(|_| "receipt_write_failed")?;
            if session.cancelled() {
                session
                    .update(|receipt| {
                        receipt["pendingCase"] = Value::Null;
                    })
                    .map_err(|_| "receipt_write_failed")?;
                break;
            }
            generate_case(
                model.as_mut(),
                case.request.into_native(),
                content,
                &mut row,
                observed.as_ref(),
            );
            used_model = true;
        } else if let Some(obs) = &observed {
            trace::instant(
                obs.sink,
                "executor",
                "Unsupported BitNet grammar",
                obs.identity(),
                trace::Details {
                    outcome: Some("skipped"),
                    ..trace::Details::default()
                },
            );
        }
        weights
            .check_path_after("frozen-replay", || Ok(()))
            .map_err(|_| "model_file_changed")?;
        session
            .update(|receipt| {
                if row["contentOmitted"] == true {
                    receipt["contentOmissions"] =
                        json!(receipt["contentOmissions"].as_u64().unwrap() + 1);
                }
                receipt["pendingCase"] = Value::Null;
                let rows = receipt["cases"].as_array_mut().unwrap();
                rows.push(row);
                receipt["completed"] = json!(rows.len());
            })
            .map_err(|_| "receipt_write_failed")?;
    }
    if let Some(model) = model {
        let _release = sink.as_ref().and_then(|sink| {
            trace::Span::phase(
                sink,
                "worker",
                "Release replay model",
                trace::Identity::default(),
            )
        });
        drop(model);
    }
    Ok(())
}

// Deliberately project only the case position. Pack authors control case ids
// and prompt text, so neither is suitable for an exported track name.
#[cfg(any(feature = "llama", test))]
struct ReplayCaseTrace<'a> {
    sink: &'a trace::Sink,
    session: &'a str,
    index: usize,
    verified_digest: &'a str,
}

#[cfg(any(feature = "llama", test))]
impl ReplayCaseTrace<'_> {
    fn identity(&self) -> trace::Identity {
        trace::Identity {
            epoch: Some(self.session.to_owned()),
            frames: vec![1],
            attempt: Some(self.index as u64 + 1),
            item_index: Some(self.index as u64),
            plan: Some("saved-prompts".into()),
            node: Some(format!("prompt-{}", self.index + 1)),
            slot: Some("replay".into()),
            ..trace::Identity::default()
        }
    }
}

#[cfg(any(feature = "llama", test))]
fn generate_case(
    model: &mut dyn trollm_models::ModelSlot,
    request: GenerateRequest,
    content: bool,
    row: &mut Value,
    observed: Option<&ReplayCaseTrace<'_>>,
) {
    use trollm_models::{FinishReason, ModelCallTiming, ModelDiagnosticError};
    let mut timing = ModelCallTiming::default();
    let call = observed.and_then(|obs| {
        let identity = trace::Identity {
            ordinal: Some(1),
            ..obs.identity()
        };
        timing.observer = trace::model_observer(obs.sink, identity.clone());
        trace::Span::begin(
            obs.sink.clone(),
            trace::Kind::Model,
            identity,
            trace::Details::default(),
        )
    });
    let started = Instant::now();
    let result = model.generate_with_timing(request, Some(&mut timing));
    let call_ms = elapsed_ms(started);
    if let (Some(span), Some(obs)) = (call, observed) {
        let end = trace::boottime_ns();
        let diagnostics = match &result {
            Ok(reply) => reply.diagnostics.as_ref(),
            Err(error) => error
                .downcast_ref::<ModelDiagnosticError>()
                .map(|e| &e.diagnostics),
        };
        span.finish(
            end,
            trace::model_details(
                None,
                diagnostics,
                Some(obs.verified_digest.to_owned()),
                result.as_ref().ok(),
            ),
        );
    }
    let mut input_tokens = None;
    let mut output_tokens = None;
    let mut capacity = None;
    let diagnostics = match result {
        Ok(reply) => {
            row["finish"] = json!(match reply.finish {
                FinishReason::Stop => "stop",
                FinishReason::Length => "length",
                FinishReason::Timeout => "timeout",
                FinishReason::GrammarReject => "grammar_reject",
            });
            row["replyBytes"] = json!(reply.text.len());
            row["rawReplySha256"] = json!(hex_sha256(reply.text.as_bytes()));
            if content {
                if reply.text.len() <= REPLY_LIMIT {
                    row["responseText"] = json!(reply.text);
                } else {
                    row["contentOmitted"] = json!(true);
                }
            }
            input_tokens = Some(reply.tokens_in);
            output_tokens = Some(reply.tokens_out);
            capacity = reply.capacity;
            reply.diagnostics
        }
        Err(error) => {
            row["finish"] = json!("generate_error");
            error
                .downcast_ref::<ModelDiagnosticError>()
                .map(|error| error.diagnostics.clone())
        }
    };
    let d = diagnostics.as_ref();
    row["metrics"] = json!({"executorCallMs":call_ms,"inputTokens":input_tokens,"outputTokens":output_tokens,
        "firstSampledTokenMs":timing.first_sampled_token_ms,"capacity":capacity,
        "prepareMs":d.and_then(|d| d.prepare_ms),"prefillMs":d.and_then(|d| d.prefill_ms),
        "generationMs":d.and_then(|d| d.generation_ms),"traceCallId":d.and_then(|d| d.trace_call_id.as_deref()),
        "nativeSettings":d.map(|d| &d.settings)});
}

impl TrollmRuntime {
    fn frozen_workers(
        &self,
        session_id: String,
    ) -> Result<Vec<hardware_timeline::WorkerSource>, TrollmError> {
        crate::history::validate_run_id(&session_id)?;
        let _admission = self.resume_lock.lock().unwrap();
        let directory = self.base.join(STORE).join(&session_id);
        if !fs::symlink_metadata(&directory).is_ok_and(|meta| meta.is_dir()) {
            return Err(TrollmError::Run("replay trace unavailable".into()));
        }
        let _lease = try_lease(&directory.join(WORKER_LEASE))
            .map_err(|_| TrollmError::Run("replay trace unavailable".into()))?
            .ok_or_else(|| {
                TrollmError::Run("finish or cancel the active replay before exporting".into())
            })?;
        hardware_timeline::workers(&directory)
            .map_err(|_| TrollmError::Run("replay trace unavailable".into()))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use trollm_models::MockModel;

    #[test]
    fn verifies_a_failed_original_call_without_inventing_a_reply() {
        let call = json!({"responseText":null});
        let event = json!({"failed":true,"finishReason":null,"modelIo":{"response":null}});
        let mut receipt = json!({"failed":true,"finishReason":null,"modelIo":{"response":{"sha256":null,"utf8Bytes":null}}});
        assert!(!verify_original_response(&call, &event, &receipt).unwrap());
        assert!(verify_original_response(&json!({}), &event, &receipt).is_err());
        assert!(
            verify_original_response(&json!({"responseText":"false reply"}), &event, &receipt)
                .is_err()
        );
        receipt["modelIo"]["response"]["utf8Bytes"] = json!(1);
        assert!(verify_original_response(&call, &event, &receipt).is_err());
    }

    fn sample_pack(mode: Mode) -> Value {
        let (tool_names, routes) = match mode {
            Mode::Prose => (vec![], None),
            Mode::Calculate => (vec!["local.calculate".to_string()], None),
            Mode::FlowRoute => (vec!["flow.choose".into()], Some(vec!["yes".into()])),
            Mode::ToolOrRoute => (
                vec!["local.calculate".into(), "flow.choose".into()],
                Some(vec!["clarify".into(), "skip".into()]),
            ),
        };
        let model_fields = mode
            .grants_calculate()
            .then(|| vec!["left".into(), "right".into(), "operation".into()]);
        let grammar = authored_grammar(
            mode,
            &tool_names,
            routes.as_deref(),
            model_fields.as_deref(),
        )
        .unwrap();
        let mut contract = json!({"mode":mode,"modelFields":model_fields});
        if mode.grants_route() {
            contract["grammarSha256"] = json!(hex_sha256(grammar.as_ref().unwrap().as_bytes()));
            contract["tools"] = json!(tool_names);
            contract["routes"] = json!(routes);
        }
        let request = json!({"prompt":"héllo\r\n世界  ","grammarGbnf":grammar,"maxTokens":15,
            "maxDuration":{"secs":2,"nanos":300},"stop":["ZZ","α"]});
        json!({"format":PACK_FORMAT,"casePackSha256":"a".repeat(64),"sourceSha256":"b".repeat(64),
            "modelSha256":"c".repeat(64),"engine":"llamaCpp",
            "settings":{"contextTokens":2048,"temperature":0.0,"topP":1.0,"seed":42},
            "cases":[{"id":"case-1","sourceEventSeq":7,"sourceLinkSha256":"d".repeat(64),
                "requestSha256":hex_sha256(&serde_json::to_vec(&request).unwrap()),"request":request,"contract":contract}]})
    }

    #[test]
    fn freezes_generation_fields_at_the_model_slot_boundary() {
        let value = sample_pack(Mode::ToolOrRoute);
        let mut raw = value.to_string();
        raw.push('\n');
        let pack = VerifiedPack::parse(&raw).unwrap();
        assert_eq!(pack.sha256, hex_sha256(raw.as_bytes()));
        let request = pack
            .pack
            .cases
            .into_iter()
            .next()
            .unwrap()
            .request
            .into_native();
        let mut model = MockModel::scripted([" partial é\n"]);
        let mut row = json!({});
        generate_case(&mut model, request, false, &mut row, None);
        let captured = &model.recorded_requests()[0];
        assert_eq!(
            serde_json::to_value(captured).unwrap(),
            value["cases"][0]["request"]
        );
        assert_eq!(row["finish"], "stop");
        assert_eq!(row["rawReplySha256"], hex_sha256(" partial é\n".as_bytes()));
        assert!(row.get("responseText").is_none());
    }

    #[test]
    fn oversized_reply_retains_its_exact_fingerprint_and_no_partial_text() {
        let value = sample_pack(Mode::Prose);
        let pack = VerifiedPack::parse(&value.to_string()).unwrap();
        let request = pack
            .pack
            .cases
            .into_iter()
            .next()
            .unwrap()
            .request
            .into_native();
        let reply = "界".repeat(REPLY_LIMIT / 3 + 1);
        let mut model = MockModel::scripted([reply.clone()]);
        let mut row = json!({});
        generate_case(&mut model, request, true, &mut row, None);
        assert_eq!(row["rawReplySha256"], hex_sha256(reply.as_bytes()));
        assert_eq!(row["replyBytes"], reply.len());
        assert_eq!(row["contentOmitted"], true);
        assert!(row.get("responseText").is_none());
    }

    #[test]
    fn accepts_only_the_exact_reconstructed_supported_grammars() {
        for mode in [
            Mode::Prose,
            Mode::Calculate,
            Mode::FlowRoute,
            Mode::ToolOrRoute,
        ] {
            let valid = sample_pack(mode);
            assert!(VerifiedPack::parse(&valid.to_string()).is_ok());
            let mut wrong = valid;
            let case = &mut wrong["cases"][0];
            case["request"]["grammarGbnf"] = json!("root ::= \"x\"");
            case["requestSha256"] =
                json!(hex_sha256(&serde_json::to_vec(&case["request"]).unwrap()));
            assert!(VerifiedPack::parse(&wrong.to_string()).is_err());
        }
    }

    #[test]
    fn distinct_workers_can_share_seq_but_cannot_repeat_a_source_link() {
        let mut pack = sample_pack(Mode::FlowRoute);
        let mut other = pack["cases"][0].clone();
        other["id"] = json!("case-2");
        pack["cases"].as_array_mut().unwrap().push(other);
        assert!(VerifiedPack::parse(&pack.to_string()).is_err());
        pack["cases"][1]["sourceLinkSha256"] = json!("e".repeat(64));
        assert!(VerifiedPack::parse(&pack.to_string()).is_ok());
    }

    #[test]
    fn rejects_duplicate_fields_requests_and_invalid_limits() {
        let mut value = sample_pack(Mode::Prose);
        let raw = value
            .to_string()
            .replace("\"seed\":42", "\"seed\":42,\"seed\":42");
        assert!(VerifiedPack::parse(&raw).is_err());
        let case = value["cases"][0].clone();
        value["cases"].as_array_mut().unwrap().push(case);
        assert!(VerifiedPack::parse(&value.to_string()).is_err());
        let mut value = sample_pack(Mode::Prose);
        let case = &mut value["cases"][0];
        case["request"]["maxDuration"]["nanos"] = json!(1_000_000_000u64);
        case["requestSha256"] = json!(hex_sha256(&serde_json::to_vec(&case["request"]).unwrap()));
        assert!(VerifiedPack::parse(&value.to_string()).is_err());
    }

    #[cfg(any(target_os = "android", target_os = "linux"))]
    #[test]
    fn worker_lease_survives_contention_and_releases_on_process_exit() {
        use std::io::{BufRead, BufReader, Write};
        use std::process::{Command, Stdio};

        const CHILD_ANCHOR: &str = "TROLLM_TEST_FROZEN_REPLAY_LEASE_ANCHOR";
        const ACQUIRED: &str = "test process acquired the frozen replay lease";
        if let Some(path) = std::env::var_os(CHILD_ANCHOR) {
            let _lease = try_lease(Path::new(&path)).unwrap().unwrap();
            println!("{ACQUIRED}");
            std::io::stdout().flush().unwrap();
            let _ = std::io::stdin().read_exact(&mut [0]);
            return;
        }

        let root =
            std::env::temp_dir().join(format!("trollm-frozen-replay-{}", uuid::Uuid::new_v4()));
        let runtime = TrollmRuntime::new(root.to_str().unwrap().into(), None).unwrap();
        let store = runtime.base.join(STORE);
        fs::create_dir_all(&store).unwrap();
        let anchor = store.join(WORKER_LEASE);
        fs::write(&anchor, b"existing lease anchor").unwrap();
        assert!(!runtime.has_active_run());

        let mut child = Command::new(std::env::current_exe().unwrap())
            .env(CHILD_ANCHOR, &anchor)
            .args([
                "--exact",
                "frozen_replay::tests::worker_lease_survives_contention_and_releases_on_process_exit",
                "--nocapture",
            ])
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()
            .unwrap();
        let acquired = BufReader::new(child.stdout.take().unwrap())
            .lines()
            .map_while(std::result::Result::ok)
            .any(|line| line.contains(ACQUIRED));
        let busy = runtime.has_active_frozen_replay();
        let competing_lease = try_lease(&anchor);
        let killed = child.kill();
        let exit = child.wait().unwrap();

        assert!(acquired);
        killed.unwrap();
        assert!(!exit.success());
        assert!(busy.unwrap());
        assert!(competing_lease.unwrap().is_none());
        assert!(!runtime.has_active_run());
        assert!(try_lease(&anchor).unwrap().is_some());
        assert_eq!(fs::read(anchor).unwrap(), b"existing lease anchor");
        fs::remove_dir_all(root).unwrap();
    }

    #[cfg(any(target_os = "android", target_os = "linux"))]
    #[test]
    fn admission_reports_lease_storage_errors_without_treating_them_as_contention() {
        let root =
            std::env::temp_dir().join(format!("trollm-frozen-replay-{}", uuid::Uuid::new_v4()));
        let runtime = TrollmRuntime::new(root.to_str().unwrap().into(), None).unwrap();
        assert!(!runtime.has_active_run());
        fs::create_dir_all(&runtime.base).unwrap();
        fs::write(runtime.base.join(STORE), b"not a replay directory").unwrap();

        assert!(runtime.has_active_frozen_replay().is_err());
        assert!(!runtime.has_active_run());
        assert!(matches!(
            runtime.start_run("a".repeat(64), String::new()),
            Err(TrollmError::Io(_))
        ));
        assert!(matches!(
            runtime.resume(uuid::Uuid::new_v4().to_string()),
            Err(TrollmError::Io(_))
        ));
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn foreground_recovery_signals_frozen_session_while_checkpoint_is_locked() {
        let root = std::env::temp_dir().join(format!("frozen-recovery-{}", uuid::Uuid::new_v4()));
        let runtime = TrollmRuntime::new(root.to_str().unwrap().into(), None).unwrap();
        let id = uuid::Uuid::new_v4().to_string();
        let directory = root.join("fixture");
        fs::create_dir_all(&directory).unwrap();
        let session = Arc::new(ReplaySession {
            directory,
            id: id.clone(),
            started: Instant::now(),
            timeline: None,
            cancel_requested: AtomicBool::new(false),
            state: Mutex::new(SessionState {
                receipt: json!({"state":"running","cancelRequested":false}),
                hardware: None,
                leases: None,
            }),
        });
        *runtime.frozen_replay.lock().unwrap() = Some(session.clone());
        let admission = runtime.resume_lock.lock().unwrap();
        let checkpoint = session.state.lock().unwrap();
        assert_eq!(
            runtime
                .foreground_worker_status(id.clone(), true, None, true)
                .unwrap()
                .state,
            crate::ForegroundWorkerState::Unknown
        );
        assert!(session.cancelled());
        assert_eq!(
            runtime
                .foreground_worker_status(uuid::Uuid::new_v4().to_string(), true, None, true)
                .unwrap()
                .state,
            crate::ForegroundWorkerState::Inactive
        );
        drop(checkpoint);
        drop(admission);
        session.finish(Ok(()));
        let receipt = session.state.lock().unwrap();
        assert_eq!(receipt.receipt["state"], "cancelled");
        assert_eq!(receipt.receipt["cancelRequested"], true);
        drop(receipt);
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn concurrent_active_session_guards_release_after_terminal_publication() {
        let root =
            std::env::temp_dir().join(format!("trollm-frozen-replay-{}", uuid::Uuid::new_v4()));
        let runtime = TrollmRuntime::new(root.to_str().unwrap().into(), None).unwrap();
        let id = uuid::Uuid::new_v4().to_string();
        let pack = VerifiedPack::parse(&sample_pack(Mode::Prose).to_string()).unwrap();
        let mut receipt = start_receipt(&pack, &id, 123, json!({}), true);
        receipt["completed"] = json!(1);
        receipt["cases"] = json!([{"responseText":"private reply"}]);
        let directory = runtime.base.join(STORE).join(&id);
        persist(&directory, &receipt).unwrap();
        let store = runtime.base.join(STORE);
        let store_lease = try_lease(&store.join(WORKER_LEASE)).unwrap().unwrap();
        let session_lease = try_lease(&directory.join(WORKER_LEASE)).unwrap().unwrap();
        let timeline = trace::boottime_ns().map(|started| {
            Arc::new(Timeline::create_frozen(&directory, &id, &pack.sha256, Some(started)).unwrap())
        });
        let session = Arc::new(ReplaySession {
            timeline,
            directory,
            id: id.clone(),
            started: Instant::now(),
            cancel_requested: AtomicBool::new(false),
            state: Mutex::new(SessionState {
                receipt,
                hardware: None,
                leases: Some([store_lease, session_lease]),
            }),
        });
        *runtime.frozen_replay.lock().unwrap() = Some(session.clone());
        let other = TrollmRuntime::new(root.to_str().unwrap().into(), None).unwrap();
        assert!(runtime.open_frozen_perfetto(id.clone()).is_err());
        assert!(other.open_frozen_perfetto(id.clone()).is_err());
        if let Some(timeline) = &session.timeline {
            let sink = timeline.sink();
            let obs = ReplayCaseTrace {
                sink: &sink,
                session: &id,
                index: 0,
                verified_digest: &pack.pack.model_sha256,
            };
            let mut model = MockModel::scripted(["private reply"]);
            let request = pack
                .pack
                .cases
                .into_iter()
                .next()
                .unwrap()
                .request
                .into_native();
            let mut row = json!({});
            generate_case(&mut model, request, true, &mut row, Some(&obs));
            assert_eq!(row["responseText"], "private reply");
            assert_eq!(
                runtime.hardware_timeline_sampling_worker(id.clone()),
                Some(id.clone())
            );
            let observed = trace::boottime_ns().unwrap();
            runtime.record_hardware_timeline_poll(
                id.clone(),
                id.clone(),
                observed,
                vec![HardwareReading {
                    observed_at_ns: observed,
                    read_started_ns: observed,
                    metric: crate::HardwareMetric::ThermalStatus,
                    value: 3.0,
                }],
            );
        }
        let in_progress = session.directory.join(format!(".{RECEIPT}.tmp"));
        fs::write(&in_progress, b"active writer temporary").unwrap();
        std::thread::scope(|scope| {
            for instance in [&runtime, &other] {
                for include_content in [false, true] {
                    let id = &id;
                    scope.spawn(move || {
                        let error = instance
                            .frozen_replay_report(id.clone(), include_content)
                            .unwrap_err();
                        assert!(error.to_string().contains("before exporting"));
                    });
                }
                let id = &id;
                scope.spawn(move || {
                    let error = instance.delete_frozen_replay(id.clone()).unwrap_err();
                    assert!(error.to_string().contains("before deleting"));
                });
                scope.spawn(move || {
                    let error = instance
                        .start_run("a".repeat(64), String::new())
                        .unwrap_err();
                    assert!(error.to_string().contains("Finish the frozen replay"));
                });
                scope.spawn(move || {
                    let error = instance.resume(id.clone()).unwrap_err();
                    assert!(error.to_string().contains("Finish the frozen replay"));
                });
            }
        });
        let status: Value =
            serde_json::from_str(&other.frozen_replay_status(id.clone()).unwrap()).unwrap();
        assert_eq!(status["workerActive"], true);
        assert!(other.cancel_frozen_replay(id.clone()).is_err());
        assert!(!session.cancelled());
        assert!(try_lease(&store.join(WORKER_LEASE)).unwrap().is_none());
        assert!(runtime.has_active_run());
        assert!(session.directory.join(RECEIPT).is_file());
        assert!(in_progress.is_file());
        fs::remove_file(in_progress).unwrap();
        session.finish(Ok(()));
        let status: Value =
            serde_json::from_str(&runtime.frozen_replay_status(id.clone()).unwrap()).unwrap();
        assert_eq!(status["state"], "succeeded");
        assert_eq!(status["workerActive"], false);
        if session.timeline.is_some() {
            assert_eq!(status["perfetto"]["workers"], 1);
            assert_eq!(runtime.hardware_timeline_sampling_worker(id.clone()), None);
            let stream = other.open_frozen_perfetto(id.clone()).unwrap();
            let mut bytes = Vec::new();
            loop {
                let chunk = stream.next_chunk().unwrap();
                if chunk.is_empty() {
                    break;
                }
                bytes.extend(chunk);
            }
            let trace = String::from_utf8_lossy(&bytes);
            assert!(trace.contains("model prompt-1 replay"));
            assert!(trace.contains("thermal status"));
            assert!(trace.contains("Replay ended"));
            for private in ["private reply", "héllo", "case-1"] {
                assert!(!trace.contains(private));
            }
        }
        assert!(!runtime.has_active_run());
        assert!(!other.has_active_run());
        other.cancel_frozen_replay(id.clone()).unwrap();
        let error = runtime
            .start_run("a".repeat(64), String::new())
            .unwrap_err();
        assert!(!error.to_string().contains("Finish the frozen replay"));
        assert!(!runtime
            .frozen_replay_report(id.clone(), false)
            .unwrap()
            .contains("private reply"));
        assert!(runtime
            .frozen_replay_report(id.clone(), true)
            .unwrap()
            .contains("private reply"));
        other.delete_frozen_replay(id.clone()).unwrap();
        assert!(runtime.open_frozen_perfetto(id.clone()).is_err());
        assert!(runtime.frozen_replay_status(id).is_err());
        assert!(runtime.list_frozen_replays().unwrap().is_empty());
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn cold_open_keeps_a_pending_case_uncertain_after_the_owner_exits() {
        let root =
            std::env::temp_dir().join(format!("trollm-frozen-replay-{}", uuid::Uuid::new_v4()));
        let runtime = TrollmRuntime::new(root.to_str().unwrap().into(), None).unwrap();
        let id = uuid::Uuid::new_v4().to_string();
        let pack = VerifiedPack::parse(&sample_pack(Mode::Prose).to_string()).unwrap();
        let mut receipt = start_receipt(&pack, &id, 123, json!({}), false);
        let pending =
            json!({"id":pack.pack.cases[0].id,"requestSha256":pack.pack.cases[0].request_sha256});
        receipt["pendingCase"] = pending.clone();
        let directory = runtime.base.join(STORE).join(&id);
        persist(&directory, &receipt).unwrap();
        let lease = try_lease(&directory.join(WORKER_LEASE)).unwrap().unwrap();
        drop(lease);
        drop(runtime);
        let reopened = TrollmRuntime::new(root.to_str().unwrap().into(), None).unwrap();
        let status: Value =
            serde_json::from_str(&reopened.frozen_replay_status(id.clone()).unwrap()).unwrap();
        assert_eq!(status["state"], "interrupted");
        assert_eq!(status["pendingCase"], pending);
        assert_eq!(status["completed"], 0);
        let report: Value =
            serde_json::from_str(&reopened.frozen_replay_report(id, true).unwrap()).unwrap();
        assert_eq!(report["pendingCase"], pending);
        assert_eq!(report["cases"], json!([]));
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn cold_open_marks_an_unfinished_replay_interrupted_and_redacts_content() {
        let root =
            std::env::temp_dir().join(format!("trollm-frozen-replay-{}", uuid::Uuid::new_v4()));
        let runtime = TrollmRuntime::new(root.to_str().unwrap().into(), None).unwrap();
        let id = uuid::Uuid::new_v4().to_string();
        let pack = VerifiedPack::parse(&sample_pack(Mode::Prose).to_string()).unwrap();
        let mut receipt = start_receipt(&pack, &id, 123, json!({}), true);
        receipt["completed"] = json!(1);
        receipt["cases"] = json!([{"responseText":"private text"}]);
        let directory = runtime.base.join(STORE).join(&id);
        persist(&directory, &receipt).unwrap();
        let temporary = directory.join(format!(".{RECEIPT}.tmp"));
        fs::write(&temporary, b"uncommitted reply").unwrap();
        drop(runtime);
        let runtime = TrollmRuntime::new(root.to_str().unwrap().into(), None).unwrap();
        assert_eq!(
            runtime.list_frozen_replays().unwrap(),
            std::slice::from_ref(&id)
        );
        let report = runtime.frozen_replay_report(id.clone(), false).unwrap();
        assert!(!report.contains("private text"));
        assert!(report.contains("worker_interrupted"));
        let receipt: Value = serde_json::from_str(&report).unwrap();
        assert_eq!(receipt["pendingCase"], Value::Null);
        assert!(!temporary.exists());
        let report = runtime.frozen_replay_report(id.clone(), true).unwrap();
        assert!(report.contains("private text"));
        assert!(!report.contains("uncommitted reply"));
        assert!(!runtime.has_active_run());
        let damaged = uuid::Uuid::new_v4().to_string();
        let damaged_dir = runtime.base.join(STORE).join(&damaged);
        fs::create_dir(&damaged_dir).unwrap();
        fs::write(damaged_dir.join(RECEIPT), b"incomplete").unwrap();
        assert!(runtime.list_frozen_replays().unwrap().contains(&damaged));
        assert!(runtime.frozen_replay_status(damaged.clone()).is_err());
        assert!(runtime.frozen_replay_status(id.clone()).is_ok());
        runtime.delete_frozen_replay(id).unwrap();
        runtime.delete_frozen_replay(damaged).unwrap();
        assert!(runtime.list_frozen_replays().unwrap().is_empty());
        fs::remove_dir_all(root).unwrap();
    }
}
