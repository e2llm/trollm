//! Exact replay uses a fresh runtime worker and the same admission and durable
//! request receipts as Start. Browser requests contain only IDs and review pins.
use super::{
    is_sha, occupied, read_bounded, start_uncertain, valid_uuid, ApiError, Host, InstalledFlow,
    Phase, Receipt, ReceiptState, Result, RunConfiguration, StartResponse, StatusCode,
    CONFIGURATION_FILE, MAX_INPUT_BYTES, MAX_RUN_METADATA_BYTES,
};
use serde::Deserialize;
use serde_json::{json, Value};
use std::{
    fs,
    path::{Path, PathBuf},
    sync::MutexGuard,
};
use trollm_core::{
    plan::hex_sha256,
    recorded_tools::{Recording, RecordingPreviewText},
};
use trollm_uniffi::desktop_replay::ReplayPins;

#[derive(Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub(crate) struct ReplayRequest {
    request_id: String,
    flow_sha256: String,
    installation_sha256: String,
    source_journal_sha256: String,
}

struct Source {
    pins: ReplayPins,
    original: InstalledFlow,
    recording: Recording,
    input: String,
    configuration: RunConfiguration,
}

fn evidence() -> ApiError {
    ApiError::new(
        StatusCode::CONFLICT,
        "REPLAY_EVIDENCE",
        "The recording is missing, incomplete or has changed. Choose another recorded run.",
    )
}

fn input_error() -> ApiError {
    ApiError::new(
        StatusCode::CONFLICT,
        "REPLAY_INPUT",
        "The saved input is missing, has changed or does not fit this revision.",
    )
}

fn revision() -> ApiError {
    ApiError::new(StatusCode::CONFLICT, "REPLAY_REVISION",
        "The installed revision is missing or has changed. Check the bundle and choose the revision again.")
}

fn models() -> ApiError {
    ApiError::new(StatusCode::CONFLICT, "REPLAY_MODELS",
        "Replay needs the original local model files and settings. Check the model files in flow setup and try again.")
}

fn comparison_error() -> ApiError {
    ApiError::new(StatusCode::CONFLICT, "REPLAY_COMPARISON",
        "Desktop could not verify both closed runs. Check the saved journals, reports and original recording.")
}

fn model_settings(configuration: &RunConfiguration) -> Vec<Value> {
    configuration
        .models
        .iter()
        .map(|(slot, model)| {
            json!({
                "slot":slot, "engine":model.engine, "sha256":model.sha256, "ctx":model.ctx,
                "temperature":model.temperature, "topP":model.top_p
            })
        })
        .collect()
}

fn preview(value: Option<RecordingPreviewText>) -> Value {
    value.map_or(Value::Null, |v| {
        json!({
            "text":v.text, "truncated":v.truncated, "binary":v.binary, "bytes":v.byte_count
        })
    })
}

impl Host {
    // One full verification at a time. Polling never scans the recording.
    fn verifying(&self) -> Result<MutexGuard<'_, ()>> {
        self.replay_slot.try_lock().map_err(|_| {
            ApiError::new(
                StatusCode::TOO_MANY_REQUESTS,
                "REPLAY_BUSY",
                "Desktop is already checking a recording. Try again when it finishes.",
            )
        })
    }

    fn closed_pins(&self, id: &str) -> Result<(ReplayPins, PathBuf)> {
        let directory = self.run_path(id)?;
        if self.runtime.run_worker_active(id)
            || !fs::symlink_metadata(&directory).is_ok_and(|meta| meta.is_dir())
        {
            return Err(evidence());
        }
        let pins = ReplayPins::load(&self.base, id)
            .map_err(|_| evidence())?
            .filter(|pins| pins.journal_sha256.as_deref().is_some_and(is_sha))
            .ok_or_else(evidence)?;
        Ok((pins, directory))
    }

    fn verified_files(
        &self,
        pins: &ReplayPins,
        directory: &Path,
    ) -> Result<(InstalledFlow, String, RunConfiguration)> {
        let flow = self.load_flow(&pins.flow_sha256).map_err(|_| revision())?;
        if flow.info.installation_sha256 != pins.installation_sha256 {
            return Err(revision());
        }
        let read = |name: &str, bound| -> anyhow::Result<Vec<u8>> {
            let path = directory.join(name);
            anyhow::ensure!(
                fs::symlink_metadata(&path)?.is_file(),
                "missing regular file"
            );
            read_bounded(&path, bound)
        };
        let input = read("user_input.txt", MAX_INPUT_BYTES as u64).map_err(|_| input_error())?;
        if hex_sha256(&input) != pins.input_sha256 {
            return Err(input_error());
        }
        let input = String::from_utf8(input).map_err(|_| input_error())?;
        let bytes = read(CONFIGURATION_FILE, MAX_RUN_METADATA_BYTES).map_err(|_| models())?;
        if hex_sha256(&bytes) != pins.configuration_sha256 {
            return Err(models());
        }
        let configuration: RunConfiguration =
            serde_json::from_slice(&bytes).map_err(|_| models())?;
        if hex_sha256(&serde_json::to_vec(&configuration.models).map_err(|_| models())?)
            != pins.models_sha256
        {
            return Err(models());
        }
        if !configuration.hosted_models.is_empty() {
            return Err(ApiError::new(
                StatusCode::CONFLICT,
                "REPLAY_HOSTED",
                "This run uses a hosted model. Replay needs a recording made with local models.",
            ));
        }
        Ok((flow, input, configuration))
    }

    fn replay_source(&self, id: &str) -> Result<Source> {
        let (pins, directory) = self.closed_pins(id)?;
        if pins.source_run_id.is_some() {
            return Err(evidence());
        }
        let (original, input, mut configuration) = self.verified_files(&pins, &directory)?;
        // Never use the original endpoint overrides or reopen the credential vault.
        configuration.connections.clear();
        let recording = Recording::load(
            &directory,
            pins.journal_sha256.as_deref().ok_or_else(evidence)?,
        )
        .map_err(|_| evidence())?;
        if recording.run_id() != id || recording.entry_sha256() != pins.flow_sha256 {
            return Err(evidence());
        }
        Ok(Source {
            pins,
            original,
            recording,
            input,
            configuration,
        })
    }

    fn check_replay_models(&self, source: &Source) -> Result<()> {
        if source.configuration.models.is_empty() {
            return Ok(());
        }
        let setup = source.original.info.setup.as_ref().ok_or_else(models)?;
        // This can verify already installed files after restart, never download.
        self.models.status(setup).map_err(|_| models())?;
        let resolved = self.models.resolved_models(setup).map_err(|_| models())?;
        if hex_sha256(&serde_json::to_vec(&resolved).map_err(|_| models())?)
            != source.pins.models_sha256
        {
            return Err(models());
        }
        Ok(())
    }

    pub(crate) fn preview_replay(&self, id: &str) -> Result<Value> {
        let _slot = self.verifying()?;
        let source = self.replay_source(id)?;
        let revisions = self
            .flows()?
            .into_iter()
            .filter(|f| f.id == source.original.info.id)
            .map(|f| {
                json!({
                    "title":f.title, "version":f.version, "flowSha256":f.sha256,
                    "installationSha256":f.installation_sha256
                })
            })
            .collect::<Vec<_>>();
        Ok(json!({
            "entryFlowSha256":source.pins.flow_sha256,
            "installationSha256":source.pins.installation_sha256,
            "journalSha256":source.pins.journal_sha256,
            "input":source.input,
            "models":model_settings(&source.configuration),
            "modelsReady":self.check_replay_models(&source).is_ok(),
            "incomplete":source.recording.has_missing_results(),
            "uncertainMutation":source.recording.uncertain_mutation(),
            "revisions":revisions,
        }))
    }

    pub(crate) fn start_replay(&self, id: &str, request: ReplayRequest) -> Result<StartResponse> {
        if !valid_uuid(id)
            || !valid_uuid(&request.request_id)
            || !is_sha(&request.flow_sha256)
            || !is_sha(&request.installation_sha256)
            || !is_sha(&request.source_journal_sha256)
        {
            return Err(ApiError::invalid_request());
        }
        let fingerprint = hex_sha256(
            format!(
                "trollm.desktop-exact-replay.v1\0{id}{}{}{}",
                request.source_journal_sha256, request.flow_sha256, request.installation_sha256
            )
            .as_bytes(),
        );
        let mut current = self.current_run.lock().map_err(|_| start_uncertain())?;
        if let Some(started) = self.prior_start(&request.request_id, &fingerprint)? {
            return Ok(started);
        }
        if self.worker_active(current.as_deref()) {
            return Err(occupied());
        }
        let _slot = self.verifying()?;
        let mut source = self.replay_source(id)?;
        if source.recording.journal_pin() != request.source_journal_sha256 {
            return Err(evidence());
        }
        let flow = self
            .load_flow(&request.flow_sha256)
            .map_err(|_| revision())?;
        if flow.info.installation_sha256 != request.installation_sha256
            || flow.info.id != source.original.info.id
        {
            return Err(revision());
        }
        if let Some(input) = flow.info.setup.as_ref().and_then(|s| s.input.as_ref()) {
            input
                .validate_replay_input(&source.input)
                .map_err(|_| input_error())?;
        }
        self.check_replay_models(&source)?;
        // Keep source weights, context and sampling. The revised plan still
        // controls tasks, bindings, prompt content, budgets and generation limits.
        source
            .configuration
            .validate_and_resolve(&flow.plan)
            .map_err(|_| models())?;
        self.write_receipt(
            &request.request_id,
            &Receipt {
                fingerprint: fingerprint.clone(),
                state: ReceiptState::Pending,
            },
        )
        .map_err(|_| start_uncertain())?;
        let run_id = self
            .runtime
            .start_exact_replay(
                request.flow_sha256,
                request.installation_sha256,
                source.input,
                source.configuration,
                source.recording,
            )
            .map_err(|_| start_uncertain())?;
        *current = Some(run_id.clone());
        self.write_receipt(
            &request.request_id,
            &Receipt {
                fingerprint,
                state: ReceiptState::Started { id: run_id.clone() },
            },
        )
        .map_err(|_| start_uncertain())?;
        Ok(StartResponse {
            id: run_id,
            phase: Phase::Running,
        })
    }

    fn pinned_report(&self, pins: &ReplayPins) -> Result<Option<String>> {
        let Some(expected) = pins.report_sha256.as_ref() else {
            return Ok(None);
        };
        let report = trollm_uniffi::run::final_report(&self.base, &pins.run_id)
            .map_err(|_| comparison_error())?
            .filter(|text| hex_sha256(text.as_bytes()) == *expected)
            .ok_or_else(comparison_error)?;
        Ok(Some(report))
    }

    pub(crate) fn replay_comparison(&self, id: &str) -> Result<Value> {
        let _slot = self.verifying()?;
        let (pins, directory) = self.closed_pins(id).map_err(|_| comparison_error())?;
        let source =
            self.replay_source(pins.source_run_id.as_deref().ok_or_else(comparison_error)?)?;
        self.verified_files(&pins, &directory)
            .map_err(|_| comparison_error())?;
        if pins.source_journal_sha256 != source.pins.journal_sha256
            || pins.input_sha256 != source.pins.input_sha256
            || pins.models_sha256 != source.pins.models_sha256
        {
            return Err(comparison_error());
        }
        let comparison = source
            .recording
            .compare_exact(
                &directory,
                pins.journal_sha256
                    .as_deref()
                    .ok_or_else(comparison_error)?,
            )
            .map_err(|_| comparison_error())?;
        if comparison["replay"]["runId"] != id
            || comparison["replay"]["entryFlowSha256"] != pins.flow_sha256
        {
            return Err(comparison_error());
        }
        Ok(json!({
            "comparison":comparison, "models":model_settings(&source.configuration),
            "sourceInstallationSha256":source.pins.installation_sha256,
            "replayInstallationSha256":pins.installation_sha256,
            "sourceReport":self.pinned_report(&source.pins)?,
            "replayReport":self.pinned_report(&pins)?,
        }))
    }

    pub(crate) fn reveal_call(&self, source_id: &str, request_seq: u64) -> Result<Value> {
        let _slot = self.verifying()?;
        let source = self.replay_source(source_id)?;
        let call = source
            .recording
            .into_export()
            .preview_call(request_seq)
            .map_err(|_| evidence())?;
        Ok(json!({"arguments":preview(call.arguments), "result":preview(call.result)}))
    }
}
