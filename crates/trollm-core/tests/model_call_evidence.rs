mod common;

use serde_json::{json, Value};
use std::path::{Path, PathBuf};
use trollm_core::{
    plan::hex_sha256, ExecutionPlan, Executor, RunDir, RunStatus, SlotMap, TaskRegistry,
};
use trollm_models::{GenerateRequest, GenerateResponse, MockModel, ModelCallTiming, ModelSlot};

fn summary(
    base: &Path,
    response: Option<&str>,
) -> (Executor<MockModel, common::ScriptGateway>, RunDir) {
    summary_with_model(base, MockModel::scripted(response))
}

fn summary_with_model<M: ModelSlot>(
    base: &Path,
    model: M,
) -> (Executor<M, common::ScriptGateway>, RunDir) {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
    let plan =
        ExecutionPlan::from_yaml_file(&root.join("flows/examples/minimal-summary.flow.yaml"))
            .unwrap();
    let tasks =
        TaskRegistry::from_yaml_file(&root.join("flows/tasks/minimal-summary.tasks.yaml")).unwrap();
    let dir = RunDir::under(base);
    let executor = Executor::new(
        plan,
        tasks,
        "The sample costs €9.".into(),
        SlotMap::new().with("coder", model),
        common::ScriptGateway::new(dir.artifacts_dir()),
        dir.clone(),
    )
    .unwrap();
    (executor, dir)
}

struct Temp(PathBuf);
impl Drop for Temp {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.0);
    }
}

fn call(dir: &RunDir) -> Value {
    common::read_events(dir.path())
        .into_iter()
        .find(|e| e["type"] == "model_call")
        .unwrap()
}

#[test]
fn ordinary_success_and_slot_failure_keep_legacy_journal_contract() {
    let base = Temp(common::tmp_dir("model-io-default"));
    for response in [Some("ordinary output"), None] {
        let (mut exec, dir) = summary(&base.0, response);
        let result = exec.run_until_blocked().unwrap();
        assert_eq!(result == RunStatus::Succeeded, response.is_some());
        assert!(exec.take_model_call_capture().is_none());
        let e = call(&dir);
        assert!(e.get("modelIo").is_none() && e.get("taskRef").is_none());
        assert_eq!(e.get("requestPromptSha256").is_some(), response.is_some());
        assert_eq!(e.get("grammarSha256").is_some(), response.is_some());
    }
}

#[test]
fn receipts_do_not_require_text_capture_and_survive_slot_failure() {
    let base = Temp(common::tmp_dir("model-io-receipts"));
    for response in [Some("private synthetic answer"), None] {
        let (mut exec, dir) = summary(&base.0, response);
        exec.set_model_call_receipts(true);
        let result = exec.run_until_blocked().unwrap();
        assert_eq!(result == RunStatus::Succeeded, response.is_some());
        assert!(exec.take_model_call_capture().is_none());
        let e = call(&dir);
        assert!(e["requestPromptSha256"].is_string() && e["grammarSha256"].is_null());
        assert!(e["taskRef"].is_string());
        assert_eq!(e["modelIo"]["format"], "trollm.model-io.v1");
        assert_eq!(
            e["modelIo"]["response"],
            response
                .map(|s| json!({"sha256":hex_sha256(s.as_bytes()),"utf8Bytes":s.len()}))
                .unwrap_or(Value::Null)
        );
        assert!(e["modelIo"]["firstSampledTokenMs"].is_null());
        assert!(!e.to_string().contains("private synthetic answer"));
    }
}

#[test]
fn a_measured_slot_reports_through_the_executor_only_when_requested() {
    struct Timed(MockModel);
    impl ModelSlot for Timed {
        fn generate(&mut self, request: GenerateRequest) -> anyhow::Result<GenerateResponse> {
            self.0.generate(request)
        }

        fn generate_with_timing(
            &mut self,
            request: GenerateRequest,
            timing: Option<&mut ModelCallTiming>,
        ) -> anyhow::Result<GenerateResponse> {
            let timing = timing.expect("the executor requests sampling time only for receipts");
            assert!(timing.first_sampled_token_ms.is_none());
            timing.first_sampled_token_ms = Some(7);
            self.0.generate(request)
        }
    }

    let base = Temp(common::tmp_dir("model-io-measured"));
    for enabled in [false, true] {
        let (mut executor, dir) =
            summary_with_model(&base.0, Timed(MockModel::scripted(["sample"])));
        executor.set_model_call_receipts(enabled);
        assert_eq!(executor.run_until_blocked().unwrap(), RunStatus::Succeeded);
        let record = call(&dir);
        assert_eq!(
            record
                .pointer("/modelIo/firstSampledTokenMs")
                .and_then(Value::as_u64),
            enabled.then_some(7),
        );
    }
}

#[test]
fn bounded_capture_links_to_post_append_event_and_omits_whole_oversize_calls() {
    let base = Temp(common::tmp_dir("model-io-capture"));
    let text = "Sample returned €9.";
    for (budget, retained) in [(1, false), (16384, true)] {
        let (mut exec, dir) = summary(&base.0, Some(text));
        assert!(exec.start_model_call_capture(0, 10).is_err());
        assert!(exec
            .start_model_call_capture(1, 8 * 1024 * 1024 + 1)
            .is_err());
        exec.start_model_call_capture(1, budget).unwrap();
        assert!(exec.start_model_call_capture(1, 10).is_err());
        assert_eq!(exec.run_until_blocked().unwrap(), RunStatus::Succeeded);
        let capture = serde_json::to_value(exec.take_model_call_capture().unwrap()).unwrap();
        assert!(exec.take_model_call_capture().is_none());
        assert_eq!(capture["runId"], dir.run_id());
        assert_eq!(
            capture["calls"].as_array().unwrap().len(),
            usize::from(retained)
        );
        assert_eq!(capture["omittedCalls"], u64::from(!retained));
        let e = call(&dir);
        assert!(e.get("modelIo").is_some());
        if retained {
            let record = &capture["calls"][0];
            assert_eq!(record["eventSeq"], e["seq"]);
            let prompt = record["request"]["prompt"].as_str().unwrap();
            assert!(prompt.contains("€9"));
            assert_eq!(hex_sha256(prompt.as_bytes()), e["requestPromptSha256"]);
            assert_eq!(
                record["request"]["maxDuration"],
                e["modelIo"]["maxDuration"]
            );
            assert_eq!(record["request"]["maxTokens"], e["modelIo"]["maxTokens"]);
            assert_eq!(record["responseText"], text);
        }
    }
}

// This cross-language check is explicit so a normal Rust-only test run does
// not require Python on the host. All data is synthetic and the model is scripted.
#[test]
#[ignore = "portable verifier integration requires python3"]
fn python_verifier_reads_the_actual_rust_wire_format() {
    let base = Temp(common::tmp_dir("model-io-python"));
    let (mut exec, dir) = summary(&base.0, Some("synthetic € reply"));
    exec.start_model_call_capture(2, 16384).unwrap();
    assert_eq!(exec.run_until_blocked().unwrap(), RunStatus::Succeeded);
    let path = base.0.join("synthetic.json");
    let capture = exec.take_model_call_capture().unwrap();
    let wire = serde_json::to_value(capture).unwrap();
    std::fs::write(&path, serde_json::to_vec(&wire).unwrap()).unwrap();
    let sample = &wire["calls"][0];
    let prompt = base.0.join("prompt.txt");
    std::fs::write(&prompt, sample["request"]["prompt"].as_str().unwrap()).unwrap();
    let tool = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../scripts/run_evidence.py");
    let result = std::process::Command::new("python3")
        .arg(tool)
        .arg(dir.events_path())
        .arg("--capture")
        .arg(path)
        .arg("--content")
        .arg(prompt)
        .arg("--list-matches")
        .output()
        .unwrap();
    assert!(
        result.status.success(),
        "{}",
        String::from_utf8_lossy(&result.stderr)
    );
    let counts: Value = serde_json::from_slice(&result.stdout).unwrap();
    assert_eq!(counts["verifiedRequests"], 1);
    assert_eq!(counts["verifiedResponses"], 1);
    assert_eq!(counts["matchedContent"]["promptAndGrammarMatches"], 1);
    assert_eq!(counts["matchedContent"]["responseTextMatches"], 0);
    assert_eq!(counts["matchedContent"]["reconstructableRequests"], 1);
    assert_eq!(
        counts["matchedContent"]["promptAndGrammarEventSeqs"],
        json!([sample["eventSeq"]])
    );
}
