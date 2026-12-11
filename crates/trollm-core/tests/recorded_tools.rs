//! Real graph execution with scripted model replies and private tool captures.
mod common;

use anyhow::Result;
use serde_json::{json, Value};
use std::fs;
use std::path::{Path, PathBuf};
use std::process::{Command, Output};
use std::sync::{Arc, Mutex};
use trollm_core::recorded_tools::{RecordedGateway, Recording, ReplayOptions};
use trollm_core::{EventLog, ExecutionPlan, Executor, RunDir, RunStatus, SlotMap, TaskRegistry};
use trollm_mcp::policy::ToolClass;
use trollm_mcp::preparation::{PreparationContext, PreparedCall};
use trollm_mcp::{Provenance, ToolCall, ToolDescriptor, ToolGateway, ToolResult};
use trollm_models::{GenerateRequest, GenerateResponse, MockModel, ModelSlot};

const PLAN: &str = r#"
schemaVersion: ledger.execution-plan.v1
id: recorded-tools-test
version: 1
limits: { maxSteps: 8, maxReasonerCalls: 0, maxTokensTotal: 10000, timeoutS: 60, artifactMaxMb: 1 }
onLimit: abort
models: { coder: { ctx: 2048 } }
mcp: { servers: [{name: tracker, url: 'https://example.invalid/mcp'}] }
entryStep: work
nodes:
  work: { kind: task, taskRef: work, onVerified: done, onError: {retry: 0, then: done} }
  done: { kind: end, outcome: succeeded }
"#;
const TASKS: &str = r#"
schemaVersion: ledger.task-registry.v1
tasks:
  work:
    model: coder
    prompt: work.md
    tools: [tracker.observe]
    loop: {maxSteps: 6}
    outputContract:
      outputs: {report: {from: model, type: prose}}
"#;
const STRING_CALL: &str =
    r#"<tool_call>{"server":"tracker","tool":"observe","args":{"id":"7"}}</tool_call>"#;
const NUMBER_CALL: &str =
    r#"<tool_call>{"server":"tracker","tool":"observe","args":{"id":7}}</tool_call>"#;

#[derive(Default)]
struct Calls {
    prepared: usize,
    dispatched: Vec<Value>,
}

struct FakeTrack {
    run: RunDir,
    calls: Arc<Mutex<Calls>>,
    class: ToolClass,
    fails: bool,
    selected: bool,
}

impl ToolGateway for FakeTrack {
    fn requires_preparation(&self, _: &str, _: &str) -> bool {
        self.selected
    }
    fn tool_class(&self, _: &str, tool: &str) -> ToolClass {
        match tool {
            "read" => ToolClass::Read,
            "write" => ToolClass::Mutation,
            _ => self.class,
        }
    }
    fn list_tools(&self) -> Result<Vec<ToolDescriptor>> {
        Ok(["observe", "read", "write"]
            .into_iter()
            .map(|name| ToolDescriptor {
                server: "tracker".into(),
                name: name.into(),
                input_schema: json!({"type":"object","required":["id"],"additionalProperties":false,
                "properties":{"id":{"type":["number","string"]}}}),
            })
            .collect())
    }
    fn available_tools(&self, grants: &[String]) -> Vec<ToolDescriptor> {
        self.list_tools()
            .unwrap()
            .into_iter()
            .filter(|descriptor| {
                grants.contains(&format!("{}.{}", descriptor.server, descriptor.name))
            })
            .collect()
    }
    fn validate_call(&self, call: &ToolCall) -> Result<()> {
        anyhow::ensure!(
            call.args["id"].is_number() || call.args["id"].is_string(),
            "invalid id"
        );
        Ok(())
    }
    fn prepare_call(
        &mut self,
        _: &ToolCall,
        _: &PreparationContext,
    ) -> Result<Option<PreparedCall>> {
        assert!(
            !self.selected,
            "replay must stop before reaching a selected preparer"
        );
        self.calls.lock().unwrap().prepared += 1;
        Ok(None)
    }
    fn call(&mut self, call: &ToolCall) -> Result<ToolResult> {
        if self.tool_class(&call.server, &call.tool) == ToolClass::Mutation {
            assert!(common::read_events(self.run.path())
                .iter()
                .any(|event| event["type"] == "tool_call_intent" && event["args"] == call.args));
        }
        let mut calls = self.calls.lock().unwrap();
        calls.dispatched.push(call.args.clone());
        anyhow::ensure!(
            !self.fails || call.tool == "read",
            "fixture lost a response after dispatch"
        );
        Ok(ToolResult {
            content_for_model: json!({"ordinal":calls.dispatched.len()}),
            artifacts: vec![],
            provenance: Provenance::Live,
        })
    }
}

struct Model {
    slot: MockModel,
    prompts: Arc<Mutex<Vec<String>>>,
}
impl ModelSlot for Model {
    fn generate(&mut self, request: GenerateRequest) -> Result<GenerateResponse> {
        self.prompts.lock().unwrap().push(request.prompt.clone());
        self.slot.generate(request)
    }
}

struct Fixture {
    root: PathBuf,
    plan: ExecutionPlan,
    tasks: TaskRegistry,
    class: ToolClass,
}

impl Fixture {
    fn new(class: ToolClass) -> Self {
        let root = common::tmp_dir("recorded-tools");
        fs::write(root.join("work.md"), "Inspect this input: {{ user_input }}").unwrap();
        let tasks = if class == ToolClass::Mutation {
            format!("{TASKS}    mutations: {{ idempotency: intent-log, onUncertain: fail-run }}\n")
        } else {
            TASKS.to_owned()
        };
        Self {
            plan: ExecutionPlan::from_yaml_str(PLAN).unwrap(),
            tasks: TaskRegistry::from_yaml_str(&tasks, &root).unwrap(),
            root,
            class,
        }
    }

    fn gateway(&self, run: &RunDir, fails: bool, selected: bool) -> FakeTrack {
        FakeTrack {
            run: run.clone(),
            calls: Arc::default(),
            class: self.class,
            fails,
            selected,
        }
    }

    fn capture(&self, script: &[&str], fails: bool) -> (RunDir, RunStatus) {
        let run = RunDir::under(&self.root);
        let mut executor = Executor::new(
            self.plan.clone(),
            self.tasks.clone(),
            "old input".into(),
            SlotMap::new().with("coder", MockModel::scripted(script.iter().copied())),
            self.gateway(&run, fails, false),
            run.clone(),
        )
        .unwrap();
        executor.enable_tool_recording().unwrap();
        let status = executor.run_until_blocked().unwrap();
        (run, status)
    }

    fn replay(
        &self,
        source: &RunDir,
        script: &[&str],
        options: ReplayOptions,
        selected: bool,
    ) -> (RunStatus, Vec<Value>, Vec<String>, Arc<Mutex<Calls>>) {
        let pin = Recording::journal_sha256(source.path()).unwrap();
        let recording = Recording::load(source.path(), &pin).unwrap();
        let run = RunDir::under(&self.root);
        let live = self.gateway(&run, false, selected);
        let calls = live.calls.clone();
        let gateway = RecordedGateway::new(
            recording,
            live,
            self.plan.mcp.policies.clone(),
            run.clone(),
            options,
        )
        .unwrap();
        let prompts = Arc::new(Mutex::new(Vec::new()));
        let model = Model {
            slot: MockModel::scripted(script.iter().copied()),
            prompts: prompts.clone(),
        };
        let mut executor = Executor::new(
            self.plan.clone(),
            self.tasks.clone(),
            "revised input".into(),
            SlotMap::new().with("coder", model),
            gateway,
            run.clone(),
        )
        .unwrap();
        let status = executor.run_until_blocked().unwrap();
        assert!(executor.resume().is_err());
        let transcript = prompts.lock().unwrap().clone();
        (status, common::read_events(run.path()), transcript, calls)
    }
}

impl Drop for Fixture {
    fn drop(&mut self) {
        fs::remove_dir_all(&self.root).unwrap();
    }
}

#[test]
fn exact_repeated_occurrences_feed_fresh_model_requests_without_discovery_or_dispatch() {
    let mut fixture = Fixture::new(ToolClass::Read);
    fixture
        .plan
        .mcp
        .policies
        .insert("tracker.observe".into(), json!({"class": "read"}));
    let (source, status) = fixture.capture(&[STRING_CALL, STRING_CALL, "old"], false);
    assert_eq!(status, RunStatus::Succeeded);
    let (status, events, prompts, live) = fixture.replay(
        &source,
        &[STRING_CALL, STRING_CALL, "different response"],
        ReplayOptions::default(),
        false,
    );
    assert_eq!(status, RunStatus::Succeeded);
    assert!(prompts[0].contains("revised input"));
    assert!(prompts[1].contains(r#""ordinal":1"#));
    assert!(prompts[2].contains(r#""ordinal":2"#));
    assert_eq!(live.lock().unwrap().prepared, 0);
    assert!(live.lock().unwrap().dispatched.is_empty());
    let sequence: Vec<_> = events
        .iter()
        .filter_map(|event| event["replay"]["sourceEventSeq"].as_u64())
        .collect();
    assert_eq!(sequence.len(), 2);
    assert!(sequence[0] < sequence[1]);
    assert_eq!(
        events[0]["sourceJournalSha256"],
        Recording::journal_sha256(source.path()).unwrap()
    );
    assert!(events
        .iter()
        .any(|event| event["type"] == "tool_call_result" && event["provenance"] == "Recorded"));

    let (stopped, events, _, live) = fixture.replay(
        &source,
        &[STRING_CALL, STRING_CALL, STRING_CALL],
        ReplayOptions::default(),
        false,
    );
    assert!(matches!(stopped, RunStatus::Failed { .. }));
    assert!(events.iter().any(|event| event["detail"]
        .as_str()
        .is_some_and(|text| text.contains("already been consumed"))));
    assert!(live.lock().unwrap().dispatched.is_empty());

    let allowed = ReplayOptions {
        live_tools: ["tracker.observe".to_string()].into(),
        ..ReplayOptions::default()
    };
    let (status, events, _, live) = fixture.replay(
        &source,
        &[STRING_CALL, STRING_CALL, STRING_CALL, "done"],
        allowed,
        false,
    );
    assert_eq!(status, RunStatus::Succeeded);
    assert_eq!(live.lock().unwrap().dispatched.len(), 1);
    assert!(events.iter().any(|e| e["replay"]["mode"] == "live-fallback"
        && e["replay"]["reason"] == "all exact source occurrences have already been consumed"));
}

#[test]
fn a_live_read_permission_requires_an_authored_class_for_a_new_remote_tool() {
    let fixture = Fixture::new(ToolClass::Read);
    let (source, _) = fixture.capture(&["done"], false);
    let allowed = ReplayOptions {
        live_tools: ["tracker.observe".to_string()].into(),
        ..ReplayOptions::default()
    };
    let (status, events, _, live) = fixture.replay(&source, &[STRING_CALL, "done"], allowed, false);
    assert!(matches!(status, RunStatus::Failed { .. }));
    assert!(events.iter().any(|e| e["detail"]
        .as_str()
        .is_some_and(|s| s.contains("declared read policy"))));
    assert!(live.lock().unwrap().dispatched.is_empty());
}

#[test]
fn a_failed_live_validation_records_the_attempt_before_authored_recovery() {
    let mut fixture = Fixture::new(ToolClass::Read);
    fixture
        .plan
        .mcp
        .policies
        .insert("tracker.observe".into(), json!({"class": "read"}));
    let (source, _) = fixture.capture(&[STRING_CALL, "done"], false);
    let allowed = ReplayOptions {
        live_tools: ["tracker.observe".to_string()].into(),
        ..ReplayOptions::default()
    };
    let invalid =
        r#"<tool_call>{"server":"tracker","tool":"observe","args":{"id":true}}</tool_call>"#;
    let (status, events, _, live) = fixture.replay(&source, &[invalid], allowed, false);
    assert_eq!(status, RunStatus::Succeeded);
    let preflight = events
        .iter()
        .find(|e| e["phase"] == "tool_preflight")
        .unwrap();
    assert_eq!(preflight["stage"], "validate");
    assert_eq!(preflight["toolDispatched"], false);
    assert_eq!(preflight["replay"]["mode"], "live-fallback");
    assert!(preflight["replay"]["actualArgsSha256"].is_string());
    assert!(live.lock().unwrap().dispatched.is_empty());
}

#[test]
fn changed_types_stop_before_authored_error_route_and_reuse_requires_an_explicit_policy() {
    let fixture = Fixture::new(ToolClass::Read);
    let (source, _) = fixture.capture(&[STRING_CALL, "old"], false);
    let (status, events, _, live) =
        fixture.replay(&source, &[NUMBER_CALL], ReplayOptions::default(), false);
    assert!(matches!(status, RunStatus::Failed { .. }));
    assert!(events
        .iter()
        .any(|event| event["class"] == "recorded-tool-replay"));
    assert!(!events.iter().any(|event| event["type"] == "transition"));
    assert_eq!(live.lock().unwrap().prepared, 0);
    let (status, events, prompts, live) = fixture.replay(
        &source,
        &[NUMBER_CALL, "replayed"],
        ReplayOptions {
            reuse_previous: true,
            ..ReplayOptions::default()
        },
        false,
    );
    assert_eq!(status, RunStatus::Succeeded);
    assert!(prompts[1].contains(r#""ordinal":1"#));
    let call = events
        .iter()
        .find(|event| event["type"] == "tool_call_result")
        .unwrap();
    assert_eq!(call["replay"]["changedArguments"], true);
    assert_ne!(
        call["replay"]["sourceArgsSha256"],
        call["replay"]["actualArgsSha256"]
    );
    assert!(live.lock().unwrap().dispatched.is_empty());

    let (two, _) = fixture.capture(&[STRING_CALL, STRING_CALL, "old"], false);
    let (status, _, _, _) = fixture.replay(
        &two,
        &[NUMBER_CALL],
        ReplayOptions {
            reuse_previous: true,
            ..ReplayOptions::default()
        },
        false,
    );
    assert!(matches!(status, RunStatus::Failed { .. }));
    let seq = common::read_events(two.path())
        .into_iter()
        .filter(|event| event["type"] == "tool_call_result")
        .nth(1)
        .unwrap()["seq"]
        .as_u64()
        .unwrap();
    let (status, events, prompts, _) = fixture.replay(
        &two,
        &[NUMBER_CALL, "done"],
        ReplayOptions {
            previous_by_tool: [("tracker.observe".into(), seq)].into(),
            ..ReplayOptions::default()
        },
        false,
    );
    assert_eq!(status, RunStatus::Succeeded);
    assert!(prompts[1].contains(r#""ordinal":2"#));
    assert!(events
        .iter()
        .any(|event| event["replay"]["sourceEventSeq"] == seq));
}

#[test]
fn replay_uses_the_new_models_authored_route_and_refuses_the_source_namespace() {
    let mut fixture = Fixture::new(ToolClass::Read);
    let plan = PLAN
        .replace(
            "onVerified: done, onError: {retry: 0, then: done}",
            "routes: {left: done, right: alternate}",
        )
        .replace(
            "  done: { kind: end, outcome: succeeded }",
            "  done: { kind: end, outcome: succeeded }\n  alternate: { kind: end, outcome: succeeded }",
        );
    fixture.plan = ExecutionPlan::from_yaml_str(&plan).unwrap();
    fixture.tasks = TaskRegistry::from_yaml_str(
        r#"
schemaVersion: ledger.task-registry.v1
tasks:
  work:
    model: coder
    prompt: work.md
    tools: [flow.choose]
    completion: flow-route
"#,
        &fixture.root,
    )
    .unwrap();
    let left =
        r#"<tool_call>{"server":"flow","tool":"choose","args":{"route":"left"}}</tool_call>"#;
    let right =
        r#"<tool_call>{"server":"flow","tool":"choose","args":{"route":"right"}}</tool_call>"#;
    let (source, status) = fixture.capture(&[left], false);
    assert_eq!(status, RunStatus::Succeeded);
    let (status, events, _, live) =
        fixture.replay(&source, &[right], ReplayOptions::default(), false);
    assert_eq!(status, RunStatus::Succeeded);
    assert!(events
        .iter()
        .any(|event| event["type"] == "transition" && event["to"] == "alternate"));
    assert!(live.lock().unwrap().dispatched.is_empty());

    let pin = Recording::journal_sha256(source.path()).unwrap();
    let recording = Recording::load(source.path(), &pin).unwrap();
    let refused = RecordedGateway::new(
        recording,
        fixture.gateway(&source, false, false),
        fixture.plan.mcp.policies.clone(),
        source.clone(),
        ReplayOptions::default(),
    );
    assert!(refused.is_err());
    assert_eq!(Recording::journal_sha256(source.path()).unwrap(), pin);
}

#[test]
fn selected_and_uncertain_calls_never_reach_fallback_and_simulated_writes_have_no_real_intent() {
    let fixture = Fixture::new(ToolClass::Mutation);
    let (source, status) = fixture.capture(&[STRING_CALL, "old"], false);
    assert_eq!(status, RunStatus::Succeeded);
    let live_policy = || ReplayOptions {
        live_mutations: ["tracker.observe".into()].into(),
        ..ReplayOptions::default()
    };
    let (status, events, _, calls) =
        fixture.replay(&source, &[STRING_CALL, "fresh"], live_policy(), false);
    assert_eq!(status, RunStatus::Succeeded);
    assert!(events
        .iter()
        .any(|event| event["replay"]["simulatedMutation"] == true
            && event["mutationOutcome"] == "simulated"));
    assert!(!events
        .iter()
        .any(|event| event["type"] == "tool_call_intent"));
    assert!(calls.lock().unwrap().dispatched.is_empty());

    let (status, events, _, calls) =
        fixture.replay(&source, &[NUMBER_CALL, "fresh"], live_policy(), false);
    assert_eq!(status, RunStatus::Succeeded);
    assert!(events
        .iter()
        .any(|event| event["type"] == "tool_call_intent"
            && event["replay"]["mode"] == "live-fallback"));
    assert!(events
        .iter()
        .any(|event| event["provenance"] == "Live" && event["mutationOutcome"] == "returned"));
    assert_eq!(calls.lock().unwrap().dispatched, [json!({"id":7})]);

    let (status, _, _, calls) =
        fixture.replay(&source, &[STRING_CALL, NUMBER_CALL], live_policy(), false);
    assert!(matches!(status, RunStatus::Failed { .. }));
    assert!(calls.lock().unwrap().dispatched.is_empty());
    let (status, _, _, calls) = fixture.replay(&source, &[NUMBER_CALL], live_policy(), true);
    assert!(matches!(status, RunStatus::Failed { .. }));
    assert_eq!(calls.lock().unwrap().prepared, 0);
    let (uncertain, _) = fixture.capture(&[STRING_CALL], true);
    let pin = Recording::journal_sha256(uncertain.path()).unwrap();
    assert_eq!(
        Recording::load(uncertain.path(), &pin).unwrap().summary()["uncertainMutation"],
        true
    );
    let (status, _, _, calls) = fixture.replay(&uncertain, &[NUMBER_CALL], live_policy(), false);
    assert!(matches!(status, RunStatus::Failed { .. }));
    assert_eq!(calls.lock().unwrap().prepared, 0);
}

#[test]
fn an_explicit_mutation_permission_allows_one_real_write_after_historical_reads() {
    let mut fixture = Fixture::new(ToolClass::Read);
    let plan = PLAN.replace(
        "  work: { kind: task, taskRef: work, onVerified: done, onError: {retry: 0, then: done} }",
        "  work: { kind: task, taskRef: read, onVerified: write }\n  write: { kind: task, taskRef: write, onVerified: done }",
    );
    fixture.plan = ExecutionPlan::from_yaml_str(&plan).unwrap();
    fixture.tasks = TaskRegistry::from_yaml_str(
        r#"
schemaVersion: ledger.task-registry.v1
tasks:
  read:
    model: coder
    prompt: work.md
    tools: [tracker.read]
    completion: tool-result
  write:
    model: coder
    prompt: work.md
    tools: [tracker.write]
    completion: tool-result
    mutations: { idempotency: intent-log, onUncertain: fail-run }
"#,
        &fixture.root,
    )
    .unwrap();
    let read = STRING_CALL.replace("observe", "read");
    let changed_read = NUMBER_CALL.replace("observe", "read");
    let write = STRING_CALL.replace("observe", "write");
    let changed_write = NUMBER_CALL.replace("observe", "write");
    let (source, status) = fixture.capture(&[&read, &write], false);
    assert_eq!(status, RunStatus::Succeeded);

    let (status, _, _, calls) = fixture.replay(
        &source,
        &[&read, &changed_write],
        ReplayOptions {
            live_tools: ["tracker.write".into()].into(),
            ..ReplayOptions::default()
        },
        false,
    );
    assert!(matches!(status, RunStatus::Failed { .. }));
    assert_eq!(calls.lock().unwrap().prepared, 0);

    let explicit = || ReplayOptions {
        reuse_previous: true,
        live_mutations: ["tracker.write".into()].into(),
        ..ReplayOptions::default()
    };
    for revised_read in [&read, &changed_read] {
        let (status, events, _, calls) =
            fixture.replay(&source, &[revised_read, &changed_write], explicit(), false);
        assert_eq!(status, RunStatus::Succeeded);
        assert_eq!(calls.lock().unwrap().dispatched, [json!({"id":7})]);
        let intent = events
            .iter()
            .find(|event| event["type"] == "tool_call_intent")
            .unwrap();
        assert_eq!(intent["replay"]["historicalObservations"], true);
        assert_eq!(intent["replay"]["explicitMutationPermission"], true);
        assert!(events
            .iter()
            .any(|event| event["type"] == "tool_call_result"
                && event["replay"]["changedArguments"] == (revised_read == &changed_read)));
    }

    let (uncertain, _) = fixture.capture(&[&read, &write], true);
    let (status, _, _, calls) =
        fixture.replay(&uncertain, &[&read, &changed_write], explicit(), false);
    assert!(matches!(status, RunStatus::Failed { .. }));
    assert_eq!(calls.lock().unwrap().prepared, 0);
}

fn execute_cli(command: &str, options: &[&str]) -> Output {
    Command::new(env!("CARGO_BIN_EXE_trollm-recorded-flow"))
        .arg(command)
        .args(options)
        .output()
        .unwrap()
}
fn successful_json(output: Output) -> Value {
    assert!(
        output.status.success(),
        "{}\n{}",
        String::from_utf8_lossy(&output.stdout),
        String::from_utf8_lossy(&output.stderr)
    );
    serde_json::from_slice(&output.stdout).unwrap()
}

#[test]
fn workstation_cli_replays_a_large_bound_list_accepted_by_the_original_tool() {
    let root = common::tmp_dir("recorded-large-selection");
    let flow = root.join("selection.flow.yaml");
    let tasks = root.join("selection.tasks.yaml");
    let input = root.join("input.json");
    fs::write(
        &flow,
        r#"
schemaVersion: ledger.execution-plan.v1
id: recorded-selection
version: 1
models: {}
limits: {maxSteps: 4, maxReasonerCalls: 0, maxTokensTotal: 0, timeoutS: 60, artifactMaxMb: 1}
onLimit: abort
mcp: {servers: []}
entryStep: select
nodes:
  select: {kind: task, taskRef: select, onVerified: done}
  done: {kind: end, outcome: succeeded}
"#,
    )
    .unwrap();
    fs::write(
        &tasks,
        r#"
schemaVersion: ledger.task-registry.v1
tasks:
  select:
    execution: tool
    completion: tool-result
    tools: [local.select_unique]
    toolArguments:
      local.select_unique:
        modelFields: []
        fromInput: {items: candidates}
        fixed: {field: /id, equals: target, prefix: ''}
"#,
    )
    .unwrap();
    let candidates = json!({"candidates": [
        {"id": "target"}, {"id": "other", "description": "x".repeat(300 * 1024)}
    ]});
    fs::write(&input, candidates.to_string()).unwrap();
    let mut args = vec![
        "--flow",
        flow.to_str().unwrap(),
        "--tasks",
        tasks.to_str().unwrap(),
        "--input",
        input.to_str().unwrap(),
        "--work",
        root.to_str().unwrap(),
    ];
    let original = successful_json(execute_cli("record", &args));
    let source = original["runDirectory"].as_str().unwrap();
    let pin = original["journalSha256"].as_str().unwrap();
    let identity = ["--source", source, "--journal-sha256", pin];
    assert_eq!(
        successful_json(execute_cli("inspect", &identity))["completeResults"],
        1
    );
    args.extend(identity);
    let replay = successful_json(execute_cli("replay", &args));
    assert_eq!(replay["exactRecordedResults"], 1);
    assert_eq!(replay["fallbackResults"], 0);
    fs::remove_dir_all(root).unwrap();
}

#[test]
fn workstation_cli_replays_real_check_total_flow_and_its_overwritten_calculator_artifact() {
    let root = common::tmp_dir("recorded-check-total");
    let starter = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../flows/starters/check-total");
    let flow = starter.join("check-total.flow.yaml");
    let revised_flow = root.join("revised.flow.yaml");
    let revision = fs::read_to_string(&flow).unwrap().replace(
        "taskRef: sum-cart,",
        "taskRef: sum-cart, promptSupplement: Revised prompt, ",
    );
    fs::write(&revised_flow, revision).unwrap();
    let tasks = starter.join("check-total.tasks.yaml");
    let input = root.join("input.json");
    let script = root.join("replies.json");
    fs::write(
        &input,
        r#"{"items":"Two items cost 39.99 and 40.10", "budget":"80"}"#,
    )
    .unwrap();
    let calculate = r#"<tool_call>{"server":"local","tool":"calculate","args":{"right":"40.10","left":"39.99"}}</tool_call>"#;
    fs::write(
        &script,
        json!({"coder":[calculate,"Original report"],"reasoner":["Original advice"]}).to_string(),
    )
    .unwrap();
    let options = |flow: &Path| -> Vec<String> {
        vec![
            "--flow".into(),
            flow.display().to_string(),
            "--tasks".into(),
            tasks.display().to_string(),
            "--input".into(),
            input.display().to_string(),
            "--work".into(),
            root.display().to_string(),
            "--scripted".into(),
            script.display().to_string(),
        ]
    };
    let options1 = options(&flow);
    let source = successful_json(execute_cli(
        "record",
        &options1.iter().map(String::as_str).collect::<Vec<_>>(),
    ));
    let source_path = source["runDirectory"].as_str().unwrap();
    let pin = source["journalSha256"].as_str().unwrap();
    let inspected = successful_json(execute_cli(
        "inspect",
        &["--source", source_path, "--journal-sha256", pin],
    ));
    assert_eq!(inspected["completeResults"], 2);
    let nested = Path::new(source_path).join("unused-work");
    let mut nested_args = options1.iter().map(String::as_str).collect::<Vec<_>>();
    let work_flag = nested_args.iter().position(|a| *a == "--work").unwrap();
    nested_args[work_flag + 1] = nested.to_str().unwrap();
    nested_args.extend(["--source", source_path, "--journal-sha256", pin]);
    assert_eq!(execute_cli("replay", &nested_args).status.code(), Some(2));
    assert!(!nested.exists());
    #[cfg(unix)]
    {
        let alternate = root.join("linked-work");
        fs::create_dir(&alternate).unwrap();
        std::os::unix::fs::symlink(source_path, alternate.join("runs")).unwrap();
        nested_args[work_flag + 1] = alternate.to_str().unwrap();
        let entries_before = fs::read_dir(source_path).unwrap().count();
        assert_eq!(execute_cli("replay", &nested_args).status.code(), Some(2));
        assert_eq!(fs::read_dir(source_path).unwrap().count(), entries_before);
    }
    fs::write(
        &script,
        json!({"coder":[calculate,"Revised report"],"reasoner":["Revised advice"]}).to_string(),
    )
    .unwrap();
    let options2 = options(&revised_flow);
    let mut replay_args = options2.iter().map(String::as_str).collect::<Vec<_>>();
    replay_args.extend(["--source", source_path, "--journal-sha256", pin]);
    let result = successful_json(execute_cli("replay", &replay_args));
    assert_eq!(result["sourceJournalSha256"], pin);
    assert_ne!(source["runId"], result["runId"]);
    assert_eq!(result["exactRecordedResults"], 2);
    assert_eq!(result["fallbackResults"], 0);
    assert_eq!(result["modelCalls"], 3);
    let run_path = Path::new(result["runDirectory"].as_str().unwrap());
    let snapshot: Value =
        serde_json::from_slice(&fs::read(run_path.join("state.snapshot.json")).unwrap()).unwrap();
    assert_eq!(
        snapshot["stack"][0]["vars"]["sum"]["outputs"]["calculation"]["result"],
        "80.09"
    );
    assert_eq!(
        snapshot["stack"][0]["vars"]["compare"]["outputs"]["calculation"]["result"],
        "greater"
    );
    assert_eq!(
        snapshot["stack"][0]["vars"]["report"]["outputs"]["report"],
        "Revised report"
    );
    let report = EventLog::read_all(&run_path.join("events.jsonl")).unwrap();
    assert!(report
        .iter()
        .any(|event| event["type"] == "direct_tool_step"));

    let result_seq = inspected["calls"][0]["resultSeq"].as_u64().unwrap();
    fs::write(
        Path::new(source_path).join(format!("tool-recording/{result_seq}.result.json")),
        b"tampered",
    )
    .unwrap();
    let tampered = execute_cli("replay", &replay_args);
    assert_eq!(tampered.status.code(), Some(2));
    assert!(String::from_utf8_lossy(&tampered.stderr).contains("integrity check"));
    fs::remove_dir_all(root).unwrap();
}
