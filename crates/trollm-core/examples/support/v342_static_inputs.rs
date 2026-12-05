//! Offline content reconstruction for the fixed, published v342 bundle.

use std::{
    collections::BTreeMap,
    fs::{self, File},
    io::Read as _,
    path::Path,
};

use anyhow::{ensure, Context as _, Result};
use serde::Deserialize;
use serde_json::json;
use trollm_core::{plan::hex_sha256, registry::TaskCompletion, ExecutionPlan, TaskRegistry};
use trollm_models::fence::{tool_call_grammar_with_argument_schemas, ToolCallGrammarMode};

const MAX_FILE: u64 = 1024 * 1024;
pub(super) const BUNDLE_SHA256: &str =
    "5ab7385fa61e88470ad408458faf15096d116c202d57ea783f7652945b2e7e83";
const MANIFEST_SHA256: &str = "09c5de21637909c13b2775c52de4b4cbc905d320ed9be514a52121d8bf0fba56";

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct Manifest {
    entry_flow: String,
    task_registry: String,
    files: Vec<Member>,
}

#[derive(Deserialize)]
struct Member {
    path: String,
    sha256: String,
}

#[derive(Debug, Eq, Ord, PartialEq, PartialOrd)]
pub struct Candidate {
    pub prompt: String,
    pub grammar: Option<String>,
}

pub fn read_bounded(path: &Path) -> Result<Vec<u8>> {
    let metadata = fs::symlink_metadata(path)?;
    // Reject a named pipe before opening it. The source tree is trusted.
    ensure!(metadata.is_file() && metadata.len() <= MAX_FILE);
    let file = File::open(path)?;
    ensure!(file.metadata()?.is_file());
    let mut data = Vec::new();
    file.take(MAX_FILE + 1).read_to_end(&mut data)?;
    ensure!(data.len() as u64 <= MAX_FILE);
    Ok(data)
}

pub fn candidates() -> Result<BTreeMap<Candidate, Option<String>>> {
    let examples = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../examples");
    let release = examples.join("run-342");
    let flow = release.join("flow");
    // The pinned manifest contains only files in the flow root and prompts/.
    for directory in [&examples, &release, &flow, &flow.join("prompts")] {
        ensure!(fs::symlink_metadata(directory)?.is_dir());
    }
    let manifest_bytes = read_bounded(&flow.join("manifest.json"))?;
    ensure!(hex_sha256(&manifest_bytes) == MANIFEST_SHA256);
    // Both published journal identities pin this same archive.
    ensure!(hex_sha256(&read_bounded(&release.join("amazon-cart-v342.tar"))?) == BUNDLE_SHA256);
    let manifest: Manifest = serde_json::from_slice(&manifest_bytes)?;
    let mut files = BTreeMap::new();
    for member in manifest.files {
        let bytes = read_bounded(&flow.join(&member.path))?;
        ensure!(hex_sha256(&bytes) == member.sha256);
        files.insert(member.path, String::from_utf8(bytes)?);
    }
    ensure!(files.contains_key(&manifest.entry_flow));
    let registry = files
        .get(&manifest.task_registry)
        .context("registry is outside the v342 manifest")?;
    let tasks = TaskRegistry::from_yaml_str(registry, flow)?;
    let mut inputs = BTreeMap::new();
    // This fixed archive lists the root and every child plan. Parse the
    // already verified bytes without following paths from the YAML.
    for (path, text) in &files {
        if path.ends_with(".flow.yaml") {
            collect(
                &ExecutionPlan::from_yaml_str(text)?,
                &tasks,
                &files,
                &mut inputs,
            )?;
        }
    }
    ensure!(!inputs.is_empty());
    Ok(inputs)
}

fn collect(
    plan: &ExecutionPlan,
    tasks: &TaskRegistry,
    files: &BTreeMap<String, String>,
    inputs: &mut BTreeMap<Candidate, Option<String>>,
) -> Result<()> {
    for node in plan.nodes.values() {
        let Some(task_ref) = &node.task_ref else {
            continue;
        };
        let task = tasks.task(task_ref).context("missing authored task")?;
        if task.model_slot() != Some("coder") {
            continue;
        }
        let empty_bindings = BTreeMap::new();
        let bindings = task.tool_arguments.as_ref().unwrap_or(&empty_bindings);
        // With every argument bound by the runtime, the v342 model saw
        // an empty argument object. Flow routes have a model-owned argument.
        if bindings.len() != task.tools.len()
            || task.tools.iter().any(|name| {
                name == "flow.choose"
                    || bindings
                        .get(name)
                        .and_then(|binding| binding.model_fields.as_deref())
                        != Some(&[])
            })
        {
            continue;
        }
        let template = files
            .get(task.prompt_path().context("missing authored prompt")?)
            .context("prompt is outside the v342 manifest")?;
        let supplement = node.prompt_supplement.as_deref();
        if template.contains("{{") || supplement.is_some_and(|text| text.contains("{{")) {
            continue;
        }

        // Preserve the v342 request wrapping and its ordering, including
        // blank lines. These candidates use no retry or mutation context.
        let mut prompt = String::new();
        if let Some(routes) = node.routes.as_ref().filter(|routes| !routes.is_empty()) {
            let visible = json!({"availableRoutes": routes.keys().collect::<Vec<_>>()});
            prompt.push_str(&format!(
                "[Runtime choices and current retry data]\n{visible}\n[/Runtime choices and current retry data]\n"
            ));
        }
        for name in bindings.keys() {
            prompt.push_str(&format!("\n[Allowed model arguments for {name}] []\n"));
        }
        if supplement.is_some() || node.routes.is_some() {
            prompt.push_str("[Task registry instructions]\n");
        }
        prompt.push_str(template);
        if let Some(text) = supplement {
            prompt.push_str("\n[Node instructions]\n");
            prompt.push_str(text);
        }

        let grammar = if task.tools.is_empty() {
            None
        } else {
            Some(grammar(&task.tools, task.completion)?)
        };
        let tool = match task.tools.as_slice() {
            [tool] => Some(tool.clone()),
            _ => None,
        };
        inputs.insert(Candidate { prompt, grammar }, tool);
    }
    Ok(())
}

fn grammar(tools: &[String], completion: TaskCompletion) -> Result<String> {
    let tools = tools
        .iter()
        .map(|name| {
            name.split_once('.')
                .map(|(server, tool)| (server.to_owned(), tool.to_owned()))
                .context("unqualified v342 tool")
        })
        .collect::<Result<Vec<_>>>()?;
    let empty_schema = json!({
        "type": "object", "properties": {}, "required": [], "additionalProperties": false,
    });
    let schemas = tools
        .iter()
        .cloned()
        .map(|pair| (pair, empty_schema.clone()))
        .collect();
    let mode = match completion {
        TaskCompletion::ToolResult | TaskCompletion::ToolOrRoute => {
            ToolCallGrammarMode::SingleToolCall
        }
        TaskCompletion::FlowRoute if tools.len() == 1 => ToolCallGrammarMode::SingleToolCall,
        TaskCompletion::FlowRoute => ToolCallGrammarMode::ToolCallsOnly,
        TaskCompletion::ModelProse => ToolCallGrammarMode::ProseOrToolCalls,
    };
    Ok(tool_call_grammar_with_argument_schemas(
        &tools, &schemas, mode,
    ))
}
