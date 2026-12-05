use serde_json::{json, Value};
use std::{collections::BTreeMap, fs, path::Path};
use trollm_core::plan::hex_sha256;
use trollm_flow_review::{import, tool_requirements::inspect_bundle};

#[test]
fn real_starter_reports_direct_and_model_bindings_by_name() {
    let path = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../../../apps/android/app/src/main/assets/flows/check-total.tar");
    let report = serde_json::to_value(inspect_bundle(&path).unwrap()).unwrap();
    assert_eq!(report["format"], "trollm.tool-requirements.v1");
    assert_eq!(report["entryPlan"], "check-total");
    assert_eq!(report["plans"]["check-total"]["nodes"]["sum"], "sum-cart");
    assert_eq!(report["tasks"]["sum-cart"]["execution"], "model");
    assert!(report["tasks"]["sum-cart"]["tools"]["local.calculate"]["modelFields"].is_null());
    assert_eq!(report["tasks"]["compare-budget"]["execution"], "tool");
    assert_eq!(
        report["tasks"]["compare-budget"]["tools"]["local.calculate"],
        json!({
            "kind": "built-in-local",
            "authoredClass": "read",
            "modelFields": [],
            "fixed": ["operation"],
            "fromInput": ["right"],
            "fromVars": ["left"],
        })
    );
    assert_eq!(report["tasks"]["advise-cart"]["tools"], json!({}));
    let serialized = report.to_string();
    for excluded in [
        "\"add\"",
        "\"budget\"",
        "sum.outputs.calculation.result",
        "prompts/",
        "https://",
    ] {
        assert!(!serialized.contains(excluded), "{excluded} was exposed");
    }
}

#[test]
fn selected_subflows_pool_tasks_and_report_only_authored_data() {
    let files = fixture();
    let mut reversed = files.clone();
    reversed.reverse();
    let temp = tempfile::tempdir().unwrap();
    let first = temp.path().join("first.tar");
    let second = temp.path().join("second.tar");
    fs::write(&first, archive(&files)).unwrap();
    fs::write(&second, archive(&reversed)).unwrap();
    let bytes = serde_json::to_vec(&inspect_bundle(&first).unwrap()).unwrap();
    assert_eq!(
        bytes,
        serde_json::to_vec(&inspect_bundle(&second).unwrap()).unwrap()
    );
    let report: Value = serde_json::from_slice(&bytes).unwrap();
    assert_eq!(
        report["plans"],
        json!({
            "child": {"nodes": {"mutate": "mutate", "repeat": "mutate"}},
            "main": {"nodes": {"choose": "choose"}},
        })
    );
    assert_eq!(
        report["tasks"]["choose"]["tools"]["flow.choose"]["kind"],
        "runtime"
    );
    assert_eq!(
        report["tasks"]["mutate"]["tools"]["records.update"],
        json!({
            "kind": "remote",
            "authoredClass": "mutation",
            "modelFields": ["alpha", "zeta"],
            "fixed": ["value"],
            "fromInput": ["id"],
            "fromVars": ["reference"],
        })
    );
    assert_eq!(
        report["tasks"]["mutate"]["tools"]["rules.lookup"]["authoredClass"],
        "unknown"
    );
    assert!(report["tasks"]["mutate"]["tools"]["rules.lookup"]["modelFields"].is_null());
    assert!(report["tasks"].get("unused").is_none());
    let serialized = report.to_string();
    for excluded in [
        "privileged.unused",
        "bundle-endpoint.example.invalid",
        "secret-input-key",
        "secret.path.0",
        "sensitive-fixture-value",
        "sensitive prompt text",
        "prompt.txt",
    ] {
        assert!(!serialized.contains(excluded), "{excluded} was exposed");
    }
}

#[test]
fn invalid_archives_fail_without_echoing_authored_values() {
    let mut files = fixture();
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("invalid.tar");
    let original = archive(&files);
    let plain_files = import::archive(&original).unwrap();
    let mut tampered = plain_files
        .iter()
        .map(|(name, body)| (name.as_str(), body.as_str()))
        .collect::<Vec<_>>();
    tampered
        .iter_mut()
        .find(|(name, _)| *name == "prompt.txt")
        .unwrap()
        .1 = "modified content";
    fs::write(&path, pack(&tampered)).unwrap();
    let error = inspect_bundle(&path).unwrap_err().to_string();
    assert!(error.contains("manifest-integrity"), "{error}");
    assert!(!error.contains("prompt.txt"), "{error}");

    files
        .iter_mut()
        .find(|(name, _)| *name == "child.flow.yaml")
        .unwrap()
        .1 = INVALID_CHILD;
    fs::write(&path, archive(&files)).unwrap();
    let error = inspect_bundle(&path).unwrap_err().to_string();
    assert!(error.contains("execution-validation"), "{error}");
    assert!(!error.contains("sensitive-missing-reference"), "{error}");

    fs::write(&path, pack(&files)).unwrap();
    assert!(inspect_bundle(&path)
        .unwrap_err()
        .to_string()
        .contains("manifest is required"));
}

fn fixture() -> Vec<(&'static str, &'static str)> {
    vec![
        ("main.flow.yaml", MAIN),
        ("child.flow.yaml", CHILD),
        ("other.flow.yaml", OTHER),
        ("main.tasks.yaml", TASKS),
        ("prompt.txt", "sensitive prompt text"),
    ]
}

fn archive(files: &[(&str, &str)]) -> Vec<u8> {
    let declared: BTreeMap<_, _> = files
        .iter()
        .map(|(path, content)| (*path, hex_sha256(content.as_bytes())))
        .collect();
    let manifest = json!({
        "format": "trollm.flow-bundle.v1",
        "entryFlow": "main.flow.yaml",
        "taskRegistry": "main.tasks.yaml",
        "files": declared.into_iter()
            .map(|(path, sha256)| json!({"path": path, "sha256": sha256}))
            .collect::<Vec<_>>(),
    })
    .to_string();
    let mut members = files.to_vec();
    members.push(("manifest.json", &manifest));
    pack(&members)
}

fn pack(files: &[(&str, &str)]) -> Vec<u8> {
    let mut builder = tar::Builder::new(Vec::new());
    for (path, content) in files {
        let mut header = tar::Header::new_ustar();
        header.set_size(content.len() as u64);
        header.set_mode(0o644);
        header.set_cksum();
        builder
            .append_data(&mut header, path, content.as_bytes())
            .unwrap();
    }
    builder.into_inner().unwrap()
}

const MAIN: &str = r#"
schemaVersion: ledger.execution-plan.v1
id: main
version: 1
limits: {maxSteps: 10, maxReasonerCalls: 0, maxTokensTotal: 100, timeoutS: 30, artifactMaxMb: 1}
onLimit: abort
models: {coder: {ctx: 4096}}
mcp:
  servers: [{name: records, url: "https://bundle-endpoint.example.invalid"}]
  policies: {records.update: {class: mutation}}
entryStep: choose
nodes:
  choose: {kind: task, taskRef: choose, routes: {inspect: each}}
  each:
    kind: foreach
    items: {from: user_input.items}
    itemKey: id
    bindAs: item
    enumeration: snapshot
    ordering: source
    body: {flowRef: child}
    between: {flowRef: child}
    outputs: {results: {collect: body.outputs, indexBy: itemKey}}
    onEmpty: done
    onComplete: done
  done: {kind: end, outcome: succeeded}
"#;

const CHILD: &str = r#"
schemaVersion: ledger.execution-plan.v1
id: child
version: 1
limits: {maxSteps: 10, maxReasonerCalls: 0, maxTokensTotal: 100, timeoutS: 30, artifactMaxMb: 1}
onLimit: abort
models: {coder: {ctx: 4096}}
mcp:
  policies: {rules.lookup: {class: read}}
entryStep: mutate
nodes:
  mutate: {kind: task, taskRef: mutate, onVerified: repeat}
  repeat: {kind: task, taskRef: mutate, onVerified: done}
  done: {kind: end, outcome: succeeded}
"#;

const INVALID_CHILD: &str = r#"
schemaVersion: ledger.execution-plan.v1
id: child
version: 1
limits: {maxSteps: 10, maxReasonerCalls: 0, maxTokensTotal: 100, timeoutS: 30, artifactMaxMb: 1}
onLimit: abort
models: {coder: {ctx: 4096}}
entryStep: invalid
nodes:
  invalid: {kind: task, taskRef: sensitive-missing-reference, onVerified: done}
  done: {kind: end, outcome: succeeded}
"#;

const OTHER: &str = r#"
schemaVersion: ledger.execution-plan.v1
id: other
version: 1
limits: {maxSteps: 10, maxReasonerCalls: 0, maxTokensTotal: 100, timeoutS: 30, artifactMaxMb: 1}
onLimit: abort
models: {coder: {ctx: 4096}}
entryStep: unused
nodes:
  unused: {kind: task, taskRef: unused, onVerified: done}
  done: {kind: end, outcome: succeeded}
"#;

const TASKS: &str = r#"
schemaVersion: ledger.task-registry.v1
id: main
version: 1
tasks:
  choose:
    model: coder
    prompt: prompt.txt
    tools: [flow.choose]
    completion: flow-route
  mutate:
    model: coder
    prompt: prompt.txt
    tools: [records.update, rules.lookup]
    completion: tool-result
    mutations: {idempotency: intent-log, onUncertain: fail-run}
    toolArguments:
      records.update:
        modelFields: [zeta, alpha]
        fixed: {value: sensitive-fixture-value}
        fromInput: {id: secret-input-key}
        fromVars: {reference: secret.path.0}
  unused:
    model: coder
    prompt: prompt.txt
    tools: [privileged.unused]
"#;
