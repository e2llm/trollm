//! Built-in tool-free Android workload and its receipt-only evaluation.
use crate::{
    configuration::RunConfiguration,
    diagnostic::{Consent, DiagnosticDevice},
    run,
    setup::DiagnosticLevel,
    DiagnosticArchiveBudget, TrollmError, TrollmRuntime,
};
use anyhow::{ensure, Context, Result};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::{
    collections::BTreeMap,
    fs,
    io::{ErrorKind, Read},
    path::{Path, PathBuf},
    sync::LazyLock,
};
use trollm_core::plan::hex_sha256;

const BUNDLE: &[u8] =
    include_bytes!("../../../flows/diagnostics/hardware-model-check/hardware-model-check.tar");
const REFERENCES: &[u8] =
    include_bytes!("../../../flows/diagnostics/hardware-model-check/references.json");
const SLOT: &str = "reasoner";
const OUTPUT_TOKENS: u64 = 32;
const CALL_TIMEOUT_S: u64 = 35;
const RUN_TIMEOUT_S: u64 = 300;

#[derive(Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct References {
    format: String,
    cases: BTreeMap<String, Reference>,
    trials: Vec<Trial>,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Reference {
    exact_response: String,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Trial {
    task_ref: String,
    case: String,
}

struct Workload {
    flow_sha: String,
    manifest_sha: String,
    archive_sha: String,
    references_sha: String,
    references: References,
    prompts: BTreeMap<String, (String, usize)>,
}

static WORKLOAD: LazyLock<Workload> = LazyLock::new(|| {
    let members = crate::tar::extract(BUNDLE).expect("embedded check bundle must be readable");
    let member = |path: &str| {
        &members
            .iter()
            .find(|item| item.path == path)
            .expect("embedded check member")
            .data
    };
    let references: References =
        serde_json::from_slice(REFERENCES).expect("embedded check references");
    assert_eq!(
        references.format,
        "trollm.android-model-check-references.v1"
    );
    let registry: serde_yaml::Value =
        serde_yaml::from_slice(member("hardware-model-check.tasks.yaml"))
            .expect("embedded check registry");
    for trial in &references.trials {
        assert_eq!(
            registry["tasks"][&trial.task_ref]["prompt"],
            format!("prompts/{}.md", trial.case)
        );
    }
    let prompts = references
        .cases
        .keys()
        .map(|case| {
            let bytes = member(&format!("prompts/{case}.md"));
            (case.clone(), (hex_sha256(bytes), bytes.len()))
        })
        .collect();
    Workload {
        flow_sha: hex_sha256(member("hardware-model-check.flow.yaml")),
        manifest_sha: hex_sha256(member(crate::bundle::MANIFEST_NAME)),
        archive_sha: hex_sha256(BUNDLE),
        references_sha: hex_sha256(REFERENCES),
        references,
        prompts,
    }
});

pub(crate) fn canonical_identity() -> (&'static str, &'static str) {
    (&WORKLOAD.flow_sha, &WORKLOAD.manifest_sha)
}

pub(crate) fn is_canonical(flow_sha: &str, manifest_sha: &str) -> bool {
    flow_sha == WORKLOAD.flow_sha && manifest_sha == WORKLOAD.manifest_sha
}

pub(crate) fn bundle_store(base: &Path, manifest_sha: &str) -> PathBuf {
    base.join("diagnostic-model-check").join(manifest_sha)
}

const DISPOSITION: &str = "model-check.json";
const DISPOSITION_FORMAT: &str = "trollm.android-model-check-run.v1";

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub(crate) struct Disposition {
    format: String,
    run_id: String,
    pub(crate) flow_sha256: String,
    pub(crate) installation_sha256: String,
}

impl Disposition {
    pub(crate) fn canonical(run_id: String) -> Self {
        Self {
            format: DISPOSITION_FORMAT.into(),
            run_id,
            flow_sha256: WORKLOAD.flow_sha.clone(),
            installation_sha256: WORKLOAD.manifest_sha.clone(),
        }
    }

    pub(crate) fn read(directory: &Path) -> Result<Option<Self>> {
        let file = match fs::File::open(directory.join(DISPOSITION)) {
            Ok(file) => file,
            Err(error) if error.kind() == ErrorKind::NotFound => return Ok(None),
            Err(error) => return Err(error.into()),
        };
        let mut bytes = Vec::new();
        file.take(1025).read_to_end(&mut bytes)?;
        ensure!(bytes.len() <= 1024, "invalid model check disposition size");
        let value: Self = serde_json::from_slice(&bytes)?;
        let digest = |s: &str| {
            s.len() == 64
                && s.bytes()
                    .all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
        };
        ensure!(
            value.format == DISPOSITION_FORMAT
                && directory.file_name().and_then(|name| name.to_str())
                    == Some(value.run_id.as_str())
                && digest(&value.flow_sha256)
                && digest(&value.installation_sha256),
            "invalid model check disposition"
        );
        Ok(Some(value))
    }

    pub(crate) fn save(&self, directory: &Path) -> Result<()> {
        trollm_core::artifacts::write_atomic(directory, DISPOSITION, &serde_json::to_vec(self)?)?;
        Ok(())
    }
}

pub(crate) fn selection(
    configuration: &RunConfiguration,
) -> Result<&crate::configuration::ResolvedModel> {
    ensure!(
        configuration.models.len() == 1 && configuration.connections.is_empty(),
        "model check requires one local model and zero connections"
    );
    #[cfg(feature = "hosted")]
    ensure!(
        configuration.hosted_models.is_empty(),
        "model check requires local weights"
    );
    configuration
        .models
        .get(SLOT)
        .context("model check slot is missing")
}

#[uniffi::export]
impl TrollmRuntime {
    pub fn is_hardware_model_check_run(&self, run_id: String) -> Result<bool, TrollmError> {
        crate::history::validate_run_id(&run_id)?;
        Disposition::read(&self.base.join("runs").join(run_id))
            .map(|binding| binding.is_some())
            .map_err(TrollmError::run)
    }

    /// Start the embedded synthetic workload with the model already verified in Android setup.
    pub fn start_hardware_model_check(
        &self,
        configuration_json: String,
        expected_size_bytes: u64,
        device: DiagnosticDevice,
    ) -> Result<String, TrollmError> {
        self.validate_diagnostic_device(&device)?;
        let configuration: RunConfiguration = serde_json::from_str(&configuration_json)
            .map_err(|_| TrollmError::Run("invalid model check configuration".into()))?;
        let model = selection(&configuration).map_err(TrollmError::run)?;
        let matches_size = fs::symlink_metadata(&model.path)
            .is_ok_and(|info| info.is_file() && info.len() == expected_size_bytes);
        if expected_size_bytes == 0 || !matches_size {
            return Err(TrollmError::Run(
                "verified model file or size changed".into(),
            ));
        }
        if let Some(storage) = &self.android_storage {
            crate::frozen_replay::selected_model_path(
                &self.base,
                Some(storage),
                Path::new(&model.path),
                expected_size_bytes,
            )
            .map_err(TrollmError::run)?;
        }
        model
            .engine
            .validate_asset(&model.sha256, model.ctx, Some(expected_size_bytes))
            .map_err(TrollmError::run)?;
        let _admission = self.resume_lock.lock().unwrap();
        self.check_model_check_overlap(true)?;
        let installed = crate::bundle::install_bundle(
            &bundle_store(&self.base, &WORKLOAD.manifest_sha),
            BUNDLE,
        )
        .map_err(TrollmError::bundle)?;
        if !is_canonical(&installed.flow_sha256, &installed.installation_sha256) {
            return Err(TrollmError::Bundle(
                "embedded check identity differs".into(),
            ));
        }
        let spawned = run::spawn_hardware_model_check(
            self.base.clone(),
            installed.flow_sha256,
            configuration,
            Consent {
                level: DiagnosticLevel::Receipts,
                device,
                budget: DiagnosticArchiveBudget::Compact,
            },
        )
        .map_err(TrollmError::run)?;
        self.runs.insert(spawned.run_id.clone(), spawned.handle);
        Ok(spawned.run_id)
    }
}

pub(crate) fn model_size(configuration: &RunConfiguration) -> Option<u64> {
    let model = selection(configuration).ok()?;
    let info = fs::symlink_metadata(&model.path).ok()?;
    info.is_file()
        .then_some(info.len())
        .filter(|size| *size > 0)
}

fn valid_token_budget(receipt: &Value, context: Option<u64>) -> bool {
    let finish = receipt["finishReason"].as_str();
    let capacity = &receipt["capacity"];
    if !matches!(finish, Some("stop" | "length")) && capacity.is_null() {
        // Preparation timeouts and failures may precede tokenization.
        return true;
    }
    let (Some(context), Some(tokens_in), Some(tokens_out), Some(requested), Some(bytes)) = (
        context,
        receipt["tokensIn"].as_u64(),
        receipt["tokensOut"].as_u64(),
        receipt["modelIo"]["maxTokens"].as_u64(),
        receipt["modelIo"]["response"]["utf8Bytes"].as_u64(),
    ) else {
        return false;
    };
    let Some(remaining) = context.checked_sub(tokens_in).filter(|n| *n > 0) else {
        return false;
    };
    let effective = requested.min(remaining);
    tokens_in > 0
        && tokens_out <= effective
        && (bytes == 0 || tokens_out > 0)
        && (finish != Some("length") || tokens_out == effective)
        && (capacity.is_null()
            || (capacity["contextTokens"] == context
                && capacity["contextRemaining"] == remaining
                && capacity["effectiveMaxTokens"] == effective))
}

pub(crate) fn annotate_report(summary: &mut Value, size_bytes: Option<u64>) {
    if summary["flowSha256"] != WORKLOAD.flow_sha
        || summary["installationSha256"] != WORKLOAD.manifest_sha
        || summary["casePackSha256"] != WORKLOAD.references_sha
    {
        return;
    }
    let model = summary["models"]
        .as_array()
        .filter(|models| models.len() == 1)
        .and_then(|models| models.first());
    let slot_sha = hex_sha256(SLOT.as_bytes());
    let model = model.filter(|model| model["slotSha256"] == slot_sha);
    let expected_engine = model.and_then(|model| match model["engine"].as_str()? {
        "llamaCpp" => Some("llama.cpp"),
        "bitnet" => Some("bitnet-i2s"),
        _ => None,
    });
    let context = model.and_then(|model| model["contextTokens"].as_u64());
    let receipts = summary["modelCalls"]
        .as_array()
        .map(Vec::as_slice)
        .unwrap_or_default();

    let mut load_receipt_seq = None;
    let mut seen_call = false;
    let mut retained = BTreeMap::<&str, Vec<&Value>>::new();
    let mut counts = BTreeMap::from([
        ("exact", 0u64),
        ("different", 0),
        ("length", 0),
        ("timeout", 0),
        ("error", 0),
        ("missing", 0),
        ("unverified", 0),
    ]);
    let trials: Vec<_> = WORKLOAD.references.trials.iter().map(|trial| {
        let task_sha = hex_sha256(trial.task_ref.as_bytes());
        let answer = &WORKLOAD.references.cases[&trial.case].exact_response;
        let reference_sha = hex_sha256(answer.as_bytes());
        let mut matches = receipts.iter().filter(|receipt| {
            receipt["caseId"] == trial.task_ref
                && receipt["taskRefSha256"] == task_sha
                && receipt["nodeSha256"] == task_sha
                && receipt["slotSha256"] == slot_sha
        });
        let receipt = matches.next();
        let duplicate = matches.next().is_some();
        let mut phase = "unknown";
        let outcome = if duplicate {
            seen_call = true;
            "unverified"
        } else if let Some(receipt) = receipt {
            let diag = &receipt["diagnostics"];
            let io = &receipt["modelIo"];
            let native_settings_match = expected_engine.is_some_and(|engine| diag["settings"]["engine"] == engine)
                && context.is_some_and(|tokens| diag["settings"]["configuredContextTokens"] == tokens);
            let duration = &io["maxDuration"];
            let (prompt_sha, prompt_bytes) = &WORKLOAD.prompts[&trial.case];
            let within_bounds = io["maxTokens"].as_u64().is_some_and(|n| (1..=OUTPUT_TOKENS).contains(&n))
                && duration["secs"].as_u64().zip(duration["nanos"].as_u64())
                    .is_some_and(|(s, ns)| ns < 1_000_000_000 && (s < CALL_TIMEOUT_S || (s == CALL_TIMEOUT_S && ns == 0)))
                && receipt["modelCallOrdinal"] == 1
                && receipt["grammarSha256"].is_null()
                && receipt["requestPromptSha256"] == *prompt_sha
                && receipt["requestPromptUtf8Bytes"] == *prompt_bytes
                && io["stopSha256"].as_array().is_some_and(Vec::is_empty)
                && valid_token_budget(receipt, context);
            let load = diag["loadMs"].is_u64();
            let verify = diag["weightVerifyMs"].is_u64();
            if !seen_call {
                phase = "first-worker-call";
            } else if within_bounds && load_receipt_seq.is_some() && native_settings_match
                && !load && !verify && diag["preparationWaitMs"].is_null() {
                phase = "retained-model";
            }
            seen_call = true;
            if within_bounds && load_receipt_seq.is_none() && native_settings_match && load && verify {
                load_receipt_seq = receipt["seq"].as_u64();
            }
            let response = &io["response"];
            let outcome = match (within_bounds, receipt["finishReason"].as_str(), receipt["failed"].as_bool()) {
                (true, Some("timeout"), Some(false)) => "timeout",
                (true, Some("length"), Some(false)) => "length",
                (true, Some("stop"), Some(false)) if native_settings_match
                    && response["sha256"].is_string() && response["utf8Bytes"].is_u64() => {
                    if response["sha256"] == reference_sha && response["utf8Bytes"] == answer.len() {
                        "exact"
                    } else {
                        "different"
                    }
                }
                (true, Some("grammar-reject"), Some(false)) | (true, None, Some(true)) => "error",
                _ => "unverified",
            };
            if phase == "retained-model" && matches!(outcome, "exact" | "different") {
                retained.entry(&trial.case).or_default().push(receipt);
            }
            outcome
        } else {
            "missing"
        };
        *counts.get_mut(outcome).expect("fixed outcome") += 1;
        json!({
            "taskRef": trial.task_ref, "case": trial.case, "referenceSha256": reference_sha,
            "referenceUtf8Bytes": answer.len(), "receiptSeq": receipt.and_then(|r| r["seq"].as_u64()),
            "phase": phase, "outcome": outcome
        })
    }).collect();
    let retained_by_case: BTreeMap<_, _> = WORKLOAD.references.cases.keys().map(|case| {
        let samples = retained.get(case.as_str()).map(Vec::as_slice).unwrap_or_default();
        (case, json!({
            "successfulCalls": samples.len(),
            "callMs": spread(samples.iter().filter_map(|r| r["ms"].as_u64())),
            "prefillMs": spread(samples.iter().filter_map(|r| r["diagnostics"]["prefillMs"].as_u64())),
            "decodeMs": spread(samples.iter().filter_map(|r| r["diagnostics"]["generationMs"].as_u64())),
        }))
    }).collect();
    summary["modelCheck"] = json!({
        "format": "trollm.android-model-check.v1",
        "archiveSha256": WORKLOAD.archive_sha,
        "referencesSha256": WORKLOAD.references_sha,
        "modelSizeBytes": size_bytes,
        "loadReceiptSeq": load_receipt_seq,
        "limits": {"maxOutputTokens": OUTPUT_TOKENS, "callTimeoutS": CALL_TIMEOUT_S, "runTimeoutS": RUN_TIMEOUT_S},
        "outcomes": counts,
        "trials": trials,
        "retainedByCase": retained_by_case,
    });
}

fn spread(values: impl Iterator<Item = u64>) -> Option<Value> {
    let mut values: Vec<_> = values.collect();
    values.sort_unstable();
    let n = values.len();
    let min = *values.first()?;
    let median = (values[(n - 1) / 2] as f64 + values[n / 2] as f64) / 2.0;
    Some(json!({"n":n, "min":min, "median":median, "max":values[n-1]}))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn report(receipts: &[Value]) -> Value {
        json!({
            "flowSha256": WORKLOAD.flow_sha,
            "installationSha256": WORKLOAD.manifest_sha,
            "casePackSha256": WORKLOAD.references_sha,
            "models": [{
                "modelSha256": "a".repeat(64),
                "slotSha256": hex_sha256(SLOT.as_bytes()),
                "engine": "llamaCpp",
                "contextTokens": 3072
            }],
            "modelCalls": receipts,
        })
    }

    fn call(ref_name: &str, seq: u64, text: &str, ms: u64) -> Value {
        let trial = WORKLOAD
            .references
            .trials
            .iter()
            .find(|trial| trial.task_ref == ref_name)
            .unwrap();
        let (prompt_sha, prompt_bytes) = &WORKLOAD.prompts[&trial.case];
        json!({
            "seq": seq,
            "caseId": ref_name,
            "taskRefSha256": hex_sha256(ref_name.as_bytes()),
            "nodeSha256": hex_sha256(ref_name.as_bytes()),
            "slotSha256": hex_sha256(SLOT.as_bytes()),
            "modelCallOrdinal": 1,
            "requestPromptSha256": prompt_sha,
            "requestPromptUtf8Bytes": prompt_bytes,
            "finishReason": "stop",
            "failed": false,
            "ms": ms,
            "tokensIn": 66,
            "tokensOut": if text.is_empty() { 0 } else { 4 },
            "modelIo": {
                "maxTokens": OUTPUT_TOKENS,
                "stopSha256": [],
                "maxDuration": {"secs": CALL_TIMEOUT_S, "nanos": 0},
                "response": {"utf8Bytes": text.len(), "sha256": hex_sha256(text.as_bytes())}
            },
            "diagnostics": {
                "prefillMs": ms / 2,
                "generationMs": ms / 4,
                "settings": {"engine": "llama.cpp", "configuredContextTokens": 3072}
            }
        })
    }

    #[test]
    fn scores_receipts_and_retains_only_proven_same_worker_timings() {
        let mut first = call("initial", 8, "Choose option B.", 44);
        first["diagnostics"]["loadMs"] = json!(12);
        first["diagnostics"]["weightVerifyMs"] = json!(18);
        first["diagnostics"]["preparationWaitMs"] = json!(22);
        let mut wrong_size = call("delivery-2", 28, "Choose option B.", 9);
        wrong_size["modelIo"]["response"]["utf8Bytes"] = json!(1);
        let mut length = call("fit-2", 38, "Ask for clarification.", 90);
        length["finishReason"] = json!("length");
        length["tokensOut"] = json!(32);
        let mut timeout = call("fit-3", 48, "Ask for clarification.", 500);
        timeout["finishReason"] = json!("timeout");
        let mut report = report(&[
            first,
            call("delivery-1", 10, "Choose option B.", 7),
            call("fit-1", 20, "Ask for clarification. ", 8),
            wrong_size,
            length,
            timeout,
        ]);
        annotate_report(&mut report, Some(532517120));
        let check = &report["modelCheck"];
        assert_eq!(check["loadReceiptSeq"], 8);
        assert_eq!(check["modelSizeBytes"], 532517120);
        assert_eq!(
            check["outcomes"],
            json!({"exact":2,"different":2,"length":1,"timeout":1,"error":0,"unverified":0,"missing":1})
        );
        assert_eq!(
            check["retainedByCase"]["delivery"]["callMs"],
            json!({"n":2,"min":7,"median":8.0,"max":9})
        );
        assert_eq!(check["retainedByCase"]["fit"]["callMs"]["n"], 1);
        assert_eq!(check["trials"][0]["phase"], "first-worker-call");
    }

    #[test]
    fn unknown_settings_or_workload_cannot_score_and_resume_starts_separately() {
        let mut bad = call("delivery-2", 80, "Choose option B.", 6);
        bad["diagnostics"]["settings"]["configuredContextTokens"] = json!(4096);
        let mut output = report(&[bad, call("delivery-3", 100, "Choose option B.", 9)]);
        output["resumedWorker"] = json!(true);
        annotate_report(&mut output, None);
        let check = &output["modelCheck"];
        assert_eq!(check["outcomes"]["unverified"], 1);
        assert_eq!(check["outcomes"]["exact"], 1);
        assert_eq!(check["trials"][3]["phase"], "first-worker-call");
        assert_eq!(check["trials"][5]["phase"], "unknown");
        assert_eq!(check["retainedByCase"]["delivery"]["successfulCalls"], 0);

        output.as_object_mut().unwrap().remove("modelCheck");
        output["installationSha256"] = json!("a".repeat(64));
        annotate_report(&mut output, None);
        assert!(output["modelCheck"].is_null());
    }

    #[test]
    fn altered_or_unavailable_request_identity_is_unverified() {
        let mut altered_prompt = call("initial", 8, "Choose option B.", 44);
        altered_prompt["requestPromptSha256"] = json!("a".repeat(64));
        altered_prompt["diagnostics"]["loadMs"] = json!(12);
        altered_prompt["diagnostics"]["weightVerifyMs"] = json!(18);
        let mut missing_prompt_bytes = call("delivery-1", 10, "Choose option B.", 9);
        missing_prompt_bytes
            .as_object_mut()
            .unwrap()
            .remove("requestPromptUtf8Bytes");
        let mut altered_stop = call("fit-1", 15, "Ask for clarification.", 7);
        altered_stop["modelIo"]["stopSha256"] = json!(["a".repeat(64)]);
        let mut missing_stop = call("delivery-2", 20, "Choose option B.", 6);
        missing_stop["modelIo"]
            .as_object_mut()
            .unwrap()
            .remove("stopSha256");
        let mut output = report(&[
            altered_prompt,
            missing_prompt_bytes,
            altered_stop,
            missing_stop,
            call("delivery-3", 30, "Choose option B.", 8),
        ]);
        annotate_report(&mut output, None);
        let check = &output["modelCheck"];
        assert_eq!(check["outcomes"]["unverified"], 4);
        assert_eq!(check["outcomes"]["exact"], 1);
        assert!(check["loadReceiptSeq"].is_null());
        assert_eq!(check["retainedByCase"]["delivery"]["successfulCalls"], 0);
    }

    #[test]
    fn impossible_token_frames_are_unverified_and_empty_stop_and_length_are_retained_as_outcomes() {
        let mut oversized = call("initial", 8, "Choose option B.", 6);
        oversized["tokensOut"] = json!(33000);
        let mut impossible = call("delivery-1", 10, "Choose option B.", 7);
        impossible["capacity"] =
            json!({"contextTokens":3072,"contextRemaining":3006,"effectiveMaxTokens":4});
        let mut zero_nonempty = call("fit-1", 20, "Ask for clarification.", 8);
        zero_nonempty["tokensOut"] = json!(0);
        let empty = call("delivery-2", 30, "", 9);
        let mut length = call("fit-2", 40, "Ask for clarification.", 10);
        length["finishReason"] = json!("length");
        length["tokensIn"] = json!(3070);
        length["tokensOut"] = json!(2);
        length["capacity"] =
            json!({"contextTokens":3072,"contextRemaining":2,"effectiveMaxTokens":2});
        let mut output = report(&[oversized, impossible, zero_nonempty, empty, length]);
        annotate_report(&mut output, None);
        assert_eq!(
            output["modelCheck"]["outcomes"],
            json!({"exact":0,"different":1,"length":1,"timeout":0,"error":0,"missing":2,"unverified":3})
        );
    }

    #[test]
    fn embedded_workload_installs_as_versioned_tool_free_graph() {
        let base =
            std::env::temp_dir().join(format!("trollm-hardware-workload-{}", uuid::Uuid::new_v4()));
        let installation = crate::bundle::install_bundle(&base, BUNDLE).unwrap();
        assert!(is_canonical(
            &installation.flow_sha256,
            &installation.installation_sha256
        ));
        assert_eq!(installation.archive_sha256, WORKLOAD.archive_sha);
        assert_eq!(installation.flow_version, 1);
        let setup = crate::bundle::installed_flow_setup(&base, &installation.flow_sha256)
            .unwrap()
            .unwrap();
        let evaluation = setup.diagnostic_evaluation.unwrap();
        assert_eq!(evaluation.case_pack_sha256, WORKLOAD.references_sha);
        assert_eq!(
            evaluation.cases_by_task.len(),
            WORKLOAD.references.trials.len()
        );
        assert!(!installation.bundle_dir.join("references.json").exists());
        assert_eq!(setup.diagnostic_capture, Some(DiagnosticLevel::Receipts));
        fs::remove_dir_all(base).unwrap();
    }

    #[cfg(all(feature = "stub", not(feature = "llama")))]
    #[test]
    fn explicit_check_uses_normal_foreground_run_lifecycle_and_receipts() {
        use std::time::{Duration, Instant};

        let base =
            std::env::temp_dir().join(format!("trollm-hardware-run-{}", uuid::Uuid::new_v4()));
        fs::create_dir_all(&base).unwrap();
        let file = base.join("synthetic.gguf");
        fs::write(&file, b"stub").unwrap();
        let configuration = json!({
            "version": 1,
            "models": {
                "reasoner": {"path":file,"sha256":hex_sha256(b"stub"),"ctx":3072,"temperature":0.2,"topP":0.9}
            },
            "connections": {}
        }).to_string();
        let device = DiagnosticDevice {
            manufacturer: "test".into(),
            model: "stub".into(),
            soc_manufacturer: String::new(),
            soc_model: String::new(),
            android_sdk: 33,
            firmware_build: "stub".into(),
            abi: "x86_64".into(),
            application_id: "com.trollm.app.diagnostic.rc".into(),
            apk_sha256: "a".repeat(64),
            revision: "b".repeat(40),
            build_identity: None,
        };
        let runtime = TrollmRuntime::new(base.to_string_lossy().into_owned(), None).unwrap();
        for application_id in [
            "com.trollm.app.diagnostic",
            "com.trollm.app.diagnostic.trial",
        ] {
            let old_device = DiagnosticDevice {
                application_id: application_id.into(),
                ..device.clone()
            };
            assert!(runtime
                .start_hardware_model_check(configuration.clone(), 4, old_device)
                .is_err());
        }
        assert!(runtime
            .start_hardware_model_check(configuration.clone(), 5, device.clone())
            .is_err());
        let run = runtime
            .start_hardware_model_check(configuration, 4, device)
            .unwrap();
        assert!(runtime.list_flows().unwrap().is_empty());
        assert!(runtime.is_hardware_model_check_run(run.clone()).unwrap());
        let cold_runtime = TrollmRuntime::new(base.to_string_lossy().into_owned(), None).unwrap();
        assert!(cold_runtime
            .is_hardware_model_check_run(run.clone())
            .unwrap());
        let end = Instant::now() + Duration::from_secs(5);
        while runtime.run_worker_active(&run) {
            assert!(Instant::now() < end, "diagnostic worker did not finish");
            std::thread::sleep(Duration::from_millis(10));
        }
        let status = runtime.poll_status(run.clone()).unwrap();
        assert!(matches!(status.phase, crate::RunPhaseApi::Succeeded));
        assert_eq!(
            runtime
                .run_summary(run.clone())
                .unwrap()
                .flow_sha256
                .as_deref(),
            Some(WORKLOAD.flow_sha.as_str())
        );
        let report: Value = serde_json::from_str(
            &runtime
                .read_run_diagnostic(run.clone(), false)
                .unwrap()
                .unwrap(),
        )
        .unwrap();
        assert_eq!(report["modelCalls"].as_array().unwrap().len(), 7);
        assert_eq!(report["modelCheck"]["outcomes"]["unverified"], 7);
        assert_eq!(report["modelCheck"]["outcomes"]["missing"], 0);
        assert_eq!(report["modelCheck"]["modelSizeBytes"], 4);
        assert!(runtime.read_run_diagnostic(run, true).unwrap().is_none());
        fs::remove_dir_all(base).unwrap();
    }
}
