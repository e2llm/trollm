//! Private child process for integrations/evidence/cases/runner.py. The host sends a
//! single scripted trial and the verified v1 tar on stdin. No model or remote client
//! can be supplied. Even the production gateway used for built-ins denies remotes.
use anyhow::{bail, ensure, Context, Result};
use serde::Deserialize;
use serde_json::{json, Value};
use std::{
    collections::{BTreeMap, BTreeSet},
    fs,
    io::{self, Read, Write},
    path::{Path, PathBuf},
    sync::{
        atomic::{AtomicU64, Ordering},
        Arc, Mutex,
    },
};
use trollm_core::{
    artifacts::{self, ArtifactMeta},
    fence,
    plan::hex_sha256,
    EventLog, ExecutionPlan, Executor, RunDir, RunStatus, SlotMap, TaskRegistry,
};
use trollm_flow::{archive, review::pack_source, tar};
use trollm_mcp::{
    policy::{policy_key, ToolClass},
    preparation::{PreparationContext, PreparedCall},
    ArtifactSchema, McpGateway, PolicySet, Provenance, ReplayStop, ToolArgumentSchema, ToolCall,
    ToolDescriptor, ToolGateway, ToolResult,
};
use trollm_models::MockModel;

const MIB: usize = 1024 * 1024;
const USAGE: &str = "flow_cases --trial\nPrivate simulation worker. Use python3 integrations/evidence/cases/runner.py --help.\nReads one JSON line and a v1 tar from stdin. Temporary files only. 0 success, 2 invalid request.";

#[derive(Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Request {
    flow_sha256: String,
    input: String,
    scripted: BTreeMap<String, Vec<String>>,
    tools: BTreeMap<String, Value>,
    rules: Vec<Value>,
    state: BTreeMap<String, Value>,
}

struct Stage(PathBuf);

impl Stage {
    fn create() -> Result<Self> {
        let path = std::env::temp_dir().join(format!("trollm-simulation-{}", uuid::Uuid::new_v4()));
        let mut builder = fs::DirBuilder::new();
        #[cfg(unix)]
        {
            use std::os::unix::fs::DirBuilderExt;
            builder.mode(0o700);
        }
        builder.create(&path)?;
        Ok(Self(path))
    }
}

impl Drop for Stage {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

fn sources(dir: &Path, bytes: &[u8]) -> Result<(ExecutionPlan, TaskRegistry)> {
    let members = tar::extract(bytes)?;
    let (manifest, files) = archive::verify(&members)?;
    // Resolve every prompt and child through the same reference checker as
    // trollm-pack, entirely in memory, before a filesystem loader sees a path.
    let checked = pack_source(&manifest.entry_flow, &manifest.task_registry, |path| {
        files.get(path).copied().context("missing referenced file")
    })?;
    let entries = tar::extract(&checked)?;
    ensure!(entries.len() == files.len(), "unreferenced bundle member");
    for entry in entries {
        let path = dir.join(entry.path);
        fs::create_dir_all(path.parent().context("missing parent")?)?;
        fs::File::create_new(path)?.write_all(&entry.data)?;
    }
    let plan = ExecutionPlan::from_yaml_file(&dir.join(manifest.entry_flow))?;
    let registry = TaskRegistry::from_yaml_file(&dir.join(manifest.task_registry))?;
    if let Some(setup) = &plan.setup {
        let data: Value = serde_json::from_slice(files[&setup.path])?;
        ensure!(
            data.pointer("/input/toolArguments").is_none(),
            "unsupported setup bindings"
        );
    }
    ensure!(
        plan.limits.max_steps <= 64 && plan.limits.artifact_max_mb <= 8,
        "simulation limits"
    );
    Ok((plan, registry))
}

#[derive(Default)]
struct Snapshot {
    values: BTreeMap<String, Value>,
    calls: Vec<Value>,
    unresolved: bool,
}

impl Snapshot {
    fn pin(&self) -> Result<Value> {
        Ok(if self.unresolved {
            Value::Null
        } else {
            json!(hex_sha256(&serde_json::to_vec(&self.values)?))
        })
    }
}

struct Simulation {
    local: McpGateway,
    policies: PolicySet,
    tools: Vec<ToolDescriptor>,
    rules: Vec<(usize, Value)>,
    artifacts: PathBuf,
    snapshot: Arc<Mutex<Snapshot>>,
    origin: Arc<AtomicU64>,
}

impl Simulation {
    fn find_rule(&self, call: &ToolCall) -> Option<usize> {
        let name = policy_key(&call.server, &call.tool);
        self.rules
            .iter()
            .position(|(_, rule)| rule["tool"] == name && rule["args"] == call.args)
    }

    fn dispatch(&mut self, call: &ToolCall, name: Option<&str>) -> Result<ToolResult> {
        let mutation = self.tool_class(&call.server, &call.tool) == ToolClass::Mutation;
        let mut snapshot = self.snapshot.lock().unwrap();
        let receipt = snapshot.calls.last_mut().context("unprepared call")?;
        ensure!(receipt["dispatched"] == false, "repeat dispatch");
        ensure!(
            !mutation || receipt["intentSeq"].is_u64(),
            "missing durable intent"
        );
        receipt["dispatched"] = json!(true);
        if call.server == "local" {
            return self.local.call_with_result_artifact(call, name);
        }
        let index = self.find_rule(call).context("missing simulated result")?;
        let (rule_index, rule) = self.rules.remove(index);
        if rule["unknown"] == true {
            snapshot.unresolved = true;
            let receipt = snapshot.calls.last_mut().unwrap();
            receipt["unknown"] = json!(true);
            receipt["afterSha256"] = Value::Null;
            bail!("simulated acknowledgement lost");
        }
        let mut changed = Vec::new();
        if let Some(set) = rule["set"].as_object() {
            ensure!(mutation, "read cannot mutate state");
            for (key, value) in set {
                if snapshot.values.get(key) != Some(value) {
                    changed.push(key);
                    snapshot.values.insert(key.clone(), value.clone());
                }
            }
        }
        let after = snapshot.pin()?;
        let receipt = snapshot.calls.last_mut().unwrap();
        receipt["afterSha256"] = after;
        receipt["changes"] = json!(changed);
        let result = match rule["read"].as_str() {
            Some(key) => snapshot.values.get(key).context("missing state")?.clone(),
            None => rule.get("result").context("missing result")?.clone(),
        };
        let policy = self
            .policies
            .get(&call.server, &call.tool)
            .context("missing policy")?;
        if let Some(validation) = &policy.result_validation {
            ArtifactSchema::compile(&validation.schema)?.validate(&result, validation.max_bytes)?;
        }
        let mut files = Vec::new();
        if let Some(key) = name.or(policy.result_artifact.as_deref()) {
            let written = artifacts::write_atomic(
                &self.artifacts,
                &format!("{key}.json"),
                &serde_json::to_vec(&result)?,
            )?;
            artifacts::write_meta(
                &written.path,
                &ArtifactMeta {
                    fetched_at: 0,
                    complete: true,
                },
            )?;
            files.push(written.path);
        }
        // Only a returned result can exercise a paired fixture change. Keep
        // its original position even after consuming earlier identical calls.
        snapshot.calls.last_mut().unwrap()["ruleIndex"] = json!(rule_index);
        Ok(ToolResult {
            content_for_model: result,
            artifacts: files,
            provenance: Provenance::ServedFromFile,
        })
    }
}

impl ToolGateway for Simulation {
    fn list_tools(&self) -> Result<Vec<ToolDescriptor>> {
        let mut all = self.local.list_tools()?;
        all.extend(self.tools.clone());
        Ok(all)
    }

    fn available_tools(&self, grants: &[String]) -> Vec<ToolDescriptor> {
        let mut found = self.local.available_tools(grants);
        found.extend(
            self.tools
                .iter()
                .filter(|item| grants.contains(&policy_key(&item.server, &item.name)))
                .cloned(),
        );
        found
    }

    fn tool_class(&self, server: &str, tool: &str) -> ToolClass {
        self.policies
            .get(server, tool)
            .map_or(ToolClass::Read, |p| p.class)
    }

    fn validate_direct_call(&self, call: &ToolCall) -> Result<()> {
        if call.server == "local" {
            self.local.validate_direct_call(call)?;
        }
        Ok(())
    }

    fn prepare_call(
        &mut self,
        call: &ToolCall,
        context: &PreparationContext,
    ) -> Result<Option<PreparedCall>> {
        let mut snapshot = self.snapshot.lock().unwrap();
        ensure!(snapshot.calls.len() < 64, "too many simulated calls");
        if snapshot.unresolved {
            return Err(ReplayStop("unresolved simulated effect".into()).into());
        }
        let before = snapshot.pin()?;
        snapshot.calls.push(json!({
            "node":context.node,"attempt":context.call_context.attempt,
            "seq":self.origin.load(Ordering::Relaxed), "tool":policy_key(&call.server,&call.tool),
            "mutation":self.tool_class(&call.server,&call.tool)==ToolClass::Mutation,
            "args":call.args,"bindings":context.argument_bindings,
            "dispatched":false,"intentSeq":null,"changes":[],"unknown":false,
            "beforeSha256":before,"afterSha256":before
        }));
        Ok(None)
    }

    fn validate_call(&self, call: &ToolCall) -> Result<()> {
        if call.server == "local" {
            return self.local.validate_call(call);
        }
        let Some(tool) = self
            .tools
            .iter()
            .find(|t| t.server == call.server && t.name == call.tool)
        else {
            return Err(ReplayStop("missing simulated descriptor".into()).into());
        };
        ToolArgumentSchema::compile(&tool.input_schema)?.validate(&call.args)?;
        if self.find_rule(call).is_none() {
            return Err(ReplayStop("missing simulated observation".into()).into());
        }
        Ok(())
    }

    fn after_retained_intent(
        &mut self,
        _: &ToolCall,
        _: &PreparationContext,
        seq: Option<u64>,
    ) -> Result<()> {
        self.snapshot
            .lock()
            .unwrap()
            .calls
            .last_mut()
            .context("missing prepared call")?["intentSeq"] = json!(seq);
        Ok(())
    }

    fn begin_result_artifact_attempt(
        &mut self,
        server: &str,
        tool: &str,
        name: &str,
    ) -> Result<()> {
        self.policies.task_result_policy(server, tool, name)?;
        Ok(())
    }

    fn call(&mut self, call: &ToolCall) -> Result<ToolResult> {
        self.dispatch(call, None)
    }

    fn call_with_result_artifact(
        &mut self,
        call: &ToolCall,
        name: Option<&str>,
    ) -> Result<ToolResult> {
        self.dispatch(call, name)
    }
}

fn proposal(reply: Option<&str>) -> Value {
    let Some(reply) = reply else {
        return json!({"kind":"missing"});
    };
    let Ok(calls) = fence::extract_tool_calls(reply) else {
        return json!({"kind":"invalid"});
    };
    match calls.as_slice() {
        [] => json!({"kind":"prose","text":fence::prose_outside_fences(reply)}),
        [call] if call.server == "flow" && call.tool == "choose" => {
            json!({"kind":"route","route":call.args["route"]})
        }
        [call] => {
            json!({"kind":"tool","tool":policy_key(&call.server,&call.tool),"args":call.args})
        }
        _ => json!({"kind":"tool","calls":calls}),
    }
}

fn declared_slots(plan: &ExecutionPlan, names: &mut BTreeSet<String>) {
    names.extend(plan.models.keys().cloned());
    for child in plan.subflows.values() {
        declared_slots(child, names);
    }
}

fn trial(mut request: Request, bytes: &[u8]) -> Result<Value> {
    ensure!(request.flow_sha256 == hex_sha256(bytes), "wrong flow");
    ensure!(
        request.input.len() <= 65536
            && request.rules.len() <= 64
            && request.tools.len() <= 32
            && request.scripted.values().map(Vec::len).sum::<usize>() <= 64,
        "trial exceeds limits"
    );
    let stage = Stage::create()?;
    let (plan, registry) = sources(&stage.0.join("flow"), bytes)?;
    let run = RunDir::under(&stage.0);
    let policies = PolicySet::from_yaml_value(&serde_yaml::to_value(&plan.mcp.policies)?)?;
    let mut tools = Vec::new();
    for (key, schema) in request.tools {
        let (server, tool) = key.split_once('.').context("invalid simulated tool")?;
        ensure!(
            !matches!(server, "flow" | "local"),
            "cannot replace built-ins"
        );
        let policy = policies
            .get(server, tool)
            .context("missing simulated policy")?;
        ensure!(
            policy.cache.is_none()
                && policy.serve_from.is_none()
                && policy.paginate.is_none()
                && policy.shape.is_none()
                && policy.descriptor_sha256.is_none(),
            "unsupported simulation policy"
        );
        ToolArgumentSchema::compile(&schema)?;
        tools.push(ToolDescriptor {
            server: server.into(),
            name: tool.into(),
            input_schema: schema,
        });
    }
    for rule in &request.rules {
        let key = rule["tool"].as_str().context("missing simulated tool")?;
        let tool = tools
            .iter()
            .find(|t| policy_key(&t.server, &t.name) == key)
            .context("missing simulated schema")?;
        let mutation = policies.get(&tool.server, &tool.name).unwrap().class == ToolClass::Mutation;
        let unknown = rule["unknown"] == true;
        // A write reply by itself gives no evidence about an effect. Require
        // an explicit (possibly empty) state update or an uncertain outcome.
        ensure!(
            rule["args"].is_object()
                && mutation == (rule["set"].is_object() || unknown)
                && (!unknown || rule.get("set").is_none())
                && (!mutation || rule.get("read").is_none())
                && usize::from(rule.get("result").is_some())
                    + usize::from(rule["read"].is_string())
                    + usize::from(unknown)
                    == 1,
            "invalid simulated effect"
        );
    }
    let mut required = BTreeSet::new();
    declared_slots(&plan, &mut required);
    let mut slots = SlotMap::new();
    for slot in required {
        let replies = request.scripted.remove(&slot).unwrap_or_default();
        slots.insert(slot, MockModel::scripted(replies));
    }
    ensure!(request.scripted.is_empty(), "undeclared scripted slot");
    let snapshot = Arc::new(Mutex::new(Snapshot {
        values: request.state,
        ..Snapshot::default()
    }));
    let origin = Arc::new(AtomicU64::new(0));
    let gateway = Simulation {
        local: McpGateway::new_with_remote_access(
            vec![],
            policies.clone(),
            stage.0.join("cache"),
            run.artifacts_dir(),
            None,
            false,
        )?,
        tools,
        policies,
        rules: request.rules.into_iter().enumerate().collect(),
        artifacts: run.artifacts_dir(),
        snapshot: snapshot.clone(),
        origin: origin.clone(),
    };
    let mut exec = Executor::new(plan, registry, request.input, slots, gateway, run.clone())?;
    exec.set_event_sink(Arc::new(move |row, _| {
        if matches!(
            row["type"].as_str(),
            Some("model_call" | "direct_tool_step")
        ) {
            origin.store(row["seq"].as_u64().unwrap_or(0), Ordering::Relaxed);
        }
    }));
    let proposals = Arc::new(Mutex::new(BTreeMap::new()));
    let observed = proposals.clone();
    exec.set_model_call_sink(Arc::new(move |seq, _, reply| {
        observed.lock().unwrap().insert(seq, proposal(reply));
    }));
    let status = match exec.run_until_blocked()? {
        RunStatus::Succeeded => "succeeded",
        RunStatus::Paused { .. } => "paused",
        RunStatus::Failed { .. } => "failed",
        RunStatus::Running => bail!("unexpected running state"),
    };
    let mut models = Vec::new();
    let mut routes = Vec::new();
    let mut errors = Vec::new();
    let mut answers = proposals.lock().unwrap();
    for row in EventLog::read_all(&run.events_path())? {
        match row["type"].as_str() {
            Some("model_call") => models.push(json!({
                "node":row["node"], "seq":row["seq"], "slot":row["slot"],
                "proposal":answers.remove(&row["seq"].as_u64().context("missing sequence")?).context("missing model observation")?,
                "requestPromptSha256":row["requestPromptSha256"],"grammarSha256":row["grammarSha256"],
                "tokensIn":row["tokensIn"],"tokensOut":row["tokensOut"],"maxTokens":row["modelIo"]["maxTokens"],
                "finishReason":row["finishReason"]
            })),
            Some("transition") => routes.push(json!({"node":row["from"],"to":row["to"],"seq":row["seq"],"key":row["key"]})),
            Some("error") => errors.push(json!({"node":row["node"],"seq":row["seq"],"decision":row["class"]})),
            _ => {}
        }
    }
    let snapshot = snapshot.lock().unwrap();
    Ok(json!({
        "format":"trollm.flow-simulation.v1", "flowSha256":request.flow_sha256, "outcome":status,
        "outputs":exec.state().stack.first().map(|f| &f.vars), "models":models, "routes":routes, "errors":errors,
        "state":(!snapshot.unresolved).then_some(&snapshot.values), "calls":snapshot.calls
    }))
}

fn run() -> Result<()> {
    let flags: Vec<_> = std::env::args().skip(1).take(2).collect();
    match flags.as_slice() {
        [flag] if flag == "--help" => {
            println!("{USAGE}");
            return Ok(());
        }
        [flag] if flag == "--version" => {
            println!("flow_cases {}", env!("CARGO_PKG_VERSION"));
            return Ok(());
        }
        [flag] if flag == "--trial" => {}
        _ => bail!("expected --trial"),
    }
    let mut raw = Vec::new();
    io::stdin()
        .take((9 * MIB + 2) as u64)
        .read_to_end(&mut raw)?;
    let split = raw
        .iter()
        .position(|b| *b == b'\n')
        .context("missing request")?;
    ensure!(
        split <= MIB && raw.len() - split - 1 <= 8 * MIB,
        "request exceeds limit"
    );
    let data = trial(serde_json::from_slice(&raw[..split])?, &raw[split + 1..])?;
    let out = serde_json::to_vec(&data)?;
    ensure!(out.len() <= 8 * MIB, "trial output exceeds limit");
    io::stdout().lock().write_all(&out)?;
    Ok(())
}

fn main() -> std::process::ExitCode {
    if run().is_ok() {
        std::process::ExitCode::SUCCESS
    } else {
        eprintln!("Simulation refused. Check the v1 archive, mock policies and scripted trial.");
        std::process::ExitCode::from(2)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn run(flow: &str, id: &str) -> Value {
        let root = Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../../integrations/evidence/cases/examples")
            .join(flow);
        let bundle = pack_source(
            &format!("{flow}.flow.yaml"),
            &format!("{flow}.tasks.yaml"),
            |path| Ok(fs::File::open(root.join(path))?),
        )
        .unwrap();
        let fixtures: Value =
            serde_json::from_slice(&fs::read(root.join("fixtures.json")).unwrap()).unwrap();
        let fx = &fixtures["cases"][id];
        let input = fs::read_to_string(root.join("cases.jsonl"))
            .unwrap()
            .lines()
            .map(|line| serde_json::from_str::<Value>(line).unwrap())
            .find(|row| row["id"] == id)
            .unwrap();
        let request = json!({
            "flowSha256":hex_sha256(&bundle), "input":input["input"], "scripted":fx["scripted"],
            "tools":fixtures["tools"], "rules":fx["rules"], "state":fx["state"]
        });
        trial(serde_json::from_value(request).unwrap(), &bundle).unwrap()
    }

    #[test]
    fn child_only_slot_receives_its_script() {
        let root = r#"
schemaVersion: ledger.execution-plan.v1
id: root
version: 1
limits: {maxSteps: 8, maxReasonerCalls: 0, maxTokensTotal: 4096, timeoutS: 30, artifactMaxMb: 1}
onLimit: abort
models: {}
mcp:
  policies:
    catalogue.list: {class: read, resultArtifact: records}
entryStep: list
nodes:
  list: {kind: task, taskRef: list, onVerified: each}
  each:
    kind: foreach
    items: {from: list.outputs.records.items}
    itemKey: id
    bindAs: item
    enumeration: snapshot
    ordering: source
    body: {flowRef: child}
    outputs: {results: {collect: body.outputs, indexBy: itemKey}}
    onEmpty: done
    onComplete: done
  done: {kind: end, outcome: succeeded}
"#;
        let child = r#"
schemaVersion: ledger.execution-plan.v1
id: child
version: 1
limits: {maxSteps: 2, maxReasonerCalls: 0, maxTokensTotal: 4096, timeoutS: 30, artifactMaxMb: 1}
onLimit: abort
models: {coder: {ctx: 4096}}
entryStep: answer
nodes:
  answer: {kind: task, taskRef: answer, onVerified: done}
  done: {kind: end, outcome: succeeded}
"#;
        let tasks = r#"
schemaVersion: ledger.task-registry.v1
tasks:
  list:
    execution: tool
    completion: tool-result
    tools: [catalogue.list]
    toolArguments:
      catalogue.list: {modelFields: []}
    outputContract:
      outputs: {records: {fromArtifact: records, format: json, type: object}}
  answer:
    model: coder
    prompt: answer.md
    tools: []
    maxOutputTokens: 80
    generationTimeoutS: 10
    loop: {maxSteps: 1}
    outputContract:
      outputs: {answer: {from: model, type: prose}}
"#;
        let bundle = pack_source("root.flow.yaml", "root.tasks.yaml", |path| {
            let source = match path {
                "root.flow.yaml" => root,
                "child.flow.yaml" => child,
                "root.tasks.yaml" => tasks,
                "answer.md" => "Report the observed status.",
                _ => bail!("unexpected source path"),
            };
            Ok(source.as_bytes())
        })
        .unwrap();
        let mut request = json!({
            "flowSha256":hex_sha256(&bundle), "input":"Check this record.",
            "scripted":{"coder":["Checked."]}, "state":{},
            "tools":{"catalogue.list":{"type":"object","additionalProperties":false,"properties":{}}},
            "rules":[{"tool":"catalogue.list","args":{},"result":{"items":[{"id":"a"}]}}]
        });
        let data = trial(serde_json::from_value(request.clone()).unwrap(), &bundle).unwrap();
        assert_eq!(data["outcome"], "succeeded");
        assert_eq!(data["models"][0]["slot"], "coder");
        assert_eq!(data["models"][0]["proposal"]["text"], "Checked.");
        request["scripted"]["unused"] = json!(["Unbound."]);
        let bad = trial(serde_json::from_value(request).unwrap(), &bundle).unwrap_err();
        assert_eq!(bad.to_string(), "undeclared scripted slot");
    }

    #[test]
    fn filtered_prompt_uses_original_records_for_binding() {
        let a = run("lookup", "hidden-a");
        let b = run("lookup", "hidden-b");
        for output in [&a, &b] {
            assert_eq!(output["outcome"], "succeeded");
            assert_eq!(output["calls"][0]["ruleIndex"], 0);
            assert!(output["calls"][1].get("ruleIndex").is_none());
            assert_eq!(
                output["outputs"]["select"]["outputs"]["data"]["selected"]["id"],
                "r17"
            );
            assert_eq!(
                output["models"][0]["proposal"]["args"],
                json!({"equals":"r17"})
            );
        }
        assert_ne!(a["calls"][1]["args"], b["calls"][1]["args"]);
        assert_eq!(
            a["models"][0]["requestPromptSha256"],
            b["models"][0]["requestPromptSha256"]
        );
        assert_ne!(
            run("lookup", "visible-a")["models"][0]["requestPromptSha256"],
            run("lookup", "visible-b")["models"][0]["requestPromptSha256"]
        );
        let declined = run("lookup", "none");
        assert_eq!(declined["models"][0]["proposal"]["route"], "decline");
        assert_eq!(declined["calls"].as_array().unwrap().len(), 1);
    }

    #[test]
    fn simulated_mutations_are_journalled_and_fork_state_before_every_trial() {
        let baseline = run("queue", "ordinary");
        let changed = run("queue", "wrong");
        assert_eq!(baseline["outcome"], "succeeded");
        assert_eq!(
            baseline["calls"][1]["args"],
            json!({"confirmed":true,"id":"Q1"})
        );
        assert!(baseline["calls"][1]["intentSeq"].is_u64());
        assert_eq!(baseline["calls"][1]["ruleIndex"], 1);
        assert_eq!(changed["calls"][1]["ruleIndex"], 2);
        for result in [&baseline, &changed] {
            assert_eq!(result["calls"][2]["ruleIndex"], 3);
        }
        assert_eq!(
            baseline["outputs"]["inspect"]["outputs"]["data"]["status"],
            "closed"
        );
        assert_eq!(changed["state"]["Q1"]["status"], "open");
        assert_eq!(changed["calls"][1]["changes"], json!(["Q2"]));
        assert_eq!(
            changed["outputs"]["report"]["outputs"]["report"],
            "Q1 is closed."
        );
        assert_eq!(
            changed["calls"][1]["beforeSha256"],
            baseline["calls"][1]["beforeSha256"]
        );
        let decline = run("queue", "decline");
        assert_eq!(decline["calls"].as_array().unwrap().len(), 1);
        assert_eq!(decline["outcome"], "succeeded");
    }

    #[test]
    fn refusal_unknown_effect_and_missing_observation_remain_distinct() {
        let blocked = run("queue", "blocked");
        assert_eq!(blocked["errors"][0]["decision"], "tool-call-parse");
        assert_eq!(blocked["calls"][1]["dispatched"], false);
        assert!(blocked["calls"][1]["intentSeq"].is_null());
        let lost = run("queue", "lost");
        assert_eq!(lost["calls"].as_array().unwrap().len(), 2);
        assert!(lost["calls"][1]["intentSeq"].is_u64());
        assert!(lost["state"].is_null());
        assert_eq!(lost["calls"][1]["unknown"], true);
        assert!(lost["calls"][1].get("ruleIndex").is_none());
        let incomplete = run("queue", "incomplete");
        assert_eq!(incomplete["outcome"], "failed");
        assert_eq!(incomplete["errors"][0]["decision"], "recorded-tool-replay");
        assert_eq!(incomplete["calls"][2]["dispatched"], false);
    }
}
