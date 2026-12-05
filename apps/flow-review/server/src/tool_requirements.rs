//! Static projection of authored grants for a checked flow bundle.

use crate::{
    import::{self, SourceFile, SourceRequest, MAX_BYTES},
    inspect::inspect_validated,
};
use anyhow::{anyhow, bail, ensure, Context, Result};
use serde::Serialize;
use serde_json::Value;
use std::{
    collections::{BTreeMap, BTreeSet},
    io::Read,
    path::Path,
};
use trollm_core::{ExecutionPlan, NodeKind, TaskDef, TaskExecution, TaskRegistry};
use trollm_mcp::{local, policy::split_policy_key};
use trollm_uniffi::bundle::MANIFEST_NAME;

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct ToolRequirements {
    format: &'static str,
    entry_plan: String,
    plans: BTreeMap<String, PlanRequirements>,
    tasks: BTreeMap<String, TaskRequirements>,
}

#[derive(Debug, Serialize)]
struct PlanRequirements {
    /// Node IDs mapped to registry task references.
    nodes: BTreeMap<String, String>,
}

#[derive(Debug, Serialize)]
struct TaskRequirements {
    execution: TaskExecution,
    tools: BTreeMap<String, ToolRequirement>,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
struct ToolRequirement {
    kind: ToolKind,
    authored_class: AuthoredClass,
    model_fields: Option<Vec<String>>,
    fixed: Vec<String>,
    from_input: Vec<String>,
    from_vars: Vec<String>,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "kebab-case")]
enum ToolKind {
    Runtime,
    BuiltInLocal,
    Remote,
    UnknownLocal,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "lowercase")]
enum AuthoredClass {
    Read,
    Mutation,
    Unknown,
}

/// Inspect a bounded, regular installable archive and report its authored
/// requirements. Validation diagnostics expose codes only.
pub fn inspect_bundle(path: &Path) -> Result<ToolRequirements> {
    let file = import::open_regular(path)
        .map_err(|_| anyhow!("could not open a regular bundle archive"))?;
    let mut bytes = Vec::new();
    file.take((MAX_BYTES + 1) as u64)
        .read_to_end(&mut bytes)
        .context("reading bundle archive")?;
    ensure!(
        bytes.len() <= MAX_BYTES,
        "bundle archive exceeds size limit"
    );

    let files = import::archive(&bytes).map_err(|_| anyhow!("invalid bundle archive"))?;
    drop(bytes);
    ensure!(
        files.contains_key(MANIFEST_NAME),
        "installable bundle manifest is required"
    );
    let request = SourceRequest {
        files: files
            .into_iter()
            .map(|(path, content)| SourceFile { path, content })
            .collect(),
        ..Default::default()
    };

    let mut requirements = None;
    let inspected = inspect_validated(request, &std::env::temp_dir(), "", |plan, registry| {
        requirements = Some(ToolRequirements::project(plan, registry));
    })
    .map_err(|_| anyhow!("bundle inspection failed"))?;
    if !inspected.valid {
        let codes = inspected
            .diagnostics
            .iter()
            .filter(|diagnostic| diagnostic.level == "error")
            .map(|diagnostic| diagnostic.code.as_str())
            .collect::<BTreeSet<_>>()
            .into_iter()
            .collect::<Vec<_>>()
            .join(", ");
        bail!("bundle validation failed ({codes})");
    }
    requirements.context("validated bundle has no tool requirements")
}

impl ToolRequirements {
    fn project(root: &ExecutionPlan, registry: &TaskRegistry) -> Self {
        let mut result = Self {
            format: "trollm.tool-requirements.v1",
            entry_plan: root.id.clone(),
            plans: BTreeMap::new(),
            tasks: BTreeMap::new(),
        };
        let mut plans = vec![root];
        while let Some(plan) = plans.pop() {
            plans.extend(plan.subflows.values());
            let mut nodes = BTreeMap::new();
            for (node_id, node) in &plan.nodes {
                if node.kind == NodeKind::Task {
                    let task_ref = node.task_ref.as_ref().expect("validated task reference");
                    nodes.insert(node_id.clone(), task_ref.clone());
                    result.tasks.entry(task_ref.clone()).or_insert_with(|| {
                        TaskRequirements::project(&registry.tasks[task_ref], root)
                    });
                }
            }
            result
                .plans
                .insert(plan.id.clone(), PlanRequirements { nodes });
        }
        result
    }
}

impl TaskRequirements {
    fn project(task: &TaskDef, root: &ExecutionPlan) -> Self {
        Self {
            execution: task.execution,
            tools: task
                .tools
                .iter()
                .map(|name| (name.clone(), ToolRequirement::project(name, task, root)))
                .collect(),
        }
    }
}

impl ToolRequirement {
    fn project(name: &str, task: &TaskDef, root: &ExecutionPlan) -> Self {
        let kind = match split_policy_key(name) {
            Some(("flow", "choose")) => ToolKind::Runtime,
            Some((local::SERVER, tool)) if local::supports(tool) => ToolKind::BuiltInLocal,
            Some((local::SERVER, _)) => ToolKind::UnknownLocal,
            _ => ToolKind::Remote,
        };
        // The executor's gateway uses the root policies across all child plans.
        // Report only explicit authored classes. Gateway defaults are separate.
        let authored_class = match root
            .mcp
            .policies
            .get(name)
            .and_then(|policy| policy.get("class"))
            .and_then(Value::as_str)
        {
            Some("read") => AuthoredClass::Read,
            Some("mutation") => AuthoredClass::Mutation,
            _ => AuthoredClass::Unknown,
        };

        let mut requirement = Self {
            kind,
            authored_class,
            model_fields: None,
            fixed: Vec::new(),
            from_input: Vec::new(),
            from_vars: Vec::new(),
        };
        if let Some(binding) = task
            .tool_arguments
            .as_ref()
            .and_then(|arguments| arguments.get(name))
        {
            requirement.model_fields = binding.model_fields.clone().map(|mut fields| {
                fields.sort_unstable();
                fields
            });
            requirement.fixed.extend(binding.fixed.keys().cloned());
            requirement
                .from_input
                .extend(binding.from_input.keys().cloned());
            requirement
                .from_vars
                .extend(binding.from_vars.keys().cloned());
        }
        requirement
    }
}
