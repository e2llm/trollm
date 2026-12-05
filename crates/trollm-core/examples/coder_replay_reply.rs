//! Classify a frozen coder reply. This executable has no tool gateway.
use anyhow::{ensure, Context, Result};
use serde::Deserialize;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::collections::BTreeMap;
use std::io::{self, Read};
use trollm_core::coder_replay::{authored_grammar, Mode};
use trollm_mcp::{local, ArtifactSchema};
use trollm_models::fence;

const MAX_BYTES: usize = 128 * 1024;

#[derive(Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Input {
    mode: Mode,
    model_fields: Option<Vec<String>>,
    tools: Option<Vec<String>>,
    routes: Option<Vec<String>>,
    grammar_sha256: Option<String>,
    reply: String,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct GrammarInput {
    mode: Mode,
    model_fields: Option<Vec<String>>,
    tools: Option<Vec<String>>,
    routes: Option<Vec<String>>,
    grammar_sha256: Option<String>,
}

fn grammar_fingerprint(input: GrammarInput) -> Result<Value> {
    let tools = if input.mode.grants_route() {
        input.tools.context("missing ordered tool grants")?
    } else {
        ensure!(
            input.tools.is_none() && input.grammar_sha256.is_none(),
            "routed contract fields require a routed mode"
        );
        if input.mode.grants_calculate() {
            vec!["local.calculate".into()]
        } else {
            Vec::new()
        }
    };
    let grammar = authored_grammar(
        input.mode,
        &tools,
        input.routes.as_deref(),
        input.model_fields.as_deref(),
    )?;
    let sha256 = grammar
        .as_ref()
        .map(|text| format!("{:x}", Sha256::digest(text.as_bytes())));
    if input.mode.grants_route() {
        ensure!(
            input.grammar_sha256 == sha256,
            "captured grammar differs from the native authored grammar"
        );
    }
    Ok(json!({"grammarSha256":sha256}))
}

fn classify(input: Input) -> Result<Value> {
    let calculate = (local::SERVER.to_string(), local::TOOL.to_string());
    let choose = ("flow".to_string(), "choose".to_string());
    let mut closed = BTreeMap::new();
    if let Some(fields) = &input.model_fields {
        ensure!(
            input.mode.grants_calculate()
                && fields.len() == 3
                && ["operation", "left", "right"]
                    .iter()
                    .all(|name| fields.iter().any(|field| field == name)),
            "unsupported model field ownership"
        );
        closed.insert(calculate.clone(), fields.clone());
    }
    if input.mode.grants_route() {
        let grammar = authored_grammar(
            input.mode,
            input
                .tools
                .as_deref()
                .context("missing ordered tool grants")?,
            Some(input.routes.as_deref().context("missing authored routes")?),
            input.model_fields.as_deref(),
        )?;
        let grammar = grammar.context("missing authored grammar")?;
        let expected = format!("{:x}", Sha256::digest(grammar.as_bytes()));
        ensure!(
            input.grammar_sha256.as_deref() == Some(expected.as_str()),
            "captured grammar differs from the native authored grammar"
        );
        closed.insert(choose.clone(), vec!["route".into()]);
    } else {
        ensure!(
            input.tools.is_none() && input.routes.is_none() && input.grammar_sha256.is_none(),
            "routed contract fields require a routed mode"
        );
    }
    let calls: Result<Vec<_>, _> =
        fence::extract_tool_calls_with_closed_arguments(&input.reply, &closed)
            .into_iter()
            .collect();
    let Ok(calls) = calls else {
        return Ok(json!({"kind":"invalid-reply","reason":"fence"}));
    };
    if matches!(input.mode, Mode::Prose) {
        return if calls.is_empty() {
            Ok(json!({"kind":"prose","text":input.reply.trim()}))
        } else {
            Ok(json!({"kind":"invalid-reply","reason":"ungranted-tool"}))
        };
    }
    let [call] = calls.as_slice() else {
        return Ok(json!({"kind":"invalid-reply","reason":"call-count"}));
    };
    if input.mode.grants_route() && call.server == choose.0 && call.tool == choose.1 {
        let route = call
            .args
            .as_object()
            .filter(|args| args.len() == 1)
            .and_then(|args| args.get("route"))
            .and_then(Value::as_str)
            .filter(|route| {
                input
                    .routes
                    .as_ref()
                    .is_some_and(|routes| routes.iter().any(|authored| authored == route))
            });
        return Ok(match route {
            Some(route) => json!({"kind":"route","route":route}),
            None => json!({"kind":"invalid-reply","reason":"argument-schema"}),
        });
    }
    if !input.mode.grants_calculate() || call.server != calculate.0 || call.tool != calculate.1 {
        return Ok(json!({"kind":"invalid-reply","reason":"ungranted-tool"}));
    }
    let schema = ArtifactSchema::compile(&local::descriptor().input_schema)?;
    if schema.validate(&call.args, 256 * 1024).is_err() {
        return Ok(json!({"kind":"invalid-reply","reason":"argument-schema"}));
    }
    Ok(json!({"kind":"tool","server":call.server,"tool":call.tool,"args":call.args}))
}

fn run() -> Result<()> {
    let args: Vec<_> = std::env::args_os().skip(1).take(2).collect();
    let grammar_only = match args.as_slice() {
        [] => false,
        [flag] if flag == "--grammar-sha256" => true,
        _ => anyhow::bail!("unsupported classifier arguments"),
    };
    let mut raw = Vec::new();
    io::stdin()
        .take((MAX_BYTES + 1) as u64)
        .read_to_end(&mut raw)?;
    ensure!(raw.len() <= MAX_BYTES, "input exceeds bound");
    let output = if grammar_only {
        grammar_fingerprint(serde_json::from_slice(&raw).context("invalid grammar contract")?)?
    } else {
        classify(serde_json::from_slice(&raw).context("invalid classifier input")?)?
    };
    serde_json::to_writer(io::stdout().lock(), &output)?;
    Ok(())
}

fn main() -> std::process::ExitCode {
    if run().is_ok() {
        std::process::ExitCode::SUCCESS
    } else {
        eprintln!("Invalid bounded coder classifier input.");
        std::process::ExitCode::FAILURE
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn assess(mode: &str, reply: &str, fields: Option<Vec<&str>>) -> Value {
        classify(
            serde_json::from_value(json!({"mode":mode,"reply":reply,"modelFields":fields}))
                .unwrap(),
        )
        .unwrap()
    }

    #[test]
    fn grammar_fingerprints_cover_calculator_and_prose_without_a_reply() {
        let calculate = |fields| {
            grammar_fingerprint(
                serde_json::from_value(json!({"mode":"calculate","modelFields":fields})).unwrap(),
            )
            .unwrap()
        };
        let open = calculate(Value::Null);
        let closed = calculate(json!(["right", "operation", "left"]));
        assert_eq!(open["grammarSha256"].as_str().unwrap().len(), 64);
        assert_eq!(closed["grammarSha256"].as_str().unwrap().len(), 64);
        // The calculator wire schema is already closed over these names.
        assert_eq!(open, closed);
        assert_eq!(
            grammar_fingerprint(
                serde_json::from_value(json!({"mode":"prose","modelFields":null})).unwrap()
            )
            .unwrap(),
            json!({"grammarSha256":null})
        );
        assert!(serde_json::from_value::<GrammarInput>(
            json!({"mode":"prose","reply":"unexpected"})
        )
        .is_err());
    }

    #[test]
    fn native_fence_and_schema_keep_tool_intents_separate_from_outputs() {
        let correct = r#"<tool_call>{"server":"local","tool":"calculate","args":{"operation":"add","left":"2","right":"3"}}</tool_call>"#;
        let allowed = Some(vec!["operation", "left", "right"]);
        assert_eq!(
            assess("calculate", correct, allowed.clone())["kind"],
            "tool"
        );
        assert_eq!(
            assess(
                "calculate",
                &correct.replace(r#""2""#, "2"),
                allowed.clone()
            )["reason"],
            "argument-schema"
        );
        assert_eq!(
            assess(
                "calculate",
                &correct.replace(r#""right""#, r#""extra""#),
                allowed
            )["reason"],
            "fence"
        );
        assert_eq!(assess("prose", correct, None)["reason"], "ungranted-tool");
        assert_eq!(assess("prose", "  report\n", None)["text"], "report");
    }

    const CHOOSE: &str =
        r#"<tool_call>{"server":"flow","tool":"choose","args":{"route":"Zulu-2"}}</tool_call>"#;
    const CALCULATE: &str = r#"<tool_call>{"server":"local","tool":"calculate","args":{"operation":"add","left":"2","right":"3"}}</tool_call>"#;
    const ROUTES: [&str; 3] = ["Zulu-2", "_retry", "yes"];
    const MODEL_FIELDS: [&str; 3] = ["right", "operation", "left"];

    fn capture(mode: &str, tools: &[&str], closed: bool) -> Value {
        use trollm_core::{ExecutionPlan, Executor, RunDir, RunStatus, SlotMap, TaskRegistry};
        use trollm_mcp::{McpGateway, PolicySet};
        let work = std::env::temp_dir().join(format!("coder-replay-{}", uuid::Uuid::new_v4()));
        std::fs::create_dir(&work).unwrap();
        std::fs::write(work.join("choose.md"), "A question for the coder.").unwrap();
        let plan = format!(
            r#"
schemaVersion: ledger.execution-plan.v1
id: route-replay
version: 1
limits: {{ maxSteps: 4, maxReasonerCalls: 0, maxTokensTotal: 1000, timeoutS: 20, artifactMaxMb: 1 }}
onLimit: abort
models: {{ coder: {{ ctx: 2048 }} }}
entryStep: choose
nodes:
  choose:
    kind: task
    taskRef: choose
    routes: {{ yes: done, _retry: choose, Zulu-2: done }}
{}
  done: {{ kind: end, outcome: succeeded }}
"#,
            if mode == "tool-or-route" {
                "    onVerified: done"
            } else {
                ""
            }
        );
        let registry = format!(
            r#"
schemaVersion: ledger.task-registry.v1
tasks:
  choose:
    model: coder
    prompt: choose.md
    tools: [{}]
    completion: {mode}
    maxOutputTokens: 90
    generationTimeoutS: 3
{}
"#,
            tools.join(", "),
            if closed {
                "    toolArguments: {local.calculate: {modelFields: [right, operation, left]}}"
            } else {
                ""
            }
        );
        let plan = ExecutionPlan::from_yaml_str(&plan).unwrap();
        let registry = TaskRegistry::from_yaml_str(&registry, &work).unwrap();
        let run = RunDir::under(&work);
        let gateway = McpGateway::new(
            vec![],
            PolicySet::default(),
            work.join("cache"),
            run.artifacts_dir(),
            None,
        )
        .unwrap();
        let mut exec = Executor::new(
            plan,
            registry,
            "evidence".into(),
            SlotMap::new().with("coder", trollm_models::MockModel::scripted([CHOOSE])),
            gateway,
            run,
        )
        .unwrap();
        exec.start_model_call_capture(1, 32 * 1024).unwrap();
        assert_eq!(exec.run_until_blocked().unwrap(), RunStatus::Succeeded);
        let captured = serde_json::to_value(exec.take_model_call_capture().unwrap()).unwrap();
        drop(exec);
        std::fs::remove_dir_all(&work).unwrap();
        captured["calls"][0]["request"].clone()
    }

    fn routed(reply: &str, contract: &Value) -> Result<Value> {
        let mut input = contract.clone();
        input["reply"] = json!(reply);
        classify(serde_json::from_value(input)?)
    }

    fn contract(mode: &str, tools: &[&str], closed: bool) -> Value {
        let captured = capture(mode, tools, closed);
        let grammar = captured["grammarGbnf"].as_str().unwrap();
        assert_eq!(captured["maxTokens"], 90);
        assert_eq!(captured["maxDuration"]["secs"], 3);
        assert_eq!(captured["stop"], json!([]));
        assert!(captured["prompt"].as_str().unwrap().contains("A question"));
        json!({
            "mode":mode, "tools":tools, "routes":ROUTES,
            "modelFields":closed.then_some(MODEL_FIELDS),
            "grammarSha256":format!("{:x}", Sha256::digest(grammar.as_bytes()))
        })
    }

    #[test]
    fn routed_contract_matches_real_executor_capture_and_only_declared_choices() {
        let flow = contract("flow-route", &["flow.choose"], false);
        assert_eq!(
            routed(&format!("Considered the evidence. {CHOOSE} Done."), &flow).unwrap(),
            json!({"kind":"route","route":"Zulu-2"})
        );
        assert_eq!(
            routed(CALCULATE, &flow).unwrap()["reason"],
            "ungranted-tool"
        );
        for (reply, reason) in [
            ("Finished".into(), "call-count"),
            (format!("{CHOOSE}{CHOOSE}"), "call-count"),
            (format!("{CHOOSE}{CALCULATE}"), "call-count"),
            (format!("{CHOOSE}<tool_call>"), "fence"),
            (CHOOSE.replace("Zulu-2", "invented"), "argument-schema"),
            (CHOOSE.replace("choose", "inspect"), "ungranted-tool"),
            (CHOOSE.replace(r#""Zulu-2""#, "2"), "argument-schema"),
            (CHOOSE.replace(r#""route":"Zulu-2""#, ""), "argument-schema"),
            (
                CHOOSE.replace(r#""Zulu-2""#, r#""Zulu-2","extra":true"#),
                "fence",
            ),
            (
                CHOOSE.replace(r#""Zulu-2""#, r#""Zulu-2","route":"_retry""#),
                "fence",
            ),
            (
                CHOOSE.replace(r#""Zulu-2""#, r#""Zulu-2","route":"_retry""#),
                "fence",
            ),
        ] {
            assert_eq!(routed(&reply, &flow).unwrap()["reason"], reason, "{reply}");
        }

        for tools in [
            ["flow.choose", "local.calculate"],
            ["local.calculate", "flow.choose"],
        ] {
            for closed in [false, true] {
                let mixed = contract("tool-or-route", &tools, closed);
                assert_eq!(routed(CHOOSE, &mixed).unwrap()["kind"], "route");
                assert_eq!(routed(CALCULATE, &mixed).unwrap()["kind"], "tool");
                assert_eq!(
                    routed(&format!("{CALCULATE}{CHOOSE}"), &mixed).unwrap()["reason"],
                    "call-count"
                );
                let repeated = CALCULATE.replace(r#""left":"2""#, r#""left":"4","left":"2""#);
                assert_eq!(
                    routed(&repeated, &mixed).unwrap()["kind"],
                    if closed { "invalid-reply" } else { "tool" }
                );
                let mut swapped = mixed.clone();
                swapped["tools"].as_array_mut().unwrap().reverse();
                assert!(routed(CHOOSE, &swapped).is_err());
            }
        }
    }

    #[test]
    fn rejects_false_captured_grammar_and_invalid_route_contracts() {
        let flow = contract("flow-route", &["flow.choose"], false);
        for (field, value) in [
            ("grammarSha256", json!("0".repeat(64))),
            ("routes", json!(["Zulu-2", "_retry", "changed"])),
            ("routes", json!(["Zulu-2", "_retry", "yes", "yes"])),
            ("routes", json!(["yes", "_retry", "Zulu-2"])),
            ("routes", json!([])),
            ("routes", json!([format!("A{}", "x".repeat(64))])),
            ("routes", json!(["with.dot"])),
            ("routes", json!(["1wrong"])),
            ("routes", json!(["Å"])),
            ("tools", json!(["flow.choose", "local.calculate"])),
            ("modelFields", json!(MODEL_FIELDS)),
            ("mode", json!("calculate")),
        ] {
            let mut invalid = flow.clone();
            invalid[field] = value;
            assert!(routed(CHOOSE, &invalid).is_err(), "{field} {invalid}");
        }
    }
}
