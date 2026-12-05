//! Declared/effective mutation safety with fake effects, no remote services.
mod common;

use anyhow::Result;
use serde_json::json;
use std::path::PathBuf;
use std::sync::{
    atomic::{AtomicUsize, Ordering},
    Arc, Mutex,
};
use trollm_core::{ExecutionPlan, Executor, RunDir, RunStatus, SlotMap, TaskRegistry};
use trollm_mcp::{
    policy::ToolClass, Provenance, ToolCall, ToolDescriptor, ToolGateway, ToolResult,
};
use trollm_models::MockModel;

const PLAN: &str = r#"
schemaVersion: ledger.execution-plan.v1
id: mutation-safety
version: 1
limits: { maxSteps: 10, maxReasonerCalls: 0, maxTokensTotal: 10000, timeoutS: 60, artifactMaxMb: 1 }
onLimit: abort
models: { coder: { ctx: 2048 } }
entryStep: work
nodes:
  work: { kind: task, taskRef: work, onVerified: done }
  done: { kind: end, outcome: succeeded }
"#;
const REGISTRY: &str = r#"
schemaVersion: ledger.task-registry.v1
tasks:
  work:
    model: coder
    prompt: work.md
    tools: [t.write]
    loop: { maxSteps: 4 }
    outputContract:
      outputs: { outcome: { from: model, type: prose } }
"#;
const JOURNAL: &str = "    mutations: { idempotency: intent-log, onUncertain: fail-run }\n";
const CALL: &str = r#"<tool_call>{"server":"t","tool":"write","args":{}}</tool_call>"#;

struct Gateway {
    class: ToolClass,
    effects: Arc<AtomicUsize>,
    observations: Arc<Mutex<Vec<usize>>>,
    run: RunDir,
    lose_response: bool,
}
impl ToolGateway for Gateway {
    fn validate_direct_call(&self, call: &ToolCall) -> Result<()> {
        self.validate_call(call)
    }

    fn tool_class(&self, _: &str, tool: &str) -> ToolClass {
        if tool == "read" {
            ToolClass::Read
        } else {
            self.class
        }
    }
    fn list_tools(&self) -> Result<Vec<ToolDescriptor>> {
        Ok(vec![])
    }
    fn validate_call(&self, _: &ToolCall) -> Result<()> {
        Ok(())
    }
    fn call(&mut self, call: &ToolCall) -> Result<ToolResult> {
        let content_for_model = if call.tool == "read" {
            let count = self.effects.load(Ordering::SeqCst);
            self.observations.lock().unwrap().push(count);
            anyhow::ensure!(call.args["id"] == 7, "fake ticket not found");
            json!({"appliedWrites": count})
        } else {
            if self.class == ToolClass::Mutation {
                let events = common::read_events(self.run.path());
                assert!(
                    events.iter().any(|e| e["type"] == "tool_call_intent"),
                    "durable intent must precede fake effect"
                );
            }
            // The destination changes before the reply is lost.
            self.effects.fetch_add(1, Ordering::SeqCst);
            anyhow::ensure!(
                !self.lose_response,
                "fake service applied write then lost response"
            );
            json!({"ok": true})
        };
        Ok(ToolResult {
            content_for_model,
            artifacts: vec![],
            provenance: Provenance::Live,
        })
    }
}
fn setup(
    plan: ExecutionPlan,
    registry: &str,
    class: ToolClass,
    script: Vec<&str>,
    lose_response: bool,
) -> (
    Result<Executor<MockModel, Gateway>>,
    Arc<AtomicUsize>,
    RunDir,
) {
    let base = common::tmp_dir("mutation-safety");
    std::fs::write(base.join("work.md"), "act").unwrap();
    let run = RunDir::under(&base);
    let effects = Arc::new(AtomicUsize::new(0));
    let result = Executor::new(
        plan,
        TaskRegistry::from_yaml_str(registry, &base).unwrap(),
        String::new(),
        SlotMap::new().with("coder", MockModel::scripted(script)),
        Gateway {
            class,
            effects: effects.clone(),
            observations: Arc::default(),
            run: run.clone(),
            lose_response,
        },
        run.clone(),
    );
    (result, effects, run)
}
fn plan(mutation_policy: bool, retry: bool) -> ExecutionPlan {
    let yaml = if retry {
        PLAN.replace(
            "onVerified: done",
            "onVerified: done, onError: { retry: 1, then: done }",
        )
    } else {
        PLAN.to_string()
    };
    let mut plan = ExecutionPlan::from_yaml_str(&yaml).unwrap();
    if mutation_policy {
        plan.mcp
            .policies
            .insert("t.write".into(), serde_json::json!({"class":"mutation"}));
    }
    plan
}
fn journaled() -> String {
    REGISTRY.replace("    loop:", &format!("{JOURNAL}    loop:"))
}

#[test]
fn mutation_grants_require_journaling_for_root_and_runtime_policy() {
    for (policy, gateway) in [(true, ToolClass::Read), (false, ToolClass::Mutation)] {
        let (result, effects, run) =
            setup(plan(policy, false), REGISTRY, gateway, vec![CALL], false);
        assert!(result
            .err()
            .unwrap()
            .to_string()
            .contains("requires mutations.idempotency=intent-log"));
        assert_eq!(effects.load(Ordering::SeqCst), 0);
        assert!(
            !run.path().exists(),
            "reject before creating execution state"
        );
    }
}

#[test]
fn root_policy_applies_to_nested_subflow_grants() {
    for retry in [false, true] {
        let mut root = plan(true, false);
        root.nodes.remove("work");
        root.entry_step = "done".into();
        let mut parent = plan(false, false);
        parent.id = "parent".into();
        parent.nodes.remove("work");
        parent.entry_step = "done".into();
        let mut child = plan(false, retry);
        child.id = "child".into();
        parent.subflows.insert("child".into(), child);
        root.subflows.insert("parent".into(), parent);
        let registry = if retry { journaled() } else { REGISTRY.into() };
        let (result, effects, _) = setup(root, &registry, ToolClass::Read, vec![CALL], false);
        let error = result.err().unwrap().to_string();
        assert!(error.contains("child"), "{error}");
        assert!(
            error.contains(if retry {
                "automatic onError.retry"
            } else {
                "requires mutations.idempotency=intent-log"
            }),
            "{error}"
        );
        assert_eq!(effects.load(Ordering::SeqCst), 0);
    }
}

#[test]
fn mutation_and_intent_log_grants_reject_retry_even_before_dispatch() {
    for (policy, gateway, journal) in [
        (true, ToolClass::Read, false),
        (false, ToolClass::Mutation, true),
        (false, ToolClass::Read, true),
    ] {
        let registry = if journal {
            journaled()
        } else {
            REGISTRY.into()
        };
        let (result, effects, _) = setup(
            plan(policy, true),
            &registry,
            gateway,
            vec!["malformed pre-dispatch output"],
            false,
        );
        assert!(result
            .err()
            .unwrap()
            .to_string()
            .contains("automatic onError.retry"));
        assert_eq!(effects.load(Ordering::SeqCst), 0);
    }
}

#[test]
fn journaled_write_never_repeats_after_response_loss_or_later_failure() {
    for (lose_response, script) in [
        (true, vec![CALL, CALL]),
        (false, vec![CALL]),
        (false, vec![CALL, "<tool_call>invalid</tool_call>"]),
        (false, vec![CALL, ""]),
    ] {
        let registry = if script.last() == Some(&"") {
            journaled().replace("type: prose", "type: list")
        } else {
            journaled()
        };
        let (result, effects, run) = setup(
            plan(false, false),
            &registry,
            ToolClass::Mutation,
            script,
            lose_response,
        );
        let status = result.unwrap().run_until_blocked().unwrap();
        assert!(matches!(status, RunStatus::Failed { .. }), "{status:?}");
        assert_eq!(effects.load(Ordering::SeqCst), 1);
        let events = common::read_events(run.path());
        assert_eq!(
            events
                .iter()
                .filter(|e| e["type"] == "tool_call_intent")
                .count(),
            1
        );
    }
}

#[test]
fn read_only_retry_survives_pre_dispatch_failure() {
    let (result, effects, _) = setup(
        plan(false, true),
        REGISTRY,
        ToolClass::Read,
        vec!["<tool_call>invalid</tool_call>", CALL, "done"],
        false,
    );
    assert_eq!(
        result.unwrap().run_until_blocked().unwrap(),
        RunStatus::Succeeded
    );
    assert_eq!(effects.load(Ordering::SeqCst), 1);
}

#[test]
fn journaled_mutation_dispatches_once_with_durable_intent() {
    let (result, effects, run) = setup(
        plan(true, false),
        &journaled(),
        ToolClass::Mutation,
        vec![CALL, "done"],
        false,
    );
    assert_eq!(
        result.unwrap().run_until_blocked().unwrap(),
        RunStatus::Succeeded
    );
    assert_eq!(effects.load(Ordering::SeqCst), 1);
    let events = common::read_events(run.path());
    let intent = events
        .iter()
        .find(|e| e["type"] == "tool_call_intent")
        .unwrap();
    let result = events
        .iter()
        .find(|e| e["type"] == "tool_call_result")
        .unwrap();
    assert_eq!(result["intentSeq"], intent["seq"]);
}

const RECOVERY_TASKS: &str = r#"
schemaVersion: ledger.task-registry.v1
tasks:
  work:
    completion: tool-result
    tools: [t.write]
    mutations: { idempotency: intent-log, onUncertain: fail-run }
    toolArguments:
      t.write:
        modelFields: []
        fromInput: { id: id }
  observe:
    execution: tool
    completion: tool-result
    tools: [t.read]
    toolArguments:
      t.read:
        modelFields: []
        fromInput: { id: id }
"#;

#[derive(Clone, Copy, Debug)]
enum Writer {
    Direct,
    Model,
}

impl Writer {
    fn registry(self) -> String {
        let execution = match self {
            Self::Direct => "    execution: tool",
            Self::Model => "    model: coder\n    prompt: work.md\n    loop: { maxSteps: 1 }",
        };
        RECOVERY_TASKS.replace("  work:", &format!("  work:\n{execution}"))
    }
}

const PAUSE_AFTER_ERROR: &str = r#"
  work:
    kind: task
    taskRef: work
    onVerified: done
    onError: { then: { status: paused, reason: Observe before continuing, resumeAt: work } }
"#;
const OBSERVE_THEN_REVISIT: &str = r#"
  work: { kind: task, taskRef: work, onVerified: done, onError: { then: observe } }
  observe: { kind: task, taskRef: observe, onVerified: revisit }
  revisit: { kind: task, taskRef: work, onVerified: done }
"#;
const WRITE_READ_WRITE: &str = r#"
  work: { kind: task, taskRef: work, onVerified: observe }
  observe: { kind: task, taskRef: observe, onVerified: write-again }
  write-again: { kind: task, taskRef: work, onVerified: done }
"#;

struct RecoveryFixture {
    base: PathBuf,
    run: RunDir,
    effects: Arc<AtomicUsize>,
    observations: Arc<Mutex<Vec<usize>>>,
}

impl RecoveryFixture {
    fn new() -> Self {
        let base = common::tmp_dir("mutation-resume");
        std::fs::write(base.join("work.md"), "Act on the explicit ticket.").unwrap();
        Self {
            run: RunDir::under(&base),
            base,
            effects: Arc::default(),
            observations: Arc::default(),
        }
    }

    fn executor(
        &self,
        writer: Writer,
        nodes: &str,
        lose_response: bool,
    ) -> Executor<MockModel, Gateway> {
        let (header, _) = PLAN.split_once("\nnodes:").unwrap();
        let plan = format!("{header}\nnodes:{nodes}  done: {{ kind: end, outcome: succeeded }}\n");
        Executor::new(
            ExecutionPlan::from_yaml_str(&plan).unwrap(),
            TaskRegistry::from_yaml_str(&writer.registry(), &self.base).unwrap(),
            json!({"id": 7}).to_string(),
            SlotMap::new().with("coder", MockModel::scripted([CALL, CALL])),
            Gateway {
                class: ToolClass::Mutation,
                effects: self.effects.clone(),
                observations: self.observations.clone(),
                run: self.run.clone(),
                lose_response,
            },
            self.run.clone(),
        )
        .unwrap()
    }

    fn assert_destination(&self, writes: usize, reads: &[usize], writer: Writer) {
        assert_eq!(
            self.effects.load(Ordering::SeqCst),
            writes,
            "{writer:?} writes"
        );
        assert_eq!(
            *self.observations.lock().unwrap(),
            reads,
            "{writer:?} reads"
        );
        let intents = common::read_events(self.run.path())
            .into_iter()
            .filter(|event| event["type"] == "tool_call_intent")
            .count();
        assert_eq!(intents, writes, "{writer:?} intents");
    }
}

impl Drop for RecoveryFixture {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.base);
    }
}

fn assert_warm_resume_refuses_uncertain_write(writer: Writer) {
    let fixture = RecoveryFixture::new();
    let mut executor = fixture.executor(writer, PAUSE_AFTER_ERROR, true);
    assert!(matches!(
        executor.run_until_blocked().unwrap(),
        RunStatus::Paused { .. }
    ));
    fixture.assert_destination(1, &[], writer);
    for _ in 0..2 {
        let status = executor.resume().unwrap();
        fixture.assert_destination(1, &[], writer);
        assert!(
            matches!(&status, RunStatus::Failed { reason } if reason.contains("uncertain mutation")),
            "{writer:?}: {status:?}"
        );
    }
}

#[test]
fn repeated_warm_resume_does_not_repeat_a_direct_write() {
    assert_warm_resume_refuses_uncertain_write(Writer::Direct);
}

#[test]
fn repeated_warm_resume_does_not_repeat_a_model_selected_write() {
    assert_warm_resume_refuses_uncertain_write(Writer::Model);
}

#[test]
fn repeated_cold_resume_does_not_repeat_a_write_with_lost_reply() {
    for writer in [Writer::Direct, Writer::Model] {
        let fixture = RecoveryFixture::new();
        let mut initial = fixture.executor(writer, PAUSE_AFTER_ERROR, true);
        assert!(matches!(
            initial.run_until_blocked().unwrap(),
            RunStatus::Paused { .. }
        ));
        fixture.assert_destination(1, &[], writer);
        drop(initial);

        for _ in 0..2 {
            let mut restored = fixture.executor(writer, PAUSE_AFTER_ERROR, false);
            let status = restored.resume().unwrap();
            fixture.assert_destination(1, &[], writer);
            assert!(
                matches!(status, RunStatus::Failed { .. }),
                "{writer:?}: {status:?}"
            );
        }
    }
}

fn assert_error_path_observes_without_repeating_write(writer: Writer) {
    let fixture = RecoveryFixture::new();
    let mut executor = fixture.executor(writer, OBSERVE_THEN_REVISIT, true);
    let status = executor.run_until_blocked().unwrap();
    fixture.assert_destination(1, &[1], writer);
    assert!(
        matches!(status, RunStatus::Failed { .. }),
        "{writer:?}: {status:?}"
    );
}

#[test]
fn authored_error_path_can_observe_but_cannot_repeat_a_direct_write() {
    assert_error_path_observes_without_repeating_write(Writer::Direct);
}

#[test]
fn authored_error_path_can_observe_but_cannot_repeat_a_model_selected_write() {
    assert_error_path_observes_without_repeating_write(Writer::Model);
}

#[test]
fn completed_write_and_read_allow_a_new_authored_write() {
    for writer in [Writer::Direct, Writer::Model] {
        let fixture = RecoveryFixture::new();
        let mut executor = fixture.executor(writer, WRITE_READ_WRITE, false);
        assert_eq!(executor.run_until_blocked().unwrap(), RunStatus::Succeeded);
        fixture.assert_destination(2, &[1], writer);
    }
}

fn write_after_known_failure(first_call: &str) -> Vec<serde_json::Value> {
    let (header, _) = PLAN.split_once("\nnodes:").unwrap();
    let nodes = r#"
  work: { kind: task, taskRef: work, onVerified: done, onError: { then: write-once } }
  write-once: { kind: task, taskRef: work, onVerified: done }
  done: { kind: end, outcome: succeeded }
"#;
    let registry = r#"
schemaVersion: ledger.task-registry.v1
tasks:
  work:
    model: coder
    prompt: work.md
    completion: tool-result
    tools: [t.read, t.write]
    mutations: { idempotency: intent-log, onUncertain: fail-run }
    toolArguments:
      t.write: { fixed: { id: 7 } }
"#;
    let (executor, effects, run) = setup(
        ExecutionPlan::from_yaml_str(&format!("{header}\nnodes:{nodes}")).unwrap(),
        registry,
        ToolClass::Mutation,
        vec![first_call, CALL],
        false,
    );
    let mut executor = executor.unwrap();
    let status = executor.run_until_blocked().unwrap();
    assert_eq!(effects.load(Ordering::SeqCst), 1, "{status:?}");
    assert_eq!(status, RunStatus::Succeeded);
    let error = executor.state().stack[0].last_error.as_ref().unwrap();
    assert_eq!(error.node, "work");
    assert_eq!(
        error.mutation_outcome,
        trollm_core::state::MutationOutcome::None
    );
    let events = common::read_events(run.path());
    let writes: Vec<_> = events
        .iter()
        .filter(|e| e["type"] == "tool_call_intent" && e["tool"] == "write")
        .collect();
    assert_eq!(writes.len(), 1);
    assert_eq!(writes[0]["node"], "write-once");
    assert_eq!(writes[0]["args"], json!({"id": 7}));
    let results: Vec<_> = events
        .iter()
        .filter(|e| e["type"] == "tool_call_result")
        .collect();
    assert_eq!(results.len(), 1);
    assert_eq!(results[0]["intentSeq"], writes[0]["seq"]);
    events
}

#[test]
fn failed_journaled_read_allows_the_authored_live_write() {
    let events = write_after_known_failure(
        r#"<tool_call>{"server":"t","tool":"read","args":{"id":8}}</tool_call>"#,
    );
    assert_eq!(
        events
            .iter()
            .filter(|e| e["type"] == "tool_call_intent" && e["tool"] == "read")
            .count(),
        1
    );
    assert!(events.iter().any(|e| e["phase"] == "tool_call"
        && e["detail"]
            .as_str()
            .is_some_and(|detail| detail.contains("fake ticket not found"))));
}

#[test]
fn pre_intent_binding_conflict_allows_the_authored_live_write() {
    let events = write_after_known_failure(
        r#"<tool_call>{"server":"t","tool":"write","args":{"id":8}}</tool_call>"#,
    );
    assert!(!events
        .iter()
        .any(|e| e["type"] == "tool_call_intent" && e["node"] == "work"));
    assert!(events.iter().any(|e| e["type"] == "error"
        && e["detail"]
            .as_str()
            .is_some_and(|detail| detail.contains("conflicts with fixed"))));
}
