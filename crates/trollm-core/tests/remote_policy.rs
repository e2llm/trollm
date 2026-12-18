//! Scripted model choices exercise the runtime-owned remote permission boundary.
mod common;

use std::sync::{Arc, Mutex};
use trollm_core::{ExecutionPlan, Executor, RunDir, RunStatus, SlotMap, TaskRegistry};
use trollm_mcp::{McpGateway, PolicySet};
use trollm_models::{GenerateRequest, GenerateResponse, MockModel, ModelSlot};

const PLAN: &str = r#"
schemaVersion: ledger.execution-plan.v1
id: remote-policy
version: 1
limits: {maxSteps: 12, maxReasonerCalls: 0, maxTokensTotal: 4096, timeoutS: 60, artifactMaxMb: 1}
onLimit: abort
models: {coder: {ctx: 2048}}
mcp:
  servers: [{name: tracker, url: 'https://example.invalid/mcp'}]
  policies:
    local.calculate: {class: read, resultArtifact: calculation}
    tracker.get_issue: {class: read, resultArtifact: issue}
    tracker.close_issue: {class: mutation, passthrough: true}
entryStep: choose
nodes:
  choose:
    kind: task
    taskRef: choose
    routes: {finish: done, remote: remote}
    onVerified: done
    onError: {retry: 2, then: done}
  remote:
    kind: task
    taskRef: remote
    onVerified: done
    onError: {retry: 0, then: done}
  done: {kind: end, outcome: succeeded}
"#;

const REGISTRY: &str = r#"
schemaVersion: ledger.task-registry.v1
tasks:
  choose:
    model: coder
    prompt: task.md
    tools: [local.calculate, tracker.get_issue, flow.choose]
    completion: tool-or-route
    toolArguments:
      tracker.get_issue:
        modelFields: [query]
        fromVars: {id: absent.remote_id}
  remote:
    execution: tool
    tools: [tracker.close_issue]
    completion: tool-result
    mutations: {idempotency: intent-log, onUncertain: fail-run}
    toolArguments:
      tracker.close_issue: {modelFields: [], fixed: {id: 7}}
"#;

struct RecordingModel {
    script: MockModel,
    requests: Arc<Mutex<Vec<GenerateRequest>>>,
}

impl ModelSlot for RecordingModel {
    fn generate(&mut self, request: GenerateRequest) -> anyhow::Result<GenerateResponse> {
        self.requests.lock().unwrap().push(request.clone());
        self.script.generate(request)
    }
}

#[test]
fn local_call_and_authored_route_are_available_while_remote_calls_stop_without_retry() {
    for (reply, denied) in [
        (
            r#"<tool_call>{"server":"local","tool":"calculate","args":{"operation":"add","left":"1","right":"2"}}</tool_call>"#,
            None,
        ),
        (
            r#"<tool_call>{"server":"flow","tool":"choose","args":{"route":"finish"}}</tool_call>"#,
            None,
        ),
        (
            r#"<tool_call>{"server":"flow","tool":"choose","args":{"route":"remote"}}</tool_call>"#,
            Some("tracker.close_issue"),
        ),
        (
            r#"<tool_call>{"server":"tracker","tool":"get_issue","args":{"query":"denied"}}</tool_call>"#,
            Some("tracker.get_issue"),
        ),
    ] {
        let base = common::tmp_dir("remote-policy-choice");
        std::fs::write(base.join("task.md"), "Pick an available route.").unwrap();
        let plan = ExecutionPlan::from_yaml_str(PLAN).unwrap();
        let registry = TaskRegistry::from_yaml_str(REGISTRY, &base).unwrap();
        let run = RunDir::under(&base);
        let policies =
            PolicySet::from_yaml_value(&serde_yaml::to_value(&plan.mcp.policies).unwrap()).unwrap();
        let gateway = McpGateway::new_with_remote_access(
            vec![],
            policies,
            base.join("cache"),
            run.artifacts_dir(),
            None,
            false,
        )
        .unwrap();
        let requests = Arc::new(Mutex::new(Vec::new()));
        let model = RecordingModel {
            script: MockModel::scripted([reply]),
            requests: requests.clone(),
        };
        let mut executor = Executor::new(
            plan,
            registry,
            "".into(),
            SlotMap::new().with("coder", model),
            gateway,
            run.clone(),
        )
        .unwrap();
        let status = executor.run_until_blocked().unwrap();
        match denied {
            Some(tool) => assert!(matches!(status, RunStatus::Failed { reason }
                if reason.starts_with("remote-tools-disabled: ") && reason.contains(tool))),
            None => assert_eq!(status, RunStatus::Succeeded),
        }
        let requests = requests.lock().unwrap();
        assert_eq!(requests.len(), 1);
        let grammar = requests[0].grammar_gbnf.as_ref().unwrap();
        assert!(!grammar.contains("tracker"));
        assert!(!grammar.contains("get_issue"));
        assert!(grammar.contains("calculate"));
        assert!(grammar.contains("choose"));
        assert!(!requests[0].prompt.contains("tracker.get_issue"));
        let events = common::read_events(run.path());
        assert!(!events.iter().any(|e| e["type"] == "tool_call_intent"));
        assert!(!events
            .iter()
            .any(|e| e["type"] == "tool_call_result" && e["server"] == "tracker"));
        assert_eq!(
            events
                .iter()
                .filter(|e| e["policyReason"] == "remote-tools-disabled")
                .count(),
            usize::from(denied.is_some())
        );
        assert!(!events.iter().any(|e| e["key"] == "onError"));
        drop(executor);
        std::fs::remove_dir_all(base).unwrap();
    }
}

#[test]
fn remote_only_required_model_stops_before_generation_but_optional_prose_can_finish() {
    for (allow_noop, proposed_call) in [(false, false), (true, false), (true, true)] {
        let base = common::tmp_dir("remote-policy-prose");
        std::fs::write(base.join("task.md"), "Write a report.").unwrap();
        let plan = ExecutionPlan::from_yaml_str(
            &PLAN.replace("    routes: {finish: done, remote: remote}\n", ""),
        )
        .unwrap();
        let registry = TaskRegistry::from_yaml_str(
            &format!(
                r#"
schemaVersion: ledger.task-registry.v1
tasks:
  choose:
    model: coder
    prompt: task.md
    tools: [tracker.get_issue]
    outputContract:
      allowNoop: {allow_noop}
      outputs: {{report: {{from: model, type: prose}}}}
  remote:
    execution: tool
    tools: [tracker.close_issue]
    completion: tool-result
    mutations: {{idempotency: intent-log, onUncertain: fail-run}}
    toolArguments:
      tracker.close_issue: {{modelFields: [], fixed: {{id: 7}}}}
"#
            ),
            &base,
        )
        .unwrap();
        let run = RunDir::under(&base);
        let policies =
            PolicySet::from_yaml_value(&serde_yaml::to_value(&plan.mcp.policies).unwrap()).unwrap();
        let gateway = McpGateway::new_with_remote_access(
            vec![],
            policies,
            base.join("cache"),
            run.artifacts_dir(),
            None,
            false,
        )
        .unwrap();
        let requests = Arc::new(Mutex::new(Vec::new()));
        let reply = if proposed_call {
            r#"<tool_call>{"server":"tracker","tool":"get_issue","args":{}}</tool_call>"#
        } else {
            "Local report."
        };
        let model = RecordingModel {
            script: MockModel::scripted([reply]),
            requests: requests.clone(),
        };
        let mut executor = Executor::new(
            plan,
            registry,
            "".into(),
            SlotMap::new().with("coder", model),
            gateway,
            run.clone(),
        )
        .unwrap();
        let status = executor.run_until_blocked().unwrap();
        if allow_noop && !proposed_call {
            assert_eq!(status, RunStatus::Succeeded);
        } else {
            assert!(
                matches!(status, RunStatus::Failed { reason } if reason.contains("remote-tools-disabled"))
            );
        }
        let requests = requests.lock().unwrap();
        assert_eq!(requests.len(), usize::from(allow_noop));
        assert!(requests
            .iter()
            .all(|request| request.grammar_gbnf.is_none()));
        drop(executor);
        std::fs::remove_dir_all(base).unwrap();
    }
}

const CHILD_ROOT: &str = r#"
schemaVersion: ledger.execution-plan.v1
id: operator-root
version: 1
limits: {maxSteps: 8, maxReasonerCalls: 0, maxTokensTotal: 0, timeoutS: 60, artifactMaxMb: 1}
onLimit: abort
models: {}
mcp:
  policies:
    local.prepare_worklist: {class: read, resultArtifact: prepared}
    tracker.close_issue: {class: mutation, passthrough: true}
entryStep: prepare
nodes:
  prepare:
    kind: task
    taskRef: prepare
    onVerified: {status: paused, reason: checkpoint, resumeAt: each}
  each:
    kind: foreach
    items: {from: prepare.outputs.worklist.items}
    itemKey: id
    bindAs: item
    enumeration: snapshot
    ordering: source
    body: {flowRef: child}
    outputs: {results: {collect: body.outputs, indexBy: itemKey}}
    onItemOutcome: {failed: done}
    onEmpty: done
    onComplete: done
  done: {kind: end, outcome: succeeded}
"#;
const CHILD: &str = r#"
schemaVersion: ledger.execution-plan.v1
id: child
version: 1
limits: {maxSteps: 2, maxReasonerCalls: 0, maxTokensTotal: 0, timeoutS: 60, artifactMaxMb: 1}
onLimit: abort
models: {}
mcp:
  servers: [{name: tracker, url: 'https://example.invalid/mcp'}]
entryStep: write
nodes:
  write:
    kind: task
    taskRef: write
    onVerified: done
    onError: {retry: 0, then: failed}
  done: {kind: end, outcome: succeeded}
  failed: {kind: end, outcome: failed}
"#;
const CHILD_REGISTRY: &str = r#"
schemaVersion: ledger.task-registry.v1
tasks:
  prepare:
    execution: tool
    completion: tool-result
    tools: [local.prepare_worklist]
    toolArguments:
      local.prepare_worklist:
        modelFields: []
        fixed: {input: '{"context":"test","items":[{"id":7}]}'}
    outputContract:
      outputs: {worklist: {fromArtifact: prepared, format: json, type: object}}
  write:
    execution: tool
    completion: tool-result
    tools: [tracker.close_issue]
    mutations: {idempotency: intent-log, onUncertain: fail-run}
    toolArguments:
      tracker.close_issue: {modelFields: [], fixed: {id: 7}}
"#;

#[test]
fn denied_child_is_terminal_even_if_the_parent_would_recover_and_snapshot_was_lost() {
    for keep_run_ended in [false, true] {
        let base = common::tmp_dir("remote-policy-child");
        let run = RunDir::under(&base);
        let mut plan = ExecutionPlan::from_yaml_str(CHILD_ROOT).unwrap();
        plan.subflows
            .insert("child".into(), ExecutionPlan::from_yaml_str(CHILD).unwrap());
        let registry = TaskRegistry::from_yaml_str(CHILD_REGISTRY, &base).unwrap();
        let policies =
            PolicySet::from_yaml_value(&serde_yaml::to_value(&plan.mcp.policies).unwrap()).unwrap();
        let create_executor = || {
            let gateway = McpGateway::new_with_remote_access(
                vec![],
                policies.clone(),
                base.join("cache"),
                run.artifacts_dir(),
                None,
                false,
            )
            .unwrap();
            Executor::new(
                plan.clone(),
                registry.clone(),
                "".into(),
                SlotMap::<MockModel>::new(),
                gateway,
                run.clone(),
            )
            .unwrap()
        };
        let mut executor = create_executor();
        assert!(matches!(
            executor.run_until_blocked().unwrap(),
            RunStatus::Paused { .. }
        ));
        assert!(run.artifacts_dir().join("prepared.json").exists());
        let checkpoint = Arc::new(Mutex::new(None));
        let observed = checkpoint.clone();
        let snapshot = run.snapshot_path();
        executor.set_event_sink(Arc::new(move |event, _| {
            if event["policyReason"] == "remote-tools-disabled" {
                *observed.lock().unwrap() = Some(std::fs::read(&snapshot).unwrap());
            }
        }));
        let reason = match executor.resume().unwrap() {
            RunStatus::Failed { reason } => reason,
            other => panic!("expected whole-run policy denial, got {other:?}"),
        };
        assert!(reason.contains("write") && reason.contains("tracker.close_issue"));
        drop(executor);
        let events = common::read_events(run.path());
        assert_eq!(
            events
                .iter()
                .filter(|e| e["policyReason"] == "remote-tools-disabled")
                .count(),
            1
        );
        assert!(events
            .iter()
            .any(|e| e["policyReason"] == "remote-tools-disabled"
                && e["attemptContext"]["frameDepth"] == 2));
        assert!(!events.iter().any(|e| e["type"] == "tool_call_intent"));

        // The policy event and optional terminal event survived a simulated
        // outage. Restoring an earlier snapshot must never re-run the child.
        std::fs::write(
            run.snapshot_path(),
            checkpoint.lock().unwrap().as_ref().unwrap(),
        )
        .unwrap();
        if !keep_run_ended {
            let journal = std::fs::read_to_string(run.events_path()).unwrap();
            let restored = journal
                .lines()
                .filter(|line| {
                    let event: serde_json::Value = serde_json::from_str(line).unwrap();
                    event["type"] != "run_ended"
                })
                .map(|line| format!("{line}\n"))
                .collect::<String>();
            std::fs::write(run.events_path(), restored).unwrap();
        }
        let mut reopened = create_executor();
        assert_eq!(reopened.resume().unwrap(), RunStatus::Failed { reason });
        let events = common::read_events(run.path());
        assert_eq!(
            events.iter().filter(|e| e["type"] == "run_ended").count(),
            1
        );
        assert_eq!(
            events
                .iter()
                .filter(|e| e["policyReason"] == "remote-tools-disabled")
                .count(),
            1
        );
        assert!(!events.iter().any(|e| e["type"] == "tool_call_intent"));
        drop(reopened);
        std::fs::remove_dir_all(base).unwrap();
    }
}

#[test]
fn required_remote_artifact_cannot_be_satisfied_by_a_local_grant() {
    for route in [false, true] {
        let base = common::tmp_dir("remote-artifact-policy");
        std::fs::write(base.join("task.md"), "Use an available route.").unwrap();
        let plan_source = if route {
            PLAN.to_owned()
        } else {
            PLAN.replace("    routes: {finish: done, remote: remote}\n", "")
        };
        let plan = ExecutionPlan::from_yaml_str(&plan_source).unwrap();
        let registry_source = REGISTRY.replace(
            "  remote:\n    execution: tool",
            "    outputContract:\n      requireArtifactComplete: [issue]\n  remote:\n    execution: tool",
        );
        let registry_source = if route {
            registry_source
        } else {
            registry_source
                .replace("tool-or-route", "tool-result")
                .replace(", flow.choose", "")
        };
        let registry = TaskRegistry::from_yaml_str(&registry_source, &base).unwrap();
        let run = RunDir::under(&base);
        let policies =
            PolicySet::from_yaml_value(&serde_yaml::to_value(&plan.mcp.policies).unwrap()).unwrap();
        let gateway = McpGateway::new_with_remote_access(
            vec![],
            policies,
            base.join("cache"),
            run.artifacts_dir(),
            None,
            false,
        )
        .unwrap();
        let requests = Arc::new(Mutex::new(Vec::new()));
        let model = RecordingModel {
            script: MockModel::scripted([
                r#"<tool_call>{"server":"flow","tool":"choose","args":{"route":"finish"}}</tool_call>"#,
            ]),
            requests: requests.clone(),
        };
        let mut executor = Executor::new(
            plan,
            registry,
            "".into(),
            SlotMap::new().with("coder", model),
            gateway,
            run.clone(),
        )
        .unwrap();
        let status = executor.run_until_blocked().unwrap();
        if route {
            assert_eq!(status, RunStatus::Succeeded);
        } else {
            assert!(matches!(status, RunStatus::Failed { reason }
                if reason.contains("remote-tools-disabled") && reason.contains("tracker.get_issue")));
        }
        assert_eq!(requests.lock().unwrap().len(), usize::from(route));
        assert!(!run.artifacts_dir().join("issue.json").exists());
        drop(executor);
        std::fs::remove_dir_all(base).unwrap();
    }
}

#[test]
fn denied_call_wins_over_malformed_fences_and_never_reveals_model_supplied_identifiers() {
    const DENIED: &str =
        r#"<tool_call>{"server":"tracker","tool":"get_issue","args":{}}</tool_call>"#;
    const MALFORMED: &str = "<tool_call>{not-json}</tool_call>";
    const UNTRUSTED: &str = r#"<tool_call>{"server":"private-secret\nidentifier","tool":"arbitrary-payload","args":{}}</tool_call>"#;
    for (reply, expected) in [
        (format!("{DENIED}{MALFORMED}"), "tracker.get_issue"),
        (format!("{MALFORMED}{DENIED}"), "tracker.get_issue"),
        (
            format!("{MALFORMED}{UNTRUSTED}"),
            "remote tool outside the authored grants",
        ),
    ] {
        let base = common::tmp_dir("mixed-denied-fences");
        std::fs::write(base.join("task.md"), "Choose a tool.").unwrap();
        let plan = ExecutionPlan::from_yaml_str(PLAN).unwrap();
        let registry = TaskRegistry::from_yaml_str(REGISTRY, &base).unwrap();
        let run = RunDir::under(&base);
        let policies =
            PolicySet::from_yaml_value(&serde_yaml::to_value(&plan.mcp.policies).unwrap()).unwrap();
        let gateway = McpGateway::new_with_remote_access(
            vec![],
            policies,
            base.join("cache"),
            run.artifacts_dir(),
            None,
            false,
        )
        .unwrap();
        let requests = Arc::new(Mutex::new(Vec::new()));
        let model = RecordingModel {
            script: MockModel::scripted([reply]),
            requests: requests.clone(),
        };
        let mut executor = Executor::new(
            plan,
            registry,
            "".into(),
            SlotMap::new().with("coder", model),
            gateway,
            run.clone(),
        )
        .unwrap();
        let reason = match executor.run_until_blocked().unwrap() {
            RunStatus::Failed { reason } => reason,
            other => panic!("denied reply escaped through authored success fallback: {other:?}"),
        };
        assert!(reason.contains("remote-tools-disabled") && reason.contains(expected));
        assert!(!reason.contains("private-secret") && !reason.contains("arbitrary-payload"));
        assert_eq!(
            executor.state().terminal_policy,
            Some(trollm_core::error::TerminalPolicy::RemoteToolsDisabled)
        );
        assert_eq!(requests.lock().unwrap().len(), 1);
        let events = common::read_events(run.path());
        assert!(!events
            .iter()
            .any(|event| event["type"] == "tool_call_result"));
        assert!(!events.iter().any(|event| event["key"] == "onError"));
        assert_eq!(
            events
                .iter()
                .filter(|event| event["policyReason"] == "remote-tools-disabled")
                .count(),
            1
        );
        drop(executor);
        std::fs::remove_dir_all(base).unwrap();
    }
}
