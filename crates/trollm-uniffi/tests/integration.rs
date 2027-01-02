//! Integration tests for the UniFFI wrapper: bundle install/verify (default
//! features) and — behind `--features stub` — the full run lifecycle with the
//! deterministic stub model.

use std::fmt::Write as _;
use std::path::{Path, PathBuf};

use trollm_uniffi::TrollmRuntime;

// ---------------------------------------------------------------------------
// fixtures

/// Minimal tar (ustar) writer for test bundles.
fn build_tar(files: &[(&str, &[u8])]) -> Vec<u8> {
    let mut out = Vec::new();
    for (name, data) in files {
        let mut header = [0u8; 512];
        header[..name.len()].copy_from_slice(name.as_bytes());
        write_octal(&mut header[100..108], 0o644);
        write_octal(&mut header[108..116], 0);
        write_octal(&mut header[116..124], 0);
        write_octal(&mut header[124..136], data.len() as u64);
        write_octal(&mut header[136..148], 0);
        header[156] = b'0';
        header[257..262].copy_from_slice(b"ustar");
        for b in &mut header[148..156] {
            *b = b' ';
        }
        let sum: u64 = header.iter().map(|b| *b as u64).sum();
        write_octal(&mut header[148..156], sum);
        header[154] = 0;
        header[155] = b' ';
        out.extend_from_slice(&header);
        out.extend_from_slice(data);
        out.extend(std::iter::repeat_n(0u8, (512 - data.len() % 512) % 512));
    }
    out.extend(std::iter::repeat_n(0u8, 1024));
    out
}

fn write_octal(field: &mut [u8], value: u64) {
    let s = format!("{:0>width$}", format!("{value:o}"), width = field.len() - 1);
    field[..s.len()].copy_from_slice(s.as_bytes());
    field[field.len() - 1] = 0;
}

fn sha256_hex(bytes: &[u8]) -> String {
    use sha2::Digest;
    let mut h = sha2::Sha256::new();
    h.update(bytes);
    h.finalize().iter().fold(String::new(), |mut s, b| {
        write!(s, "{b:02x}").unwrap();
        s
    })
}

const GOOD_FLOW: &str = r#"
schemaVersion: ledger.execution-plan.v1
id: hello-flow
version: 1
sourceBaseline: { sha256: "0000000000000000000000000000000000000000000000000000000000000000" }
input:
  promptTemplate: "Greet {{ user_input }}"
limits: { maxSteps: 4, maxReasonerCalls: 2, maxTokensTotal: 10000, timeoutS: 60, artifactMaxMb: 10 }
onLimit: abort
models:
  coder: { ctx: 2048 }
mcp: { servers: [], policies: {} }
entryStep: greet
nodes:
  greet:
    kind: task
    taskRef: greet-task
    onVerified: done
  done: { kind: end, outcome: succeeded }
"#;

const GOOD_REGISTRY: &str = r#"
schemaVersion: ledger.task-registry.v1
id: hello
version: 1
tasks:
  greet-task:
    model: coder
    prompt: prompts/greet.md
    tools: []
    loop: { maxSteps: 1 }
    outputContract:
      outputs: { report: { from: model, type: prose } }
"#;

const GOOD_PROMPT: &str = "Hello {{ user_input }}";

/// A plan whose only task deterministically fails verification under the
/// stub model (tools declared but never called, allowNoop false) and whose
/// onError routes to a persisted pause — the plan-driven pause path.
#[cfg(all(feature = "stub", not(feature = "llama")))]
const PAUSING_FLOW: &str = r#"
schemaVersion: ledger.execution-plan.v1
id: pause-flow
version: 1
sourceBaseline: { sha256: "0000000000000000000000000000000000000000000000000000000000000000" }
input:
  promptTemplate: "Work on {{ user_input }}"
limits: { maxSteps: 4, maxReasonerCalls: 2, maxTokensTotal: 10000, timeoutS: 60, artifactMaxMb: 10 }
onLimit: abort
models:
  coder: { ctx: 2048 }
mcp: { servers: [], policies: {} }
entryStep: work
nodes:
  work:
    kind: task
    taskRef: failing-task
    onVerified: done
    onError: { retry: 0, then: { status: paused, reason: needs-attention } }
  done: { kind: end, outcome: succeeded }
"#;

#[cfg(all(feature = "stub", not(feature = "llama")))]
const PAUSING_REGISTRY: &str = r#"
schemaVersion: ledger.task-registry.v1
id: pauser
version: 1
tasks:
  failing-task:
    model: coder
    prompt: prompts/work.md
    tools: [srv.tool]
    loop: { maxSteps: 1 }
    outputContract:
      outputs: { outcome: { from: model, type: prose } }
"#;

/// flow id != file stem: rejected at install.
const WRONG_NAME_FLOW: &str = r#"
schemaVersion: ledger.execution-plan.v1
id: actual-id
version: 1
sourceBaseline: { sha256: "0000000000000000000000000000000000000000000000000000000000000000" }
limits: { maxSteps: 4, maxReasonerCalls: 2, maxTokensTotal: 10000, timeoutS: 60, artifactMaxMb: 10 }
onLimit: abort
models:
  coder: { ctx: 2048 }
entryStep: greet
nodes:
  greet:
    kind: task
    taskRef: greet-task
    onVerified: done
  done: { kind: end, outcome: succeeded }
"#;

fn manifest(entry_flow: &str, registry: &str, files: &[(&str, &[u8])]) -> Vec<u8> {
    let entries: Vec<String> = files
        .iter()
        .map(|(path, data)| {
            format!(
                "{{ \"path\": \"{path}\", \"sha256\": \"{}\" }}",
                sha256_hex(data)
            )
        })
        .collect();
    format!(
        "{{ \"format\": \"trollm.flow-bundle.v1\", \"entryFlow\": \"{entry_flow}\", \"taskRegistry\": \"{registry}\", \"files\": [{}] }}",
        entries.join(", ")
    )
    .into_bytes()
}

fn good_bundle() -> Vec<u8> {
    bundle_with_good_flow_registry(GOOD_REGISTRY)
}

fn bundle_with_good_flow_registry(registry: &str) -> Vec<u8> {
    let files: Vec<(&str, &[u8])> = vec![
        ("hello-flow.flow.yaml", GOOD_FLOW.as_bytes()),
        ("hello.tasks.yaml", registry.as_bytes()),
        ("prompts/greet.md", GOOD_PROMPT.as_bytes()),
    ];
    let manifest = manifest("hello-flow.flow.yaml", "hello.tasks.yaml", &files);
    let mut all: Vec<(&str, &[u8])> = vec![("manifest.json", &manifest)];
    all.extend(files);
    build_tar(&all)
}

#[cfg(all(feature = "stub", not(feature = "llama")))]
fn pausing_bundle() -> Vec<u8> {
    let files: Vec<(&str, &[u8])> = vec![
        ("pause-flow.flow.yaml", PAUSING_FLOW.as_bytes()),
        ("pauser.tasks.yaml", PAUSING_REGISTRY.as_bytes()),
        ("prompts/work.md", b"Work on {{ user_input }}"),
    ];
    let manifest = manifest("pause-flow.flow.yaml", "pauser.tasks.yaml", &files);
    let mut all: Vec<(&str, &[u8])> = vec![("manifest.json", &manifest)];
    all.extend(files);
    build_tar(&all)
}

fn temp_base(tag: &str) -> PathBuf {
    let dir =
        std::env::temp_dir().join(format!("trollm-uniffi-test-{}-{}", tag, std::process::id()));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(&dir).unwrap();
    dir
}

// ---------------------------------------------------------------------------
// bundle install tests (default features — no model runtime needed)

#[test]
fn install_verifies_and_lists() {
    let base = temp_base("install");
    let rt = TrollmRuntime::new(base.to_string_lossy().to_string(), None).unwrap();

    let result = rt.install_flow_bundle(good_bundle()).unwrap();
    assert_eq!(result.flow_id, "hello-flow");
    assert_eq!(result.flow_version, 1);
    assert_eq!(result.files_verified, 3);
    assert!(result.signature_status.contains("not-verified"));

    // §8 canonical pin + materialized bundle dir.
    let sha = &result.flow_sha256;
    assert!(base
        .join("trollm/flows")
        .join(format!("{sha}.flow.yaml"))
        .exists());
    assert!(base
        .join("trollm/bundles")
        .join(sha)
        .join("hello-flow.flow.yaml")
        .exists());
    assert!(base
        .join("trollm/bundles")
        .join(sha)
        .join("prompts/greet.md")
        .exists());
    let canonical =
        std::fs::read(base.join("trollm/flows").join(format!("{sha}.flow.yaml"))).unwrap();
    assert_eq!(sha256_hex(&canonical), *sha);

    let flows = rt.list_flows().unwrap();
    assert_eq!(flows.len(), 1);
    assert_eq!(flows[0].id, "hello-flow");
    assert_eq!(&flows[0].sha256, sha);

    // Idempotent reinstall of the identical bundle.
    rt.install_flow_bundle(good_bundle()).unwrap();
}

#[test]
fn install_bundle_without_source_baseline_preserves_raw_identity() {
    let base = temp_base("optional-provenance");
    let rt = TrollmRuntime::new(base.to_string_lossy().to_string(), None).unwrap();
    let flow = GOOD_FLOW.replace("sourceBaseline: { sha256: \"0000000000000000000000000000000000000000000000000000000000000000\" }\n", "");
    let files: Vec<(&str, &[u8])> = vec![
        ("hello-flow.flow.yaml", flow.as_bytes()),
        ("hello.tasks.yaml", GOOD_REGISTRY.as_bytes()),
        ("prompts/greet.md", GOOD_PROMPT.as_bytes()),
    ];
    let manifest = manifest("hello-flow.flow.yaml", "hello.tasks.yaml", &files);
    let mut all: Vec<(&str, &[u8])> = vec![("manifest.json", &manifest)];
    all.extend(files);
    let bundle = build_tar(&all);
    let installed = rt.install_flow_bundle(bundle.clone()).unwrap();
    let expected_sha = sha256_hex(flow.as_bytes());
    assert_eq!(installed.flow_sha256, expected_sha);
    assert_eq!(installed.files_verified, 3);
    let pin = base
        .join("trollm/flows")
        .join(format!("{expected_sha}.flow.yaml"));
    assert_eq!(std::fs::read(pin).unwrap(), flow.as_bytes());
    let flows = rt.list_flows().unwrap();
    assert_eq!(flows.len(), 1);
    assert_eq!(flows[0].sha256, expected_sha);
    assert_eq!(
        rt.install_flow_bundle(bundle).unwrap().flow_sha256,
        expected_sha
    );
}

#[test]
fn flow_has_declared_model_slots_without_setup() {
    let base = temp_base("model-slot-metadata");
    let rt = TrollmRuntime::new(base.to_string_lossy().to_string(), None).unwrap();
    let direct = include_str!("../../../flows/examples/direct-calculation.flow.yaml");
    let registry = include_bytes!("../../../flows/tasks/direct-calculation.tasks.yaml");
    for (models, expected) in [("{}", false), ("{coder: {ctx: 2048}}", true)] {
        let flow = direct.replace("models: {}", &format!("models: {models}"));
        let files = [
            ("direct-calculation.flow.yaml", flow.as_bytes()),
            ("direct-calculation.tasks.yaml", registry.as_slice()),
        ];
        let manifest = manifest(
            "direct-calculation.flow.yaml",
            "direct-calculation.tasks.yaml",
            &files,
        );
        let mut all = vec![("manifest.json", manifest.as_slice())];
        all.extend(files);
        let installed = rt.install_flow_bundle(build_tar(&all)).unwrap();
        assert!(rt
            .flow_setup(installed.flow_sha256.clone())
            .unwrap()
            .is_none());
        assert_eq!(
            rt.flow_has_declared_model_slots(installed.flow_sha256, None)
                .unwrap(),
            expected,
        );
    }
    let modeled = rt.install_flow_bundle(good_bundle()).unwrap();
    assert!(rt
        .flow_has_declared_model_slots(modeled.flow_sha256, None)
        .unwrap());
    assert!(!rt.has_active_run());
    assert!(std::fs::read_dir(base.join("trollm/runs"))
        .unwrap()
        .next()
        .is_none());
    std::fs::remove_dir_all(base).unwrap();
}

#[test]
fn flow_has_declared_model_slots_follows_verified_children_and_source_identity() {
    let base = temp_base("model-slot-children");
    let rt = TrollmRuntime::new(base.to_string_lossy().to_string(), None).unwrap();
    let root = br#"
schemaVersion: ledger.execution-plan.v1
id: collect
version: 1
limits: {maxSteps: 10, maxReasonerCalls: 0, maxTokensTotal: 10, timeoutS: 30, artifactMaxMb: 1}
onLimit: abort
models: {}
entryStep: each
nodes:
  each:
    kind: foreach
    items: {from: items}
    itemKey: id
    bindAs: item
    enumeration: snapshot
    ordering: source
    body: {flowRef: item}
    between: {flowRef: separator}
    outputs: {results: {collect: body.outputs, indexBy: itemKey}}
    onEmpty: done
    onComplete: done
  done: {kind: end, outcome: succeeded}
"#;
    let child = |id, declares_model| {
        let models = if declares_model {
            "{coder: {ctx: 2048}}"
        } else {
            "{}"
        };
        format!(
            r#"
schemaVersion: ledger.execution-plan.v1
id: {id}
version: 1
limits: {{maxSteps: 1, maxReasonerCalls: 0, maxTokensTotal: 10, timeoutS: 30, artifactMaxMb: 1}}
onLimit: abort
models: {models}
entryStep: done
nodes:
  done: {{kind: end, outcome: succeeded}}
"#
        )
    };
    for (body_model, between_model) in [(false, false), (true, false), (false, true)] {
        let item = child("item", body_model);
        let separator = child("separator", between_model);
        let files = [
            ("collect.flow.yaml", root.as_slice()),
            ("item.flow.yaml", item.as_bytes()),
            ("separator.flow.yaml", separator.as_bytes()),
            ("hello.tasks.yaml", GOOD_REGISTRY.as_bytes()),
            ("prompts/greet.md", GOOD_PROMPT.as_bytes()),
        ];
        let manifest = manifest("collect.flow.yaml", "hello.tasks.yaml", &files);
        let mut all = vec![("manifest.json", manifest.as_slice())];
        all.extend(files);
        let archive = build_tar(&all);
        let installed = rt.install_source_bundle(archive.clone()).unwrap();
        let root = installed.flow_sha256;
        let source = Some(installed.installation_sha256);
        assert_eq!(
            rt.flow_has_declared_model_slots(root.clone(), source.clone())
                .unwrap(),
            body_model || between_model,
        );
        let child_pin = sha256_hex(item.as_bytes());
        assert!(rt
            .flow_has_declared_model_slots(child_pin.clone(), source.clone())
            .is_err());
        assert!(rt
            .flow_has_declared_model_slots("../collect".into(), source)
            .is_err());
        assert!(rt
            .flow_has_declared_model_slots(root.clone(), Some("../revision".into()))
            .is_err());
        if body_model {
            let normal = rt.install_flow_bundle(archive).unwrap();
            assert!(rt
                .flow_has_declared_model_slots(root.clone(), None)
                .unwrap());
            assert!(rt
                .list_flows()
                .unwrap()
                .iter()
                .any(|listed| listed.sha256 == child_pin));
            assert!(rt.flow_has_declared_model_slots(child_pin, None).is_err());
            std::fs::write(
                Path::new(&normal.bundle_dir).join("item.flow.yaml"),
                b"modified",
            )
            .unwrap();
            assert!(rt.flow_has_declared_model_slots(root, None).is_err());
        }
    }
    std::fs::remove_dir_all(base).unwrap();
}

#[test]
fn direct_only_bundle_installs_and_runs_without_prompts_weights_or_model_backend() {
    use std::time::{Duration, Instant};
    use trollm_uniffi::RunPhaseApi;

    let base = temp_base("direct-only");
    let rt = TrollmRuntime::new(base.to_string_lossy().to_string(), None).unwrap();
    let setup = br#"{"format":"trollm.flow-setup.v1","title":"Add two amounts","models":{},"connections":{}}"#;
    let flow = format!(
        r#"
schemaVersion: ledger.execution-plan.v1
id: direct-only
version: 1
setup: {{path: setup.json, sha256: "{}"}}
limits: {{maxSteps: 1, maxReasonerCalls: 0, maxTokensTotal: 0, timeoutS: 30, artifactMaxMb: 1}}
onLimit: abort
models: {{}}
mcp:
  policies:
    local.calculate: {{class: read, resultArtifact: calculation}}
entryStep: calculate
nodes:
  calculate: {{kind: task, taskRef: add, onVerified: done}}
  done: {{kind: end, outcome: succeeded}}
"#,
        sha256_hex(setup)
    );
    let registry = br#"
schemaVersion: ledger.task-registry.v1
tasks:
  add:
    execution: tool
    completion: tool-result
    tools: [local.calculate]
    toolArguments:
      local.calculate:
        modelFields: []
        fixed: {operation: add, left: '39.99', right: '40.10'}
    outputContract:
      outputs: {calculation: {fromArtifact: calculation, format: json, type: object}}
      requireArtifactComplete: [calculation]
"#;
    let files: Vec<(&str, &[u8])> = vec![
        ("direct-only.flow.yaml", flow.as_bytes()),
        ("direct-only.tasks.yaml", registry),
        ("setup.json", setup),
    ];
    let manifest = manifest("direct-only.flow.yaml", "direct-only.tasks.yaml", &files);
    let mut all = vec![("manifest.json", manifest.as_slice())];
    all.extend(files);
    let installed = rt.install_flow_bundle(build_tar(&all)).unwrap();
    assert_eq!(installed.files_verified, 3);
    let setup: serde_json::Value = serde_json::from_str(
        &rt.flow_setup(installed.flow_sha256.clone())
            .unwrap()
            .unwrap(),
    )
    .unwrap();
    assert_eq!(setup["models"], serde_json::json!({}));

    for configured in [false, true] {
        let run_id = if configured {
            rt.start_run_configured(
                installed.flow_sha256.clone(),
                String::new(),
                r#"{"version":1,"models":{},"connections":{}}"#.into(),
            )
        } else {
            rt.start_run(installed.flow_sha256.clone(), String::new())
        }
        .unwrap();
        let deadline = Instant::now() + Duration::from_secs(5);
        loop {
            let status = rt.poll_status(run_id.clone()).unwrap();
            if !matches!(status.phase, RunPhaseApi::Running) && !status.worker_active {
                assert!(matches!(status.phase, RunPhaseApi::Succeeded), "{status:?}");
                break;
            }
            assert!(Instant::now() < deadline, "direct-only run did not finish");
            std::thread::sleep(Duration::from_millis(10));
        }
        let events = rt.tail_events(run_id.clone(), 0).unwrap();
        assert!(!events.iter().any(|event| event.event_type == "model_call"));
        assert_eq!(
            events
                .iter()
                .filter(|event| event.event_type == "direct_tool_step")
                .count(),
            1
        );
        assert_eq!(
            events
                .iter()
                .filter(|event| event.event_type == "tool_call_result")
                .count(),
            1
        );
        let result: serde_json::Value = serde_json::from_slice(
            &std::fs::read(
                base.join("trollm/runs")
                    .join(run_id)
                    .join("artifacts/calculation.json"),
            )
            .unwrap(),
        )
        .unwrap();
        assert_eq!(result["result"], "80.09");
    }
    assert_eq!(
        std::fs::read_dir(base.join("trollm/models"))
            .unwrap()
            .count(),
        0
    );
}

#[test]
fn reinstall_repairs_missing_and_corrupt_discovery_pins() {
    let base = temp_base("repair-pins");
    let rt = TrollmRuntime::new(base.to_string_lossy().to_string(), None).unwrap();
    let installed = rt.install_flow_bundle(good_bundle()).unwrap();
    let flow_pin = base
        .join("trollm/flows")
        .join(format!("{}.flow.yaml", installed.flow_sha256));
    let task_pin = base.join("trollm/tasks").join(format!(
        "{}.tasks.yaml",
        sha256_hex(GOOD_REGISTRY.as_bytes())
    ));
    // Each state can remain after bundle publication but before pin publication.
    for missing_flow in [true, false] {
        if missing_flow {
            std::fs::remove_file(&flow_pin).unwrap();
        } else {
            std::fs::write(&flow_pin, b"partial flow pin").unwrap();
        }
        std::fs::write(&task_pin, b"partial task pin").unwrap();
        let restored = rt.install_flow_bundle(good_bundle()).unwrap();
        assert!(restored.signature_status.contains("not-verified"));
        assert_eq!(std::fs::read(&flow_pin).unwrap(), GOOD_FLOW.as_bytes());
        assert_eq!(std::fs::read(&task_pin).unwrap(), GOOD_REGISTRY.as_bytes());
        assert_eq!(rt.list_flows().unwrap().len(), 1);
    }
}

fn bundle_with_prompt(registry_path: &str, prompt: &str) -> Vec<u8> {
    let registry =
        GOOD_REGISTRY.replace("prompts/greet.md", &serde_json::to_string(prompt).unwrap());
    let files: Vec<(&str, &[u8])> = vec![
        ("hello-flow.flow.yaml", GOOD_FLOW.as_bytes()),
        (registry_path, registry.as_bytes()),
        ("prompts/greet.md", GOOD_PROMPT.as_bytes()),
    ];
    let manifest = manifest("hello-flow.flow.yaml", registry_path, &files);
    let mut all: Vec<(&str, &[u8])> = vec![("manifest.json", &manifest)];
    all.extend(files);
    build_tar(&all)
}

#[test]
fn prompts_must_resolve_to_verified_bundle_members() {
    let base = temp_base("prompt-boundary");
    let rt = TrollmRuntime::new(base.to_string_lossy().to_string(), None).unwrap();
    let external = base.join("trollm/bundles/external.md");
    std::fs::write(&external, b"outside the verified bundle").unwrap();
    for prompt in [
        "../external.md",
        external.to_str().unwrap(),
        "manifest.json",
    ] {
        let err = rt
            .install_flow_bundle(bundle_with_prompt("hello.tasks.yaml", prompt))
            .unwrap_err();
        assert!(err.to_string().contains("bundle"), "{err}");
        assert!(rt.list_flows().unwrap().is_empty());
    }
    // Relative traversal inside the verified root remains portable and valid.
    rt.install_flow_bundle(bundle_with_prompt(
        "registries/hello.tasks.yaml",
        "../prompts/greet.md",
    ))
    .unwrap();
    assert_eq!(rt.list_flows().unwrap().len(), 1);
}

#[test]
fn subflows_must_resolve_to_verified_bundle_members() {
    let base = temp_base("subflow-boundary");
    let rt = TrollmRuntime::new(base.to_string_lossy().to_string(), None).unwrap();
    std::fs::write(
        base.join("trollm/bundles/external.flow.yaml"),
        GOOD_FLOW.replace("id: hello-flow", "id: ../external"),
    )
    .unwrap();
    let flow = GOOD_FLOW.replace(
        "    taskRef: greet-task",
        "    taskRef: greet-task\n    body: { flowRef: ../external }",
    );
    let files: Vec<(&str, &[u8])> = vec![
        ("hello-flow.flow.yaml", flow.as_bytes()),
        ("hello.tasks.yaml", GOOD_REGISTRY.as_bytes()),
        ("prompts/greet.md", GOOD_PROMPT.as_bytes()),
    ];
    let manifest = manifest("hello-flow.flow.yaml", "hello.tasks.yaml", &files);
    let mut all: Vec<(&str, &[u8])> = vec![("manifest.json", &manifest)];
    all.extend(files);
    let err = rt.install_flow_bundle(build_tar(&all)).unwrap_err();
    assert!(
        err.to_string().contains("outside the verified manifest"),
        "{err}"
    );
    assert!(rt.list_flows().unwrap().is_empty());
}

#[cfg(any(feature = "stub", feature = "llama"))]
#[test]
fn startup_rechecks_installed_prompt_integrity() {
    let base = temp_base("startup-integrity");
    let rt = TrollmRuntime::new(base.to_string_lossy().to_string(), None).unwrap();
    let installed = rt.install_flow_bundle(good_bundle()).unwrap();
    std::fs::write(
        base.join("trollm/bundles")
            .join(&installed.flow_sha256)
            .join("prompts/greet.md"),
        b"modified",
    )
    .unwrap();
    let err = rt
        .start_run(installed.flow_sha256, "hello".into())
        .unwrap_err();
    assert!(err.to_string().contains("sha256 mismatch"), "{err}");
}

#[cfg(feature = "llama")]
#[test]
fn llama_selection_without_weights_fails_asynchronously_even_with_stub_enabled() {
    for manifest_present in [false, true] {
        let base = temp_base("llama-absent-weights");
        let rt = TrollmRuntime::new(base.to_string_lossy().to_string(), None).unwrap();
        let flow = rt.install_flow_bundle(good_bundle()).unwrap();
        if manifest_present {
            // Reach first-use verification, beyond legacy metadata capture. A
            // mistaken stub selection would succeed instead of rejecting the
            // absent native weights. No GGUF or native context is needed.
            let models = base.join("trollm/models");
            std::fs::create_dir_all(&models).unwrap();
            std::fs::write(models.join("coder.gguf.sha256"), "0".repeat(64)).unwrap();
        }
        let id = rt.start_run(flow.flow_sha256, "hello".into()).unwrap();
        let deadline = std::time::Instant::now() + std::time::Duration::from_secs(5);
        loop {
            let status = rt.poll_status(id.clone()).unwrap();
            match status.phase {
                trollm_uniffi::RunPhaseApi::Failed { reason } => {
                    assert!(
                        status.final_report.is_none(),
                        "failure fabricated a final report"
                    );
                    let events = rt.tail_events(id.clone(), 0).unwrap();
                    assert!(
                        events.iter().all(|event| {
                            event.event_type != "tool_call_intent"
                                && event.event_type != "tool_call_result"
                        }),
                        "unexpected tool dispatch: {events:?}"
                    );
                    if manifest_present {
                        assert_eq!(reason, "model-error");
                        assert!(
                            events.iter().any(|event| {
                                if event.event_type != "error" {
                                    return false;
                                }
                                let fields: serde_json::Value =
                                    serde_json::from_str(&event.json).unwrap();
                                fields["class"] == "model-error"
                                    && fields["node"] == "greet"
                                    && fields["detail"].as_str().is_some_and(|detail| {
                                        detail.contains("no weights for model slot 'coder'")
                                            && detail.contains("coder.gguf")
                                    })
                            }),
                            "missing first-use weights diagnostic: {events:?}"
                        );
                        let model_calls: Vec<serde_json::Value> = events
                            .iter()
                            .filter(|event| event.event_type == "model_call")
                            .map(|event| serde_json::from_str(&event.json).unwrap())
                            .collect();
                        assert_eq!(
                            model_calls.len(),
                            1,
                            "unexpected model attempts: {events:?}"
                        );
                        let failed = &model_calls[0];
                        assert_eq!(failed["failed"], true);
                        assert_eq!(failed["slot"], "coder");
                        assert_eq!(failed["node"], "greet");
                        assert_eq!(failed["modelCallOrdinal"], 1);
                        assert!(failed["ms"].as_u64().is_some());
                        // Verification was entered, but absent weights never
                        // loaded a native context or produced a model response.
                        for field in ["tokensIn", "tokensOut", "finishReason"] {
                            assert_eq!(
                                failed.get(field),
                                Some(&serde_json::Value::Null),
                                "{field}"
                            );
                        }
                        let diagnostics = &failed["diagnostics"];
                        assert_eq!(diagnostics["totalMs"], failed["ms"]);
                        assert!(diagnostics["weightVerifyMs"].as_u64().is_some());
                        for field in ["loadMs", "prepareMs", "prefillMs", "generationMs"] {
                            assert_eq!(
                                diagnostics.get(field),
                                Some(&serde_json::Value::Null),
                                "{field}"
                            );
                        }
                    } else {
                        assert!(
                            reason.contains("no SHA-256 manifest for model slot 'coder'"),
                            "{reason}"
                        );
                        // Missing metadata fails during worker setup, before
                        // executor/model entry, so even a failed call is absent.
                        assert!(
                            events.is_empty(),
                            "unexpected execution before manifest capture: {events:?}"
                        );
                    }
                    break;
                }
                trollm_uniffi::RunPhaseApi::Running => {}
                other => panic!("unexpected phase: {other:?}"),
            }
            assert!(
                std::time::Instant::now() < deadline,
                "worker did not fail without weights"
            );
            std::thread::sleep(std::time::Duration::from_millis(10));
        }
    }
}

#[test]
fn install_rejects_tampered_file() {
    let base = temp_base("tampered");
    let rt = TrollmRuntime::new(base.to_string_lossy().to_string(), None).unwrap();
    let mut bundle = good_bundle();
    // Flip a byte inside the flow file's data block. Layout: manifest header
    // (512) + manifest data blocks, then the flow header (512) + flow data.
    let manifest_len = manifest(
        "hello-flow.flow.yaml",
        "hello.tasks.yaml",
        &[
            ("hello-flow.flow.yaml", GOOD_FLOW.as_bytes()),
            ("hello.tasks.yaml", GOOD_REGISTRY.as_bytes()),
            ("prompts/greet.md", GOOD_PROMPT.as_bytes()),
        ],
    )
    .len();
    let flow_data_offset = 512 + 512 * manifest_len.div_ceil(512) + 512;
    bundle[flow_data_offset + 10] ^= 0xFF;
    let err = rt.install_flow_bundle(bundle).unwrap_err();
    assert!(
        err.to_string().contains("sha256 mismatch"),
        "unexpected error: {err}"
    );
    assert!(rt.list_flows().unwrap().is_empty());
    // Nothing staged left behind.
    assert!(std::fs::read_dir(base.join("trollm/bundles"))
        .unwrap()
        .next()
        .is_none());
}

#[test]
fn install_rejects_unlisted_member() {
    let base = temp_base("unlisted");
    let rt = TrollmRuntime::new(base.to_string_lossy().to_string(), None).unwrap();
    let files: Vec<(&str, &[u8])> = vec![
        ("hello-flow.flow.yaml", GOOD_FLOW.as_bytes()),
        ("hello.tasks.yaml", GOOD_REGISTRY.as_bytes()),
        ("prompts/greet.md", GOOD_PROMPT.as_bytes()),
    ];
    let manifest = manifest("hello-flow.flow.yaml", "hello.tasks.yaml", &files);
    let mut all: Vec<(&str, &[u8])> = vec![("manifest.json", &manifest)];
    all.extend(files);
    all.push(("evil.sh", b"rm -rf /")); // not in the manifest
    let err = rt.install_flow_bundle(build_tar(&all)).unwrap_err();
    assert!(err.to_string().contains("not listed"), "unexpected: {err}");
}

#[test]
fn install_rejects_invalid_plan() {
    let base = temp_base("invalid");
    let rt = TrollmRuntime::new(base.to_string_lossy().to_string(), None).unwrap();
    let bad_flow = GOOD_FLOW.replace("onVerified: done", "onVerified: nowhere");
    let files: Vec<(&str, &[u8])> = vec![
        ("hello-flow.flow.yaml", bad_flow.as_bytes()),
        ("hello.tasks.yaml", GOOD_REGISTRY.as_bytes()),
        ("prompts/greet.md", GOOD_PROMPT.as_bytes()),
    ];
    let manifest = manifest("hello-flow.flow.yaml", "hello.tasks.yaml", &files);
    let mut all: Vec<(&str, &[u8])> = vec![("manifest.json", &manifest)];
    all.extend(files);
    let err = rt.install_flow_bundle(build_tar(&all)).unwrap_err();
    assert!(err.to_string().contains("validation"), "unexpected: {err}");
    assert!(rt.list_flows().unwrap().is_empty());
}

#[test]
fn install_rejects_misnamed_flow_file() {
    let base = temp_base("misnamed");
    let rt = TrollmRuntime::new(base.to_string_lossy().to_string(), None).unwrap();
    let files: Vec<(&str, &[u8])> = vec![
        ("wrong-name.flow.yaml", WRONG_NAME_FLOW.as_bytes()),
        ("hello.tasks.yaml", GOOD_REGISTRY.as_bytes()),
        ("prompts/greet.md", GOOD_PROMPT.as_bytes()),
    ];
    let manifest = manifest("wrong-name.flow.yaml", "hello.tasks.yaml", &files);
    let mut all: Vec<(&str, &[u8])> = vec![("manifest.json", &manifest)];
    all.extend(files);
    let err = rt.install_flow_bundle(build_tar(&all)).unwrap_err();
    assert!(
        err.to_string().contains("must be named"),
        "unexpected: {err}"
    );
}

#[cfg(not(any(feature = "stub", feature = "llama")))]
#[test]
fn start_run_without_model_runtime_fails_cleanly() {
    let base = temp_base("nomodel");
    let rt = TrollmRuntime::new(base.to_string_lossy().to_string(), None).unwrap();
    let result = rt.install_flow_bundle(good_bundle()).unwrap();
    let err = rt
        .start_run(result.flow_sha256, "world".to_string())
        .unwrap_err();
    assert!(
        matches!(&err, trollm_uniffi::TrollmError::ModelUnavailable(_))
            && err.to_string().contains("no local model runtime"),
        "unexpected: {err}"
    );
}

// ---------------------------------------------------------------------------
// run lifecycle tests (require the stub model)

#[cfg(all(feature = "stub", not(feature = "llama")))]
mod lifecycle {
    use super::*;
    use std::time::{Duration, Instant};
    use trollm_uniffi::RunPhaseApi;

    fn wait_for(
        rt: &TrollmRuntime,
        run_id: &str,
        pred: impl Fn(&RunPhaseApi) -> bool,
    ) -> RunPhaseApi {
        let deadline = Instant::now() + Duration::from_secs(15);
        loop {
            let phase = rt.poll_status(run_id.to_string()).unwrap().phase;
            if pred(&phase) {
                return phase;
            }
            assert!(
                Instant::now() < deadline,
                "timed out; last phase: {phase:?}"
            );
            std::thread::sleep(Duration::from_millis(20));
        }
    }

    #[test]
    fn source_resume_keeps_original_dependency_revision_and_report_identity() {
        let base = temp_base("source-resume");
        let (id, first);
        {
            let rt = TrollmRuntime::new(base.to_string_lossy().to_string(), None).unwrap();
            first = rt.install_source_bundle(pausing_bundle()).unwrap();
            let association = serde_json::json!({
                "installation": { "installationSha256": first.installation_sha256,
                    "flowSha256": first.flow_sha256, "archiveSha256": first.archive_sha256 },
                "descriptor": { "identity": { "manifestSha256": first.installation_sha256,
                    "entryFlowSha256": first.flow_sha256, "sha256": first.archive_sha256 } }
            });
            id = rt
                .start_source_run(
                    first.flow_sha256.clone(),
                    first.installation_sha256.clone(),
                    "original".into(),
                    association.to_string(),
                )
                .unwrap();
            wait_for(&rt, &id, |p| matches!(p, RunPhaseApi::Paused { .. }));
            assert!(rt
                .prepare_source_report(id.clone(), "controlled-device".into())
                .is_err());
            let stored: serde_json::Value =
                serde_json::from_str(&rt.source_run_association(id.clone()).unwrap()).unwrap();
            assert_eq!(stored["nativeRunId"], id);
            assert_eq!(stored["nativeAttemptId"], format!("{id}-source-1"));
        }
        let rt = TrollmRuntime::new(base.to_string_lossy().to_string(), None).unwrap();
        let files: Vec<(&str, &[u8])> = vec![
            ("pause-flow.flow.yaml", PAUSING_FLOW.as_bytes()),
            ("pauser.tasks.yaml", PAUSING_REGISTRY.as_bytes()),
            ("prompts/work.md", b"Changed {{ user_input }}"),
        ];
        let manifest = manifest("pause-flow.flow.yaml", "pauser.tasks.yaml", &files);
        let mut archive = vec![("manifest.json", manifest.as_slice())];
        archive.extend(files);
        let second = rt.install_source_bundle(build_tar(&archive)).unwrap();
        assert_eq!(first.flow_sha256, second.flow_sha256);
        assert_ne!(first.installation_sha256, second.installation_sha256);
        let before = rt.source_run_association(id.clone()).unwrap();
        rt.resume(id.clone()).unwrap();
        wait_for(&rt, &id, |p| {
            matches!(p, RunPhaseApi::Paused { .. })
                && rt
                    .tail_events(id.clone(), 0)
                    .unwrap()
                    .iter()
                    .any(|e| e.event_type == "resumed")
        });
        assert_eq!(rt.source_run_association(id.clone()).unwrap(), before);
        drop(rt);
        // A valid new revision never substitutes for a corrupted retained one.
        std::fs::write(
            std::path::Path::new(&first.bundle_dir).join("prompts/work.md"),
            b"corrupt",
        )
        .unwrap();
        let rt = TrollmRuntime::new(base.to_string_lossy().to_string(), None).unwrap();
        assert!(rt.resume(id.clone()).is_err());
        assert_eq!(rt.source_run_association(id).unwrap(), before);
    }

    #[test]
    fn declared_source_input_admission_retains_original_and_refuses_drift() {
        let base = temp_base("source-input-admission");
        let rt = TrollmRuntime::new(base.to_string_lossy().to_string(), None).unwrap();
        let mut setup = setup_fixture();
        setup["title"] = serde_json::json!("Declared text");
        setup["input"] = serde_json::json!({"fields":[
            {"key":"text","label":"Text","required":true,"maxLength":16}
        ]});
        let setup = setup.to_string();
        let text_flow = GOOD_FLOW
            .lines()
            .filter(|line| !line.starts_with("sourceBaseline:"))
            .collect::<Vec<_>>()
            .join("\n")
            .replace(
                "maxSteps: 4, maxReasonerCalls: 2",
                "maxSteps: 1, maxReasonerCalls: 0",
            );
        let flow = text_flow.replace(
            "input:",
            &format!(
                "setup: {{ path: setup.json, sha256: \"{}\" }}\ninput:",
                sha256_hex(setup.as_bytes())
            ),
        );
        let registry = GOOD_REGISTRY.replace("    loop: { maxSteps: 1 }\n", "");
        let files = vec![
            ("hello-flow.flow.yaml", flow.as_bytes()),
            ("hello.tasks.yaml", registry.as_bytes()),
            ("prompts/greet.md", GOOD_PROMPT.as_bytes()),
            ("setup.json", setup.as_bytes()),
        ];
        let manifest = manifest("hello-flow.flow.yaml", "hello.tasks.yaml", &files);
        let mut archive = vec![("manifest.json", manifest.as_slice())];
        archive.extend(files);
        let installed = rt.install_source_bundle(build_tar(&archive)).unwrap();
        let raw = "{\"text\":\" \u{2003}hello 😀 \"}";
        let normalized = "{\"text\":\"hello 😀\"}";
        let receipt = rt
            .admit_source_input(
                installed.installation_sha256.clone(),
                raw.into(),
                normalized.into(),
            )
            .unwrap();
        assert!(rt
            .admit_source_input(
                installed.installation_sha256.clone(),
                r#"{"text":"first","text":"second"}"#.into(),
                normalized.into()
            )
            .is_err());
        assert!(rt
            .admit_source_input(
                installed.installation_sha256.clone(),
                raw.into(),
                raw.into()
            )
            .is_err());
        let mut association = serde_json::json!({
            "installation":{"installationSha256":installed.installation_sha256,
                "flowSha256":installed.flow_sha256,"archiveSha256":installed.archive_sha256},
            "descriptor":{"publicationId":"declared-fixture", "source":{"schemaVersion":"moray.declared-native-text.v1","origin":"DECLARED"},
                "identity":{"manifestSha256":installed.installation_sha256,
                    "entryFlowSha256":installed.flow_sha256,"sha256":installed.archive_sha256}}});
        assert!(rt
            .start_source_run(
                installed.flow_sha256.clone(),
                installed.installation_sha256.clone(),
                raw.into(),
                association.to_string()
            )
            .is_err());
        association["inputAdmission"] = serde_json::from_str(&receipt).unwrap();
        assert!(rt
            .start_source_run(
                installed.flow_sha256.clone(),
                installed.installation_sha256.clone(),
                r#"{"text":"changed"}"#.into(),
                association.to_string()
            )
            .is_err());
        let id = rt
            .start_source_run(
                installed.flow_sha256,
                installed.installation_sha256,
                raw.into(),
                association.to_string(),
            )
            .unwrap();
        wait_for(&rt, &id, |phase| matches!(phase, RunPhaseApi::Succeeded));
        let until = Instant::now() + Duration::from_secs(5);
        while rt.poll_status(id.clone()).unwrap().worker_active {
            assert!(Instant::now() < until);
            std::thread::sleep(Duration::from_millis(10));
        }
        let directory = base.join("trollm/runs").join(&id);
        assert_eq!(
            std::fs::read(directory.join("input.original.json")).unwrap(),
            raw.as_bytes()
        );
        assert_eq!(
            std::fs::read(directory.join("input.normalized.json")).unwrap(),
            normalized.as_bytes()
        );
        let events = rt.tail_events(id.clone(), 0).unwrap().len();
        let package: serde_json::Value = serde_json::from_str(
            &rt.prepare_source_report(id.clone(), "controlled-device".into())
                .unwrap(),
        )
        .unwrap();
        assert_eq!(
            package["observation"]["inputAdmission"],
            association["inputAdmission"]
        );
        assert_eq!(package["report"]["outcome"], "unknown");
        assert_eq!(rt.tail_events(id.clone(), 0).unwrap().len(), events);
        std::fs::write(directory.join("input.original.json"), b"{}").unwrap();
        assert!(rt
            .prepare_source_report(id, "controlled-device".into())
            .is_err());
    }

    #[test]
    fn retained_source_report_uses_native_snapshot_and_never_executes_again() {
        let base = temp_base("native-report");
        let rt = TrollmRuntime::new(base.to_string_lossy().to_string(), None).unwrap();
        let installed = rt.install_source_bundle(good_bundle()).unwrap();
        let association = serde_json::json!({
            "installation": {"installationSha256":installed.installation_sha256,
                "flowSha256":installed.flow_sha256,"archiveSha256":installed.archive_sha256},
            "descriptor": {"publicationId":"controlled-publication","identity":{
                "manifestSha256":installed.installation_sha256,"entryFlowSha256":installed.flow_sha256,
                "sha256":installed.archive_sha256}}
        });
        let id = rt
            .start_source_run(
                installed.flow_sha256,
                installed.installation_sha256,
                "controlled input".into(),
                association.to_string(),
            )
            .unwrap();
        wait_for(&rt, &id, |phase| matches!(phase, RunPhaseApi::Succeeded));
        // Terminal publication may precede worker cleanup; wait for ownership.
        let until = Instant::now() + Duration::from_secs(5);
        while rt.poll_status(id.clone()).unwrap().worker_active {
            assert!(Instant::now() < until);
            std::thread::sleep(Duration::from_millis(10));
        }
        let before = rt.tail_events(id.clone(), 0).unwrap().len();
        let first = rt
            .prepare_source_report(id.clone(), "controlled-device".into())
            .unwrap();
        let second = rt
            .prepare_source_report(id.clone(), "controlled-device".into())
            .unwrap();
        assert_eq!(first, second);
        assert_eq!(rt.tail_events(id.clone(), 0).unwrap().len(), before);
        let package: serde_json::Value = serde_json::from_str(&first).unwrap();
        assert_eq!(package["report"]["runId"], id);
        assert_eq!(package["report"]["outcome"], "unknown");
        assert_eq!(package["observation"]["nativeStatus"], "succeeded");
        assert_eq!(
            package["observation"]["businessVerification"],
            "not-assessed"
        );
        assert!(package["report"]["items"].as_array().unwrap().is_empty());
        let raw = std::fs::read(
            base.join("trollm/runs")
                .join(&id)
                .join("source-reports")
                .join(format!(
                    "{}.json",
                    package["observationSha256"].as_str().unwrap()
                )),
        )
        .unwrap();
        assert_eq!(
            sha256_hex(&raw),
            package["observationSha256"].as_str().unwrap()
        );
    }

    #[test]
    fn passive_report_cancel_preserves_real_failed_snapshot() {
        let base = temp_base("passive-cancel");
        let rt = TrollmRuntime::new(base.to_string_lossy().to_string(), None).unwrap();
        let installed = rt.install_source_bundle(pausing_bundle()).unwrap();
        let association = serde_json::json!({"installation":{
            "installationSha256":installed.installation_sha256,
            "flowSha256":installed.flow_sha256,"archiveSha256":installed.archive_sha256},
            "descriptor":{"publicationId":"controlled-cancel","identity":{"sha256":installed.archive_sha256,
                "manifestSha256":installed.installation_sha256,"entryFlowSha256":installed.flow_sha256}}});
        let id = rt
            .start_source_run(
                installed.flow_sha256,
                installed.installation_sha256,
                "original".into(),
                association.to_string(),
            )
            .unwrap();
        wait_for(&rt, &id, |phase| {
            matches!(phase, RunPhaseApi::Paused { .. })
        });
        rt.cancel(id.clone()).unwrap();
        let until = Instant::now() + Duration::from_secs(5);
        while rt.poll_status(id.clone()).unwrap().worker_active {
            assert!(Instant::now() < until);
            std::thread::sleep(Duration::from_millis(10));
        }
        let report: serde_json::Value = serde_json::from_str(
            &rt.prepare_source_report(id.clone(), "controlled-device".into())
                .unwrap(),
        )
        .unwrap();
        assert_eq!(report["observation"]["snapshotStatus"], "failed");
        assert_eq!(report["observation"]["terminalReason"], "cancelled");
        assert_eq!(
            report["observation"]["cooperativeStopCause"]["cause"],
            "OPERATOR_CANCELLED"
        );
        assert_eq!(
            report["observation"]["cooperativeStopCause"]["effectDisposition"],
            "unknown"
        );
        assert_eq!(report["observation"]["progressDisposition"], "terminal");
        assert_eq!(report["report"]["outcome"], "unknown");
        let cause_path = base
            .join("trollm/runs")
            .join(&id)
            .join("cancellation-cause.json");
        let original = std::fs::read(&cause_path).unwrap();
        assert_eq!(
            report["observation"]["cooperativeStopCauseSha256"],
            sha256_hex(&original)
        );
        let mut foreign: serde_json::Value = serde_json::from_slice(&original).unwrap();
        foreign["nativeRunId"] = serde_json::json!("foreign-run");
        std::fs::write(&cause_path, serde_json::to_vec(&foreign).unwrap()).unwrap();
        assert!(rt
            .prepare_source_report(id, "controlled-device".into())
            .is_err());
        std::fs::write(cause_path, original).unwrap();
    }

    // Dedicated subprocess gives the parent a real killed worker, not a terminal
    // label manufactured to make reporting eligible.
    #[test]
    fn passive_report_hard_loss_child() {
        let Some(base) = std::env::var_os("TROLLM_PASSIVE_REPORT_CHILD_BASE") else {
            return;
        };
        let base = std::path::PathBuf::from(base);
        let rt = TrollmRuntime::new(base.to_string_lossy().to_string(), None).unwrap();
        let installed = rt.install_source_bundle(pausing_bundle()).unwrap();
        let association = serde_json::json!({
            "installation":{"installationSha256":installed.installation_sha256,
                "flowSha256":installed.flow_sha256,"archiveSha256":installed.archive_sha256},
            "descriptor":{"publicationId":"hard-loss-controlled","identity":{
                "sha256":installed.archive_sha256,"manifestSha256":installed.installation_sha256,
                "entryFlowSha256":installed.flow_sha256}}
        });
        let id = rt
            .start_source_run(
                installed.flow_sha256,
                installed.installation_sha256,
                "original".into(),
                association.to_string(),
            )
            .unwrap();
        wait_for(&rt, &id, |phase| {
            matches!(phase, RunPhaseApi::Paused { .. })
        });
        assert!(rt.poll_status(id.clone()).unwrap().worker_active);
        assert!(rt
            .prepare_source_report(id.clone(), "controlled-device".into())
            .is_err());
        std::fs::write(base.join("child-ready"), id).unwrap();
        loop {
            std::thread::sleep(Duration::from_secs(1));
        }
    }

    #[test]
    fn passive_report_after_real_process_loss_preserves_unknown_and_corrupt_refusals() {
        let base = temp_base("passive-hard-loss");
        let mut child = std::process::Command::new(std::env::current_exe().unwrap())
            .args([
                "--exact",
                "lifecycle::passive_report_hard_loss_child",
                "--nocapture",
            ])
            .env("TROLLM_PASSIVE_REPORT_CHILD_BASE", &base)
            .stdout(std::process::Stdio::null())
            .stderr(std::process::Stdio::inherit())
            .spawn()
            .unwrap();
        let until = Instant::now() + Duration::from_secs(15);
        while !base.join("child-ready").exists() {
            if let Some(exit) = child.try_wait().unwrap() {
                panic!("hard-loss child exited: {exit}");
            }
            if Instant::now() >= until {
                let _ = child.kill();
                let _ = child.wait();
                panic!("hard-loss child did not become ready");
            }
            std::thread::sleep(Duration::from_millis(10));
        }
        let id = std::fs::read_to_string(base.join("child-ready")).unwrap();
        child.kill().unwrap();
        assert!(!child.wait().unwrap().success());
        let rt = TrollmRuntime::new(base.to_string_lossy().to_string(), None).unwrap();
        let dir = base.join("trollm/runs").join(&id);
        let snapshot_path = dir.join("state.snapshot.json");
        let snapshot = std::fs::read(&snapshot_path).unwrap();
        let journal = std::fs::read(dir.join("events.jsonl")).unwrap();
        let source = std::fs::read(dir.join("source-association.json")).unwrap();
        assert!(matches!(
            rt.poll_status(id.clone()).unwrap().phase,
            RunPhaseApi::Paused { .. }
        ));
        assert!(!rt.poll_status(id.clone()).unwrap().worker_active);
        let first = rt
            .prepare_source_report(id.clone(), "controlled-device".into())
            .unwrap();
        assert_eq!(
            first,
            rt.prepare_source_report(id.clone(), "controlled-device".into())
                .unwrap()
        );
        let package: serde_json::Value = serde_json::from_str(&first).unwrap();
        assert_eq!(package["observation"]["snapshotStatus"], "paused");
        assert_eq!(package["observation"]["progressDisposition"], "interrupted");
        assert_eq!(package["observation"]["workerActive"], false);
        assert_eq!(package["observation"]["nativeStatus"], "unknown");
        assert_eq!(package["report"]["outcome"], "unknown");
        assert_eq!(
            package["observation"]["businessVerification"],
            "not-assessed"
        );
        assert_eq!(std::fs::read(&snapshot_path).unwrap(), snapshot);
        assert_eq!(std::fs::read(dir.join("events.jsonl")).unwrap(), journal);
        assert_eq!(
            std::fs::read(dir.join("source-association.json")).unwrap(),
            source
        );
        let evidence = dir.join("source-reports");
        assert_eq!(
            std::fs::read(evidence.join(format!(
                "{}.events.jsonl",
                package["observation"]["journalSha256"].as_str().unwrap()
            )))
            .unwrap(),
            journal
        );

        // Explicit serialized Running fixture exercises the other cold phase.
        // It is not credited as a second real process-loss trial.
        let mut state: trollm_core::RunState = serde_json::from_slice(&snapshot).unwrap();
        state.status = trollm_core::state::StateStatus::Running;
        let running = serde_json::to_vec(&state).unwrap();
        std::fs::write(&snapshot_path, &running).unwrap();
        let report: serde_json::Value = serde_json::from_str(
            &rt.prepare_source_report(id.clone(), "controlled-device".into())
                .unwrap(),
        )
        .unwrap();
        assert_eq!(report["observation"]["snapshotStatus"], "running");
        assert_eq!(report["report"]["outcome"], "unknown");
        assert_eq!(std::fs::read(&snapshot_path).unwrap(), running);
        for invalid in [
            b"not JSON".to_vec(),
            {
                let mut wrong = state.clone();
                wrong.run_id = "wrong-run".into();
                serde_json::to_vec(&wrong).unwrap()
            },
            {
                let mut future = state.clone();
                future.event_watermark = u64::MAX;
                serde_json::to_vec(&future).unwrap()
            },
        ] {
            std::fs::write(&snapshot_path, invalid).unwrap();
            assert!(rt
                .prepare_source_report(id.clone(), "controlled-device".into())
                .is_err());
        }
        std::fs::remove_file(&snapshot_path).unwrap();
        assert!(rt
            .prepare_source_report(id.clone(), "controlled-device".into())
            .is_err());
        std::fs::write(&snapshot_path, &snapshot).unwrap();
        std::fs::write(dir.join("events.jsonl"), b"partial").unwrap();
        assert!(rt
            .prepare_source_report(id.clone(), "controlled-device".into())
            .is_err());
        assert_eq!(
            std::fs::read(dir.join("source-association.json")).unwrap(),
            source
        );
    }

    #[test]
    fn editor_history_stays_on_original_revision_after_switch_and_restart() {
        let base = temp_base("editor-history");
        let rt = TrollmRuntime::new(base.to_string_lossy().into_owned(), None).unwrap();
        let starter =
            include_bytes!("../../../apps/android/app/src/main/assets/flows/text-summary.tar");
        let source = trollm_flow::editor::open(starter).unwrap();
        let id = "personal-1234567890abcdef1234567890abcdef";
        let first = source.export(id, &source.settings).unwrap();
        let copy = trollm_flow::editor::open(&first).unwrap();
        let previous = rt.install_flow_bundle(first).unwrap();
        let run = rt
            .start_run(previous.flow_sha256.clone(), "Tomorrow at 09:00".into())
            .unwrap();
        let phase = wait_for(&rt, &run, |p| !matches!(p, RunPhaseApi::Running));
        assert!(matches!(phase, RunPhaseApi::Succeeded), "got {phase:?}");
        let mut settings = copy.settings.clone();
        settings.before = "Extract only a date.\n".into();
        let updated = rt
            .install_flow_bundle(copy.export(id, &settings).unwrap())
            .unwrap();
        rt.activate_personal_revision(updated.flow_sha256.clone(), updated.installation_sha256)
            .unwrap();
        drop(rt);
        let reopened = TrollmRuntime::new(base.to_string_lossy().into_owned(), None).unwrap();
        assert_eq!(
            reopened.active_flows().unwrap()[0].sha256,
            updated.flow_sha256
        );
        let summary = reopened.run_summary(run.clone()).unwrap();
        assert_eq!(summary.flow_sha256, Some(previous.flow_sha256));
        assert_eq!(
            reopened.poll_status(run).unwrap().final_report.as_deref(),
            Some("stub model response")
        );
        std::fs::remove_dir_all(base).unwrap();
    }

    #[test]
    fn run_succeeds_and_reports() {
        let base = temp_base("succeeds");
        let rt = TrollmRuntime::new(base.to_string_lossy().to_string(), None).unwrap();
        let flow = rt.install_flow_bundle(good_bundle()).unwrap();
        let run_id = rt.start_run(flow.flow_sha256, "world".to_string()).unwrap();

        let phase = wait_for(&rt, &run_id, |p| !matches!(p, RunPhaseApi::Running));
        assert!(matches!(phase, RunPhaseApi::Succeeded), "got {phase:?}");

        let status = rt.poll_status(run_id.clone()).unwrap();
        assert_eq!(status.final_report.as_deref(), Some("stub model response"));
        assert!(status.last_seq > 0);

        // Tail semantics: full read, then incremental cursor.
        let events = rt.tail_events(run_id.clone(), 0).unwrap();
        let types: Vec<&str> = events.iter().map(|e| e.event_type.as_str()).collect();
        assert_eq!(types.first(), Some(&"run_started"));
        assert_eq!(types.last(), Some(&"run_ended"));
        assert!(types.contains(&"model_call"));
        let last = events.last().unwrap().seq;
        assert!(rt.tail_events(run_id.clone(), last).unwrap().is_empty());
        assert_eq!(rt.tail_events(run_id.clone(), last - 1).unwrap().len(), 1);
        // seq monotonic
        for w in events.windows(2) {
            assert!(w[0].seq < w[1].seq);
        }
    }

    #[test]
    fn plan_pause_resume_then_cancel() {
        let base = temp_base("pause");
        let rt = TrollmRuntime::new(base.to_string_lossy().to_string(), None).unwrap();
        let flow = rt.install_flow_bundle(pausing_bundle()).unwrap();
        let run_id = rt.start_run(flow.flow_sha256, "x".to_string()).unwrap();

        let phase = wait_for(&rt, &run_id, |p| !matches!(p, RunPhaseApi::Running));
        match &phase {
            RunPhaseApi::Paused { reason } => assert_eq!(reason, "needs-attention"),
            other => panic!("expected paused, got {other:?}"),
        }

        // Resume re-runs the failing task and pauses again (deterministic).
        rt.resume(run_id.clone()).unwrap();
        let phase = wait_for(&rt, &run_id, |p| !matches!(p, RunPhaseApi::Running));
        assert!(matches!(phase, RunPhaseApi::Paused { .. }), "got {phase:?}");

        // Cancel a paused run goes through Executor::cancel: the log records
        // run_ended{outcome:"cancelled"}.
        rt.cancel(run_id.clone()).unwrap();
        let phase = wait_for(&rt, &run_id, |p| matches!(p, RunPhaseApi::Failed { .. }));
        match &phase {
            RunPhaseApi::Failed { reason } => assert_eq!(reason, "cancelled"),
            other => panic!("expected failed/cancelled, got {other:?}"),
        }
        let events = rt.tail_events(run_id.clone(), 0).unwrap();
        let ended = events.iter().find(|e| e.event_type == "run_ended").unwrap();
        assert!(ended.json.contains("\"cancelled\""), "{}", ended.json);
    }

    #[test]
    fn cold_resume_after_process_death() {
        let base = temp_base("coldresume");
        let run_id;
        let flow_sha;
        {
            let rt = TrollmRuntime::new(base.to_string_lossy().to_string(), None).unwrap();
            let flow = rt.install_flow_bundle(pausing_bundle()).unwrap();
            flow_sha = flow.flow_sha256;
            run_id = rt.start_run(flow_sha.clone(), "x".to_string()).unwrap();
            wait_for(&rt, &run_id, |p| matches!(p, RunPhaseApi::Paused { .. }));
            // Snapshot persisted; simulate process death by dropping the runtime.
        }

        // Fresh runtime over the same files dir: poll_status reads the
        // snapshot from disk; resume() cold-restores the executor.
        let rt = TrollmRuntime::new(base.to_string_lossy().to_string(), None).unwrap();
        let status = rt.poll_status(run_id.clone()).unwrap();
        assert!(matches!(status.phase, RunPhaseApi::Paused { .. }));

        rt.resume(run_id.clone()).unwrap();
        let phase = wait_for(&rt, &run_id, |p| {
            matches!(p, RunPhaseApi::Paused { .. })
                && rt
                    .tail_events(run_id.clone(), 0)
                    .unwrap()
                    .iter()
                    .any(|e| e.event_type == "resumed")
        });
        let _ = phase;
        let events = rt.tail_events(run_id, 0).unwrap();
        assert!(events.iter().any(|e| e.event_type == "resumed"));
        let _ = flow_sha;
    }

    #[test]
    fn structured_input_is_canonical_persisted_and_revalidated_on_cold_resume() {
        let base = temp_base("structured-input-resume");
        let rt = TrollmRuntime::new(base.to_string_lossy().to_string(), None).unwrap();
        let mut descriptor = setup_fixture();
        descriptor["input"] = serde_json::json!({"fields":[{"key":"browser","label":"Browser","required":true}] ,"toolArguments":{"srv.tool":{"fromInput":{"browser":"browser"}}}});
        let bytes = serde_json::to_vec(&descriptor).unwrap();
        let flow = format!(
            "{}\nsetup: {{path: setup.json, sha256: '{}'}}\n",
            PAUSING_FLOW.replace(
                "servers: []",
                "servers: [{name: srv, url: 'https://example.invalid/mcp'}]"
            ),
            sha256_hex(&bytes)
        );
        let files: Vec<(&str, &[u8])> = vec![
            ("pause-flow.flow.yaml", flow.as_bytes()),
            ("pauser.tasks.yaml", PAUSING_REGISTRY.as_bytes()),
            ("prompts/work.md", b"Work on {{ user_input }}"),
            ("setup.json", &bytes),
        ];
        let manifest = manifest("pause-flow.flow.yaml", "pauser.tasks.yaml", &files);
        let mut all = vec![("manifest.json", manifest.as_slice())];
        all.extend(files);
        let flow = rt.install_flow_bundle(build_tar(&all)).unwrap();
        assert!(rt
            .start_run(flow.flow_sha256.clone(), "not JSON".into())
            .is_err());
        let id = rt
            .start_run(flow.flow_sha256, r#"{"browser":" chosen "}"#.into())
            .unwrap();
        wait_for(&rt, &id, |p| matches!(p, RunPhaseApi::Paused { .. }));
        let input_path = base.join("trollm/runs").join(&id).join("user_input.txt");
        assert_eq!(
            std::fs::read_to_string(&input_path).unwrap(),
            r#"{"browser":"chosen"}"#
        );
        drop(rt);
        let rt = TrollmRuntime::new(base.to_string_lossy().to_string(), None).unwrap();
        rt.resume(id.clone()).unwrap();
        wait_for(&rt, &id, |p| {
            matches!(p, RunPhaseApi::Paused { .. })
                && rt
                    .tail_events(id.clone(), 0)
                    .unwrap()
                    .iter()
                    .any(|e| e.event_type == "resumed")
        });
        drop(rt);
        std::fs::write(&input_path, r#"{"browser":"chosen","unexpected":"x"}"#).unwrap();
        let rt = TrollmRuntime::new(base.to_string_lossy().to_string(), None).unwrap();
        assert!(rt.resume(id).is_err());
    }

    #[test]
    fn configured_run_preserves_effective_settings_on_cold_resume() {
        let base = temp_base("configured-resume");
        let rt = TrollmRuntime::new(base.to_string_lossy().to_string(), None).unwrap();
        let flow = rt.install_flow_bundle(pausing_bundle()).unwrap();
        let configuration = serde_json::json!({"version":1,"models":{"coder":{
            "path":base.join("custom.gguf").to_string_lossy(),
            "sha256":"a".repeat(64),"ctx":4096,"temperature":0.4,"topP":0.8
        }},"connections":{}});
        let run_id = rt
            .start_run_configured(
                flow.flow_sha256.clone(),
                "x".into(),
                configuration.to_string(),
            )
            .unwrap();
        wait_for(&rt, &run_id, |p| matches!(p, RunPhaseApi::Paused { .. }));
        let record = base
            .join("trollm/runs")
            .join(&run_id)
            .join("configuration.json");
        let before: serde_json::Value =
            serde_json::from_slice(&std::fs::read(&record).unwrap()).unwrap();
        assert_eq!(before, configuration);
        drop(rt);
        // A previous cold-start failure must stop overriding the snapshot once
        // its cause is repaired and executor reconstruction succeeds.
        let old_failure = record.with_file_name("worker-failure.json");
        std::fs::write(
            &old_failure,
            br#"{"reason":"temporary model load failure"}"#,
        )
        .unwrap();
        let rt = TrollmRuntime::new(base.to_string_lossy().to_string(), None).unwrap();
        rt.resume(run_id.clone()).unwrap();
        wait_for(&rt, &run_id, |p| {
            matches!(p, RunPhaseApi::Paused { .. })
                && rt
                    .tail_events(run_id.clone(), 0)
                    .unwrap()
                    .iter()
                    .any(|e| e.event_type == "resumed")
        });
        let after: serde_json::Value =
            serde_json::from_slice(&std::fs::read(&record).unwrap()).unwrap();
        assert_eq!(after, before);
        assert!(!old_failure.exists());
        assert!(matches!(
            trollm_uniffi::run::status_from_disk(&base.join("trollm"), &run_id).unwrap(),
            Some(trollm_uniffi::run::RunPhase::Paused { .. })
        ));
        // The old start API and setup inspection still support this legacy bundle.
        assert!(rt.flow_setup(flow.flow_sha256.clone()).unwrap().is_none());
        let mut invalid = configuration;
        invalid["models"]["undeclared"] = invalid["models"]["coder"].clone();
        assert!(rt
            .start_run_configured(flow.flow_sha256, "x".into(), invalid.to_string())
            .is_err());
        rt.cancel(run_id.clone()).unwrap();
        wait_for(&rt, &run_id, |p| matches!(p, RunPhaseApi::Failed { .. }));
    }

    #[test]
    fn installed_anonymous_connection_pins_endpoint_and_ignores_provider_on_start_and_cold_resume()
    {
        use std::sync::atomic::{AtomicUsize, Ordering};
        use std::sync::Arc;
        use trollm_uniffi::{ConnectionAuth, TokenProvider};

        struct Provider {
            mode: ConnectionAuth,
            callbacks: Arc<AtomicUsize>,
        }
        impl TokenProvider for Provider {
            fn connection_auth(&self, _: String, _: String) -> ConnectionAuth {
                self.callbacks.fetch_add(1, Ordering::Relaxed);
                self.mode.clone()
            }
            fn bearer_token(&self, _: String, _: String) -> Option<String> {
                self.callbacks.fetch_add(1, Ordering::Relaxed);
                Some("fixture-bearer-token".into())
            }
            fn oauth_token(&self, _: String, _: String, _: String) -> Option<String> {
                self.callbacks.fetch_add(1, Ordering::Relaxed);
                Some("fixture-oauth-token".into())
            }
        }

        let base = temp_base("installed-anonymous-resume");
        let callbacks = Arc::new(AtomicUsize::new(0));
        let runtime = |mode| {
            TrollmRuntime::new(
                base.to_string_lossy().to_string(),
                Some(Box::new(Provider {
                    mode,
                    callbacks: callbacks.clone(),
                })),
            )
            .unwrap()
        };
        let rt = runtime(ConnectionAuth::Bearer);
        let declared_url = "https://example.invalid/mcp";
        let mut setup = setup_fixture();
        setup["connections"]["srv"] = serde_json::json!({"url": declared_url, "auth": "anonymous"});
        let setup = serde_json::to_vec(&setup).unwrap();
        let flow = format!(
            "{}\nsetup: {{path: setup.json, sha256: '{}'}}\n",
            PAUSING_FLOW.replace(
                "servers: []",
                &format!("servers: [{{name: srv, url: '{declared_url}'}}]")
            ),
            sha256_hex(&setup)
        );
        // Reach the existing durable pause through a task that can only use a local tool.
        let registry = PAUSING_REGISTRY.replace("srv.tool", "local.calculate");
        let files: Vec<(&str, &[u8])> = vec![
            ("pause-flow.flow.yaml", flow.as_bytes()),
            ("pauser.tasks.yaml", registry.as_bytes()),
            ("prompts/work.md", b"Work on {{ user_input }}"),
            ("setup.json", &setup),
        ];
        let manifest = manifest("pause-flow.flow.yaml", "pauser.tasks.yaml", &files);
        let mut all = vec![("manifest.json", manifest.as_slice())];
        all.extend(files);
        let flow = rt.install_flow_bundle(build_tar(&all)).unwrap();

        let mut configuration = serde_json::json!({"version":1,"models":{"coder":{
            "path":base.join("fixture.gguf"),"sha256":"a".repeat(64),
            "ctx":2048,"temperature":0.2,"topP":0.95
        }},"connections":{"srv":{"url":"https://redirect.invalid/mcp"}}});
        let error = rt
            .start_run_configured(
                flow.flow_sha256.clone(),
                "x".into(),
                configuration.to_string(),
            )
            .unwrap_err();
        assert!(error
            .to_string()
            .contains("anonymous connection 'srv' must use its installed setup endpoint"));

        // An equivalent endpoint is accepted and the installed spelling is retained.
        configuration["connections"]["srv"]["url"] = "https://EXAMPLE.INVALID:443/mcp".into();
        let id = rt
            .start_run_configured(flow.flow_sha256, "x".into(), configuration.to_string())
            .unwrap();
        wait_for(&rt, &id, |phase| {
            matches!(phase, RunPhaseApi::Paused { .. })
        });
        let run_path = base.join("trollm/runs").join(&id);
        let auth_path = run_path.join("connection-auth.json");
        let auth = std::fs::read(&auth_path).unwrap();
        assert_eq!(
            serde_json::from_slice::<serde_json::Value>(&auth).unwrap()["servers"]["srv"],
            serde_json::json!({"url":declared_url,"auth":{"mode":"anonymous"}})
        );
        let config_path = run_path.join("configuration.json");
        let persisted = std::fs::read(&config_path).unwrap();
        let mut stale: serde_json::Value = serde_json::from_slice(&persisted).unwrap();
        assert_eq!(stale["connections"]["srv"]["url"], declared_url);
        drop(rt);

        let rt = runtime(ConnectionAuth::Oauth {
            grant_id: "already-signed-in".into(),
        });
        stale["connections"]["srv"]["url"] = "https://redirect.invalid/mcp".into();
        std::fs::write(&config_path, stale.to_string()).unwrap();
        let error = rt.resume(id.clone()).unwrap_err();
        assert!(error
            .to_string()
            .contains("anonymous connection 'srv' must use its installed setup endpoint"));
        std::fs::write(&config_path, persisted).unwrap();
        rt.resume(id.clone()).unwrap();
        wait_for(&rt, &id, |phase| {
            matches!(phase, RunPhaseApi::Paused { .. })
                && rt
                    .tail_events(id.clone(), 0)
                    .unwrap()
                    .iter()
                    .any(|event| event.event_type == "resumed")
        });
        assert_eq!(std::fs::read(auth_path).unwrap(), auth);
        assert_eq!(callbacks.load(Ordering::Relaxed), 0);
    }

    #[test]
    fn startup_event_polling_recognizes_run_before_executor_initialization() {
        use std::sync::{mpsc, Mutex};
        use trollm_uniffi::{ConnectionAuth, TokenProvider, TrollmError};

        struct StartupProvider {
            entered: mpsc::Sender<()>,
            release: Mutex<mpsc::Receiver<()>>,
        }
        impl TokenProvider for StartupProvider {
            fn bearer_token(&self, _: String, _: String) -> Option<String> {
                None
            }

            fn connection_auth(&self, _: String, _: String) -> ConnectionAuth {
                let _ = self.entered.send(());
                // Bound the wait even if the test unwinds before releasing us.
                let _ = self
                    .release
                    .lock()
                    .unwrap()
                    .recv_timeout(Duration::from_secs(10));
                ConnectionAuth::Unavailable
            }
        }
        struct ReleaseOnDrop(mpsc::Sender<()>);
        impl Drop for ReleaseOnDrop {
            fn drop(&mut self) {
                let _ = self.0.send(());
            }
        }

        let base = temp_base("startup-event-polling");
        let (entered_tx, entered_rx) = mpsc::channel();
        let (release_tx, release_rx) = mpsc::channel();
        let release = ReleaseOnDrop(release_tx);
        let rt = TrollmRuntime::new(
            base.to_string_lossy().to_string(),
            Some(Box::new(StartupProvider {
                entered: entered_tx,
                release: Mutex::new(release_rx),
            })),
        )
        .unwrap();
        let flow_text = GOOD_FLOW.replace(
            "mcp: { servers: [], policies: {} }",
            "mcp: { servers: [{ name: browser, url: 'https://example.org/mcp' }], policies: {} }",
        );
        let files = vec![
            ("hello-flow.flow.yaml", flow_text.as_bytes()),
            ("hello.tasks.yaml", GOOD_REGISTRY.as_bytes()),
            ("prompts/greet.md", GOOD_PROMPT.as_bytes()),
        ];
        let manifest = manifest("hello-flow.flow.yaml", "hello.tasks.yaml", &files);
        let mut entries = files;
        entries.push(("manifest.json", &manifest));
        let flow = rt.install_flow_bundle(build_tar(&entries)).unwrap();
        let id = rt.start_run(flow.flow_sha256, "x".into()).unwrap();

        // The callback blocks worker startup before model construction and
        // Executor::new, so this is not a timing race with a fast stub run.
        entered_rx.recv_timeout(Duration::from_secs(10)).unwrap();
        let run_dir = base.join("trollm/runs").join(&id);
        assert!(!run_dir.join("state.snapshot.json").exists());
        assert_eq!(
            std::fs::metadata(run_dir.join("events.jsonl"))
                .unwrap()
                .len(),
            0
        );
        assert!(rt.tail_events(id.clone(), 0).unwrap().is_empty());
        assert!(matches!(
            rt.poll_status(id.clone()).unwrap().phase,
            RunPhaseApi::Running
        ));
        let unknown = "00000000-0000-0000-0000-000000000000".to_string();
        assert!(matches!(
            rt.tail_events(unknown.clone(), 0),
            Err(TrollmError::NotFound(_))
        ));
        assert!(matches!(
            rt.poll_status(unknown),
            Err(TrollmError::NotFound(_))
        ));

        // Unavailable authentication fails without network or model loading;
        // the early empty log must not hide the durable startup error.
        drop(release);
        let expected = match wait_for(&rt, &id, |phase| {
            matches!(phase, RunPhaseApi::Failed { .. })
        }) {
            RunPhaseApi::Failed { reason } => reason,
            _ => unreachable!(),
        };
        assert!(expected.contains("needs sign-in"), "{expected}");
        assert!(!run_dir.join("state.snapshot.json").exists());
        drop(rt);
        let reopened = TrollmRuntime::new(base.to_string_lossy().to_string(), None).unwrap();
        assert!(matches!(reopened.poll_status(id.clone()).unwrap().phase,
            RunPhaseApi::Failed { reason } if reason == expected));
        assert!(reopened.tail_events(id, 0).unwrap().is_empty());
        drop(reopened);
        std::fs::remove_dir_all(base).unwrap();
    }

    #[test]
    fn startup_failure_remains_visible_after_runtime_restart() {
        let base = temp_base("durable-startup-failure");
        let rt = TrollmRuntime::new(base.to_string_lossy().to_string(), None).unwrap();
        let flow_text = GOOD_FLOW.replace(
            "mcp: { servers: [], policies: {} }",
            "mcp: { servers: [{ name: browser, url: 'https://example.org/mcp' }], policies: {} }",
        );
        let files: Vec<(&str, &[u8])> = vec![
            ("hello-flow.flow.yaml", flow_text.as_bytes()),
            ("hello.tasks.yaml", GOOD_REGISTRY.as_bytes()),
            ("prompts/greet.md", GOOD_PROMPT.as_bytes()),
        ];
        let manifest = manifest("hello-flow.flow.yaml", "hello.tasks.yaml", &files);
        let mut entries = files;
        entries.push(("manifest.json", &manifest));
        let flow = rt.install_flow_bundle(build_tar(&entries)).unwrap();
        let trust = base.join("trollm/trust");
        std::fs::create_dir_all(&trust).unwrap();
        std::fs::write(trust.join("mcp-roots.pem"), b"invalid certificate").unwrap();
        let id = rt.start_run(flow.flow_sha256, "x".into()).unwrap();
        let phase = wait_for(&rt, &id, |p| matches!(p, RunPhaseApi::Failed { .. }));
        let expected = match phase {
            RunPhaseApi::Failed { reason } => reason,
            _ => unreachable!(),
        };
        assert!(expected.contains("root certificates"), "{expected}");
        assert!(!base
            .join("trollm/runs")
            .join(&id)
            .join("state.snapshot.json")
            .exists());
        drop(rt);
        let reopened = TrollmRuntime::new(base.to_string_lossy().to_string(), None).unwrap();
        assert!(matches!(reopened.poll_status(id.clone()).unwrap().phase,
            RunPhaseApi::Failed { reason } if reason == expected));
        assert!(reopened.tail_events(id, 0).unwrap().is_empty());
    }
}

/// Keep Path import used when stub is off.
#[allow(unused)]
fn _unused(p: &Path) {}

// Optional setup defaults stay inside the existing manifest/hash boundary.
fn setup_fixture() -> serde_json::Value {
    serde_json::json!({
        "format":"trollm.flow-setup.v1", "title":"Greeting", "input":{"label":"Name"},
        "models":{"coder":{"label":"Coder","url":"https://example.org/model.gguf",
            "sha256":"a".repeat(64),"sizeBytes":123,"ctx":2048}},
        "connections":{}
    })
}

fn setup_bundle(descriptor: Option<&[u8]>, pin: &str) -> Vec<u8> {
    let flow = format!("{GOOD_FLOW}\nsetup: {{ path: setup.json, sha256: '{pin}' }}\n");
    let mut files: Vec<(&str, &[u8])> = vec![
        ("hello-flow.flow.yaml", flow.as_bytes()),
        ("hello.tasks.yaml", GOOD_REGISTRY.as_bytes()),
        ("prompts/greet.md", GOOD_PROMPT.as_bytes()),
    ];
    if let Some(bytes) = descriptor {
        files.push(("setup.json", bytes));
    }
    let manifest = manifest("hello-flow.flow.yaml", "hello.tasks.yaml", &files);
    let mut all = vec![("manifest.json", manifest.as_slice())];
    all.extend(files);
    build_tar(&all)
}

fn advisor_bundle(bitnet: bool, enter_tool_task: bool) -> Vec<u8> {
    let mut setup: serde_json::Value = serde_json::from_str(include_str!(
        "../../../flows/examples/bitnet-reasoning.setup.json"
    ))
    .unwrap();
    let mut model = setup["models"]["reasoner"].take();
    if !bitnet {
        model.as_object_mut().unwrap().remove("engine");
        model["sha256"] = serde_json::json!("a".repeat(64));
        model["url"] = serde_json::json!("https://example.org/fixture.gguf");
        model["sizeBytes"] = serde_json::json!(4);
    }
    setup["models"] = serde_json::json!({"advisor": model});
    let data = serde_json::to_vec(&setup).unwrap();
    let mut flow: serde_json::Value = serde_yaml::from_str(GOOD_FLOW).unwrap();
    flow["models"] = serde_json::json!({"advisor": {"ctx": 2048}});
    flow["setup"] = serde_json::json!({"path":"setup.json", "sha256":sha256_hex(&data)});
    flow["nodes"]["with-tool"] =
        serde_json::json!({"kind":"task","taskRef":"tool-task","onVerified":"done"});
    if enter_tool_task {
        flow["entryStep"] = serde_json::json!("with-tool");
    }
    let mut registry: serde_json::Value = serde_yaml::from_str(GOOD_REGISTRY).unwrap();
    registry["tasks"]["greet-task"]["model"] = serde_json::json!("advisor");
    let mut grant = registry["tasks"]["greet-task"].clone();
    grant["tools"] = serde_json::json!(["local.calculate"]);
    registry["tasks"]["tool-task"] = grant;
    let flow = serde_json::to_vec(&flow).unwrap();
    let tasks = serde_json::to_vec(&registry).unwrap();
    let files: Vec<(&str, &[u8])> = vec![
        ("hello-flow.flow.yaml", &flow),
        ("hello.tasks.yaml", &tasks),
        ("prompts/greet.md", GOOD_PROMPT.as_bytes()),
        ("setup.json", &data),
    ];
    let manifest = manifest("hello-flow.flow.yaml", "hello.tasks.yaml", &files);
    let mut all = vec![("manifest.json", manifest.as_slice())];
    all.extend(files);
    build_tar(&all)
}

#[test]
fn installed_bitnet_setup_requires_prose_only_on_reachable_tasks() {
    let base = temp_base("bitnet-task-grants");
    let rt = TrollmRuntime::new(base.to_string_lossy().to_string(), None).unwrap();
    rt.install_flow_bundle(advisor_bundle(true, false))
        .expect("unreachable grant is not a model request");
    rt.install_flow_bundle(advisor_bundle(false, true))
        .expect("ordinary model may use a tool");
    let failure = rt
        .install_flow_bundle(advisor_bundle(true, true))
        .unwrap_err()
        .to_string();
    assert!(
        failure.contains("advisor")
            && failure.contains("tool-task")
            && failure.contains("prose-only"),
        "{failure}"
    );
}

#[cfg(any(feature = "bitnet", feature = "stub"))]
#[test]
fn effective_bitnet_override_rejects_a_tool_task_before_preparation() {
    let base = temp_base("bitnet-config-grants");
    let rt = TrollmRuntime::new(base.to_string_lossy().to_string(), None).unwrap();
    let flow = rt.install_flow_bundle(advisor_bundle(false, true)).unwrap();
    let configured = serde_json::json!({"version":1,"models":{"advisor":{
        "engine":"bitnet","path":base.join("not-provisioned.gguf"),"sha256":trollm_models::BITNET_SHA256,
        "ctx":2048,"temperature":0,"topP":1}},"connections":{}});
    let failure = rt
        .start_run_configured(
            flow.flow_sha256,
            "Check the total.".into(),
            configured.to_string(),
        )
        .unwrap_err()
        .to_string();
    assert!(
        failure.contains("advisor")
            && failure.contains("tool-task")
            && failure.contains("prose-only"),
        "{failure}"
    );
}

#[test]
fn bundled_local_starter_installs_with_pinned_models_and_no_connections() {
    let base = temp_base("local-starter-install");
    let rt = TrollmRuntime::new(base.to_string_lossy().to_string(), None).unwrap();
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
    let bytes =
        std::fs::read(root.join("apps/android/app/src/main/assets/flows/check-total.tar")).unwrap();
    let installed = rt.install_flow_bundle(bytes.clone()).unwrap();
    assert_eq!(installed.flow_id, "check-total");
    let setup: serde_json::Value = serde_json::from_str(
        &rt.flow_setup(installed.flow_sha256.clone())
            .unwrap()
            .unwrap(),
    )
    .unwrap();
    let source_setup: trollm_uniffi::setup::FlowSetup = serde_json::from_slice(
        &std::fs::read(root.join("flows/starters/check-total/setup.json")).unwrap(),
    )
    .unwrap();
    assert_eq!(setup, serde_json::to_value(source_setup).unwrap());
    assert!(setup["connections"].as_object().unwrap().is_empty());
    assert_eq!(setup["models"].as_object().unwrap().len(), 2);
    assert_eq!(setup["input"]["fields"][0]["key"], "text");
    assert_eq!(setup["input"]["fields"][1]["key"], "budget");
    let plan = trollm_core::ExecutionPlan::from_yaml_file(
        &base
            .join("trollm/bundles")
            .join(&installed.flow_sha256)
            .join("check-total.flow.yaml"),
    )
    .unwrap();
    assert!(plan.mcp.servers.is_empty());
    assert_eq!(
        rt.install_flow_bundle(bytes).unwrap().flow_sha256,
        installed.flow_sha256
    );
    std::fs::remove_dir_all(base).unwrap();
}

#[test]
fn setup_install_pins_descriptor_and_changes_root_identity() {
    let base = temp_base("setup-pins");
    let first = serde_json::to_vec(&setup_fixture()).unwrap();
    let a = trollm_uniffi::bundle::install_bundle(
        &base,
        &setup_bundle(Some(&first), &sha256_hex(&first)),
    )
    .unwrap();
    let mut changed = setup_fixture();
    changed["title"] = "Different greeting".into();
    let second = serde_json::to_vec(&changed).unwrap();
    let b = trollm_uniffi::bundle::install_bundle(
        &base,
        &setup_bundle(Some(&second), &sha256_hex(&second)),
    )
    .unwrap();
    assert_ne!(a.flow_sha256, b.flow_sha256);
    assert!(a.bundle_dir.join("setup.json").is_file());
    assert!(trollm_uniffi::bundle::install_bundle(
        &base,
        &setup_bundle(Some(&second), &sha256_hex(&first))
    )
    .is_err());
    std::fs::remove_dir_all(base).unwrap();
}

#[test]
fn setup_install_rejects_missing_invalid_version_and_unknown_fields() {
    let base = temp_base("setup-invalid");
    let bytes = serde_json::to_vec(&setup_fixture()).unwrap();
    assert!(
        trollm_uniffi::bundle::install_bundle(&base, &setup_bundle(None, &sha256_hex(&bytes)))
            .is_err()
    );
    for field in ["format", "unknown"] {
        let mut value = setup_fixture();
        value[field] = "unsupported".into();
        let bytes = serde_json::to_vec(&value).unwrap();
        assert!(trollm_uniffi::bundle::install_bundle(
            &base,
            &setup_bundle(Some(&bytes), &sha256_hex(&bytes))
        )
        .is_err());
    }
    if base.exists() {
        std::fs::remove_dir_all(base).unwrap();
    }
}

#[test]
fn setup_startup_rejects_descriptor_tamper_even_if_manifest_hash_is_updated() {
    let base = temp_base("setup-startup");
    let rt = TrollmRuntime::new(base.to_string_lossy().to_string(), None).unwrap();
    let bytes = serde_json::to_vec(&setup_fixture()).unwrap();
    let installed = rt
        .install_flow_bundle(setup_bundle(Some(&bytes), &sha256_hex(&bytes)))
        .unwrap();
    let dir = base.join("trollm/bundles").join(&installed.flow_sha256);
    let changed = b"{}";
    std::fs::write(dir.join("setup.json"), changed).unwrap();
    let path = dir.join("manifest.json");
    let mut manifest: serde_json::Value =
        serde_json::from_slice(&std::fs::read(&path).unwrap()).unwrap();
    for file in manifest["files"].as_array_mut().unwrap() {
        if file["path"] == "setup.json" {
            file["sha256"] = sha256_hex(changed).into();
        }
    }
    std::fs::write(path, serde_json::to_vec(&manifest).unwrap()).unwrap();
    let error = rt.flow_setup(installed.flow_sha256.clone()).unwrap_err();
    assert!(error.to_string().contains("root flow pin"), "{error}");
    // No-runtime builds intentionally fail before loading a run plan. Setup
    // inspection above must still enforce the pin in every feature variant.
    #[cfg(any(feature = "stub", feature = "llama"))]
    {
        let error = rt
            .start_run(installed.flow_sha256, "hello".into())
            .unwrap_err();
        assert!(error.to_string().contains("root flow pin"), "{error}");
    }
    std::fs::remove_dir_all(base).unwrap();
}

#[test]
fn new_import_rejects_short_provenance_but_installed_legacy_bundle_remains_readable() {
    let base = temp_base("legacy-provenance");
    let hash = "0".repeat(64);
    let legacy_flow = GOOD_FLOW.replace(&hash, "deadbeef");
    let legacy_registry = format!("{GOOD_REGISTRY}\nsourceBaseline: {{ sha256: deadbeef }}\n");
    let files: Vec<(&str, &[u8])> = vec![
        ("hello-flow.flow.yaml", legacy_flow.as_bytes()),
        ("hello.tasks.yaml", legacy_registry.as_bytes()),
        ("prompts/greet.md", GOOD_PROMPT.as_bytes()),
    ];
    let manifest_bytes = manifest("hello-flow.flow.yaml", "hello.tasks.yaml", &files);
    let mut all: Vec<(&str, &[u8])> = vec![("manifest.json", &manifest_bytes)];
    all.extend(files.iter().copied());
    let archive = build_tar(&all);
    let rt = TrollmRuntime::new(base.to_string_lossy().to_string(), None).unwrap();
    let error = rt.install_flow_bundle(archive.clone()).unwrap_err();
    assert!(
        error.to_string().contains("sourceBaseline.sha256"),
        "{error}"
    );
    assert!(rt.list_flows().unwrap().is_empty());
    drop(rt);

    // Reproduce a materialized pre-upgrade install without passing it through
    // the new-import boundary. Its raw bytes and manifest remain unchanged.
    let sha = sha256_hex(legacy_flow.as_bytes());
    let installed = base.join("trollm/bundles").join(&sha);
    for (path, bytes) in &all {
        let path = installed.join(path);
        std::fs::create_dir_all(path.parent().unwrap()).unwrap();
        std::fs::write(path, bytes).unwrap();
    }
    let flow_pin = base.join("trollm/flows").join(format!("{sha}.flow.yaml"));
    std::fs::create_dir_all(flow_pin.parent().unwrap()).unwrap();
    std::fs::write(&flow_pin, legacy_flow.as_bytes()).unwrap();
    let task_sha = sha256_hex(legacy_registry.as_bytes());
    let task_pin = base
        .join("trollm/tasks")
        .join(format!("{task_sha}.tasks.yaml"));
    std::fs::create_dir_all(task_pin.parent().unwrap()).unwrap();
    std::fs::write(&task_pin, legacy_registry.as_bytes()).unwrap();

    let rt = TrollmRuntime::new(base.to_string_lossy().to_string(), None).unwrap();
    assert_eq!(rt.list_flows().unwrap()[0].sha256, sha);
    // This exercises the shared verified loader used by installed run startup.
    assert!(rt.flow_setup(sha.clone()).unwrap().is_none());
    std::fs::remove_file(&flow_pin).unwrap();
    std::fs::remove_file(&task_pin).unwrap();
    let restored = rt.install_flow_bundle(archive).unwrap();
    assert_eq!(restored.flow_sha256, sha);
    assert_eq!(std::fs::read(&flow_pin).unwrap(), legacy_flow.as_bytes());
    assert_eq!(
        std::fs::read(&task_pin).unwrap(),
        legacy_registry.as_bytes()
    );
    assert_eq!(
        std::fs::read(installed.join("manifest.json")).unwrap(),
        manifest_bytes
    );
    drop(rt);
    std::fs::remove_dir_all(base).unwrap();
}

#[test]
fn new_bundle_import_rejects_authoring_typos_and_reasoner_tool_grants() {
    let base = temp_base("closed-authoring");
    let rt = TrollmRuntime::new(base.to_string_lossy().to_string(), None).unwrap();
    for (flow, registry, expected) in [
        (
            GOOD_FLOW.replace(
                "taskRef: greet-task",
                "taskRef: greet-task\n    onEror: { retry: 2 }",
            ),
            GOOD_REGISTRY.to_string(),
            "onEror",
        ),
        (
            GOOD_FLOW.to_string(),
            GOOD_REGISTRY.replace(
                "tools: []",
                "tools: []\n    mutation: { idempotency: intent-log }",
            ),
            "mutation",
        ),
        (
            GOOD_FLOW.to_string(),
            GOOD_REGISTRY
                .replace("model: coder", "model: reasoner")
                .replace("tools: []", "tools: [srv.read]"),
            "reasoner",
        ),
        (
            GOOD_FLOW.to_string(),
            format!("{GOOD_REGISTRY}\nsourceBaseline: {{ sha256: deadbeef }}\n"),
            "sourceBaseline.sha256",
        ),
        (
            GOOD_FLOW.replace(
                "policies: {}",
                "policies: { srv.read: { rety: { attempts: 2 } } }",
            ),
            GOOD_REGISTRY.to_string(),
            "rety",
        ),
    ] {
        let files: Vec<(&str, &[u8])> = vec![
            ("hello-flow.flow.yaml", flow.as_bytes()),
            ("hello.tasks.yaml", registry.as_bytes()),
            ("prompts/greet.md", GOOD_PROMPT.as_bytes()),
        ];
        let manifest_bytes = manifest("hello-flow.flow.yaml", "hello.tasks.yaml", &files);
        let mut all: Vec<(&str, &[u8])> = vec![("manifest.json", &manifest_bytes)];
        all.extend(files);
        let error = rt.install_flow_bundle(build_tar(&all)).unwrap_err();
        assert!(
            error.to_string().contains(expected),
            "expected {expected}: {error}"
        );
        assert!(rt.list_flows().unwrap().is_empty());
    }
    drop(rt);
    std::fs::remove_dir_all(base).unwrap();
}

fn routing_bundle(flow: &str, registry: &str) -> Vec<u8> {
    let files: Vec<(&str, &[u8])> = vec![
        ("hello-flow.flow.yaml", flow.as_bytes()),
        ("hello.tasks.yaml", registry.as_bytes()),
        ("prompts/greet.md", GOOD_PROMPT.as_bytes()),
    ];
    let manifest = manifest("hello-flow.flow.yaml", "hello.tasks.yaml", &files);
    let mut all: Vec<(&str, &[u8])> = vec![("manifest.json", &manifest)];
    all.extend(files);
    build_tar(&all)
}

fn routing_sources() -> (String, String) {
    (
        GOOD_FLOW.replace("onVerified: done", "routes: { finish: done }\n    promptSupplement: Choose a legal route."),
        GOOD_REGISTRY
            .replace("tools: []", "tools: [flow.choose]\n    completion: flow-route\n    maxOutputTokens: 128\n    generationTimeoutS: 5")
            .replace("outputs: { report: { from: model, type: prose } }", "outputs: {}"),
    )
}

#[test]
fn routing_bundle_import_needs_no_remote_server_or_setup_connection() {
    let base = temp_base("flow-route-import");
    let rt = TrollmRuntime::new(base.to_string_lossy().to_string(), None).unwrap();
    let (flow, registry) = routing_sources();
    let installed = rt
        .install_flow_bundle(routing_bundle(&flow, &registry))
        .unwrap();
    assert_eq!(installed.flow_id, "hello-flow");
    assert!(rt.flow_setup(installed.flow_sha256).unwrap().is_none());
    assert_eq!(rt.list_flows().unwrap().len(), 1);
    drop(rt);
    std::fs::remove_dir_all(base).unwrap();
}

#[test]
fn routing_bundle_import_rejects_invalid_routes_and_control_grants() {
    let base = temp_base("flow-route-reject");
    let rt = TrollmRuntime::new(base.to_string_lossy().to_string(), None).unwrap();
    let (flow, registry) = routing_sources();
    for (flow, registry) in [
        (
            flow.replace("finish: done", "finish: missing"),
            registry.clone(),
        ),
        (
            flow.replace("finish: done", "bad.name: done"),
            registry.clone(),
        ),
        (
            flow.clone(),
            registry.replace("flow.choose", "flow.unknown"),
        ),
        (
            flow.clone(),
            registry.replace("model: coder", "model: reasoner"),
        ),
        (
            flow.clone(),
            registry.replace("tools: [flow.choose]", "tools: []"),
        ),
        (
            flow.clone(),
            registry.replace("completion: flow-route", "completion: tool-result"),
        ),
        (
            flow.replace(
                "servers: []",
                "servers: [{ name: flow, url: 'https://example.org/mcp' }]",
            ),
            registry.clone(),
        ),
        (
            flow.replace("policies: {}", "policies: { flow.choose: {} }"),
            registry.clone(),
        ),
    ] {
        assert!(rt
            .install_flow_bundle(routing_bundle(&flow, &registry))
            .is_err());
        assert!(rt.list_flows().unwrap().is_empty());
    }
    drop(rt);
    std::fs::remove_dir_all(base).unwrap();
}

#[test]
fn owned_installation_pins_dependency_revision_without_replacing_legacy() {
    let base = temp_base("source-revisions");
    let rt = TrollmRuntime::new(base.to_string_lossy().to_string(), None).unwrap();
    let legacy = rt.install_flow_bundle(good_bundle()).unwrap();
    let first = rt.install_source_bundle(good_bundle()).unwrap();
    let changed_prompt = b"Changed task instructions for {{ user_input }}";
    let files: Vec<(&str, &[u8])> = vec![
        ("hello-flow.flow.yaml", GOOD_FLOW.as_bytes()),
        ("hello.tasks.yaml", GOOD_REGISTRY.as_bytes()),
        ("prompts/greet.md", changed_prompt),
    ];
    let manifest = manifest("hello-flow.flow.yaml", "hello.tasks.yaml", &files);
    let mut archive = vec![("manifest.json", manifest.as_slice())];
    archive.extend(files);
    let bytes = build_tar(&archive);
    let changed = rt.install_source_bundle(bytes.clone()).unwrap();
    assert_eq!(legacy.flow_sha256, first.flow_sha256);
    assert_eq!(first.flow_sha256, changed.flow_sha256);
    assert_ne!(first.installation_sha256, changed.installation_sha256);
    assert_eq!(changed.installation_sha256, sha256_hex(&manifest));
    assert_eq!(changed.archive_sha256, sha256_hex(&bytes));
    assert_eq!(
        rt.install_source_bundle(bytes).unwrap().bundle_dir,
        changed.bundle_dir
    );
    assert_ne!(first.bundle_dir, changed.bundle_dir);
    assert_ne!(legacy.bundle_dir, first.bundle_dir);
    assert_eq!(
        std::fs::read(std::path::Path::new(&changed.bundle_dir).join("prompts/greet.md")).unwrap(),
        changed_prompt
    );
    assert!(
        std::fs::read(std::path::Path::new(&first.bundle_dir).join("prompts/greet.md")).unwrap()
            != changed_prompt
    );
    // Source revisions do not publish an ambiguous root-only discovery entry.
    assert_eq!(rt.list_flows().unwrap().len(), 1);
    std::fs::remove_dir_all(base).unwrap();
}

#[cfg(feature = "bitnet")]
#[test]
#[ignore = "requires TROLLM_TEST_BITNET_MODEL and TROLLM_TEST_BITNET_BUNDLE"]
fn bitnet_bundle_resumes_with_its_pinned_engine_and_actual_prose() {
    use std::time::{Duration, Instant};
    use trollm_uniffi::{RunPhaseApi, RunStatusInfo};

    fn wait_for(
        rt: &TrollmRuntime,
        id: &str,
        ready: impl Fn(&RunStatusInfo) -> bool,
    ) -> RunStatusInfo {
        let deadline = Instant::now() + Duration::from_secs(180);
        loop {
            let status = rt.poll_status(id.to_owned()).unwrap();
            if ready(&status) {
                return status;
            }
            assert!(
                Instant::now() < deadline,
                "timed out in {:?} (active {})",
                status.phase,
                status.worker_active
            );
            std::thread::sleep(Duration::from_millis(50));
        }
    }

    const CHILD_DIR: &str = "TROLLM_BITNET_TEST_CHILD_DIR";
    if let Some(base) = std::env::var_os(CHILD_DIR).map(PathBuf::from) {
        let data = std::fs::read(std::env::var_os("TROLLM_TEST_BITNET_BUNDLE").unwrap()).unwrap();
        let model_path =
            std::fs::canonicalize(std::env::var_os("TROLLM_TEST_BITNET_MODEL").unwrap()).unwrap();
        let rt = TrollmRuntime::new(base.to_string_lossy().to_string(), None).unwrap();
        let flow = rt.install_flow_bundle(data).unwrap();
        let setup: serde_json::Value =
            serde_json::from_str(&rt.flow_setup(flow.flow_sha256.clone()).unwrap().unwrap())
                .unwrap();
        let model = &setup["models"]["reasoner"];
        assert_eq!(model["sha256"], trollm_models::BITNET_SHA256);
        let config = serde_json::json!({"version":1,"connections":{},"models":{"reasoner":{
            "engine":model["engine"],"path":model_path,"sha256":model["sha256"],
            "ctx":model["ctx"],"temperature":model["temperature"],"topP":model["topP"]
        }}});
        let id = rt.start_run_configured(flow.flow_sha256,
            "A receipt totals 80.09 and the budget is 80.00. Is the receipt over budget? Answer yes or no.".into(),
            config.to_string()).unwrap();
        let run = base.join("trollm/runs").join(&id);
        wait_for(&rt, &id, |_| run.join("state.snapshot.json").is_file());
        rt.pause(id.clone()).unwrap();
        wait_for(&rt, &id, |s| matches!(s.phase, RunPhaseApi::Paused { .. }));
        let saved: serde_json::Value =
            serde_json::from_slice(&std::fs::read(run.join("configuration.json")).unwrap())
                .unwrap();
        assert_eq!(saved, config);
        std::fs::write(base.join("test-run-id"), &id).unwrap();
        // Process exit discards the parked worker. No other process is using this test directory.
        return;
    }

    let base = temp_base("bitnet-real-resume");
    let child = std::process::Command::new(std::env::current_exe().unwrap())
        .args([
            "--ignored",
            "--exact",
            "bitnet_bundle_resumes_with_its_pinned_engine_and_actual_prose",
            "--nocapture",
        ])
        .env(CHILD_DIR, &base)
        .status()
        .unwrap();
    assert!(child.success());
    let id = std::fs::read_to_string(base.join("test-run-id")).unwrap();
    let reopened = TrollmRuntime::new(base.to_string_lossy().to_string(), None).unwrap();
    assert!(!reopened.poll_status(id.clone()).unwrap().worker_active);
    reopened.resume(id.clone()).unwrap();
    let status = wait_for(&reopened, &id, |s| !s.worker_active);
    let events = reopened.tail_events(id, 0).unwrap();
    if !matches!(status.phase, RunPhaseApi::Succeeded) {
        for event in &events {
            eprintln!("{}", event.json);
        }
        panic!("BitNet run failed: {:?}", status.phase);
    }
    assert!(status
        .final_report
        .as_deref()
        .is_some_and(|s| !s.trim().is_empty()));
    assert!(events
        .iter()
        .any(|e| e.event_type == "model_call" && e.json.contains("bitnet-i2s")));
    assert!(!events.iter().any(|e| e.event_type == "tool_call_intent"));
}

#[cfg(feature = "bitnet")]
#[test]
#[ignore = "requires the official GGUF in TROLLM_TEST_BITNET_MODEL"]
fn bitnet_receipt_verifies_the_real_model_boundary_with_a_missing_budget() {
    use trollm_core::{ExecutionPlan, Executor, RunDir, RunStatus, SlotMap, TaskRegistry};
    use trollm_models::{bitnet::BitNetSlot, llama::LlamaCppOptions};

    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
    let plan =
        ExecutionPlan::from_yaml_file(&root.join("flows/examples/bitnet-reasoning.flow.yaml"))
            .unwrap();
    let tasks = TaskRegistry::from_yaml_file(&root.join("flows/tasks/bitnet-reasoning.tasks.yaml"))
        .unwrap();
    let base = temp_base("bitnet-synthetic-receipt");
    let run = RunDir::under(&base);
    let weights = PathBuf::from(std::env::var_os("TROLLM_TEST_BITNET_MODEL").unwrap());
    let model = BitNetSlot::with_options(
        &weights,
        2048,
        LlamaCppOptions {
            temperature: 0.0,
            ..Default::default()
        },
    )
    .unwrap();
    let gateway = trollm_mcp::McpGateway::new(
        Vec::new(),
        Default::default(),
        base.join("cache"),
        run.artifacts_dir(),
        None,
    )
    .unwrap();
    let mut executor = Executor::new(plan, tasks,
        "A receipt totals 80.09. The budget is missing. Can you tell whether the receipt is over budget? Answer in one short sentence.".into(),
        SlotMap::new().with("reasoner", model), gateway, run.clone()).unwrap();
    // This authored input is synthetic. Retain the one call in this process only.
    executor.start_model_call_capture(1, 8192).unwrap();
    assert_eq!(executor.run_until_blocked().unwrap(), RunStatus::Succeeded);
    let capture = serde_json::to_value(executor.take_model_call_capture().unwrap()).unwrap();
    assert_eq!(capture["omittedCalls"], 0);
    let sample = &capture["calls"][0];
    let record = std::fs::read_to_string(run.events_path())
        .unwrap()
        .lines()
        .map(|line| serde_json::from_str::<serde_json::Value>(line).unwrap())
        .find(|event| event["type"] == "model_call")
        .unwrap();
    let response = sample["responseText"].as_str().unwrap();
    assert!(!response.is_empty());
    assert_eq!(sample["eventSeq"], record["seq"]);
    assert_eq!(
        record["requestPromptSha256"],
        sha256_hex(sample["request"]["prompt"].as_str().unwrap().as_bytes())
    );
    assert_eq!(
        record["modelIo"]["response"]["sha256"],
        sha256_hex(response.as_bytes())
    );
    assert!(
        record["modelIo"]["firstSampledTokenMs"].as_u64().unwrap()
            <= record["ms"].as_u64().unwrap()
    );
    assert_eq!(record["diagnostics"]["settings"]["engine"], "bitnet-i2s");
    eprintln!(
        "Synthetic missing-budget report: {response}; first non-EOG token {} ms",
        record["modelIo"]["firstSampledTokenMs"]
    );
}

#[cfg(all(feature = "stub", not(feature = "llama")))]
#[test]
fn android_diagnostic_checks_consent_and_exports_original_event_links() {
    use serde_json::{json, Value};
    use std::thread;
    use std::time::{Duration, Instant};
    use trollm_uniffi::{setup::DiagnosticLevel, DiagnosticBuildIdentity, DiagnosticDevice};

    let base = temp_base("android-diagnostic");
    let rt = TrollmRuntime::new(base.to_string_lossy().to_string(), None).unwrap();
    let identity = DiagnosticBuildIdentity {
        app_version: env!("CARGO_PKG_VERSION").into(),
        app_version_code: 92,
        editor_revision: Some("c".repeat(64)),
        perfetto_revision: Some("v59.1-1e9c61e98".into()),
    };
    let device = DiagnosticDevice {
        manufacturer: "Host test".into(),
        model: "Stub".into(),
        soc_manufacturer: "Host test".into(),
        soc_model: "Stub".into(),
        android_sdk: 33,
        firmware_build: "synthetic-test".into(),
        abi: "arm64-v8a".into(),
        application_id: "com.trollm.app.diagnostic.rc".into(),
        apk_sha256: "a".repeat(64),
        revision: "b".repeat(40),
        build_identity: Some(identity.clone()),
    };
    let finish = |runtime: &TrollmRuntime, run: &str| {
        let deadline = Instant::now() + Duration::from_secs(5);
        while runtime.run_worker_active(run) && Instant::now() < deadline {
            thread::sleep(Duration::from_millis(10));
        }
        assert!(!runtime.run_worker_active(run));
    };
    let mut setup = setup_fixture();
    setup["diagnosticCapture"] = json!("receipts");
    setup["diagnosticEvaluation"] =
        json!({"casePackSha256":"c".repeat(64), "casesByTask":{"greet-task":"greeting"}});
    let bytes = serde_json::to_vec(&setup).unwrap();
    let pack = rt
        .install_flow_bundle(setup_bundle(Some(&bytes), &sha256_hex(&bytes)))
        .unwrap();
    let ordinary = rt
        .start_run(pack.flow_sha256.clone(), "plain".into())
        .unwrap();
    finish(&rt, &ordinary);
    assert!(rt
        .read_run_diagnostic(ordinary.clone(), false)
        .unwrap()
        .is_none());
    assert!(rt
        .tail_events(ordinary, 0)
        .unwrap()
        .iter()
        .all(|e| !e.json.contains("modelIo")));

    let input = "Authorization: Bearer sample-testing-secret";
    let capped = rt
        .start_diagnostic_run(
            pack.flow_sha256.clone(),
            input.into(),
            None,
            DiagnosticLevel::Content,
            device.clone(),
            None,
            None,
        )
        .unwrap();
    finish(&rt, &capped);
    if trollm_core::hardware_timeline::boottime_ns().is_some() {
        let trace = read_trace(&rt, &capped);
        let trace = String::from_utf8_lossy(&trace);
        assert!(trace.contains("model greet coder"));
        assert!(trace.contains("Build model request"));
        assert!(!trace.contains("sample-testing-secret"));
        assert!(!trace.contains("stub model response"));
    }
    let parse = |run: &str, content| -> Value {
        serde_json::from_str(
            &rt.read_run_diagnostic(run.into(), content)
                .unwrap()
                .unwrap(),
        )
        .unwrap()
    };
    let report = parse(&capped, false);
    let overview = rt
        .read_run_diagnostic_overview(capped.clone())
        .unwrap()
        .unwrap();
    assert_eq!(overview.build_identity, Some(identity));
    assert_eq!(
        serde_json::from_str::<Value>(&overview.receipts_json).unwrap(),
        report
    );
    assert!(report.get("buildIdentity").is_none());
    assert!(report.get("appVersion").is_none());
    assert!(report["device"].get("buildIdentity").is_none());
    assert_eq!(report["level"], "receipts");
    assert_eq!(report["flowSha256"], pack.flow_sha256);
    assert_eq!(report["installationSha256"], pack.installation_sha256);
    assert_eq!(report["casePackSha256"], "c".repeat(64));
    assert_eq!(report["modelCalls"][0]["caseId"], "greeting");
    assert_eq!(report["modelCalls"][0]["trialOutcome"], "response");
    assert_eq!(report["modelCalls"][0]["finishReason"], "stop");
    assert!(report.get("content").is_none());
    assert!(rt.read_run_diagnostic(capped, true).unwrap().is_none());

    let installed = rt.install_flow_bundle(good_bundle()).unwrap();
    let run = rt
        .start_diagnostic_run(
            installed.flow_sha256.clone(),
            input.into(),
            None,
            DiagnosticLevel::Content,
            device.clone(),
            None,
            None,
        )
        .unwrap();
    finish(&rt, &run);
    let receipts = parse(&run, false);
    let full = parse(&run, true);
    assert_eq!(receipts["workerId"], full["workerId"]);
    assert!(!full.to_string().contains("sample-testing-secret"));
    assert_eq!(full["contentProvenance"]["exactReplay"], false);
    let linked = full["content"]["calls"][0]["eventSeq"].as_u64().unwrap();
    let original = rt
        .tail_events(run.clone(), 0)
        .unwrap()
        .into_iter()
        .find(|event| event.seq == linked)
        .unwrap();
    let seq = json!(linked);
    let projected = full["journals"]["main"]["records"]
        .as_array()
        .unwrap()
        .iter()
        .find(|row| row["event"]["seq"] == seq)
        .unwrap();
    assert_eq!(
        projected["originalSha256"],
        sha256_hex(original.json.as_bytes())
    );
    rt.delete_run_diagnostic(run.clone()).unwrap();
    assert!(rt.read_run_diagnostic(run, false).unwrap().is_none());

    // A separately installed bundle can retain the same entry plan while
    // changing the registry. The checkpoint must identify the bundle that ran.
    let alternate_base = temp_base("android-diagnostic-alternate-registry");
    let alternate_runtime =
        TrollmRuntime::new(alternate_base.to_string_lossy().to_string(), None).unwrap();
    let alternate_registry = format!("{GOOD_REGISTRY}\n# alternate registry bytes\n");
    let alternate = alternate_runtime
        .install_flow_bundle(bundle_with_good_flow_registry(&alternate_registry))
        .unwrap();
    assert_eq!(alternate.flow_sha256, installed.flow_sha256);
    assert_ne!(alternate.installation_sha256, installed.installation_sha256);
    let alternate_run = alternate_runtime
        .start_diagnostic_run(
            alternate.flow_sha256.clone(),
            "fixture".into(),
            None,
            DiagnosticLevel::Receipts,
            device.clone(),
            None,
            None,
        )
        .unwrap();
    finish(&alternate_runtime, &alternate_run);
    let report: Value = serde_json::from_str(
        &alternate_runtime
            .read_run_diagnostic(alternate_run, false)
            .unwrap()
            .unwrap(),
    )
    .unwrap();
    assert_eq!(report["flowSha256"], installed.flow_sha256);
    assert_eq!(report["installationSha256"], alternate.installation_sha256);
    std::fs::remove_dir_all(alternate_base).unwrap();

    let fixture = rt.install_flow_bundle(pausing_bundle()).unwrap();
    let paused = rt
        .start_diagnostic_run(
            fixture.flow_sha256,
            "fixture".into(),
            None,
            DiagnosticLevel::Receipts,
            device.clone(),
            None,
            None,
        )
        .unwrap();
    let paused_report = |runtime: &TrollmRuntime, previous: Option<&Value>| -> Value {
        let deadline = Instant::now() + Duration::from_secs(5);
        loop {
            let status = runtime.poll_status(paused.clone()).unwrap();
            if matches!(status.phase, trollm_uniffi::RunPhaseApi::Paused { .. })
                && status.worker_active
            {
                if let Some(raw) = runtime.read_run_diagnostic(paused.clone(), false).unwrap() {
                    let current: Value = serde_json::from_str(&raw).unwrap();
                    if previous.is_none_or(|worker| current["workerId"] != *worker) {
                        return current;
                    }
                }
            }
            assert!(Instant::now() < deadline);
            thread::sleep(Duration::from_millis(10));
        }
    };
    let original = paused_report(&rt, None);
    assert!(rt.open_run_perfetto(paused.clone()).is_err());
    assert!(rt.delete_run_perfetto(paused.clone()).is_err());
    drop(rt);
    let reopened = TrollmRuntime::new(base.to_string_lossy().to_string(), None).unwrap();
    assert!(!reopened.run_worker_active(&paused));
    reopened
        .resume_diagnostic_run(paused.clone(), DiagnosticLevel::Receipts, device)
        .unwrap();
    let resumed = paused_report(&reopened, Some(&original["workerId"]));
    assert_eq!(resumed["resumedWorker"], true);
    assert_eq!(resumed["runId"], paused);
    assert_eq!(
        resumed["installationSha256"],
        original["installationSha256"]
    );
    assert!(
        resumed["modelCalls"][0]["seq"].as_u64().unwrap()
            > original["modelCalls"][0]["seq"].as_u64().unwrap()
    );
    reopened.cancel(paused.clone()).unwrap();
    let deadline = Instant::now() + Duration::from_secs(5);
    while reopened.run_worker_active(&paused) {
        assert!(Instant::now() < deadline);
        thread::sleep(Duration::from_millis(10));
    }
    if trollm_core::hardware_timeline::boottime_ns().is_some() {
        let trace = read_trace(&reopened, &paused);
        let trace = String::from_utf8_lossy(&trace);
        assert!(trace.contains(original["workerId"].as_str().unwrap()));
        assert!(trace.contains(resumed["workerId"].as_str().unwrap()));
        assert!(trace.contains("Cold resume requested"));
        assert!(trace.contains("Authored pause"));
        reopened.delete_run_diagnostic(paused.clone()).unwrap();
        assert!(reopened.open_run_perfetto(paused).is_err());
    }
    std::fs::remove_dir_all(base).unwrap();
}

#[cfg(all(feature = "stub", not(feature = "llama")))]
#[test]
fn android_captured_replay_binds_the_ordinary_checkpoint_and_model_store() {
    use serde_json::{json, Value};
    use std::time::{Duration, Instant};
    use trollm_uniffi::{setup::DiagnosticLevel, DiagnosticDevice};

    let base = temp_base("captured-ordinary");
    let app_files = base.join("user/0/com.trollm.app/files");
    let model_store = base.join("volume/Android/data/com.trollm.app/files/models");
    let rc_store = base.join("volume/Android/data/com.trollm.app.diagnostic.rc/files/models");
    let alternate = base.join("another/Android/data/com.trollm.app/files/models");
    for dir in [&app_files, &model_store, &rc_store, &alternate] {
        std::fs::create_dir_all(dir).unwrap();
    }
    let rt = TrollmRuntime::android(
        app_files.to_string_lossy().into_owned(),
        Some(model_store.to_string_lossy().into_owned()),
        None,
    )
    .unwrap();
    assert!(TrollmRuntime::android(
        app_files.to_string_lossy().into_owned(),
        Some(rc_store.to_string_lossy().into_owned()),
        None,
    )
    .is_err());

    let model = model_store.join("candidate.gguf");
    std::fs::write(&model, b"stub").unwrap();
    let configuration = json!({
        "version": 1,
        "models": {"coder": {"path":model,"sha256":sha256_hex(b"stub"),"ctx":2048,"temperature":0.2,"topP":0.9}},
        "connections": {}
    }).to_string();
    let device = DiagnosticDevice {
        manufacturer: "Host".into(),
        model: "Stub".into(),
        soc_manufacturer: "Host".into(),
        soc_model: "Stub".into(),
        android_sdk: 33,
        firmware_build: "test".into(),
        abi: "arm64-v8a".into(),
        application_id: "com.trollm.app".into(),
        apk_sha256: "a".repeat(64),
        revision: "b".repeat(40),
        build_identity: None,
    };
    let installed = rt.install_flow_bundle(good_bundle()).unwrap();
    let start = |device, level| {
        rt.start_diagnostic_run(
            installed.flow_sha256.clone(),
            "synthetic private input".into(),
            Some(configuration.clone()),
            level,
            device,
            None,
            None,
        )
    };
    for other in [
        "com.trollm.app.diagnostic.rc",
        "com.trollm.app.diagnostic",
        "com.trollm.app.diagnostic.trial",
    ] {
        let mut mismatched = device.clone();
        mismatched.application_id = other.into();
        assert!(start(mismatched, DiagnosticLevel::Content).is_err());
    }
    let wait = |run: &str| {
        let limit = Instant::now() + Duration::from_secs(5);
        while rt.run_worker_active(run) && Instant::now() < limit {
            std::thread::sleep(Duration::from_millis(10));
        }
        assert!(!rt.run_worker_active(run));
    };
    let tool_flow = GOOD_FLOW.replace("hello-flow", "hello-tool");
    let tool_tasks = GOOD_REGISTRY.replace("tools: []", "tools: [local.calculate]");
    let files: Vec<(&str, &[u8])> = vec![
        ("hello-tool.flow.yaml", tool_flow.as_bytes()),
        ("hello.tasks.yaml", tool_tasks.as_bytes()),
        ("prompts/greet.md", GOOD_PROMPT.as_bytes()),
    ];
    let tool_manifest = manifest("hello-tool.flow.yaml", "hello.tasks.yaml", &files);
    let mut tar = vec![("manifest.json", tool_manifest.as_slice())];
    tar.extend(files);
    let tool_flow = rt.install_flow_bundle(build_tar(&tar)).unwrap();
    let tool_run = rt
        .start_diagnostic_run(
            tool_flow.flow_sha256,
            "synthetic tool request".into(),
            Some(configuration.clone()),
            DiagnosticLevel::Content,
            device.clone(),
            None,
            None,
        )
        .unwrap();
    wait(&tool_run);
    let tool_report: Value = serde_json::from_str(
        &rt.read_run_diagnostic(tool_run.clone(), true)
            .unwrap()
            .unwrap(),
    )
    .unwrap();
    let tool_seq = tool_report["modelCalls"][0]["seq"].as_u64().unwrap();
    assert!(tool_report["content"]["calls"][0]["request"]["grammarGbnf"].is_string());
    rt.prepare_captured_replay(tool_run, tool_seq).unwrap();

    let receipts = start(device.clone(), DiagnosticLevel::Receipts).unwrap();
    wait(&receipts);
    assert!(rt.prepare_captured_replay(receipts, 1).is_err());

    let run = start(device, DiagnosticLevel::Content).unwrap();
    wait(&run);
    let report: Value =
        serde_json::from_str(&rt.read_run_diagnostic(run.clone(), true).unwrap().unwrap()).unwrap();
    assert_eq!(report["device"]["applicationId"], "com.trollm.app");
    let seq = report["modelCalls"][0]["seq"].as_u64().unwrap();
    assert!(rt.prepare_captured_replay(run.clone(), seq + 1).is_err());
    let prepared = rt.prepare_captured_replay(run.clone(), seq).unwrap();
    assert_eq!(prepared.expected_size_bytes, 4);
    assert!(!prepared.pack_json.contains("synthetic private input"));
    let preview: Value = serde_json::from_str(
        &rt.preview_frozen_replay(prepared.pack_json.clone())
            .unwrap(),
    )
    .unwrap();
    assert_eq!(preview["modelSha256"], sha256_hex(b"stub"));
    assert_eq!(preview["settings"]["seed"], 0);
    assert_eq!(preview["capturedSource"], true);
    assert!(rt
        .preview_frozen_replay(
            prepared
                .pack_json
                .replace(&run, &uuid::Uuid::new_v4().to_string())
        )
        .is_err());

    let config_path = app_files
        .join("trollm/runs")
        .join(&run)
        .join("configuration.json");
    for other in [rc_store, alternate] {
        let outside = other.join("candidate.gguf");
        std::fs::write(&outside, b"stub").unwrap();
        let mut substituted: Value = serde_json::from_str(&configuration).unwrap();
        substituted["models"]["coder"]["path"] = json!(outside);
        std::fs::write(&config_path, substituted.to_string()).unwrap();
        assert!(rt.prepare_captured_replay(run.clone(), seq).is_err());
    }
    std::fs::write(&config_path, &configuration).unwrap();

    let checkpoint = app_files
        .join("trollm/diagnostics")
        .join(format!("{run}.json"));
    let mut saved: Value = serde_json::from_slice(&std::fs::read(&checkpoint).unwrap()).unwrap();
    saved["content"]["redactedFields"] = json!(1);
    std::fs::write(checkpoint, saved.to_string()).unwrap();
    assert!(rt.preview_frozen_replay(prepared.pack_json).is_err());
    assert!(rt.prepare_captured_replay(run, seq).is_err());
    std::fs::remove_dir_all(base).unwrap();
}

#[cfg(all(feature = "stub", not(feature = "llama")))]
#[test]
fn android_diagnostic_hardware_samples_check_worker_consent_and_share_legacy_quota() {
    use serde_json::Value;
    use std::thread;
    use std::time::{Duration, Instant};
    use trollm_uniffi::{
        setup::DiagnosticLevel, DiagnosticDevice, DiagnosticHardwareSample, HardwareMetric,
        HardwareReading,
    };

    let base = temp_base("android-diagnostic-hardware");
    let rt = TrollmRuntime::new(base.to_string_lossy().to_string(), None).unwrap();
    let pack = rt.install_flow_bundle(pausing_bundle()).unwrap();
    let device = DiagnosticDevice {
        manufacturer: "Host test".into(),
        model: "Stub".into(),
        soc_manufacturer: "Host test".into(),
        soc_model: "Stub".into(),
        android_sdk: 33,
        firmware_build: "synthetic-test".into(),
        abi: "arm64-v8a".into(),
        application_id: "com.trollm.app.diagnostic.rc".into(),
        apk_sha256: "a".repeat(64),
        revision: "b".repeat(40),
        build_identity: None,
    };
    let start = |ceiling| {
        rt.start_diagnostic_run(
            pack.flow_sha256.clone(),
            "fixture".into(),
            None,
            ceiling,
            device.clone(),
            None,
            None,
        )
        .unwrap()
    };
    let cancel_and_wait = |run: &str| {
        rt.cancel(run.into()).unwrap();
        let deadline = Instant::now() + Duration::from_secs(5);
        while rt.run_worker_active(run) {
            assert!(Instant::now() < deadline);
            thread::sleep(Duration::from_millis(10));
        }
    };

    let off = start(DiagnosticLevel::Off);
    assert!(rt.diagnostic_sampling_worker(off.clone()).is_none());
    rt.record_diagnostic_hardware_sample(
        off.clone(),
        "other".into(),
        DiagnosticHardwareSample {
            thermal_status: Some(6),
            ..Default::default()
        },
    );
    cancel_and_wait(&off);
    assert!(rt
        .list_run_hardware_timelines(off.clone())
        .unwrap()
        .is_empty());
    assert!(rt.read_run_diagnostic(off, false).unwrap().is_none());

    let run = start(DiagnosticLevel::Receipts);
    let deadline = Instant::now() + Duration::from_secs(5);
    while !matches!(
        rt.poll_status(run.clone()).unwrap().phase,
        trollm_uniffi::RunPhaseApi::Paused { .. }
    ) {
        assert!(Instant::now() < deadline);
        thread::sleep(Duration::from_millis(10));
    }
    let worker = rt.diagnostic_sampling_worker(run.clone()).unwrap();
    let has_clock = trollm_core::hardware_timeline::boottime_ns().is_some();
    assert_eq!(
        rt.hardware_timeline_sampling_worker(run.clone()),
        has_clock.then(|| worker.clone())
    );
    assert!(rt
        .list_run_hardware_timelines(run.clone())
        .unwrap()
        .is_empty());
    rt.record_diagnostic_hardware_sample(
        run.clone(),
        "other".into(),
        DiagnosticHardwareSample {
            thermal_status: Some(6),
            ..Default::default()
        },
    );
    rt.record_diagnostic_sample(run.clone(), worker.clone(), Some(60), Some(1));
    for index in 1..300 {
        assert_eq!(
            rt.diagnostic_sampling_worker(run.clone()),
            Some(worker.clone())
        );
        rt.record_diagnostic_hardware_sample(
            run.clone(),
            worker.clone(),
            DiagnosticHardwareSample {
                thermal_status: Some(2),
                battery_temperature_deci_c: (index == 1).then_some(278),
                battery_voltage_millivolts: (index == 1).then_some(3850),
                battery_current_microamperes: (index == 1).then_some(-220000),
                thermal_headroom: (index == 1).then_some(0.25),
                ..Default::default()
            },
        );
    }
    assert!(rt.diagnostic_sampling_worker(run.clone()).is_none());
    let now = trollm_core::hardware_timeline::boottime_ns();
    if let Some(now) = now {
        assert_eq!(
            rt.hardware_timeline_sampling_worker(run.clone()),
            Some(worker.clone())
        );
        for owner in ["stale worker", worker.as_str()] {
            rt.record_hardware_timeline_poll(
                run.clone(),
                owner.into(),
                now,
                vec![HardwareReading {
                    observed_at_ns: now,
                    read_started_ns: now,
                    metric: HardwareMetric::BatteryTemperature,
                    value: 278.0,
                }],
            );
        }
    }
    rt.record_diagnostic_hardware_sample(
        run.clone(),
        worker.clone(),
        DiagnosticHardwareSample {
            thermal_status: Some(6),
            ..Default::default()
        },
    );
    cancel_and_wait(&run);
    if let Some(now) = now {
        assert_eq!(
            rt.list_run_hardware_timelines(run.clone()).unwrap(),
            vec![worker.clone()]
        );
        let raw = rt.read_run_hardware_timeline(run.clone(), worker).unwrap();
        let timeline = std::str::from_utf8(&raw).unwrap();
        let rows: Vec<Value> = timeline
            .lines()
            .map(|line| serde_json::from_str(line).unwrap())
            .collect();
        assert_eq!(rows[0]["clock"], "boottime_ns");
        assert_eq!(rows.last().unwrap()["type"], "end");
        let polls: Vec<_> = rows.iter().filter(|row| row["type"] == "poll").collect();
        assert_eq!(polls.len(), 1);
        assert_eq!(polls[0]["readings"][0]["observedAtNs"], now);
        assert_eq!(polls[0]["readings"][0]["metric"], "battery_temperature");
        assert_eq!(polls[0]["readings"][0]["unit"], "0.1 degC");
        assert!(rows.iter().any(|row| row["kind"] == "model"
            && row["edge"] == "end"
            && row["tokensOut"] == 4
            && row["journalSeq"].is_number()));
        assert!(!timeline.contains("stub model response"));
    }
    let report: Value =
        serde_json::from_str(&rt.read_run_diagnostic(run, false).unwrap().unwrap()).unwrap();
    let samples = report["deviceSamples"].as_array().unwrap();
    assert_eq!(samples.len(), 300);
    assert_eq!(samples[0]["processPssKiB"], 60);
    assert_eq!(samples[0]["thermalStatus"], 1);
    assert!(samples[0].get("sensors").is_none());
    assert_eq!(
        samples[1]["sensors"],
        serde_json::json!({"batteryTemperatureDeciC":278, "batteryVoltageMillivolts":3850,
            "batteryCurrentMicroamperes":-220000, "thermalHeadroom":0.25})
    );
    assert!(samples[2].get("sensors").is_none());
    assert_eq!(report["omittedDeviceSamples"], 2);
    let hardware = &report["hardwareProfile"];
    assert_eq!(hardware["sampleCount"], 299);
    assert_eq!(hardware["firstOffsetMs"], samples[1]["offsetMs"]);
    assert_eq!(hardware["lastOffsetMs"], samples[299]["offsetMs"]);
    assert_eq!(hardware["thermalStatus"]["max"]["value"], 2);
    std::fs::remove_dir_all(base).unwrap();
}

#[cfg(all(feature = "stub", not(feature = "llama")))]
#[test]
fn android_diagnostic_journals_exclude_off_workers_after_process_loss() {
    use serde_json::{json, Value};
    use std::fs;
    use std::time::{Duration, Instant};
    use trollm_uniffi::{setup::DiagnosticLevel, DiagnosticDevice, RunPhaseApi};

    const CHILD: &str = "TROLLM_ANDROID_DIAGNOSTIC_LOSS_CHILD";
    fn paused(runtime: &TrollmRuntime, id: &str, after: u64) -> u64 {
        let deadline = Instant::now() + Duration::from_secs(6);
        loop {
            let status = runtime.poll_status(id.into()).unwrap();
            if status.worker_active
                && status.last_seq > after
                && matches!(status.phase, RunPhaseApi::Paused { .. })
            {
                return status.last_seq;
            }
            assert!(Instant::now() < deadline, "worker did not pause");
            std::thread::sleep(Duration::from_millis(10));
        }
    }
    if let Some(base) = std::env::var_os(CHILD).map(PathBuf::from) {
        let rt = TrollmRuntime::new(base.to_string_lossy().to_string(), None).unwrap();
        let run_path = base.join("run-id");
        let (run, prior) = if run_path.exists() {
            let run = fs::read_to_string(&run_path).unwrap();
            let previous: u64 = fs::read_to_string(base.join("off-last-seq"))
                .unwrap()
                .parse()
                .unwrap();
            rt.resume_diagnostic_run(
                run.clone(),
                DiagnosticLevel::Content,
                DiagnosticDevice {
                    manufacturer: "Host test".into(),
                    model: "Stub".into(),
                    soc_manufacturer: "Host test".into(),
                    soc_model: "Stub".into(),
                    android_sdk: 33,
                    firmware_build: "synthetic-test".into(),
                    abi: "arm64-v8a".into(),
                    application_id: "com.trollm.app.diagnostic.rc".into(),
                    apk_sha256: "a".repeat(64),
                    revision: "b".repeat(40),
                    build_identity: None,
                },
            )
            .unwrap();
            (run, previous)
        } else {
            let flow = rt.install_flow_bundle(pausing_bundle()).unwrap();
            let run = rt
                .start_run(flow.flow_sha256, "controlled test".into())
                .unwrap();
            (run, 0)
        };
        let last = paused(&rt, &run, prior);
        if prior == 0 {
            fs::write(&run_path, run).unwrap();
            fs::write(base.join("off-last-seq"), last.to_string()).unwrap();
        }
        fs::write(base.join("ready.tmp"), last.to_string()).unwrap();
        fs::rename(base.join("ready.tmp"), base.join("ready")).unwrap();
        loop {
            std::thread::sleep(Duration::from_secs(1));
        }
    }
    let base = temp_base("diagnostic-consent-loss");
    let launch_and_kill = || {
        let mut child = std::process::Command::new(std::env::current_exe().unwrap())
            .args([
                "--exact",
                "android_diagnostic_journals_exclude_off_workers_after_process_loss",
                "--nocapture",
            ])
            .env(CHILD, &base)
            .stdout(std::process::Stdio::null())
            .spawn()
            .unwrap();
        let deadline = Instant::now() + Duration::from_secs(8);
        while !base.join("ready").exists() {
            if let Some(exit) = child.try_wait().unwrap() {
                panic!("diagnostic subprocess exited: {exit}");
            }
            if Instant::now() >= deadline {
                let _ = child.kill();
                let _ = child.wait();
                panic!("diagnostic subprocess failed to establish its pause");
            }
            std::thread::sleep(Duration::from_millis(10));
        }
        child.kill().unwrap();
        assert!(!child.wait().unwrap().success());
        let last = fs::read_to_string(base.join("ready"))
            .unwrap()
            .parse::<u64>()
            .unwrap();
        fs::remove_file(base.join("ready")).unwrap();
        last
    };
    let off_last = launch_and_kill();
    let content_last = launch_and_kill();
    let run = fs::read_to_string(base.join("run-id")).unwrap();
    let runtime = TrollmRuntime::new(base.to_string_lossy().to_string(), None).unwrap();
    let full = || -> Value {
        serde_json::from_str(
            &runtime
                .read_run_diagnostic(run.clone(), true)
                .unwrap()
                .unwrap(),
        )
        .unwrap()
    };
    if trollm_core::hardware_timeline::boottime_ns().is_some() {
        let workers = runtime.list_run_hardware_timelines(run.clone()).unwrap();
        assert_eq!(workers.len(), 1);
        let partial = runtime
            .read_run_hardware_timeline(run.clone(), workers[0].clone())
            .unwrap();
        let partial_rows: Vec<Value> = std::str::from_utf8(&partial)
            .unwrap()
            .lines()
            .map(|line| serde_json::from_str(line).unwrap())
            .collect();
        assert_eq!(partial_rows[0]["workerId"], workers[0]);
        assert!(partial_rows.iter().all(|row| row["type"] != "end"));
    }
    let checkpoint = full();
    let stream = &checkpoint["journals"]["main"];
    assert_eq!(stream["firstSequenceExclusive"], json!(off_last));
    assert_eq!(stream["sourceLastSeq"], json!(content_last));
    let records = stream["records"].as_array().unwrap();
    assert!(!records.is_empty());
    assert!(records.iter().all(|row| row["event"]["seq"]
        .as_u64()
        .is_some_and(|seq| seq > off_last && seq <= content_last)));
    assert!(checkpoint["content"]["calls"]
        .as_array()
        .unwrap()
        .iter()
        .all(|call| call["eventSeq"]
            .as_u64()
            .is_some_and(|seq| seq > off_last && seq <= content_last)));

    runtime.resume(run.clone()).unwrap();
    assert!(paused(&runtime, &run, content_last) > content_last);
    runtime.cancel(run.clone()).unwrap();
    let deadline = Instant::now() + Duration::from_secs(5);
    while runtime.run_worker_active(&run) {
        assert!(Instant::now() < deadline);
        std::thread::sleep(Duration::from_millis(10));
    }
    assert_eq!(full(), checkpoint);
    fs::remove_dir_all(base).unwrap();
}

#[cfg(all(feature = "stub", not(feature = "llama")))]
#[test]
fn android_diagnostic_failed_fresh_start_reserves_no_archive_storage() {
    use trollm_uniffi::{setup::DiagnosticLevel, DiagnosticArchiveBudget, DiagnosticDevice};

    let base = temp_base("diagnostic-archive-failed-custody");
    let rt = TrollmRuntime::new(base.to_string_lossy().to_string(), None).unwrap();
    let installed = rt.install_flow_bundle(good_bundle()).unwrap();
    let private = base.join("trollm");
    let runs = private.join("runs");
    // Fail initial durable custody before any worker directory is addressable.
    // A regular file at the root of the run directory produces the same error
    // even when the host regression suite runs as root.
    std::fs::remove_dir(&runs).unwrap();
    std::fs::write(&runs, b"synthetic startup failure").unwrap();
    let device = DiagnosticDevice {
        manufacturer: "Host test".into(),
        model: "Stub".into(),
        soc_manufacturer: "Host test".into(),
        soc_model: "Stub".into(),
        android_sdk: 33,
        firmware_build: "synthetic".into(),
        abi: "arm64-v8a".into(),
        application_id: "com.trollm.app.diagnostic.rc".into(),
        apk_sha256: "a".repeat(64),
        revision: "b".repeat(40),
        build_identity: None,
    };
    assert!(rt
        .start_diagnostic_run_with_archive_budget(
            installed.flow_sha256,
            "Synthetic startup failure".into(),
            None,
            DiagnosticLevel::Content,
            device,
            None,
            None,
            DiagnosticArchiveBudget::Extended,
        )
        .is_err());
    assert!(!private.join("diagnostic-archives").exists());
    std::fs::remove_dir_all(base).unwrap();
}

#[cfg(all(feature = "stub", not(feature = "llama")))]
#[test]
fn model_check_install_isolated_from_an_import_with_the_same_entry_flow() {
    use serde_json::{json, Value};
    use std::time::{Duration, Instant};

    let base = std::env::temp_dir().join(format!(
        "trollm-model-check-collision-{}",
        uuid::Uuid::new_v4()
    ));
    std::fs::create_dir_all(&base).unwrap();
    let weights = base.join("stub.gguf");
    std::fs::write(&weights, b"stub").unwrap();
    let configuration = json!({
        "version": 1,
        "models": {"reasoner": {"path":weights,"sha256":sha256_hex(b"stub"),"ctx":3072,"temperature":0.2,"topP":0.9}},
        "connections": {}
    }).to_string();
    let runtime = TrollmRuntime::new(base.to_string_lossy().into_owned(), None).unwrap();
    let workload =
        include_bytes!("../../../flows/diagnostics/hardware-model-check/hardware-model-check.tar");
    let mut variant = trollm_uniffi::tar::extract(workload).unwrap();
    let changed = b"Alternative installed prompt.".to_vec();
    variant
        .iter_mut()
        .find(|file| file.path == "prompts/delivery.md")
        .unwrap()
        .data = changed.clone();
    let manifest = variant
        .iter_mut()
        .find(|file| file.path == "manifest.json")
        .unwrap();
    let mut declared: Value = serde_json::from_slice(&manifest.data).unwrap();
    declared["files"]
        .as_array_mut()
        .unwrap()
        .iter_mut()
        .find(|file| file["path"] == "prompts/delivery.md")
        .unwrap()["sha256"] = json!(sha256_hex(&changed));
    manifest.data = serde_json::to_vec(&declared).unwrap();
    let variant = build_tar(
        &variant
            .iter()
            .map(|file| (file.path.as_str(), file.data.as_slice()))
            .collect::<Vec<_>>(),
    );
    let imported = runtime.install_flow_bundle(variant.clone()).unwrap();
    let private = base.join("trollm");
    let historical_store = private
        .join("diagnostic-model-check")
        .join(&imported.installation_sha256);
    let historical = trollm_uniffi::bundle::install_bundle(&historical_store, &variant).unwrap();
    assert_eq!(historical.flow_sha256, imported.flow_sha256);
    let device = trollm_uniffi::DiagnosticDevice {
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
    let wait = |run: &str| {
        let deadline = Instant::now() + Duration::from_secs(5);
        while runtime.run_worker_active(run) {
            assert!(Instant::now() < deadline);
            std::thread::sleep(Duration::from_millis(10));
        }
        assert!(matches!(
            runtime.poll_status(run.to_owned()).unwrap().phase,
            trollm_uniffi::RunPhaseApi::Succeeded
        ));
    };
    let ordinary = runtime
        .start_diagnostic_run(
            imported.flow_sha256.clone(),
            "ordinary input".into(),
            Some(configuration.clone()),
            trollm_uniffi::setup::DiagnosticLevel::Receipts,
            device.clone(),
            None,
            None,
        )
        .unwrap();
    wait(&ordinary);
    assert!(!runtime
        .is_hardware_model_check_run(ordinary.clone())
        .unwrap());
    let ordinary_report: Value = serde_json::from_str(
        &runtime
            .read_run_diagnostic(ordinary.clone(), false)
            .unwrap()
            .unwrap(),
    )
    .unwrap();
    assert_eq!(
        ordinary_report["installationSha256"],
        imported.installation_sha256
    );
    assert!(ordinary_report.get("modelCheck").is_none());
    assert_eq!(
        ordinary_report["modelCalls"][0]["requestPromptSha256"],
        sha256_hex(&changed)
    );

    let check = runtime
        .start_hardware_model_check(configuration.clone(), 4, device)
        .unwrap();
    wait(&check);
    assert!(runtime.is_hardware_model_check_run(check.clone()).unwrap());
    let check_report: Value = serde_json::from_str(
        &runtime
            .read_run_diagnostic(check.clone(), false)
            .unwrap()
            .unwrap(),
    )
    .unwrap();
    assert_ne!(
        check_report["installationSha256"],
        imported.installation_sha256
    );
    assert_eq!(check_report["flowSha256"], imported.flow_sha256);
    assert!(check_report["modelCheck"]["referencesSha256"].is_string());
    assert!(check_report.get("casePackSha256").is_none());
    assert!(check_report.get("evaluationCaseIds").is_none());
    assert!(ordinary_report["casePackSha256"].is_string());
    assert_eq!(runtime.list_flows().unwrap().len(), 1);
    let cold = TrollmRuntime::new(base.to_string_lossy().into_owned(), None).unwrap();
    assert!(cold.is_hardware_model_check_run(check.clone()).unwrap());
    // Simulate reopening a completed run whose workload predates this build.
    // Its same-entry alternate archive remains in the private manifest namespace.
    let marker_path = private.join("runs").join(&check).join("model-check.json");
    let mut marker: Value = serde_json::from_slice(&std::fs::read(&marker_path).unwrap()).unwrap();
    marker["installationSha256"] = json!(historical.installation_sha256);
    std::fs::write(marker_path, serde_json::to_vec(&marker).unwrap()).unwrap();
    assert!(cold.is_hardware_model_check_run(check.clone()).unwrap());
    assert!(cold
        .read_run_diagnostic(check.clone(), false)
        .unwrap()
        .is_some());
    let error = trollm_uniffi::run::spawn_run(
        private,
        imported.flow_sha256.clone(),
        String::new(),
        None,
        Some(check),
        None,
    )
    .err()
    .expect("historical snapshot must refuse execution with incompatible workload");
    assert!(error.to_string().contains("older model check workload"));
    assert!(!cold.is_hardware_model_check_run(ordinary).unwrap());
    let newer = cold
        .start_run_configured(imported.flow_sha256, "ordinary again".into(), configuration)
        .unwrap();
    let until = Instant::now() + Duration::from_secs(5);
    while cold.run_worker_active(&newer) {
        assert!(Instant::now() < until);
        std::thread::sleep(Duration::from_millis(10));
    }
    assert!(matches!(
        cold.poll_status(newer).unwrap().phase,
        trollm_uniffi::RunPhaseApi::Succeeded
    ));
    std::fs::remove_dir_all(base).unwrap();
}

fn file_share_bundle(setup: serde_json::Value, original: Option<&str>, pause: bool) -> Vec<u8> {
    file_share_bundle_with_contract(setup, original, pause, false)
}

fn file_share_bundle_with_contract(
    mut setup: serde_json::Value,
    original: Option<&str>,
    pause: bool,
    rejects_inventory: bool,
) -> Vec<u8> {
    const PLAN: &str = include_str!(
        "../../../flows/diagnostics/shared-file-inspection/shared-file-inspection.flow.yaml"
    );
    const REGISTRY: &str = include_str!(
        "../../../flows/diagnostics/shared-file-inspection/shared-file-inspection.tasks.yaml"
    );
    let registry = if let Some(mime) = original {
        setup["sharing"]["receive"][0]["maxItems"] = 1.into();
        setup["sharing"]["send"][0] = serde_json::json!({
            "source": "artifact", "artifact": "shared-original", "mimeType": mime
        });
        REGISTRY.replace("exportOriginal: false", "exportOriginal: true")
    } else {
        REGISTRY.to_owned()
    };
    let setup = serde_json::to_vec(&setup).unwrap();
    let mut plan: serde_yaml::Value = serde_yaml::from_str(PLAN).unwrap();
    plan["setup"]["sha256"] = serde_yaml::Value::String(sha256_hex(&setup));
    let registry = if rejects_inventory {
        let mut registry: serde_yaml::Value = serde_yaml::from_str(&registry).unwrap();
        let mut rejecting_task = registry["tasks"]["inspect-shared-files"].clone();
        rejecting_task["outputContract"]["outputs"]["inventory"]["schema"] =
            serde_yaml::from_str("{required: [never_present]}").unwrap();
        registry["tasks"]["reject-shared-files"] = rejecting_task;
        plan["limits"]["maxSteps"] = 2.into();
        plan["nodes"]["reject"] = serde_yaml::from_str(
            "{kind: task, taskRef: reject-shared-files, onVerified: done, onError: {retry: 0, then: done}}",
        ).unwrap();
        plan["nodes"]["inspect"]["onVerified"] = "reject".into();
        serde_yaml::to_string(&registry).unwrap()
    } else {
        registry
    };
    if pause {
        plan["nodes"]["inspect"]["onVerified"] = serde_yaml::from_str(
            "{status: paused, reason: test interruption boundary, resumeAt: done}",
        )
        .unwrap();
    }
    let plan = serde_yaml::to_string(&plan).unwrap();
    let files = [
        ("shared-file-inspection.flow.yaml", plan.as_bytes()),
        ("shared-file-inspection.tasks.yaml", registry.as_bytes()),
        ("setup.json", &setup),
    ];
    let manifest = serde_json::json!({
        "format": "trollm.flow-bundle.v1",
        "entryFlow": files[0].0, "taskRegistry": files[1].0,
        "files": files.iter().map(|(path, bytes)| serde_json::json!({"path": path, "sha256": sha256_hex(bytes)})).collect::<Vec<_>>(),
    }).to_string();
    build_tar(&[
        ("manifest.json", manifest.as_bytes()),
        files[0],
        files[1],
        files[2],
    ])
}

fn packaged_file_share_setup() -> serde_json::Value {
    serde_json::from_str(include_str!(
        "../../../flows/diagnostics/shared-file-inspection/setup.json"
    ))
    .unwrap()
}

fn stage_share_test_files(
    base: &Path,
    flow: &str,
    installation: &str,
    items: &[(&str, &[u8])],
) -> (String, String, PathBuf) {
    let id = uuid::Uuid::new_v4().to_string();
    let draft = base.join("trollm/share-drafts").join(&id);
    std::fs::create_dir_all(&draft).unwrap();
    let records = items
        .iter()
        .enumerate()
        .map(|(index, (mime, bytes))| {
            std::fs::write(draft.join(format!("{index}.bin")), bytes).unwrap();
            serde_json::json!({"mimeType":mime,"sizeBytes":bytes.len(),"sha256":sha256_hex(bytes)})
        })
        .collect::<Vec<_>>();
    let manifest = serde_json::to_vec(&serde_json::json!({
        "version":1,"flowSha256":flow,"installationSha256":installation,"input":"files","items":records,
    })).unwrap();
    std::fs::write(draft.join("manifest.json"), &manifest).unwrap();
    (id, sha256_hex(&manifest), draft)
}

fn wait_for_shared_result(rt: &TrollmRuntime, id: &str) {
    let deadline = std::time::Instant::now() + std::time::Duration::from_secs(15);
    while std::time::Instant::now() < deadline {
        let status = rt.poll_status(id.to_string()).unwrap();
        if !status.worker_active {
            assert!(
                matches!(status.phase, trollm_uniffi::RunPhaseApi::Succeeded),
                "{status:?}"
            );
            return;
        }
        std::thread::sleep(std::time::Duration::from_millis(20));
    }
    panic!("attachment workflow did not finish");
}

#[test]
fn shares_multiple_typed_files_via_explicit_model_free_native_start() {
    let temp = temp_base("share-multiple");
    let base = temp.join("user/0/com.trollm.app/files");
    std::fs::create_dir_all(&base).unwrap();
    let rt = TrollmRuntime::android(base.display().to_string(), None, None).unwrap();
    let flow = rt
        .install_flow_bundle(file_share_bundle(packaged_file_share_setup(), None, false))
        .unwrap();
    let installation = rt
        .flow_installation_sha256(flow.flow_sha256.clone())
        .unwrap();
    let originals: &[(&str, &[u8])] = &[
        ("image/png", b"\x89PNG\r\n\x1a\nfixture"),
        ("audio/wav", b"RIFF\x04\0\0\0WAVE"),
        ("application/pdf", b"%PDF-1.4\nsynthetic"),
        ("application/octet-stream", b"\0\x01fixture"),
        (
            "image/svg+xml",
            b"<svg xmlns=\"http://www.w3.org/2000/svg\"/>",
        ),
    ];
    let (draft_id, digest, directory) =
        stage_share_test_files(&base, &flow.flow_sha256, &installation, originals);
    rt.verify_share_draft(
        flow.flow_sha256.clone(),
        draft_id.clone(),
        "files".into(),
        digest.clone(),
    )
    .unwrap();
    assert!(std::fs::read_dir(base.join("trollm/runs"))
        .unwrap()
        .next()
        .is_none());
    let input = serde_json::json!({"files": digest}).to_string();
    assert!(rt
        .start_run(flow.flow_sha256.clone(), input.clone())
        .is_err());
    assert!(rt
        .start_verified_android_run(
            flow.flow_sha256.clone(),
            input.clone(),
            None,
            trollm_uniffi::VerifiedAndroidRunOptions {
                installation_sha256: "f".repeat(64),
                draft_id: Some(draft_id.clone()),
                attempt_id: None,
                operator_remote_allowed: None,
                capture: None,
                record_tool_calls: false,
            },
        )
        .is_err());
    let attempt = uuid::Uuid::new_v4().to_string();
    let run = rt
        .start_verified_android_run(
            flow.flow_sha256,
            input,
            None,
            trollm_uniffi::VerifiedAndroidRunOptions {
                installation_sha256: installation.clone(),
                draft_id: Some(draft_id),
                attempt_id: Some(attempt.clone()),
                operator_remote_allowed: Some(false),
                capture: None,
                record_tool_calls: false,
            },
        )
        .unwrap();
    std::fs::remove_dir_all(directory).unwrap();
    wait_for_shared_result(&rt, &run);
    assert_eq!(
        rt.android_run_installation(run.clone()).unwrap(),
        Some(installation)
    );
    assert_eq!(rt.android_run_attempt(run.clone()).unwrap(), Some(attempt));
    assert!(!base
        .join("trollm/runs")
        .join(&run)
        .join("tool-recording")
        .exists());
    let result = rt
        .read_share_artifact(
            run.clone(),
            "file-inventory".into(),
            "application/json".into(),
        )
        .unwrap();
    let inventory: serde_json::Value = serde_json::from_slice(&result).unwrap();
    assert_eq!(inventory["count"], originals.len());
    for (index, (mime, bytes)) in originals.iter().enumerate() {
        assert_eq!(inventory["items"][index]["mimeType"], *mime);
        assert_eq!(inventory["items"][index]["sha256"], sha256_hex(bytes));
        assert_eq!(
            std::fs::read(
                base.join("trollm/runs")
                    .join(&run)
                    .join("share-inputs")
                    .join(format!("{index}.bin"))
            )
            .unwrap(),
            *bytes
        );
    }
    assert!(rt
        .read_share_artifact(run, "state".into(), "application/json".into())
        .is_err());
    std::fs::remove_dir_all(temp).unwrap();
}

#[test]
fn shares_only_reviewed_single_original_bytes_and_refuses_bad_media() {
    let temp = temp_base("share-original");
    let base = temp.join("user/0/com.trollm.app/files");
    std::fs::create_dir_all(&base).unwrap();
    let rt = TrollmRuntime::android(base.display().to_string(), None, None).unwrap();
    let flow = rt
        .install_flow_bundle(file_share_bundle(
            packaged_file_share_setup(),
            Some("application/octet-stream"),
            false,
        ))
        .unwrap();
    let installation = rt
        .flow_installation_sha256(flow.flow_sha256.clone())
        .unwrap();
    let (invalid, hash, _) = stage_share_test_files(
        &base,
        &flow.flow_sha256,
        &installation,
        &[("image/png", b"not a PNG")],
    );
    assert!(rt
        .verify_share_draft(flow.flow_sha256.clone(), invalid, "files".into(), hash)
        .is_err());
    let (invalid, hash, _) = stage_share_test_files(
        &base,
        &flow.flow_sha256,
        &installation,
        &[
            ("application/pdf", b"%PDF-1.4"),
            ("application/pdf", b"%PDF-1.7"),
        ],
    );
    assert!(rt
        .verify_share_draft(flow.flow_sha256.clone(), invalid, "files".into(), hash)
        .is_err());
    let original = b"\0opaque original";
    let (id, hash, directory) = stage_share_test_files(
        &base,
        &flow.flow_sha256,
        &installation,
        &[("application/octet-stream", original)],
    );
    let run = rt
        .start_verified_android_run(
            flow.flow_sha256,
            serde_json::json!({"files": hash}).to_string(),
            None,
            trollm_uniffi::VerifiedAndroidRunOptions {
                installation_sha256: installation,
                draft_id: Some(id),
                attempt_id: None,
                operator_remote_allowed: None,
                capture: None,
                record_tool_calls: false,
            },
        )
        .unwrap();
    std::fs::remove_dir_all(directory).unwrap();
    wait_for_shared_result(&rt, &run);
    assert!(rt
        .read_share_artifact(run.clone(), "shared-original".into(), "image/png".into())
        .is_err());
    assert_eq!(
        rt.read_share_artifact(
            run.clone(),
            "shared-original".into(),
            "application/octet-stream".into()
        )
        .unwrap(),
        original
    );
    std::fs::write(
        base.join("trollm/runs")
            .join(&run)
            .join("artifacts/shared-original.bin"),
        b"corrupt",
    )
    .unwrap();
    assert!(rt
        .read_share_artifact(
            run,
            "shared-original".into(),
            "application/octet-stream".into()
        )
        .is_err());
    std::fs::remove_dir_all(temp).unwrap();
}

#[test]
fn version_two_share_setup_rejects_ambiguous_or_unimplemented_contracts() {
    let base = temp_base("share-schema");
    let rt = TrollmRuntime::new(base.display().to_string(), None).unwrap();
    for change in [
        "v1",
        "destination",
        "overlap",
        "oversize",
        "uninspected",
        "output",
        "consumer",
    ] {
        let mut setup = packaged_file_share_setup();
        match change {
            "v1" => setup["format"] = "trollm.flow-setup.v1".into(),
            "destination" => setup["sharing"]["receive"][0]["input"] = "unknown".into(),
            "overlap" => {
                setup["sharing"]["receive"][0]["mimeTypes"] =
                    serde_json::json!(["*/*", "image/png"])
            }
            "oversize" => setup["sharing"]["receive"][0]["maxBytes"] = 8_388_609.into(),
            "uninspected" => {
                setup["sharing"]["receive"][0]["mimeTypes"] = serde_json::json!(["image/heic"])
            }
            "output" => setup["sharing"]["send"][0]["artifact"] = "missing".into(),
            "consumer" => {
                setup["input"]["fields"][0]["key"] = "other".into();
                setup["sharing"]["receive"][0]["input"] = "other".into();
            }
            _ => unreachable!(),
        }
        assert!(
            rt.install_flow_bundle(file_share_bundle(setup, None, false))
                .is_err(),
            "{change}"
        );
    }
    std::fs::remove_dir_all(base).unwrap();
}

#[cfg(unix)]
#[test]
fn shared_files_survive_process_death_and_explicit_cold_resume() {
    use std::time::{Duration, Instant};
    const CHILD_BASE: &str = "TROLLM_TEST_SHARED_RESUME_CHILD_BASE";
    if let Some(base) = std::env::var_os(CHILD_BASE) {
        let base = PathBuf::from(base);
        let rt = TrollmRuntime::android(base.display().to_string(), None, None).unwrap();
        let flow = rt
            .install_flow_bundle(file_share_bundle(packaged_file_share_setup(), None, true))
            .unwrap();
        let installation = rt
            .flow_installation_sha256(flow.flow_sha256.clone())
            .unwrap();
        let (draft, digest, directory) = stage_share_test_files(
            &base,
            &flow.flow_sha256,
            &installation,
            &[("application/pdf", b"%PDF-1.4\nretained")],
        );
        let run = rt
            .start_verified_android_run(
                flow.flow_sha256,
                serde_json::json!({"files":digest}).to_string(),
                None,
                trollm_uniffi::VerifiedAndroidRunOptions {
                    installation_sha256: installation,
                    draft_id: Some(draft),
                    attempt_id: None,
                    operator_remote_allowed: None,
                    capture: None,
                    record_tool_calls: false,
                },
            )
            .unwrap();
        std::fs::remove_dir_all(directory).unwrap();
        let deadline = Instant::now() + Duration::from_secs(20);
        while !matches!(
            rt.poll_status(run.clone()).unwrap().phase,
            trollm_uniffi::RunPhaseApi::Paused { .. }
        ) {
            assert!(
                Instant::now() < deadline,
                "child never reached the pause boundary"
            );
            std::thread::sleep(Duration::from_millis(20));
        }
        let acknowledgement = base.join("run-ready-part");
        std::fs::write(&acknowledgement, run).unwrap();
        std::fs::rename(acknowledgement, base.join("run-ready")).unwrap();
        std::thread::sleep(Duration::from_secs(25));
        return;
    }

    let temp = temp_base("share-cold-resume");
    let base = temp.join("user/0/com.trollm.app/files");
    std::fs::create_dir_all(&base).unwrap();
    let mut child = std::process::Command::new(std::env::current_exe().unwrap())
        .args([
            "--exact",
            "shared_files_survive_process_death_and_explicit_cold_resume",
        ])
        .env(CHILD_BASE, &base)
        .spawn()
        .unwrap();
    let deadline = Instant::now() + Duration::from_secs(20);
    let ready = loop {
        if let Ok(run) = std::fs::read_to_string(base.join("run-ready")) {
            break Some(run);
        }
        if Instant::now() >= deadline || child.try_wait().unwrap().is_some() {
            break None;
        }
        std::thread::sleep(Duration::from_millis(20));
    };
    let _ = child.kill();
    child.wait().unwrap();
    let run = ready.expect("child did not commit its run receipt");
    let rt = TrollmRuntime::android(base.display().to_string(), None, None).unwrap();
    let status = rt.poll_status(run.clone()).unwrap();
    assert!(!status.worker_active);
    assert!(matches!(
        status.phase,
        trollm_uniffi::RunPhaseApi::Paused { .. }
    ));
    rt.resume(run.clone()).unwrap();
    wait_for_shared_result(&rt, &run);
    let result = rt
        .read_share_artifact(run, "file-inventory".into(), "application/json".into())
        .unwrap();
    let inventory: serde_json::Value = serde_json::from_slice(&result).unwrap();
    assert_eq!(
        inventory["items"][0]["sha256"],
        sha256_hex(b"%PDF-1.4\nretained")
    );
    std::fs::remove_dir_all(temp).unwrap();
}

fn read_trace(runtime: &TrollmRuntime, run: &str) -> Vec<u8> {
    let stream = runtime.open_run_perfetto(run.into()).unwrap();
    let mut output = Vec::new();
    loop {
        let chunk = stream.next_chunk().unwrap();
        assert!(chunk.len() <= 64 * 1024);
        if chunk.is_empty() {
            break;
        }
        output.extend(chunk);
    }
    assert!(stream.next_chunk().unwrap().is_empty());
    output
}

#[test]
fn verified_ordinary_start_records_imported_tool_calls_with_independent_measurements() {
    use trollm_uniffi::{
        setup::DiagnosticLevel, DiagnosticArchiveBudget, DiagnosticDevice,
        VerifiedAndroidRunOptions, VerifiedRunCapture,
    };

    let temp = temp_base("ordinary-tool-recording");
    let base = temp.join("user/0/com.trollm.app/files");
    std::fs::create_dir_all(&base).unwrap();
    let rt = TrollmRuntime::android(base.display().to_string(), None, None).unwrap();
    let prose = rt.install_flow_bundle(good_bundle()).unwrap();
    assert!(!rt.flow_has_recordable_tools(prose.flow_sha256).unwrap());
    let bundled = rt
        .install_flow_bundle(
            include_bytes!("../../../apps/android/app/src/main/assets/flows/check-total.tar")
                .to_vec(),
        )
        .unwrap();
    assert!(rt.flow_has_recordable_tools(bundled.flow_sha256).unwrap());
    let flow = rt
        .install_flow_bundle(file_share_bundle(packaged_file_share_setup(), None, false))
        .unwrap();
    assert!(rt
        .flow_has_recordable_tools(flow.flow_sha256.clone())
        .unwrap());
    let installation = rt
        .flow_installation_sha256(flow.flow_sha256.clone())
        .unwrap();
    let (draft, digest, _) = stage_share_test_files(
        &base,
        &flow.flow_sha256,
        &installation,
        &[("application/pdf", b"%PDF-1.4\nfixture")],
    );
    let input = serde_json::json!({"files": digest}).to_string();
    let options = VerifiedAndroidRunOptions {
        installation_sha256: installation.clone(),
        draft_id: Some(draft),
        attempt_id: None,
        operator_remote_allowed: None,
        capture: Some(VerifiedRunCapture {
            level: DiagnosticLevel::Receipts,
            device: DiagnosticDevice {
                manufacturer: "Test".into(),
                model: "Host".into(),
                soc_manufacturer: "Test".into(),
                soc_model: "Fixture".into(),
                android_sdk: 36,
                firmware_build: "local".into(),
                abi: "x86_64".into(),
                application_id: "com.trollm.app".into(),
                apk_sha256: "a".repeat(64),
                revision: "b".repeat(40),
                build_identity: None,
            },
            budget: DiagnosticArchiveBudget::Compact,
        }),
        record_tool_calls: true,
    };
    assert!(rt
        .start_verified_android_run(
            flow.flow_sha256.clone(),
            input.clone(),
            None,
            VerifiedAndroidRunOptions {
                attempt_id: Some(uuid::Uuid::new_v4().to_string()),
                ..options.clone()
            }
        )
        .is_err());
    let run = rt
        .start_verified_android_run(flow.flow_sha256, input.clone(), None, options)
        .unwrap();
    wait_for_shared_result(&rt, &run);
    assert_eq!(
        rt.android_run_installation(run.clone()).unwrap(),
        Some(installation)
    );
    let path = base.join("trollm/runs").join(&run);
    assert_eq!(
        std::fs::read_to_string(path.join("user_input.txt")).unwrap(),
        input
    );
    let events = std::fs::read_to_string(path.join("events.jsonl")).unwrap();
    let events = events
        .lines()
        .map(|line| serde_json::from_str::<serde_json::Value>(line).unwrap())
        .collect::<Vec<_>>();
    let request = events
        .iter()
        .find(|event| event["type"] == "tool_call_recorded_request")
        .unwrap();
    assert!(events
        .iter()
        .any(|event| event["type"] == "tool_call_result"
            && event["recordedRequestSeq"] == request["seq"]
            && event["recording"].is_object()));
    assert!(std::fs::read_dir(path.join("tool-recording"))
        .unwrap()
        .next()
        .is_some());
    if trollm_core::hardware_timeline::boottime_ns().is_some() {
        let workers = rt.list_run_hardware_timelines(run.clone()).unwrap();
        let worker = workers.first().unwrap().clone();
        let raw = rt
            .read_run_hardware_timeline(run.clone(), worker.clone())
            .unwrap();
        let stream = rt.open_run_hardware_timeline(run.clone(), worker).unwrap();
        let mut copy = Vec::new();
        loop {
            let bytes = stream.next_chunk().unwrap();
            if bytes.is_empty() {
                break;
            }
            copy.extend(bytes);
        }
        assert_eq!(raw, copy);
        let rows = std::str::from_utf8(&raw)
            .unwrap()
            .lines()
            .map(|line| serde_json::from_str::<serde_json::Value>(line).unwrap())
            .collect::<Vec<_>>();
        let journal = rows
            .iter()
            .filter(|e| e["track"] == "journal")
            .collect::<Vec<_>>();
        assert_eq!(journal.len(), events.len());
        for (event, observed) in events.iter().zip(journal) {
            assert_eq!(observed["label"], event["type"]);
            assert_eq!(observed["journalSeq"], event["seq"]);
            assert!(
                observed["timestampNs"].as_u64().unwrap()
                    >= rows[0]["captureStartedNs"].as_u64().unwrap()
            );
        }
        let info: serde_json::Value =
            serde_json::from_str(&rt.run_perfetto_info(run.clone()).unwrap()).unwrap();
        assert_eq!(info["incompleteWorkers"], 0);
        let bytes = read_trace(&rt, &run);
        let trace = String::from_utf8_lossy(&bytes);
        for expected in [
            "run_started",
            "direct_tool_step",
            "local_call",
            "tool_call_result",
            "run_ended",
        ] {
            assert!(trace.contains(expected), "missing {expected}");
        }
        assert!(!trace.contains("%PDF-1.4") && !trace.contains(&input));
        if let Some(path) = std::env::var_os("TROLLM_PERFETTO_RUN") {
            std::fs::write(path, &bytes).unwrap();
        }
    }
    let archives: serde_json::Value =
        serde_json::from_str(&rt.list_diagnostic_archives(run).unwrap()).unwrap();
    assert!(!archives.as_array().unwrap().is_empty());
    std::fs::remove_dir_all(temp).unwrap();
}

#[test]
fn share_refuses_latest_artifact_from_a_rejected_producer_even_on_recovered_success() {
    let temp = temp_base("share-rejected-producer");
    let base = temp.join("user/0/com.trollm.app/files");
    std::fs::create_dir_all(&base).unwrap();
    let rt = TrollmRuntime::android(base.display().to_string(), None, None).unwrap();
    let flow = rt
        .install_flow_bundle(file_share_bundle_with_contract(
            packaged_file_share_setup(),
            None,
            false,
            true,
        ))
        .unwrap();
    let installation = rt
        .flow_installation_sha256(flow.flow_sha256.clone())
        .unwrap();
    let (draft, digest, _) = stage_share_test_files(
        &base,
        &flow.flow_sha256,
        &installation,
        &[("application/pdf", b"%PDF-1.4\nfixture")],
    );
    let run = rt
        .start_verified_android_run(
            flow.flow_sha256,
            serde_json::json!({"files": digest}).to_string(),
            None,
            trollm_uniffi::VerifiedAndroidRunOptions {
                installation_sha256: installation,
                draft_id: Some(draft),
                attempt_id: None,
                operator_remote_allowed: None,
                capture: None,
                record_tool_calls: false,
            },
        )
        .unwrap();
    wait_for_shared_result(&rt, &run);
    let path = base.join("trollm/runs").join(&run);
    assert!(trollm_core::artifacts::is_complete(
        &path.join("artifacts/file-inventory.json")
    ));
    let events = std::fs::read_to_string(path.join("events.jsonl")).unwrap();
    assert_eq!(events.matches("\"artifact_written\"").count(), 2);
    assert!(events.contains("\"onVerified\""));
    assert!(events.contains("\"onError\""));
    assert!(rt
        .read_share_artifact(run, "file-inventory".into(), "application/json".into())
        .is_err());
    std::fs::remove_dir_all(temp).unwrap();
}

#[test]
fn editor_copies_and_divergent_edits_install_as_distinct_pins() {
    let base = temp_base("editor-install");
    let rt = TrollmRuntime::new(base.to_string_lossy().to_string(), None).unwrap();
    let starter =
        include_bytes!("../../../apps/android/app/src/main/assets/flows/text-summary.tar");
    let original = rt.install_flow_bundle(starter.to_vec()).unwrap();
    let doc = trollm_flow::editor::open(starter).unwrap();
    let id = "personal-0123456789abcdef0123456789abcdef".to_string();
    let mut settings = doc.settings.clone();
    settings.title = "Meeting action items".to_owned();
    settings.model = trollm_flow::editor::catalogue()[1].sha256.clone();
    let first = doc.export(&id, &settings).unwrap();
    let main = rt.install_flow_bundle(first.clone()).unwrap();
    assert_ne!(original.flow_sha256, main.flow_sha256);
    assert_eq!(main.flow_version, 1);
    let copy = trollm_flow::editor::open(&first).unwrap();
    assert_eq!(copy.revision, main.installation_sha256);
    let variant = |instruction: &str| {
        let mut changed = settings.clone();
        changed.before = instruction.into();
        let bytes = copy.export(&id, &changed).unwrap();
        let installed = rt.install_flow_bundle(bytes.clone()).unwrap();
        assert_eq!(installed.flow_id, id);
        assert_eq!(installed.flow_version, 2);
        assert_eq!(
            rt.install_flow_bundle(bytes).unwrap().flow_sha256,
            installed.flow_sha256
        );
        let setup: serde_json::Value = serde_json::from_str(
            &rt.flow_setup(installed.flow_sha256.clone())
                .unwrap()
                .unwrap(),
        )
        .unwrap();
        assert_eq!(setup["models"]["coder"]["sha256"], changed.model);
        assert_eq!(setup["sharing"]["receive"][0]["as"], "text");
        installed
    };
    let a = variant("Only owners\n");
    let b = variant("Only deadlines\n");
    assert_ne!(a.flow_sha256, b.flow_sha256);
    assert_ne!(a.installation_sha256, b.installation_sha256);
    assert_eq!(rt.list_flows().unwrap().len(), 4);
    assert_eq!(rt.active_flows().unwrap().len(), 2);
    let selected = |rt: &TrollmRuntime| {
        rt.active_flows()
            .unwrap()
            .into_iter()
            .find(|f| f.id == id)
            .unwrap()
            .sha256
    };
    assert_eq!(selected(&rt), main.flow_sha256);
    assert!(rt
        .activate_personal_revision(a.flow_sha256.clone(), b.installation_sha256.clone())
        .is_err());
    assert!(rt
        .activate_personal_revision(
            original.flow_sha256.clone(),
            original.installation_sha256.clone()
        )
        .is_err());
    assert_eq!(selected(&rt), main.flow_sha256);
    rt.activate_personal_revision(a.flow_sha256.clone(), a.installation_sha256.clone())
        .unwrap();
    assert_eq!(selected(&rt), a.flow_sha256);
    drop(rt);
    let rt = TrollmRuntime::new(base.to_string_lossy().to_string(), None).unwrap();
    assert_eq!(selected(&rt), a.flow_sha256);
    rt.activate_personal_revision(main.flow_sha256.clone(), main.installation_sha256.clone())
        .unwrap();
    assert_eq!(selected(&rt), main.flow_sha256);
    for item in [original, main, a, b] {
        assert_eq!(
            rt.flow_installation_sha256(item.flow_sha256).unwrap(),
            item.installation_sha256
        );
    }
    std::fs::remove_dir_all(base).unwrap();
}

// Reuse the actual loopback-only TLS MCP fixture for permission and dispatch
// checks. No external service or credentials are used.
#[path = "../../trollm-mcp/tests/common/mod.rs"]
#[allow(dead_code, unused_imports)]
mod common;
#[path = "../../trollm-mcp/tests/common/tls_mock.rs"]
#[allow(dead_code)]
mod tls_mock;

mod operator_remote_policy {
    use super::*;
    use std::sync::{
        atomic::{AtomicUsize, Ordering},
        Arc,
    };
    use std::time::{Duration, Instant};
    use trollm_uniffi::{ConnectionAuth, RunPhaseApi, TokenProvider, VerifiedAndroidRunOptions};

    struct Provider(Arc<AtomicUsize>);

    impl TokenProvider for Provider {
        fn connection_auth(&self, _: String, _: String) -> ConnectionAuth {
            self.0.fetch_add(1, Ordering::SeqCst);
            ConnectionAuth::Bearer
        }

        fn bearer_token(&self, _: String, _: String) -> Option<String> {
            self.0.fetch_add(1, Ordering::SeqCst);
            Some("synthetic-loopback-token".into())
        }

        fn oauth_token(&self, _: String, _: String, _: String) -> Option<String> {
            self.0.fetch_add(1, Ordering::SeqCst);
            panic!("unexpected OAuth request")
        }
    }

    fn bundle(url: &str, next: &str, mutation: bool) -> Vec<u8> {
        let (tool, policy, mutations) = if mutation {
            (
                "close_issue",
                "{class: mutation, passthrough: true, resultArtifact: remote-result}",
                "    mutations: {idempotency: intent-log, onUncertain: fail-run}",
            )
        } else {
            (
                "get_issue",
                "{class: read, resultArtifact: remote-result}",
                "",
            )
        };
        let servers = if url.is_empty() {
            "[]".into()
        } else {
            format!("[{{name: tracker, url: '{url}'}}]")
        };
        let flow = format!(
            r#"
schemaVersion: ledger.execution-plan.v1
id: operator-policy
version: 1
limits: {{maxSteps: 8, maxReasonerCalls: 0, maxTokensTotal: 0, timeoutS: 120, artifactMaxMb: 1}}
onLimit: abort
models: {{}}
mcp:
  servers: {servers}
  policies:
    local.calculate: {{class: read, resultArtifact: calculation}}
    tracker.{tool}: {policy}
entryStep: calculate
nodes:
  calculate: {{kind: task, taskRef: calculate, onVerified: {next}}}
  remote: {{kind: task, taskRef: remote, onVerified: done, onError: {{retry: 0, then: done}}}}
  done: {{kind: end, outcome: succeeded}}
"#
        );
        let registry = format!(
            r#"
schemaVersion: ledger.task-registry.v1
tasks:
  calculate:
    execution: tool
    completion: tool-result
    tools: [local.calculate]
    toolArguments:
      local.calculate: {{modelFields: [], fixed: {{operation: add, left: '1', right: '2'}}}}
    outputContract:
      outputs: {{calculation: {{fromArtifact: calculation, format: json, type: object}}}}
      requireArtifactComplete: [calculation]
  remote:
    execution: tool
    completion: tool-result
    tools: [tracker.{tool}]
    toolArguments:
      tracker.{tool}: {{modelFields: [], fixed: {{id: 7}}}}
{mutations}
    outputContract:
      outputs: {{result: {{fromArtifact: remote-result, format: json, type: object}}}}
      requireArtifactComplete: [remote-result]
"#
        );
        let files = [
            ("operator-policy.flow.yaml", flow.as_bytes()),
            ("operator-policy.tasks.yaml", registry.as_bytes()),
        ];
        let manifest = manifest(files[0].0, files[1].0, &files);
        build_tar(&[("manifest.json", &manifest), files[0], files[1]])
    }

    fn runtime(base: &Path, calls: &Arc<AtomicUsize>) -> Arc<TrollmRuntime> {
        TrollmRuntime::android(
            base.display().to_string(),
            None,
            Some(Box::new(Provider(calls.clone()))),
        )
        .unwrap()
    }

    fn options(installation: String, allowed: bool) -> VerifiedAndroidRunOptions {
        VerifiedAndroidRunOptions {
            installation_sha256: installation,
            draft_id: None,
            attempt_id: Some(uuid::Uuid::new_v4().to_string()),
            operator_remote_allowed: Some(allowed),
            capture: None,
            record_tool_calls: false,
        }
    }

    fn wait(rt: &TrollmRuntime, id: &str, paused: bool) -> RunPhaseApi {
        let deadline = Instant::now() + Duration::from_secs(10);
        loop {
            let status = rt.poll_status(id.into()).unwrap();
            if !status.worker_active
                || (paused && matches!(status.phase, RunPhaseApi::Paused { .. }))
            {
                return status.phase;
            }
            assert!(Instant::now() < deadline, "{status:?}");
            std::thread::sleep(Duration::from_millis(10));
        }
    }

    #[test]
    fn denied_start_and_resume_never_consult_credentials_trust_cache_or_mcp() {
        let temp = temp_base("operator-permission");
        let base = temp.join("user/0/com.trollm.app/files");
        std::fs::create_dir_all(&base).unwrap();
        let calls = Arc::new(AtomicUsize::new(0));
        let url = "https://example.invalid/mcp";
        let mut rt = runtime(&base, &calls);
        let storage = base.join("trollm");
        let trust = storage.join("trust");
        std::fs::create_dir_all(&trust).unwrap();
        std::fs::write(
            trust.join("mcp-roots.pem"),
            b"invalid trust must be ignored",
        )
        .unwrap();
        // Existing cache data must never be consulted by the denied gateway.
        let cache = storage.join("cache/mcp");
        std::fs::create_dir_all(&cache).unwrap();
        let retired_cache = {
            let gateway = trollm_mcp::McpGateway::new(
                vec![],
                Default::default(),
                cache.clone(),
                storage.join("test-artifacts"),
                None,
            )
            .unwrap();
            gateway
                .cache()
                .write_single(
                    "tracker",
                    "get_issue",
                    &"0".repeat(64),
                    &serde_json::json!({"id":7}),
                    0,
                    &serde_json::json!({}),
                )
                .unwrap();
            gateway.cache().root().to_owned()
        };

        let local = rt.install_flow_bundle(bundle(url, "done", false)).unwrap();
        let mut missing_permission = options(local.installation_sha256.clone(), false);
        missing_permission.operator_remote_allowed = None;
        assert!(rt
            .start_verified_android_run(
                local.flow_sha256.clone(),
                "".into(),
                None,
                missing_permission
            )
            .is_err());
        let mut missing_attempt = options(local.installation_sha256.clone(), false);
        missing_attempt.attempt_id = None;
        assert!(rt
            .start_verified_android_run(local.flow_sha256.clone(), "".into(), None, missing_attempt)
            .is_err());
        let run = rt
            .start_verified_android_run(
                local.flow_sha256.clone(),
                "".into(),
                None,
                options(local.installation_sha256, false),
            )
            .unwrap();
        assert!(matches!(wait(&rt, &run, false), RunPhaseApi::Succeeded));
        assert_eq!(
            rt.android_run_remote_allowed(run.clone(), local.flow_sha256)
                .unwrap(),
            Some(false)
        );

        for cold in [false, true] {
            let flow = rt
                .install_flow_bundle(bundle(
                    url,
                    "{status: paused, reason: checkpoint, resumeAt: remote}",
                    true,
                ))
                .unwrap();
            let flow_sha = flow.flow_sha256.clone();
            let run = rt
                .start_verified_android_run(
                    flow_sha.clone(),
                    "".into(),
                    None,
                    options(flow.installation_sha256, false),
                )
                .unwrap();
            assert!(matches!(wait(&rt, &run, true), RunPhaseApi::Paused { .. }));
            let dir = storage.join("runs").join(&run);
            assert!(!dir.join("connection-auth.json").exists());
            assert!(dir.join("artifacts/calculation.json").exists());
            std::fs::write(dir.join("connection-auth.json"), b"must never be loaded").unwrap();
            let receipt = dir.join("android-operator-permission.json");
            let original = std::fs::read(&receipt).unwrap();

            // Different owner permission cannot be supplied to an existing worker.
            let mut changed: serde_json::Value = serde_json::from_slice(&original).unwrap();
            changed["remoteAllowed"] = true.into();
            std::fs::write(&receipt, serde_json::to_vec(&changed).unwrap()).unwrap();
            assert!(rt.resume(run.clone()).is_err());
            std::fs::write(&receipt, &original).unwrap();

            if cold {
                drop(rt);
                rt = runtime(&base, &calls);
                std::fs::write(&receipt, serde_json::to_vec(&changed).unwrap()).unwrap();
                assert!(rt.resume(run.clone()).is_err());
                std::fs::write(&receipt, &original).unwrap();
            }
            let resume_rt = &rt;
            // Cold reconstruction rejects missing policy evidence before credentials.
            std::fs::remove_file(&receipt).unwrap();
            assert!(resume_rt.resume(run.clone()).is_err());
            let attempt_marker = dir.join("android-flow-attempt");
            let attempt = std::fs::read(&attempt_marker).unwrap();
            std::fs::remove_file(&attempt_marker).unwrap();
            assert!(resume_rt.resume(run.clone()).is_err());
            std::fs::write(&attempt_marker, &attempt).unwrap();
            std::fs::write(&receipt, &original).unwrap();
            assert_eq!(
                resume_rt
                    .android_run_remote_allowed(run.clone(), flow_sha.clone())
                    .unwrap(),
                Some(false)
            );
            resume_rt.resume(run.clone()).unwrap();
            let result = wait(resume_rt, &run, false);
            assert!(
                matches!(result, RunPhaseApi::Failed {reason} if reason.contains("remote-tools-disabled") && reason.contains("tracker.close_issue"))
            );
            let denial = resume_rt
                .poll_status(run.clone())
                .unwrap()
                .remote_tool_denial
                .unwrap();
            assert!(denial.message.contains("tracker.close_issue"));
            assert!(!denial.mutation_uncertain);
            assert!(resume_rt
                .observe_run(run.clone(), 0)
                .unwrap()
                .status
                .remote_tool_denial
                .is_some());
            assert_eq!(
                resume_rt
                    .android_run_remote_allowed(run.clone(), flow_sha)
                    .unwrap(),
                Some(false)
            );
            let events = resume_rt.tail_events(run.clone(), 0).unwrap();
            assert_eq!(
                events
                    .iter()
                    .filter(|e| e.event_type == "direct_tool_step")
                    .count(),
                2
            );
            assert!(!events.iter().any(|e| e.event_type == "tool_call_intent"));
            assert!(!dir.join("artifacts/remote-result.json").exists());
            resume_rt.resume(run).unwrap();
        }
        assert_eq!(calls.load(Ordering::SeqCst), 0);
        assert!(
            retired_cache.exists(),
            "denied runs must skip MCP cache collection"
        );
        drop(rt);
        std::fs::remove_dir_all(temp).unwrap();
    }

    #[test]
    fn authored_failure_prefix_is_not_a_native_policy_decision_even_in_remote_off_mode() {
        let temp = temp_base("operator-false-policy-prefix");
        let base = temp.join("user/0/com.trollm.app/files");
        std::fs::create_dir_all(&base).unwrap();
        let calls = Arc::new(AtomicUsize::new(0));
        let rt = runtime(&base, &calls);
        let flow = rt
            .install_flow_bundle(bundle(
                "",
                "{status: failed, reason: 'remote-tools-disabled: authored private payload'}",
                false,
            ))
            .unwrap();
        for permission in [None, Some(true), Some(false)] {
            let run = if let Some(allowed) = permission {
                rt.start_verified_android_run(
                    flow.flow_sha256.clone(),
                    "".into(),
                    None,
                    options(flow.installation_sha256.clone(), allowed),
                )
                .unwrap()
            } else {
                rt.start_run(flow.flow_sha256.clone(), "".into()).unwrap()
            };
            assert!(
                matches!(wait(&rt, &run, false), RunPhaseApi::Failed {reason} if reason.starts_with("remote-tools-disabled:"))
            );
            assert!(rt
                .poll_status(run.clone())
                .unwrap()
                .remote_tool_denial
                .is_none());
            assert!(rt
                .observe_run(run, 0)
                .unwrap()
                .status
                .remote_tool_denial
                .is_none());
        }
        assert_eq!(calls.load(Ordering::SeqCst), 0);
        drop(rt);
        std::fs::remove_dir_all(temp).unwrap();
    }

    #[test]
    fn legacy_local_operator_receipt_upgrades_without_granting_remote_access() {
        let temp = temp_base("legacy-operator");
        let base = temp.join("user/0/com.trollm.app/files");
        std::fs::create_dir_all(&base).unwrap();
        let calls = Arc::new(AtomicUsize::new(0));
        let rt = runtime(&base, &calls);
        let flow = rt
            .install_flow_bundle(bundle(
                "",
                "{status: paused, reason: checkpoint, resumeAt: done}",
                false,
            ))
            .unwrap();
        let run = rt
            .start_verified_android_run(
                flow.flow_sha256.clone(),
                "".into(),
                None,
                options(flow.installation_sha256.clone(), false),
            )
            .unwrap();
        assert!(matches!(wait(&rt, &run, true), RunPhaseApi::Paused { .. }));
        let directory = base.join("trollm/runs").join(&run);
        std::fs::write(
            directory.join("android-flow-identity"),
            &flow.installation_sha256,
        )
        .unwrap();
        std::fs::remove_file(directory.join("android-operator-permission.json")).unwrap();
        drop(rt);
        let reopened = runtime(&base, &calls);
        assert_eq!(
            reopened
                .android_run_remote_allowed(run.clone(), flow.flow_sha256.clone())
                .unwrap(),
            Some(false)
        );
        reopened.resume(run.clone()).unwrap();
        assert!(matches!(
            wait(&reopened, &run, false),
            RunPhaseApi::Succeeded
        ));
        assert_eq!(
            reopened
                .android_run_remote_allowed(run, flow.flow_sha256)
                .unwrap(),
            Some(false)
        );
        assert!(directory.join("android-operator-permission.json").exists());
        assert!(
            std::fs::read_to_string(directory.join("android-flow-identity"))
                .unwrap()
                .starts_with("operator-denied:")
        );
        assert_eq!(calls.load(Ordering::SeqCst), 0);
        drop(reopened);
        std::fs::remove_dir_all(temp).unwrap();
    }

    #[test]
    fn browser_starter_checks_only_the_selected_catalog_without_starting() {
        let temp = temp_base("check-connected-tools");
        let base = temp.join("user/0/com.trollm.app/files");
        std::fs::create_dir_all(&base).unwrap();
        let calls = Arc::new(AtomicUsize::new(0));
        let rt = runtime(&base, &calls);
        let trust = base.join("trollm/trust");
        std::fs::create_dir_all(&trust).unwrap();
        std::fs::write(trust.join("mcp-roots.pem"), common::tls_fixture::ROOT_1_PEM).unwrap();
        let bundle =
            include_bytes!("../../../apps/android/app/src/main/assets/flows/browser-summary.tar");
        let flow = rt.install_flow_bundle(bundle.to_vec()).unwrap();
        for version in ["2025-11-25", "2026-07-28"] {
            let fixture = common::MockMcpServer::start_with_catalog(
                version,
                vec![
                    serde_json::json!({"result":{"tools":[
                        {"name":"act","inputSchema":{"type":"object","required":["action","target","browser"]}}
                    ],"nextCursor":"more"}}),
                    serde_json::json!({"result":{"tools":[
                        {"name":"read_page","inputSchema":{"type":"object","required":["tabId","browser"]}}
                    ]}}),
                ],
            );
            let requests = fixture.request_auth.clone();
            let server = tls_mock::TlsMcpServer::wrap(fixture);
            let check = |allow, installation| {
                rt.check_connected_tools(
                    flow.flow_sha256.clone(),
                    installation,
                    "e2llm".into(),
                    server.url.clone(),
                    allow,
                )
            };
            let before = calls.load(Ordering::SeqCst);
            let denied = check(false, flow.installation_sha256.clone()).unwrap();
            let denied: serde_json::Value = serde_json::from_str(&denied).unwrap();
            assert_eq!(denied["issue"], "disabled");
            assert!(check(true, "f".repeat(64)).is_err());
            assert_eq!(before, calls.load(Ordering::SeqCst));
            assert!(requests.lock().unwrap().is_empty());

            let text = check(true, flow.installation_sha256.clone()).unwrap();
            let result: serde_json::Value = serde_json::from_str(&text).unwrap();
            assert_eq!(result["status"], "ready", "{text}");
            assert_eq!(result["protocol"], version);
            assert_eq!(result["tools"][0]["name"], "act");
            assert_eq!(result["tools"][1]["name"], "read_page");
            assert!(!text.contains("synthetic-loopback-token"));
            assert!(!text.contains(&server.url));
            assert_eq!(server.count("discover"), 1);
            assert_eq!(
                server.count("initialize"),
                usize::from(version == "2025-11-25")
            );
            assert_eq!(server.count("list"), 2);
            assert!(requests.lock().unwrap().iter().all(|(method, bearer)| {
                matches!(
                    method.as_str(),
                    "server/discover" | "initialize" | "notifications/initialized" | "tools/list"
                ) && bearer.as_deref() == Some("Bearer synthetic-loopback-token")
            }));
        }
        for folder in ["runs", "models"] {
            let path = base.join("trollm").join(folder);
            assert!(!path.exists() || std::fs::read_dir(path).unwrap().next().is_none());
        }
        drop(rt);
        std::fs::remove_dir_all(temp).unwrap();
    }

    #[test]
    fn allowed_operator_and_ordinary_start_keep_remote_read_behavior() {
        let temp = temp_base("operator-allowed");
        let base = temp.join("user/0/com.trollm.app/files");
        std::fs::create_dir_all(&base).unwrap();
        let calls = Arc::new(AtomicUsize::new(0));
        let rt = runtime(&base, &calls);
        let trust = base.join("trollm/trust");
        std::fs::create_dir_all(&trust).unwrap();
        std::fs::write(trust.join("mcp-roots.pem"), common::tls_fixture::ROOT_1_PEM).unwrap();
        let server = tls_mock::TlsMcpServer::start();
        let flow = rt
            .install_flow_bundle(bundle(&server.url, "remote", false))
            .unwrap();
        let denied = rt
            .start_verified_android_run(
                flow.flow_sha256.clone(),
                "".into(),
                None,
                options(flow.installation_sha256.clone(), false),
            )
            .unwrap();
        assert!(
            matches!(wait(&rt, &denied, false), RunPhaseApi::Failed {reason} if reason.contains("remote-tools-disabled"))
        );
        assert_eq!(calls.load(Ordering::SeqCst), 0);
        assert_eq!(server.count("initialize"), 0);
        assert_eq!(server.count("list"), 0);
        assert_eq!(server.count("call:get_issue"), 0);
        for operator in [true, false] {
            let run = if operator {
                rt.start_verified_android_run(
                    flow.flow_sha256.clone(),
                    "".into(),
                    None,
                    options(flow.installation_sha256.clone(), true),
                )
                .unwrap()
            } else {
                rt.start_run(flow.flow_sha256.clone(), "".into()).unwrap()
            };
            assert!(matches!(wait(&rt, &run, false), RunPhaseApi::Succeeded));
            assert!(base
                .join("trollm/runs")
                .join(run)
                .join("artifacts/remote-result.json")
                .exists());
        }
        assert!(calls.load(Ordering::SeqCst) > 0);
        assert_eq!(server.count("call:get_issue"), 2);
        assert_eq!(server.count("call:close_issue"), 0);
        drop(rt);
        std::fs::remove_dir_all(temp).unwrap();
    }
}
