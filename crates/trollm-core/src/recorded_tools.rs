//! Private, explicitly captured tool evidence and a gateway for fresh authoring runs.

mod comparison;

use anyhow::{ensure, Context, Result};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, BTreeSet};
use std::fs::{self, File};
use std::io::{Read, Write};
use std::path::{Component, Path, PathBuf};
use std::time::Instant;
use trollm_mcp::policy::{policy_key, ToolClass};
use trollm_mcp::preparation::{PreparationContext, PreparedCall};
use trollm_mcp::{
    CallContext, Provenance, ReplayDispatch, ReplayStop, ToolArgumentSchema, ToolCall,
    ToolDescriptor, ToolGateway, ToolResult,
};

use crate::events::{EventLog, MAX_EVENT_LOG_BYTES};
use crate::plan::hex_sha256;
use crate::{artifacts, RunDir};

pub const FORMAT: &str = "trollm.recorded-tools.v1";
pub const COMPARISON_FORMAT: &str = "trollm.exact-replay-comparison.v1";
const DIRECTORY: &str = "tool-recording";
const MAX_FILE_BYTES: u64 = 16 * 1024 * 1024;
const MAX_TOTAL_BYTES: u64 = 128 * 1024 * 1024;
const MAX_FILES: usize = 4096;
const MAX_ARTIFACTS: usize = 64;

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub(crate) struct FilePin {
    bytes: u64,
    sha256: String,
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub(crate) struct Request {
    pub(crate) call: ToolCall,
    pub(crate) descriptor: ToolDescriptor,
    pub(crate) class: ToolClass,
    pub(crate) policy: Option<Value>,
    pub(crate) constraints: Option<Value>,
    pub(crate) result_artifact: Option<String>,
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Response<T = Value> {
    content_for_model: T,
    artifacts: Vec<Artifact>,
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Artifact {
    original_path: PathBuf,
    relative_path: PathBuf,
    data: FilePin,
    meta: Option<FilePin>,
}

pub(crate) struct Capture {
    directory: PathBuf,
    bytes: u64,
    files: usize,
}

impl Capture {
    pub(crate) fn open(run: &RunDir) -> Result<Self> {
        let directory = run.path().join(DIRECTORY);
        let mut builder = fs::DirBuilder::new();
        #[cfg(unix)]
        {
            use std::os::unix::fs::DirBuilderExt;
            builder.mode(0o700);
        }
        match builder.create(&directory) {
            Ok(()) => {}
            Err(error) if error.kind() == std::io::ErrorKind::AlreadyExists => {}
            Err(error) => return Err(error.into()),
        }
        ensure!(
            fs::symlink_metadata(&directory)?.is_dir(),
            "unsafe tool recording directory"
        );
        let mut capture = Self {
            directory,
            bytes: 0,
            files: 0,
        };
        for entry in fs::read_dir(&capture.directory)? {
            let metadata = fs::symlink_metadata(entry?.path())?;
            ensure!(
                metadata.is_file(),
                "unexpected entry in tool recording directory"
            );
            capture.files += 1;
            capture.bytes = capture.bytes.saturating_add(metadata.len());
            ensure!(
                capture.files <= MAX_FILES && capture.bytes <= MAX_TOTAL_BYTES,
                "tool recording capacity exceeded"
            );
        }
        Ok(capture)
    }

    fn check_capacity(&self, size: u64) -> Result<()> {
        ensure!(
            self.files < MAX_FILES
                && size <= MAX_FILE_BYTES
                && self.bytes.saturating_add(size) <= MAX_TOTAL_BYTES,
            "tool recording capacity exceeded"
        );
        Ok(())
    }

    fn retain(&mut self, filename: &str, bytes: &[u8]) -> Result<FilePin> {
        self.check_capacity(bytes.len() as u64)?;
        let path = self.directory.join(filename);
        ensure!(!path.exists(), "tool recording entry already exists");
        let written = artifacts::write_private_atomic(&self.directory, filename, bytes)?;
        self.bytes += written.bytes;
        self.files += 1;
        Ok(FilePin {
            bytes: written.bytes,
            sha256: written.sha256,
        })
    }

    fn retain_json(&mut self, filename: &str, value: &impl Serialize) -> Result<FilePin> {
        struct JsonBuffer(Vec<u8>);
        impl Write for JsonBuffer {
            fn write(&mut self, bytes: &[u8]) -> std::io::Result<usize> {
                if self.0.len().saturating_add(bytes.len()) > MAX_FILE_BYTES as usize {
                    return Err(std::io::Error::other(
                        "tool recording JSON exceeds byte limit",
                    ));
                }
                self.0.extend_from_slice(bytes);
                Ok(bytes.len())
            }
            fn flush(&mut self) -> std::io::Result<()> {
                Ok(())
            }
        }
        let mut buffer = JsonBuffer(Vec::new());
        serde_json::to_writer(&mut buffer, value)?;
        self.retain(filename, &buffer.0)
    }

    pub(crate) fn request(&mut self, seq: u64, request: &Request) -> Result<FilePin> {
        self.retain_json(&format!("{seq}.request.json"), request)
    }

    pub(crate) fn response(
        &mut self,
        seq: u64,
        artifact_root: &Path,
        result: &ToolResult,
    ) -> Result<FilePin> {
        ensure!(
            result.artifacts.len() <= MAX_ARTIFACTS,
            "too many tool result artifacts to record"
        );
        let mut retained = Vec::new();
        let mut paths = BTreeSet::new();
        for path in &result.artifacts {
            let relative = path
                .strip_prefix(artifact_root)
                .context("tool result artifact is outside the run")?;
            ensure!(safe_relative(relative), "unsafe tool result artifact path");
            if !paths.insert(relative) {
                continue;
            }
            let stem = format!("{seq}.artifact-{}", retained.len());
            let original = regular_beneath(artifact_root, relative)?;
            let data = self.retain(&stem, &read_bounded(&original, MAX_FILE_BYTES)?)?;
            let meta_relative = meta_path(relative);
            let meta = match fs::symlink_metadata(artifact_root.join(&meta_relative)) {
                Ok(_) => Some(self.retain(
                    &format!("{stem}.meta"),
                    &read_bounded(
                        &regular_beneath(artifact_root, &meta_relative)?,
                        MAX_FILE_BYTES,
                    )?,
                )?),
                Err(error) if error.kind() == std::io::ErrorKind::NotFound => None,
                Err(error) => return Err(error.into()),
            };
            retained.push(Artifact {
                original_path: path.clone(),
                relative_path: relative.to_owned(),
                data,
                meta,
            });
        }
        self.retain_json(
            &format!("{seq}.result.json"),
            &Response {
                content_for_model: &result.content_for_model,
                artifacts: retained,
            },
        )
    }
}

fn safe_relative(path: &Path) -> bool {
    path.to_str().is_some_and(|name| {
        !name.is_empty() && !name.contains(['\\', ':']) && !name.chars().any(char::is_control)
    }) && path.components().count() <= 12
        && path
            .components()
            .all(|component| matches!(component, Component::Normal(_)))
}

fn regular_beneath(root: &Path, relative: &Path) -> Result<PathBuf> {
    ensure!(safe_relative(relative), "unsafe recording path");
    ensure!(
        fs::symlink_metadata(root)?.is_dir(),
        "recording directory cannot be a symlink"
    );
    let mut path = root.to_owned();
    let mut components = relative.components().peekable();
    while let Some(component) = components.next() {
        path.push(component);
        let metadata = fs::symlink_metadata(&path)?;
        ensure!(
            if components.peek().is_some() {
                metadata.is_dir()
            } else {
                metadata.is_file()
            },
            "recording path must use real directories and a regular file"
        );
    }
    Ok(path)
}

fn meta_path(path: &Path) -> PathBuf {
    let mut filename = path.as_os_str().to_os_string();
    filename.push(".meta.json");
    filename.into()
}

fn read_bounded(path: &Path, limit: u64) -> Result<Vec<u8>> {
    ensure!(
        fs::symlink_metadata(path)?.is_file(),
        "expected a regular evidence file"
    );
    let file = File::open(path)?;
    ensure!(
        file.metadata()?.len() <= limit,
        "evidence file exceeds byte limit"
    );
    let mut bytes = Vec::new();
    file.take(limit + 1).read_to_end(&mut bytes)?;
    ensure!(
        bytes.len() as u64 <= limit,
        "evidence file exceeds byte limit"
    );
    Ok(bytes)
}

fn read_pinned(root: &Path, name: &str, pin: &FilePin) -> Result<Vec<u8>> {
    ensure!(
        pin.bytes <= MAX_FILE_BYTES,
        "tool recording file exceeds byte limit"
    );
    let path = regular_beneath(root, Path::new(name))?;
    let bytes = read_bounded(&path, pin.bytes)?;
    ensure!(
        bytes.len() as u64 == pin.bytes && hex_sha256(&bytes) == pin.sha256,
        "tool recording file failed its integrity check"
    );
    Ok(bytes)
}

pub(crate) fn arguments_sha256(args: &Value) -> String {
    hex_sha256(canonical_arguments(args).as_bytes())
}

fn canonical_arguments(args: &Value) -> String {
    fn sorted(value: &Value) -> Value {
        match value {
            Value::Object(values) => {
                let fields: BTreeMap<_, _> = values
                    .iter()
                    .map(|(key, value)| (key, sorted(value)))
                    .collect();
                Value::Object(
                    fields
                        .into_iter()
                        .map(|(key, value)| (key.clone(), value))
                        .collect(),
                )
            }
            Value::Array(values) => Value::Array(values.iter().map(sorted).collect()),
            _ => value.clone(),
        }
    }
    sorted(args).to_string()
}

fn context_key(record: &Value) -> Result<String> {
    let context: CallContext = serde_json::from_value(record["callContext"].clone())
        .context("missing or invalid tool call correlation")?;
    ensure!(
        !context.epoch.is_empty() && context.attempt > 0 && context.call > 0,
        "invalid tool call correlation"
    );
    Ok(serde_json::to_string(&context)?)
}

fn sequence(record: &Value) -> u64 {
    record["seq"].as_u64().expect("validated event sequence")
}

fn same_tool(event: &Value, call: &ToolCall) -> bool {
    event["server"] == call.server && event["tool"] == call.tool
}

fn event_tool(event: &Value) -> Result<String> {
    let server = event["server"]
        .as_str()
        .context("missing recorded server identity")?;
    let tool = event["tool"]
        .as_str()
        .context("missing recorded tool identity")?;
    Ok(policy_key(server, tool))
}

struct PreviousCall {
    seq: u64,
    request: Request,
    arguments: String,
    schema: ToolArgumentSchema,
    constraints: Option<ToolArgumentSchema>,
    result: Option<PreviousResult>,
    unavailable: &'static str,
    consumed: bool,
}

struct PreviousResult {
    seq: u64,
    provenance: Provenance,
    pin: FilePin,
}

/// Evidence from an operator-pinned closed run. Only the actual effective
/// arguments and captured gateway output qualify for replay.
pub struct Recording {
    run_id: String,
    entry_sha256: String,
    journal_sha256: String,
    directory: PathBuf,
    calls: Vec<PreviousCall>,
    unsupported: BTreeMap<String, &'static str>,
    uncertain_mutation: bool,
    export_entries: Vec<RecordingExportEntry>,
    omitted_calls: Vec<RecordingCallInfo>,
}

impl Recording {
    /// Identity from the verified journal, independent of its directory name.
    pub fn run_id(&self) -> &str {
        &self.run_id
    }

    pub fn entry_sha256(&self) -> &str {
        &self.entry_sha256
    }

    pub fn journal_pin(&self) -> &str {
        &self.journal_sha256
    }

    pub fn has_missing_results(&self) -> bool {
        !self.omitted_calls.is_empty() || self.calls.iter().any(|call| call.result.is_none())
    }

    pub fn uncertain_mutation(&self) -> bool {
        self.uncertain_mutation
    }

    /// A cheap eligibility check for owner UI. Preparing an export still
    /// verifies the complete contents and every referenced sidecar.
    pub fn is_closed(run: &Path, run_id: &str) -> Result<bool> {
        let path = regular_beneath(run, Path::new("events.jsonl"))?;
        let mut recording = None;
        let mut terminal = false;
        EventLog::visit(&path, Some(run_id), |event, _| {
            recording
                .get_or_insert(event["type"] == "run_started" && event["toolRecording"] == FORMAT);
            terminal = event["type"] == "run_ended";
        })?;
        Ok(recording == Some(true) && terminal)
    }

    pub fn journal_sha256(run: &Path) -> Result<String> {
        Ok(hex_sha256(&read_bounded(
            &regular_beneath(run, Path::new("events.jsonl"))?,
            MAX_EVENT_LOG_BYTES,
        )?))
    }

    pub fn load(run: &Path, journal_sha256: &str) -> Result<Self> {
        let path = regular_beneath(run, Path::new("events.jsonl"))?;
        let bytes = read_bounded(&path, MAX_EVENT_LOG_BYTES)?;
        ensure!(
            hex_sha256(&bytes) == journal_sha256,
            "source journal failed its SHA-256 pin"
        );
        ensure!(
            bytes.ends_with(b"\n"),
            "source journal lacks its final delimiter"
        );
        let events = EventLog::read_verified_bytes(&bytes, &path)?;
        let first = events.first().context("source journal is empty")?;
        ensure!(first["type"] == "run_started" && first["toolRecording"] == FORMAT,
            "source run lacks a native tool recording with complete effective arguments and per-call gateway results");
        ensure!(
            events
                .last()
                .is_some_and(|event| event["type"] == "run_ended"),
            "source run must be terminal before replay"
        );
        ensure!(
            !events[1..events.len() - 1].iter().any(|event| {
                matches!(event["type"].as_str(), Some("run_started" | "run_ended"))
            }),
            "ambiguous source run boundaries"
        );
        let directory = run.canonicalize()?.join(DIRECTORY);
        let run_id = first["runId"]
            .as_str()
            .expect("validated run ID")
            .to_owned();
        let mut calls = Vec::<PreviousCall>::new();
        let mut positions = BTreeMap::new();
        let mut intents = BTreeMap::new();
        let mut prepared = BTreeMap::new();
        let mut unsupported = BTreeMap::new();
        let mut omitted_calls = BTreeMap::new();
        let mut budget = EvidenceBudget::default();
        for event in &events {
            let seq = sequence(event);
            match event["type"].as_str() {
                Some("tool_call_prepared") => {
                    let tool = event_tool(&event["resolvedCall"])?;
                    unsupported.insert(tool.clone(), "source tool requires selected preparation");
                    omitted_calls.insert(
                        context_key(event)?,
                        RecordingCallInfo::omitted(
                            seq,
                            tool,
                            "Selected preparation has journal evidence only.",
                        ),
                    );
                    let raw: trollm_mcp::preparation::RawContext =
                        serde_json::from_value(event["nativeContext"].clone())?;
                    ensure!(
                        hex_sha256(raw.json.as_bytes()) == raw.sha256,
                        "selected preparation context fingerprint mismatch"
                    );
                    ensure!(
                        prepared
                            .insert(context_key(event)?, (event, raw.sha256, None))
                            .is_none(),
                        "duplicate selected preparation"
                    );
                }
                Some("tool_call_outcome_acknowledged") => {
                    let (start, digest, result) = prepared
                        .remove(&context_key(event)?)
                        .context("acknowledgement lacks its selected preparation")?;
                    let (intent_seq, result_seq) =
                        result.context("acknowledgement lacks a retained selected result")?;
                    ensure!(
                        event["contextSha256"] == digest
                            && event["node"] == start["node"]
                            && event["taskRef"] == start["taskRef"]
                            && event["intentSeq"].as_u64() == Some(intent_seq)
                            && event["resultSeq"].as_u64() == Some(result_seq),
                        "selected acknowledgement does not match its retained result"
                    );
                }
                Some("tool_call_recorded_request") => {
                    ensure!(calls.len() < MAX_FILES, "too many recorded tool calls");
                    let key = context_key(event)?;
                    ensure!(
                        !positions.contains_key(&key),
                        "duplicate recorded tool request correlation"
                    );
                    let Some(pin) = evidence_pin(&event["recording"])? else {
                        let tool = event_tool(event)?;
                        unsupported.insert(
                            tool.clone(),
                            "source tool has an incomplete request capture",
                        );
                        omitted_calls.insert(
                            key,
                            RecordingCallInfo::omitted(seq, tool, "Request capture was omitted."),
                        );
                        continue;
                    };
                    let request: Request = parse_private(&budget.read(
                        &directory,
                        format!("{seq}.request.json"),
                        &pin,
                    )?)?;
                    ensure!(
                        request.call.args.is_object()
                            && same_tool(event, &request.call)
                            && request.descriptor.server == request.call.server
                            && request.descriptor.name == request.call.tool
                            && event["argsSha256"] == arguments_sha256(&request.call.args),
                        "recorded request does not match its journal row"
                    );
                    let schema = ToolArgumentSchema::compile(&request.descriptor.input_schema)?;
                    let constraints = request
                        .constraints
                        .as_ref()
                        .map(ToolArgumentSchema::compile)
                        .transpose()?;
                    validate_arguments(
                        &request,
                        &schema,
                        constraints.as_ref(),
                        &request.call.args,
                    )?;
                    positions.insert(key, calls.len());
                    calls.push(PreviousCall {
                        seq,
                        arguments: canonical_arguments(&request.call.args),
                        request,
                        schema,
                        constraints,
                        result: None,
                        unavailable: "source call has no retained result",
                        consumed: false,
                    });
                }
                Some("tool_call_intent") => {
                    ensure!(
                        intents.insert(seq, event).is_none(),
                        "duplicate retained tool intent"
                    );
                }
                Some("error") if event["phase"] == "tool_call" => {
                    if let Some(&index) = positions.get(&context_key(event)?) {
                        calls[index].unavailable =
                            "source call failed before a result was retained";
                    }
                }
                Some("tool_call_result") if event["source"] != "runtime_control" => {
                    let key = context_key(event)?;
                    let intent = if let Some(intent_seq) = event["intentSeq"].as_u64() {
                        let intent = intents.remove(&intent_seq).context(
                            "tool result references an unknown or already answered intent",
                        )?;
                        ensure!(
                            context_key(intent)? == key
                                && event_tool(intent)? == event_tool(event)?,
                            "tool result does not match its retained intent"
                        );
                        Some(intent)
                    } else {
                        None
                    };
                    if let Some((start, _, recorded_result)) = prepared.get_mut(&key) {
                        let intent = intent.context("selected result lacks a retained intent")?;
                        let call: ToolCall = serde_json::from_value(start["resolvedCall"].clone())?;
                        ensure!(
                            recorded_result.is_none()
                                && same_tool(intent, &call)
                                && intent["args"] == call.args
                                && event["node"] == start["node"]
                                && event["taskRef"] == start["taskRef"]
                                && event["argsHash"]
                                    == trollm_mcp::CacheStore::hash_args(&call.args, None, None),
                            "selected result differs from its prepared call"
                        );
                        *recorded_result = Some((sequence(intent), seq));
                        continue;
                    }
                    let Some(&index) = positions.get(&key) else {
                        let tool = event_tool(event)?;
                        unsupported.insert(
                            tool.clone(),
                            "source result has no matching request capture",
                        );
                        omitted_calls.entry(key).or_insert_with(|| {
                            RecordingCallInfo::omitted(
                                seq,
                                tool,
                                "Result has no matching retained request.",
                            )
                        });
                        continue;
                    };
                    let call = &mut calls[index];
                    ensure!(
                        call.result.is_none()
                            && call.unavailable == "source call has no retained result"
                            && same_tool(event, &call.request.call)
                            && event["recordedRequestSeq"].as_u64() == Some(call.seq)
                            && event["argsHash"]
                                == trollm_mcp::CacheStore::hash_args(
                                    &call.request.call.args,
                                    None,
                                    None
                                )
                            && event["resultArtifact"]
                                == serde_json::to_value(&call.request.result_artifact)?
                            && intent.is_none_or(
                                |intent| canonical_arguments(&intent["args"]) == call.arguments
                            )
                            && (call.request.class != ToolClass::Mutation || intent.is_some()),
                        "recorded result does not match its original request or intent"
                    );
                    let Some(pin) = evidence_pin(&event["recording"])? else {
                        call.unavailable = "source call result is missing its capture";
                        continue;
                    };
                    let provenance: Provenance =
                        serde_json::from_value(event["provenance"].clone())?;
                    ensure!(
                        provenance != Provenance::Recorded,
                        "cannot use simulated provenance as an original result"
                    );
                    let response: Response = parse_private(&budget.read(
                        &directory,
                        format!("{seq}.result.json"),
                        &pin,
                    )?)?;
                    ensure!(
                        response.artifacts.len() <= MAX_ARTIFACTS
                            && crate::json_size::compact_json_bytes(&response.content_for_model)?
                                as u64
                                == event["gatewayResultCompactJsonUtf8Bytes"]
                                    .as_u64()
                                    .context("missing native result size")?,
                        "recorded response does not match its journal row"
                    );
                    let journal_paths: BTreeSet<PathBuf> =
                        serde_json::from_value(event["artifacts"].clone())?;
                    let captured_paths = response
                        .artifacts
                        .iter()
                        .map(|value| value.original_path.clone())
                        .collect();
                    ensure!(
                        journal_paths == captured_paths,
                        "recorded response artifact paths differ from the journal"
                    );
                    for (index, artifact) in response.artifacts.iter().enumerate() {
                        ensure!(
                            safe_relative(&artifact.relative_path)
                                && artifact.original_path.ends_with(
                                    Path::new("artifacts").join(&artifact.relative_path)
                                ),
                            "recorded result has an unsafe artifact location"
                        );
                        let stem = format!("{seq}.artifact-{index}");
                        if let Some(pin) = &artifact.meta {
                            budget.read(&directory, format!("{stem}.meta"), pin)?;
                        }
                        budget.read(&directory, stem, &artifact.data)?;
                    }
                    call.result = Some(PreviousResult {
                        seq,
                        provenance,
                        pin,
                    });
                }
                _ => {}
            }
        }
        let uncertain_mutation = !prepared.is_empty()
            || events
                .last()
                .is_some_and(|event| event["selectedOutcomeUnresolved"] == true)
            || !intents.is_empty()
            || calls
                .iter()
                .any(|call| call.request.class == ToolClass::Mutation && call.result.is_none());
        for intent in intents.into_values() {
            let tool = event_tool(intent)?;
            unsupported.insert(tool.clone(), "source tool has an unresolved intent");
            let key =
                context_key(intent).unwrap_or_else(|_| format!("intent:{}", sequence(intent)));
            if !positions.contains_key(&key) {
                omitted_calls.entry(key).or_insert_with(|| {
                    RecordingCallInfo::omitted(
                        sequence(intent),
                        tool,
                        "Unresolved write intent has journal evidence only.",
                    )
                });
            }
        }
        let omitted_calls = omitted_calls.into_values().collect::<Vec<_>>();

        let mut export_entries = Vec::with_capacity(budget.entries.len() + 1);
        export_entries.push(RecordingExportEntry {
            name: "events.jsonl".into(),
            byte_count: bytes.len() as u64,
            sha256: journal_sha256.to_owned(),
        });
        export_entries.extend(budget.entries);
        Ok(Self {
            run_id,
            entry_sha256: first["sha256"]
                .as_str()
                .context("missing source entry digest")?
                .to_owned(),
            journal_sha256: journal_sha256.to_owned(),
            directory,
            calls,
            unsupported,
            uncertain_mutation,
            export_entries,
            omitted_calls,
        })
    }

    /// Drop parsed tool data before streaming the allowlisted package.
    pub fn into_export(self) -> RecordingExport {
        let mut calls = self.omitted_calls;
        calls.extend(self.calls.into_iter().map(|call| RecordingCallInfo {
            sequence: call.seq,
            tool: policy_key(&call.request.call.server, &call.request.call.tool),
            request_available: true,
            result_sequence: call.result.as_ref().map(|result| result.seq),
            omitted_reason: call.result.is_none().then(|| call.unavailable.to_owned()),
        }));
        calls.sort_by_key(|call| call.sequence);
        let omitted_rows = calls.len().saturating_sub(MAX_FILES);
        calls.truncate(MAX_FILES);
        RecordingExport {
            root: self.directory.parent().expect("recording root").to_owned(),
            run_id: self.run_id,
            entries: self.export_entries,
            calls,
            omitted_rows,
        }
    }

    /// Check before creating even an empty output directory inside the source.
    pub fn check_output(&self, output: &Path) -> Result<()> {
        let absolute = std::path::absolute(output)?;
        let mut ancestor = absolute.as_path();
        loop {
            match fs::symlink_metadata(ancestor) {
                Ok(_) => break,
                Err(e) if e.kind() == std::io::ErrorKind::NotFound => {
                    ancestor = ancestor.parent().context("missing output parent")?;
                }
                Err(e) => return Err(e.into()),
            }
        }
        let missing = absolute.strip_prefix(ancestor)?;
        ensure!(
            missing
                .components()
                .all(|c| matches!(c, Component::Normal(_))),
            "ambiguous missing output path"
        );
        let resolved = ancestor.canonicalize()?.join(missing);
        let source = self.directory.parent().context("missing source root")?;
        ensure!(
            !resolved.starts_with(source),
            "replay output must be outside the source run"
        );
        Ok(())
    }

    pub fn summary(&self) -> Value {
        serde_json::json!({
            "sourceRunId": self.run_id,
            "sourceJournalSha256": self.journal_sha256,
            "capturedCalls": self.calls.len(),
            "completeResults": self.calls.iter().filter(|call| call.result.is_some()).count(),
            "unsupportedTools": self.unsupported,
            "uncertainMutation": self.uncertain_mutation,
            "calls": self.calls.iter().map(|call| serde_json::json!({
                "server": call.request.call.server,
                "tool": call.request.call.tool,
                "requestSeq": call.seq,
                "resultSeq": call.result.as_ref().map(|result| result.seq),
                "argsSha256": hex_sha256(call.arguments.as_bytes()),
                "mutation": call.request.class == ToolClass::Mutation,
                "provenance": call.result.as_ref().map(|result| result.provenance),
                "unavailable": call.result.is_none().then_some(call.unavailable),
            })).collect::<Vec<_>>(),
        })
    }
}

fn evidence_pin(value: &Value) -> Result<Option<FilePin>> {
    serde_json::from_value(value.clone()).context("invalid tool evidence pin")
}

fn parse_private<T: serde::de::DeserializeOwned>(bytes: &[u8]) -> Result<T> {
    serde_json::from_slice(bytes)
        .map_err(|_| anyhow::anyhow!("invalid private tool recording JSON"))
}

#[derive(Default)]
struct EvidenceBudget {
    bytes: u64,
    entries: Vec<RecordingExportEntry>,
}

impl EvidenceBudget {
    fn read(&mut self, root: &Path, name: String, pin: &FilePin) -> Result<Vec<u8>> {
        self.bytes = self.bytes.saturating_add(pin.bytes);
        ensure!(
            self.bytes <= MAX_TOTAL_BYTES && self.entries.len() < MAX_FILES,
            "tool recording exceeds total evidence capacity"
        );
        let bytes = read_pinned(root, &name, pin)?;
        self.entries.push(RecordingExportEntry {
            name: format!("{DIRECTORY}/{name}"),
            byte_count: pin.bytes,
            sha256: pin.sha256.clone(),
        });
        Ok(bytes)
    }
}

/// Only the verified native journal and the sidecars it authorizes.
pub struct RecordingExport {
    root: PathBuf,
    run_id: String,
    entries: Vec<RecordingExportEntry>,
    calls: Vec<RecordingCallInfo>,
    omitted_rows: usize,
}

#[derive(Clone)]
pub struct RecordingCallInfo {
    pub sequence: u64,
    pub tool: String,
    pub request_available: bool,
    pub result_sequence: Option<u64>,
    pub omitted_reason: Option<String>,
}

impl RecordingCallInfo {
    fn omitted(sequence: u64, tool: String, reason: &str) -> Self {
        Self {
            sequence,
            tool,
            request_available: false,
            result_sequence: None,
            omitted_reason: Some(reason.into()),
        }
    }
}

pub struct RecordingPreviewText {
    pub text: Option<String>,
    pub byte_count: u64,
    pub truncated: bool,
    pub binary: bool,
}

pub struct RecordingArtifactInfo {
    pub name: String,
    pub byte_count: u64,
}

pub struct RecordingCallPreview {
    pub arguments: Option<RecordingPreviewText>,
    pub result: Option<RecordingPreviewText>,
    pub artifacts: Vec<RecordingArtifactInfo>,
}

const PREVIEW_BYTES: usize = 8 * 1024;

fn preview_text(bytes: &[u8]) -> RecordingPreviewText {
    let byte_count = bytes.len() as u64;
    let Ok(text) = std::str::from_utf8(bytes) else {
        return RecordingPreviewText {
            text: None,
            byte_count,
            truncated: false,
            binary: true,
        };
    };
    if text
        .chars()
        .any(|ch| ch.is_control() && !matches!(ch, '\n' | '\r' | '\t'))
    {
        return RecordingPreviewText {
            text: None,
            byte_count,
            truncated: false,
            binary: true,
        };
    }
    let mut end = text.len().min(PREVIEW_BYTES);
    while !text.is_char_boundary(end) {
        end -= 1;
    }
    RecordingPreviewText {
        text: Some(text[..end].to_owned()),
        byte_count,
        truncated: end < text.len(),
        binary: false,
    }
}

#[derive(Clone)]
pub struct RecordingExportEntry {
    pub name: String,
    pub byte_count: u64,
    pub sha256: String,
}

impl RecordingExport {
    pub fn run_id(&self) -> &str {
        &self.run_id
    }

    pub fn entries(&self) -> &[RecordingExportEntry] {
        &self.entries
    }

    /// Metadata only. No original arguments, response or artifact bytes remain
    /// held by the export object between explicit reveal operations.
    pub fn calls(&self) -> &[RecordingCallInfo] {
        &self.calls
    }

    pub fn omitted_rows(&self) -> usize {
        self.omitted_rows
    }

    fn call(&self, sequence: u64) -> Result<&RecordingCallInfo> {
        self.calls
            .iter()
            .find(|call| call.sequence == sequence)
            .context("invalid recording call")
    }

    fn verified_bytes(&self, name: &str) -> Result<Vec<u8>> {
        let index = self
            .entries
            .iter()
            .position(|entry| entry.name == name)
            .context("recording entry is not authorized")?;
        ensure!(
            self.entries[index].byte_count <= MAX_FILE_BYTES,
            "recording preview entry exceeds capacity"
        );
        let mut bytes = Vec::new();
        self.stream_entry(index, |chunk| {
            bytes.extend_from_slice(chunk);
            Ok(())
        })?;
        Ok(bytes)
    }

    fn verified_response(&self, sequence: u64) -> Result<Response> {
        parse_private(&self.verified_bytes(&format!("{DIRECTORY}/{sequence}.result.json"))?)
    }

    /// Explicit reveal verifies the reviewed journal and requested sidecars
    /// before returning a bounded UTF-8 prefix. Missing capture stays omitted.
    pub fn preview_call(&self, sequence: u64) -> Result<RecordingCallPreview> {
        self.stream_entry(0, |_| Ok(()))?;
        let call = self.call(sequence)?;
        let arguments = if call.request_available {
            let request: Request = parse_private(
                &self.verified_bytes(&format!("{DIRECTORY}/{sequence}.request.json"))?,
            )?;
            Some(preview_text(&serde_json::to_vec(&request.call.args)?))
        } else {
            None
        };
        let (result, artifacts) = if let Some(result_sequence) = call.result_sequence {
            let response = self.verified_response(result_sequence)?;
            (
                Some(preview_text(&serde_json::to_vec(
                    &response.content_for_model,
                )?)),
                response
                    .artifacts
                    .into_iter()
                    .map(|artifact| RecordingArtifactInfo {
                        name: artifact.relative_path.to_string_lossy().into_owned(),
                        byte_count: artifact.data.bytes,
                    })
                    .collect(),
            )
        } else {
            (None, Vec::new())
        };
        Ok(RecordingCallPreview {
            arguments,
            result,
            artifacts,
        })
    }

    /// Artifact paths are resolved from a pinned response, never from UI input.
    /// A binary payload is identified but its raw bytes are never previewed.
    pub fn preview_artifact(&self, sequence: u64, index: usize) -> Result<RecordingPreviewText> {
        self.stream_entry(0, |_| Ok(()))?;
        let call = self.call(sequence)?;
        let result = call
            .result_sequence
            .context("recording result was omitted")?;
        let response = self.verified_response(result)?;
        ensure!(
            index < response.artifacts.len(),
            "invalid recording artifact"
        );
        let bytes = self.verified_bytes(&format!("{DIRECTORY}/{result}.artifact-{index}"))?;
        Ok(preview_text(&bytes))
    }

    /// Recheck every reviewed entry before allowing a private staging file to
    /// be published. A failed verification leaves the destination untouched.
    pub fn verify_entries(&self) -> Result<()> {
        for index in 0..self.entries.len() {
            self.stream_entry(index, |_| Ok(()))?;
        }
        Ok(())
    }

    /// A ZIP writer must stage the result until every streamed pin passes.
    /// Streamed paths are generated by the loader, independent of UI input.
    pub fn stream_entry(
        &self,
        index: usize,
        mut write: impl FnMut(&[u8]) -> Result<()>,
    ) -> Result<()> {
        let entry = self.entries.get(index).context("invalid recording entry")?;
        let path = regular_beneath(&self.root, Path::new(&entry.name))?;
        let mut file = File::open(path)?;
        ensure!(
            file.metadata()?.len() == entry.byte_count,
            "recording entry changed after review"
        );
        let mut remaining = entry.byte_count;
        let mut hash = Sha256::new();
        let mut buffer = [0u8; 64 * 1024];
        while remaining > 0 {
            let size = remaining.min(buffer.len() as u64) as usize;
            let chunk = &mut buffer[..size];
            file.read_exact(chunk)?;
            hash.update(&*chunk);
            write(chunk)?;
            remaining -= size as u64;
        }
        ensure!(
            file.read(&mut buffer[..1])? == 0 && format!("{:x}", hash.finalize()) == entry.sha256,
            "recording entry failed its reviewed integrity check"
        );
        Ok(())
    }
}

fn validate_arguments(
    request: &Request,
    schema: &ToolArgumentSchema,
    constraints: Option<&ToolArgumentSchema>,
    arguments: &Value,
) -> Result<()> {
    let server = &request.call.server;
    let tool = &request.call.tool;
    if let Some(constraints) = constraints {
        constraints.validate_for_tool(server, tool, arguments)?;
    }
    // Use the same caller-facing pagination adjustment as normal tool dispatch.
    if let Some(policy) = &request.policy {
        let policy: trollm_mcp::ToolPolicy = serde_json::from_value(policy.clone())?;
        if policy.class != ToolClass::Mutation
            && policy.serve_from.is_none()
            && policy.cache.is_some()
        {
            if let Some(paginate) = policy.paginate {
                let mut adjusted = arguments.clone();
                let fields = adjusted
                    .as_object_mut()
                    .context("paginated arguments must be an object")?;
                if let Some(page) = fields.remove(&paginate.param) {
                    ensure!(
                        page.as_u64().is_some_and(|n| n > 0),
                        "invalid pagination page selector"
                    );
                }
                return schema.validate_for_tool(server, tool, &adjusted);
            }
        }
    }
    schema.validate_for_tool(server, tool, arguments)
}

/// Every absent or changed call stops by default. Explicit mutation permission
/// takes precedence over generic changed-argument reuse for that tool.
#[derive(Default)]
pub struct ReplayOptions {
    pub reuse_previous: bool,
    pub previous_by_tool: BTreeMap<String, u64>,
    pub live_tools: BTreeSet<String>,
    pub live_mutations: BTreeSet<String>,
}

struct Decision {
    key: String,
    arguments: String,
    previous: Option<usize>,
    dispatch: ReplayDispatch,
}

/// Offline playback with an optional ordinary gateway for explicitly admitted
/// fallback. Recorded calls never invoke that gateway's preparation or dispatch.
pub struct RecordedGateway<G> {
    recording: Recording,
    current: G,
    policies: BTreeMap<String, Value>,
    run: RunDir,
    options: ReplayOptions,
    exact_constraints: BTreeMap<String, Value>,
    decision: Option<Decision>,
    used_recorded_result: bool,
    simulated_write: bool,
}

impl RecordedGateway<trollm_mcp::McpGateway> {
    /// Construct a validation-only gateway. No server, token provider, cached
    /// catalogue, preparation lease or live dispatch permission is installed.
    /// Setup constraints can include remote tools, so enforce them directly
    /// against recorded calls without constructing their network clients.
    pub fn exact(
        recording: Recording,
        policies: BTreeMap<String, Value>,
        constraints: BTreeMap<String, Value>,
        run: RunDir,
    ) -> Result<Self> {
        let checks = trollm_mcp::McpGateway::new(
            Vec::new(),
            trollm_mcp::PolicySet::from_yaml_value(&serde_yaml::to_value(&policies)?)?,
            run.path().join("cache"),
            run.artifacts_dir(),
            None,
        )?;
        let mut gateway = Self::new(recording, checks, policies, run, ReplayOptions::default())?;
        for schema in constraints.values() {
            ToolArgumentSchema::compile(schema)?;
        }
        gateway.exact_constraints = constraints;
        Ok(gateway)
    }
}

impl<G: ToolGateway> RecordedGateway<G> {
    pub fn new(
        recording: Recording,
        current: G,
        policies: BTreeMap<String, Value>,
        run: RunDir,
        options: ReplayOptions,
    ) -> Result<Self> {
        recording.check_output(run.path())?;
        for (key, seq) in &options.previous_by_tool {
            ensure!(
                !options.live_mutations.contains(key),
                "choose previous-result reuse or explicit live mutation for a tool"
            );
            ensure!(
                recording.calls.iter().any(|entry| {
                    policy_key(&entry.request.call.server, &entry.request.call.tool) == *key
                        && entry
                            .result
                            .as_ref()
                            .is_some_and(|result| result.seq == *seq)
                }),
                "selected previous result sequence does not identify this tool"
            );
        }
        Ok(Self {
            recording,
            current,
            policies,
            run,
            options,
            exact_constraints: BTreeMap::new(),
            decision: None,
            used_recorded_result: false,
            simulated_write: false,
        })
    }

    fn source_calls<'a>(
        &'a self,
        call: &'a ToolCall,
    ) -> impl Iterator<Item = (usize, &'a PreviousCall)> + 'a {
        self.recording
            .calls
            .iter()
            .enumerate()
            .filter(|(_, entry)| {
                entry.request.call.server == call.server && entry.request.call.tool == call.tool
            })
    }

    fn check_source_capability(&self, call: &ToolCall) -> Result<()> {
        let key = policy_key(&call.server, &call.tool);
        if self.current.requires_preparation(&call.server, &call.tool) {
            return Err(stop(call, "current tool requires selected preparation"));
        }
        if let Some(reason) = self.recording.unsupported.get(&key) {
            return Err(stop(call, reason));
        }
        Ok(())
    }

    fn decide(&self, call: &ToolCall) -> Result<Decision> {
        self.check_source_capability(call)?;
        let key = policy_key(&call.server, &call.tool);
        let arguments = canonical_arguments(&call.args);
        let actual_args_sha256 = hex_sha256(arguments.as_bytes());
        let source: Vec<_> = self.source_calls(call).collect();
        let exact = source
            .iter()
            .copied()
            .find(|(_, old)| old.arguments == arguments && !old.consumed);
        let (match_entry, changed_arguments) = if let Some(exact) = exact {
            (Some(exact), false)
        } else if source.iter().any(|(_, old)| old.arguments == arguments) {
            // Approving a new read can also supply the next observation after
            // all recorded occurrences have been used. Real-write fences below
            // still apply, including after a simulated mutation.
            (None, false)
        } else if let Some(seq) = self.options.previous_by_tool.get(&key) {
            let matching = source.iter().copied().find(|(_, old)| {
                old.result.as_ref().is_some_and(|result| result.seq == *seq) && !old.consumed
            });
            if matching.is_none() {
                return Err(stop(
                    call,
                    "the selected previous result occurrence has already been consumed",
                ));
            }
            (matching, true)
        } else if self.options.reuse_previous
            && !source.is_empty()
            && !self.options.live_mutations.contains(&key)
        {
            if source.len() != 1 {
                return Err(stop(call, "changed arguments have multiple source occurrences; select a source result sequence"));
            }
            if source[0].1.consumed {
                return Err(stop(call, "the previous result is already consumed"));
            }
            (Some(source[0]), true)
        } else {
            (None, false)
        };
        if let Some((index, entry)) = match_entry {
            let result = entry
                .result
                .as_ref()
                .ok_or_else(|| stop(call, entry.unavailable))?;
            if entry.request.policy.as_ref() != self.policies.get(&key)
                || self.current.tool_class(&call.server, &call.tool) != entry.request.class
            {
                return Err(stop(
                    call,
                    "current gateway policy or mutation class differs from the source",
                ));
            }
            return Ok(Decision {
                key,
                arguments,
                previous: Some(index),
                dispatch: ReplayDispatch::Recorded {
                    source_run_id: self.recording.run_id.clone(),
                    source_event_seq: result.seq,
                    source_args_sha256: hex_sha256(entry.arguments.as_bytes()),
                    actual_args_sha256,
                    source_provenance: result.provenance,
                    changed_arguments,
                    simulated_mutation: entry.request.class == ToolClass::Mutation,
                },
            });
        }
        let reason = if source.is_empty() {
            "tool absent from source"
        } else if source.iter().any(|(_, old)| old.arguments == arguments) {
            "all exact source occurrences have already been consumed"
        } else {
            "arguments differ from source"
        };
        let explicit_mutation_permission = self.options.live_mutations.contains(&key);
        let class = self.current.tool_class(&call.server, &call.tool);
        if explicit_mutation_permission && class != ToolClass::Mutation {
            return Err(stop(
                call,
                "live mutation permission requires a current mutation policy",
            ));
        }
        if class == ToolClass::Mutation && !explicit_mutation_permission {
            return Err(stop(
                call,
                "live mutation requires explicit live mutation permission",
            ));
        }
        if !self.options.live_tools.contains(&key) && !explicit_mutation_permission {
            return Err(stop(call, reason));
        }
        if class == ToolClass::Read
            && call.server != trollm_mcp::local::SERVER
            && self.policies.get(&key).and_then(|p| p["class"].as_str()) != Some("read")
        {
            return Err(stop(
                call,
                "live remote reads require an explicitly declared read policy",
            ));
        }
        if source.iter().any(|(_, old)| {
            old.result.is_none()
                || old.request.class != class
                || old.request.constraints
                    != self.current.argument_constraints(&call.server, &call.tool)
        }) {
            return Err(stop(
                call,
                "fallback cannot preserve original call evidence, class, or argument restrictions",
            ));
        }
        if class == ToolClass::Mutation
            && (self.simulated_write || self.recording.uncertain_mutation)
        {
            return Err(stop(
                call,
                "live mutation is fenced after a simulated write or unresolved source mutation",
            ));
        }
        Ok(Decision {
            key,
            arguments,
            previous: None,
            dispatch: ReplayDispatch::LiveFallback {
                actual_args_sha256,
                reason,
                historical_observations: self.used_recorded_result,
                explicit_mutation_permission,
            },
        })
    }

    fn decision(&self, call: &ToolCall) -> Result<&Decision> {
        self.decision
            .as_ref()
            .filter(|decision| {
                decision.key == policy_key(&call.server, &call.tool)
                    && decision.arguments == canonical_arguments(&call.args)
            })
            .ok_or_else(|| stop(call, "no replay decision for the validated arguments"))
    }

    fn materialize(&self, entry: &PreviousCall) -> Result<ToolResult> {
        let prior = entry
            .result
            .as_ref()
            .expect("decision checked recorded result");
        let mut result: Response = parse_private(&read_pinned(
            &self.recording.directory,
            &format!("{}.result.json", prior.seq),
            &prior.pin,
        )?)?;
        let mut paths = BTreeMap::new();
        let mut result_paths = Vec::new();
        for (index, artifact) in result.artifacts.iter().enumerate() {
            let stem = format!("{}.artifact-{index}", prior.seq);
            let bytes = read_pinned(&self.recording.directory, &stem, &artifact.data)?;
            let meta = artifact
                .meta
                .as_ref()
                .map(|pin| read_pinned(&self.recording.directory, &format!("{stem}.meta"), pin))
                .transpose()?;
            let (dir, filename) =
                replay_artifact_target(&self.run.artifacts_dir(), &artifact.relative_path)?;
            let sidecar = format!("{filename}.meta.json");
            // Publish completeness after data, and invalidate an earlier use
            // of this static artifact name even if the new publication fails.
            if meta.is_some() || dir.join(&sidecar).exists() {
                artifacts::write_private_atomic(&dir, &sidecar, br#"{"complete":false}"#)?;
            }
            let written = artifacts::write_private_atomic(&dir, &filename, &bytes)?;
            if let Some(meta) = meta {
                artifacts::write_private_atomic(&dir, &sidecar, &meta)?;
            }
            paths.insert(artifact.original_path.clone(), written.path.clone());
            result_paths.push(written.path);
        }
        relocate_paths(&mut result.content_for_model, &paths);
        Ok(ToolResult {
            content_for_model: result.content_for_model,
            artifacts: result_paths,
            provenance: Provenance::Recorded,
        })
    }
}

fn replay_artifact_target(root: &Path, relative: &Path) -> Result<(PathBuf, String)> {
    ensure!(
        safe_relative(relative) && fs::symlink_metadata(root)?.is_dir(),
        "unsafe replay artifact destination"
    );
    let mut directory = root.to_owned();
    for piece in relative
        .parent()
        .context("artifact filename missing")?
        .components()
    {
        directory.push(piece);
        match fs::create_dir(&directory) {
            Ok(()) => {}
            Err(error) if error.kind() == std::io::ErrorKind::AlreadyExists => {
                ensure!(
                    fs::symlink_metadata(&directory)?.is_dir(),
                    "unsafe replay artifact directory"
                );
            }
            Err(error) => return Err(error.into()),
        }
    }
    let filename = relative
        .file_name()
        .and_then(|name| name.to_str())
        .context("artifact filename missing")?;
    Ok((directory, filename.to_owned()))
}

fn relocate_paths(value: &mut Value, paths: &BTreeMap<PathBuf, PathBuf>) {
    match value {
        Value::String(text) => {
            if let Some(path) = paths.get(Path::new(text)) {
                *text = path.to_string_lossy().into_owned();
            }
        }
        Value::Object(fields) => fields
            .values_mut()
            .for_each(|value| relocate_paths(value, paths)),
        Value::Array(items) => items
            .iter_mut()
            .for_each(|value| relocate_paths(value, paths)),
        _ => {}
    }
}

fn stop(call: &ToolCall, reason: &str) -> anyhow::Error {
    ReplayStop(format!(
        "{}.{} arguments sha256:{}: {reason}",
        call.server,
        call.tool,
        arguments_sha256(&call.args)
    ))
    .into()
}

impl<G: ToolGateway> ToolGateway for RecordedGateway<G> {
    fn replay_run(&self) -> Option<trollm_mcp::ReplayRun<'_>> {
        Some(trollm_mcp::ReplayRun {
            source_id: &self.recording.run_id,
            journal_sha256: &self.recording.journal_sha256,
            output: self.run.path(),
        })
    }

    fn replay_dispatch(&self) -> Option<&ReplayDispatch> {
        self.decision.as_ref().map(|decision| &decision.dispatch)
    }

    fn validate_direct_call(&self, call: &ToolCall) -> Result<()> {
        self.check_source_capability(call)
    }

    fn set_call_context(&mut self, context: Option<CallContext>) {
        self.current.set_call_context(context);
        self.decision = None;
    }

    fn set_deadline(&mut self, deadline: Option<Instant>) {
        self.current.set_deadline(deadline);
    }

    fn prepare_call(
        &mut self,
        call: &ToolCall,
        context: &PreparationContext,
    ) -> Result<Option<PreparedCall>> {
        let decision = self.decide(call)?;
        let live = decision.previous.is_none();
        self.decision = Some(decision);
        if live {
            if context.origin.model_identity().is_none() {
                self.current.validate_direct_call(call)?;
            }
            if self.current.prepare_call(call, context)?.is_some() {
                return Err(stop(call, "fallback cannot use selected preparation"));
            }
        }
        Ok(None)
    }

    fn list_tools(&self) -> Result<Vec<ToolDescriptor>> {
        let grants: Vec<_> = self
            .recording
            .calls
            .iter()
            .map(|entry| policy_key(&entry.request.call.server, &entry.request.call.tool))
            .collect();
        Ok(self.available_tools(&grants))
    }

    fn available_tools(&self, grants: &[String]) -> Vec<ToolDescriptor> {
        let mut descriptors = BTreeMap::<_, _>::new();
        for entry in &self.recording.calls {
            let key = policy_key(&entry.request.call.server, &entry.request.call.tool);
            if grants.contains(&key) && !self.recording.unsupported.contains_key(&key) {
                let descriptor = &entry.request.descriptor;
                let saved = descriptors
                    .entry(key)
                    .or_insert_with(|| Some(descriptor.clone()));
                if saved
                    .as_ref()
                    .is_some_and(|saved| saved.input_schema != descriptor.input_schema)
                {
                    *saved = None;
                }
            }
        }
        for descriptor in self.current.available_tools(grants) {
            let key = policy_key(&descriptor.server, &descriptor.name);
            if !self.recording.unsupported.contains_key(&key) {
                descriptors.entry(key).or_insert(Some(descriptor));
            }
        }
        descriptors.into_values().flatten().collect()
    }

    fn argument_constraints(&self, server: &str, tool: &str) -> Option<Value> {
        if let Some(schema) = self.exact_constraints.get(&policy_key(server, tool)) {
            return Some(schema.clone());
        }
        self.recording
            .calls
            .iter()
            .find(|entry| entry.request.call.server == server && entry.request.call.tool == tool)
            .and_then(|entry| entry.request.constraints.clone())
            .or_else(|| self.current.argument_constraints(server, tool))
    }

    fn tool_class(&self, server: &str, tool: &str) -> ToolClass {
        if self.recording.calls.iter().any(|entry| {
            entry.request.call.server == server
                && entry.request.call.tool == tool
                && entry.request.class == ToolClass::Mutation
        }) {
            ToolClass::Mutation
        } else {
            self.current.tool_class(server, tool)
        }
    }

    fn validate_call(&self, call: &ToolCall) -> Result<()> {
        if let Some(index) = self.decision(call)?.previous {
            let entry = &self.recording.calls[index];
            validate_arguments(
                &entry.request,
                &entry.schema,
                entry.constraints.as_ref(),
                &call.args,
            )
            .map_err(|_| {
                stop(
                    call,
                    "arguments fail the recorded tool schema or restrictions",
                )
            })?;
            if self
                .exact_constraints
                .get(&policy_key(&call.server, &call.tool))
                .cloned()
                .or_else(|| self.current.argument_constraints(&call.server, &call.tool))
                .is_some_and(|current| {
                    ToolArgumentSchema::compile(&current)
                        .and_then(|schema| {
                            schema.validate_for_tool(&call.server, &call.tool, &call.args)
                        })
                        .is_err()
                })
            {
                return Err(stop(
                    call,
                    "arguments fail the current gateway restrictions",
                ));
            }
            if call.server == trollm_mcp::local::SERVER {
                self.current
                    .validate_call(call)
                    .map_err(|_| stop(call, "arguments fail the current built-in validation"))?;
            }
            Ok(())
        } else {
            self.current.validate_call(call)
        }
    }

    fn begin_result_artifact_attempt(
        &mut self,
        server: &str,
        tool: &str,
        name: &str,
    ) -> Result<()> {
        self.current
            .begin_result_artifact_attempt(server, tool, name)
    }

    fn after_retained_intent(
        &mut self,
        call: &ToolCall,
        context: &PreparationContext,
        intent_seq: Option<u64>,
    ) -> Result<()> {
        if self.decision(call)?.previous.is_none() {
            self.current
                .after_retained_intent(call, context, intent_seq)?;
        }
        Ok(())
    }

    fn after_retained_result(
        &mut self,
        call: &ToolCall,
        context: &PreparationContext,
        result: &ToolResult,
        intent_seq: Option<u64>,
        result_seq: u64,
    ) -> Result<()> {
        if self.decision(call)?.previous.is_none() {
            self.current
                .after_retained_result(call, context, result, intent_seq, result_seq)?;
        }
        Ok(())
    }

    fn call(&mut self, call: &ToolCall) -> Result<ToolResult> {
        self.call_with_result_artifact(call, None)
    }

    fn call_with_result_artifact(
        &mut self,
        call: &ToolCall,
        name: Option<&str>,
    ) -> Result<ToolResult> {
        self.validate_call(call)?;
        let Some(index) = self.decision(call)?.previous else {
            return self.current.call_with_result_artifact(call, name);
        };
        let entry = &self.recording.calls[index];
        if entry.consumed || entry.request.result_artifact.as_deref() != name {
            return Err(stop(
                call,
                "source occurrence is consumed or task resultArtifact differs",
            ));
        }
        let result = self
            .materialize(entry)
            .map_err(|_| stop(call, "recorded result evidence could not be materialized"))?;
        self.simulated_write |= entry.request.class == ToolClass::Mutation;
        self.recording.calls[index].consumed = true;
        self.used_recorded_result = true;
        Ok(result)
    }
}

#[cfg(test)]
mod preview_tests {
    use super::*;

    #[test]
    fn preview_is_bounded_valid_utf8_and_distinguishes_empty_and_binary() {
        let empty = preview_text(b"");
        assert_eq!(empty.text.as_deref(), Some(""));
        assert_eq!(empty.byte_count, 0);
        assert!(!empty.binary && !empty.truncated);
        for bytes in [b"\x00hello".as_slice(), b"\xff".as_slice()] {
            let binary = preview_text(bytes);
            assert!(binary.binary);
            assert!(binary.text.is_none());
            assert_eq!(binary.byte_count, bytes.len() as u64);
        }
        let input = format!("{}é trailing", "a".repeat(PREVIEW_BYTES - 1));
        let preview = preview_text(input.as_bytes());
        assert!(preview.truncated);
        assert_eq!(preview.byte_count, input.len() as u64);
        assert_eq!(preview.text.unwrap().len(), PREVIEW_BYTES - 1);
    }

    #[test]
    fn final_chunk_integrity_failure_cannot_be_treated_as_stream_success() {
        let root =
            std::env::temp_dir().join(format!("recording-last-chunk-{}", uuid::Uuid::new_v4()));
        fs::create_dir_all(&root).unwrap();
        let path = root.join("events.jsonl");
        let bytes = vec![b'a'; 2 * 64 * 1024 + 7];
        fs::write(&path, &bytes).unwrap();
        let export = RecordingExport {
            root: root.clone(),
            run_id: "fixture".into(),
            calls: Vec::new(),
            omitted_rows: 0,
            entries: vec![RecordingExportEntry {
                name: "events.jsonl".into(),
                byte_count: bytes.len() as u64,
                sha256: hex_sha256(&bytes),
            }],
        };
        export.verify_entries().unwrap();
        let mut changed = bytes.clone();
        *changed.last_mut().unwrap() = b'b';
        fs::write(&path, &changed).unwrap();
        let mut staged = Vec::new();
        assert!(export
            .stream_entry(0, |chunk| {
                staged.extend_from_slice(chunk);
                Ok(())
            })
            .is_err());
        assert_eq!(
            staged, changed,
            "even the last chunk can arrive before final verification"
        );
        assert!(export.verify_entries().is_err());
        fs::remove_dir_all(root).unwrap();
    }
}
