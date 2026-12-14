//! Executes the directly authored summary reference with a scripted MockModel.
//! This fixture checks wiring and output binding, not summary quality or inference.

mod common;

use std::path::Path;
use std::sync::{Arc, Mutex};
use trollm_core::{ExecutionPlan, Executor, RunDir, RunStatus, SlotMap, TaskRegistry};
use trollm_models::{GenerateRequest, GenerateResponse, MockModel, ModelSlot};

struct RecordingModel {
    model: MockModel,
    prompts: Arc<Mutex<Vec<String>>>,
}

struct RequestRecorder {
    model: MockModel,
    requests: Arc<Mutex<Vec<GenerateRequest>>>,
}

impl ModelSlot for RequestRecorder {
    fn generate(&mut self, request: GenerateRequest) -> anyhow::Result<GenerateResponse> {
        self.requests.lock().unwrap().push(request.clone());
        self.model.generate(request)
    }
}

impl ModelSlot for RecordingModel {
    fn generate(&mut self, request: GenerateRequest) -> anyhow::Result<GenerateResponse> {
        self.prompts.lock().unwrap().push(request.prompt.clone());
        self.model.generate(request)
    }
}

#[test]
fn directly_authored_summary_runs_without_tools_or_recording() {
    run_summary_fixture(
        "flows/examples/minimal-summary.flow.yaml",
        "flows/tasks/minimal-summary.tasks.yaml",
    );
}

#[test]
fn shipped_text_summary_starter_runs_without_tools() {
    run_summary_fixture(
        "flows/starters/text-summary/text-summary.flow.yaml",
        "flows/starters/text-summary/text-summary.tasks.yaml",
    );
}

#[test]
fn bitnet_prose_example_keeps_existing_executor_contract() {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
    let plan =
        ExecutionPlan::from_yaml_file(&root.join("flows/examples/bitnet-reasoning.flow.yaml"))
            .expect("BitNet source example loads");
    let registry =
        TaskRegistry::from_yaml_file(&root.join("flows/tasks/bitnet-reasoning.tasks.yaml"))
            .expect("BitNet prose registry and prompt load");
    let generation_timeout = registry.tasks["assess-premise"]
        .generation_timeout_s
        .expect("BitNet example declares a generation deadline");
    assert!(plan.mcp.servers.is_empty());
    assert!(registry.tasks.values().all(|task| task.tools.is_empty()));

    let base = common::tmp_dir(&plan.id);
    let run = RunDir::under(&base);
    let report = "The premise does not provide enough information to decide.";
    let observed = Arc::new(Mutex::new(Vec::new()));
    let model = RequestRecorder {
        model: MockModel::scripted([report]),
        requests: observed.clone(),
    };
    let mut executor = Executor::new(
        plan,
        registry,
        "A person left an umbrella outside.".into(),
        SlotMap::new().with("reasoner", model),
        common::ScriptGateway::new(run.artifacts_dir()),
        run.clone(),
    )
    .expect("example validates with a scripted reasoner");
    assert_eq!(executor.run_until_blocked().unwrap(), RunStatus::Succeeded);
    assert_eq!(
        executor.state().stack[0].vars["assess"]["outputs"]["report"],
        report
    );
    let requests = observed.lock().unwrap();
    assert_eq!(requests.len(), 1);
    assert!(requests[0].grammar_gbnf.is_none());
    assert_eq!(requests[0].max_tokens, 128);
    assert_eq!(
        requests[0].max_duration,
        Some(std::time::Duration::from_secs(generation_timeout))
    );
    drop(executor);
    std::fs::remove_dir_all(base).unwrap();
}

fn run_summary_fixture(flow_path: &str, registry_path: &str) {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
    let plan = ExecutionPlan::from_yaml_file(&root.join(flow_path))
        .expect("directly authored plan loads without sourceBaseline");
    assert!(plan.source_baseline.is_none());
    assert!(plan.mcp.servers.is_empty());
    let registry = TaskRegistry::from_yaml_file(&root.join(registry_path))
        .expect("summary registry and real prompt load");
    assert!(registry.source_baseline.is_none());
    assert!(registry.tasks.values().all(|task| task.tools.is_empty()));

    let base = common::tmp_dir(&plan.id);
    let run = RunDir::under(&base);
    let prompts = Arc::new(Mutex::new(Vec::new()));
    // Scripted fixture response: no real model or factual verification occurs.
    let report = "The team moved the meeting to Friday and will send an agenda.";
    let input = "The meeting is now on Friday. The team will send an agenda beforehand.";
    let model = RecordingModel {
        model: MockModel::scripted([report]),
        prompts: prompts.clone(),
    };
    let mut executor = Executor::new(
        plan,
        registry,
        input.to_string(),
        SlotMap::new().with("coder", model),
        common::ScriptGateway::new(run.artifacts_dir()),
        run.clone(),
    )
    .expect("example validates and constructs");

    assert_eq!(executor.run_until_blocked().unwrap(), RunStatus::Succeeded);
    assert_eq!(
        executor.state().stack[0].vars["summarize"]["outputs"]["report"],
        report
    );
    let requests = prompts.lock().unwrap();
    assert_eq!(requests.len(), 1);
    assert!(requests[0].contains(input), "user_input reaches the model");
    assert!(!requests[0].contains("{{ user_input }}"));
    let events = common::read_events(run.path());
    assert!(!events.iter().any(|event| {
        matches!(
            event["type"].as_str(),
            Some("tool_call_intent" | "tool_call_result")
        )
    }));
    drop(executor);
    std::fs::remove_dir_all(base).unwrap();
}
