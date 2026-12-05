//! Effective app-selected settings, stored with a run independently of defaults.
//! Credentials never belong in this file.

use anyhow::{bail, Context, Result};
use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;
use std::fs;
use std::path::Path;
use trollm_core::{registry::TaskDef, ExecutionPlan, TaskRegistry};
#[cfg(feature = "hosted")]
pub use trollm_models::hosted::{HostedPin, HostedProfile, HostedProfiles, HostedToolMode};
use trollm_models::ModelEngine;

pub const CONFIGURATION_FILE: &str = "configuration.json";

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RunConfiguration {
    pub version: u32,
    pub models: BTreeMap<String, ResolvedModel>,
    #[cfg(feature = "hosted")]
    #[serde(
        default,
        rename = "hostedModels",
        skip_serializing_if = "BTreeMap::is_empty"
    )]
    pub hosted_models: BTreeMap<String, HostedPin>,
    #[serde(default)]
    pub connections: BTreeMap<String, ResolvedConnection>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct ResolvedModel {
    pub path: String,
    #[serde(default, skip_serializing_if = "ModelEngine::is_llama_cpp")]
    pub engine: ModelEngine,
    pub sha256: String,
    pub ctx: u32,
    pub temperature: f64,
    pub top_p: f64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ResolvedConnection {
    pub url: String,
}

pub fn declared_slots(plan: &ExecutionPlan, slots: &mut BTreeMap<String, u32>) -> Result<()> {
    for (name, model) in &plan.models {
        if slots
            .insert(name.clone(), model.ctx)
            .is_some_and(|ctx| ctx != model.ctx)
        {
            bail!("conflicting model contexts for slot '{name}'");
        }
    }
    for child in plan.subflows.values() {
        declared_slots(child, slots)?;
    }
    Ok(())
}

fn declared_connections(
    plan: &ExecutionPlan,
    servers: &mut BTreeMap<String, String>,
) -> Result<()> {
    for server in &plan.mcp.servers {
        if servers
            .insert(server.name.clone(), server.url.clone())
            .is_some_and(|url| url != server.url)
        {
            bail!("conflicting MCP URLs for server '{}'", server.name);
        }
    }
    for child in plan.subflows.values() {
        declared_connections(child, servers)?;
    }
    Ok(())
}

/// The executor requests a grammar whenever a model task has tool grants. Check
/// every authored path from the root, including child invocations and explicit
/// pause continuations, before a prose-only asset is prepared.
pub(crate) fn validate_model_task_engines<'a>(
    root: &ExecutionPlan,
    registry: &trollm_core::TaskRegistry,
    engines: impl Iterator<Item = (&'a str, ModelEngine)>,
) -> Result<()> {
    let prose_slots: std::collections::BTreeSet<_> = engines
        .filter_map(|(slot, engine)| (engine == ModelEngine::BitNet).then_some(slot))
        .collect();
    if prose_slots.is_empty() {
        return Ok(());
    }
    visit_model_tool_tasks(root, registry, |plan, name, key, _task, slot| {
        if prose_slots.contains(slot) {
            bail!(
                "BitNet slot '{slot}' is prose-only, but task '{key}' at '{}/{name}' grants tools",
                plan.id
            );
        }
        Ok(())
    })
}

/// Hosted structured output always has one call. A task may grant several
/// read tools, with remote grants pinned in the root gateway configuration.
#[cfg(feature = "hosted")]
pub fn validate_hosted_slots<'a>(
    root: &ExecutionPlan,
    registry: &TaskRegistry,
    slots: impl Iterator<Item = (&'a str, HostedToolMode)>,
) -> Result<std::collections::BTreeSet<String>> {
    use trollm_core::registry::TaskCompletion;

    let slots: BTreeMap<_, _> = slots.collect();
    let mut remote_reads = std::collections::BTreeSet::new();
    if slots.is_empty() {
        return Ok(remote_reads);
    }
    let policies =
        trollm_mcp::PolicySet::from_yaml_value(&serde_yaml::to_value(&root.mcp.policies)?)?;
    visit_model_tool_tasks(root, registry, |plan, name, key, task, slot| {
        let Some(mode) = slots.get(slot) else {
            return Ok(());
        };
        if *mode == HostedToolMode::Prose {
            bail!(
                "Hosted slot '{slot}' is prose-only, but task '{key}' at '{}/{name}' grants tools",
                plan.id
            );
        }
        let read_grant = |grant: &String| {
            if [root, plan].iter().any(|scope| {
                scope
                    .mcp
                    .policies
                    .get(grant)
                    .and_then(|policy| policy.get("class"))
                    .is_some_and(|class| class != "read")
            }) {
                return false;
            }
            let Some((server, tool)) = grant.split_once('.') else {
                return false;
            };
            if server == "local" {
                return trollm_mcp::local::supports(tool);
            }
            root.mcp.servers.iter().any(|decl| decl.name == server)
                && policies.get(server, tool).is_some_and(|policy| {
                    root.mcp.policies[grant]
                        .get("class")
                        .is_some_and(|class| class == "read")
                        && policy.descriptor_sha256.is_some()
                        && policy.descriptor_protocol_version.is_some()
                        && !policy.passthrough
                        && policy.serve_from.is_none()
                        && policy.paginate.is_none()
                        && policy.cache.is_none()
                        && plan
                            .mcp
                            .policies
                            .get(grant)
                            .is_none_or(|child| Some(child) == root.mcp.policies.get(grant))
                })
        };
        let route = task.tools.as_slice() == ["flow.choose"];
        let eligible = match task.completion {
            TaskCompletion::ToolResult => task.tools.iter().all(read_grant),
            TaskCompletion::FlowRoute => route,
            TaskCompletion::ToolOrRoute | TaskCompletion::ModelProse => false,
        };
        if !eligible || task.mutations.is_some() {
            bail!("Hosted GBNF slot '{slot}' requires single-call completion with local reads, pinned remote reads or one runtime route at '{}/{name}'", plan.id);
        }
        remote_reads.extend(
            task.tools
                .iter()
                .filter(|grant| !grant.starts_with("local.") && !grant.starts_with("flow."))
                .cloned(),
        );
        Ok(())
    })?;
    Ok(remote_reads)
}

fn visit_model_tool_tasks(
    root: &ExecutionPlan,
    registry: &TaskRegistry,
    mut visit: impl FnMut(&ExecutionPlan, &str, &str, &TaskDef, &str) -> Result<()>,
) -> Result<()> {
    use std::collections::BTreeSet;
    use trollm_core::plan::{NodeKind, Transition};

    let mut pending = vec![(root, root.entry_step.as_str())];
    let mut visited = BTreeSet::new();
    while let Some((plan, name)) = pending.pop() {
        if !visited.insert((plan.id.as_str(), name)) {
            continue;
        }
        let Some(node) = plan.nodes.get(name) else {
            continue;
        };
        match node.kind {
            NodeKind::Task => {
                if let Some((key, task)) = node
                    .task_ref
                    .as_ref()
                    .and_then(|key| registry.tasks.get_key_value(key))
                {
                    if let Some(slot) = task.model_slot().filter(|_| !task.tools.is_empty()) {
                        visit(plan, name, key, task, slot)?;
                    }
                }
            }
            NodeKind::Foreach => {
                for child_id in [
                    node.body.as_ref().map(|c| &c.flow_ref),
                    node.between.as_ref().map(|c| &c.flow_ref),
                ]
                .into_iter()
                .flatten()
                {
                    if let Some(child) = root.find_plan(child_id) {
                        pending.push((child, child.entry_step.as_str()));
                    }
                }
            }
            NodeKind::End => continue,
        }
        let fixed = [
            node.on_verified.as_ref(),
            node.on_complete.as_ref(),
            node.on_empty.as_ref(),
            node.on_limit.as_ref(),
            node.on_error.as_ref().map(|e| &e.then),
        ];
        for transition in fixed
            .into_iter()
            .flatten()
            .chain(node.routes.iter().flat_map(|r| r.values()))
            .chain(node.on_item_outcome.iter().flat_map(|r| r.values()))
        {
            let target = match transition {
                Transition::Node(target) => Some(target.as_str()),
                Transition::Inline(inline) => inline.resume_at.as_deref(),
            };
            if let Some(target) = target {
                pending.push((plan, target));
            }
        }
    }
    Ok(())
}

/// A setup may be inspected on a build that cannot execute its optional engine.
pub fn unavailable_engine_reason(engine: ModelEngine) -> Option<&'static str> {
    (engine == ModelEngine::BitNet && !cfg!(feature = "bitnet"))
        .then_some("This build does not include the BitNet I2_S engine.")
}

impl RunConfiguration {
    pub(crate) fn pin_anonymous_connections(
        &mut self,
        declared: &BTreeMap<String, String>,
    ) -> Result<()> {
        for (name, url) in declared {
            if let Some(connection) = self.connections.get_mut(name) {
                crate::authentication::require_anonymous_endpoint(name, &connection.url, url)?;
                connection.url.clone_from(url);
            }
        }
        Ok(())
    }

    /// Normalize endpoint overrides and validate configured pins, sampling bounds and engine availability.
    pub fn validate_and_resolve(&mut self, plan: &ExecutionPlan) -> Result<()> {
        if self.version != 1 {
            bail!("unsupported run configuration version");
        }
        let mut slots = BTreeMap::new();
        declared_slots(plan, &mut slots)?;
        let configured = self
            .models
            .keys()
            .collect::<std::collections::BTreeSet<_>>();
        #[cfg(feature = "hosted")]
        let mut configured = configured;
        #[cfg(feature = "hosted")]
        for (slot, pin) in &self.hosted_models {
            if !configured.insert(slot) {
                bail!("run configuration must resolve every declared model slot exactly once");
            }
            pin.validate()?;
        }
        if !configured.into_iter().eq(slots.keys()) {
            bail!("run configuration must resolve every declared model slot exactly once");
        }
        for (name, model) in &self.models {
            model
                .engine
                .validate_asset(&model.sha256, model.ctx, None)?;
            if let Some(reason) = unavailable_engine_reason(model.engine) {
                bail!(reason);
            }
            if !Path::new(&model.path).is_absolute() {
                bail!("resolved model path for '{name}' must be absolute");
            }
            if model.sha256.len() != 64
                || !model
                    .sha256
                    .bytes()
                    .all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
            {
                bail!("resolved model '{name}' requires a lowercase SHA-256 digest");
            }
            if model.ctx == 0
                || !model.temperature.is_finite()
                || !(0.0..=2.0).contains(&model.temperature)
                || !model.top_p.is_finite()
                || model.top_p <= 0.0
                || model.top_p > 1.0
            {
                bail!("invalid context or sampling settings for model '{name}'");
            }
        }
        let mut servers = BTreeMap::new();
        declared_connections(plan, &mut servers)?;
        if self
            .connections
            .keys()
            .any(|name| !servers.contains_key(name))
        {
            bail!("run configuration names an undeclared MCP server");
        }
        for (name, url) in servers {
            self.connections
                .entry(name)
                .or_insert(ResolvedConnection { url });
        }
        for connection in self.connections.values() {
            let url = url::Url::parse(&connection.url).context("invalid resolved MCP URL")?;
            if url.scheme() != "https"
                || url.host_str().is_none()
                || !url.username().is_empty()
                || url.password().is_some()
                || url.fragment().is_some()
            {
                bail!("resolved MCP URLs must use HTTPS without embedded credentials or fragments");
            }
        }
        Ok(())
    }

    /// Capture the old manually provisioned slot paths/hashes once for a new
    /// native run. Old snapshots without this sidecar retain legacy behavior.
    #[cfg(feature = "llama")]
    pub fn legacy(plan: &ExecutionPlan, base: &Path) -> Result<Self> {
        let mut slots = BTreeMap::new();
        declared_slots(plan, &mut slots)?;
        let models = slots
            .into_iter()
            .map(|(name, ctx)| {
                let path = base.join("models").join(format!("{name}.gguf"));
                let manifest =
                    fs::read_to_string(base.join("models").join(format!("{name}.gguf.sha256")))
                        .with_context(|| format!("no SHA-256 manifest for model slot '{name}'"))?;
                Ok((
                    name,
                    ResolvedModel {
                        path: path.to_string_lossy().into_owned(),
                        engine: ModelEngine::default(),
                        sha256: manifest
                            .split_whitespace()
                            .next()
                            .unwrap_or("")
                            .to_ascii_lowercase(),
                        ctx,
                        temperature: 0.2,
                        top_p: 0.95,
                    },
                ))
            })
            .collect::<Result<_>>()?;
        let mut configuration = Self {
            version: 1,
            models,
            #[cfg(feature = "hosted")]
            hosted_models: BTreeMap::new(),
            connections: BTreeMap::new(),
        };
        configuration.validate_and_resolve(plan)?;
        Ok(configuration)
    }

    pub fn save(&self, run_dir: &Path) -> Result<()> {
        trollm_core::artifacts::write_atomic(
            run_dir,
            CONFIGURATION_FILE,
            &serde_json::to_vec_pretty(self)?,
        )?;
        Ok(())
    }

    pub fn load(run_dir: &Path) -> Result<Option<Self>> {
        match fs::read(run_dir.join(CONFIGURATION_FILE)) {
            Ok(bytes) => Ok(Some(
                serde_json::from_slice(&bytes).context("invalid persisted run configuration")?,
            )),
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(None),
            Err(error) => Err(error.into()),
        }
    }

    pub fn apply_to_plan(&self, plan: &mut ExecutionPlan) {
        for (name, model) in &mut plan.models {
            if let Some(configured) = self.models.get(name) {
                model.ctx = configured.ctx;
            }
        }
        for server in &mut plan.mcp.servers {
            if let Some(connection) = self.connections.get(&server.name) {
                server.url = connection.url.clone();
            }
        }
        for child in plan.subflows.values_mut() {
            self.apply_to_plan(child);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    // Exercise authored edges on the existing examples without starting a model.
    #[test]
    fn prose_slot_validation_follows_children_outcomes_and_pause_continuations() {
        use trollm_core::plan::{InlineStatus, InlineTransition, Transition};
        use trollm_core::TaskRegistry;

        let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
        let load = |file: &str| {
            ExecutionPlan::from_yaml_file(&root.join(format!("flows/examples/{file}.flow.yaml")))
                .unwrap()
        };
        let tasks = |file: &str| {
            TaskRegistry::from_yaml_file(&root.join(format!("flows/tasks/{file}.tasks.yaml")))
                .unwrap()
        };
        let check = |plan: &ExecutionPlan, registry: &TaskRegistry| {
            validate_model_task_engines(
                plan,
                registry,
                [("advisor", ModelEngine::BitNet)].into_iter(),
            )
        };
        let grant = |registry: &mut TaskRegistry, key: &str| {
            let task = registry.tasks.get_mut(key).unwrap();
            task.model = Some("advisor".to_owned());
            task.tools = vec!["local.calculate".to_owned()];
        };

        for (key, child) in [
            ("enrich-ticket", "process-item"),
            ("progress-checkpoint", "return-to-list"),
        ] {
            let mut plan = load("ticket-triage");
            let mut registry = tasks("tickets");
            grant(&mut registry, key);
            let error = check(&plan, &registry).unwrap_err().to_string();
            assert!(error.contains(child) && error.contains(key), "{error}");
            plan.entry_step = "done".into();
            check(&plan, &registry).unwrap();
        }

        let mut plan = load("ticket-triage");
        let mut registry = tasks("tickets");
        grant(&mut registry, "finalize-empty-batch");
        let each = plan.nodes.get_mut("each").unwrap();
        each.on_empty = Some(Transition::Node("done".into()));
        each.on_item_outcome = Some(BTreeMap::from([(
            "completed".into(),
            Transition::Node("finish-empty".into()),
        )]));
        assert!(check(&plan, &registry)
            .unwrap_err()
            .to_string()
            .contains("finish-empty"));
        plan.nodes.get_mut("each").unwrap().on_item_outcome = None;
        check(&plan, &registry).unwrap();

        let mut plan = load("adaptive-routing");
        let mut registry = tasks("adaptive-routing");
        grant(&mut registry, "report");
        let pause = Transition::Inline(InlineTransition {
            status: InlineStatus::Paused,
            reason: "later".into(),
            resume_at: Some("explain".into()),
        });
        plan.nodes.get_mut("decide").unwrap().routes = Some(BTreeMap::from([
            ("again".into(), Transition::Node("advise".into())),
            ("later".into(), pause),
        ]));
        assert!(check(&plan, &registry)
            .unwrap_err()
            .to_string()
            .contains("explain"));
        plan.nodes
            .get_mut("decide")
            .unwrap()
            .routes
            .as_mut()
            .unwrap()
            .remove("later");
        check(&plan, &registry).unwrap();
        check(&load("direct-calculation"), &tasks("direct-calculation")).unwrap();
    }

    #[test]
    fn configuration_rejects_unknown_fields_and_credentials() {
        assert!(serde_json::from_value::<RunConfiguration>(json!({
            "version":1,"models":{},"bearerToken":"secret"
        }))
        .is_err());
    }

    #[test]
    fn model_settings_roundtrip_without_defaults_changing() {
        let value = json!({"version":1,"models":{"coder":{
            "path":"/models/pinned.gguf","sha256":"a".repeat(64),
            "ctx":4096,"temperature":0.3,"topP":0.9
        }},"connections":{"browser":{"url":"https://example.org/mcp"}}});
        let configuration: RunConfiguration = serde_json::from_value(value.clone()).unwrap();
        assert_eq!(serde_json::to_value(configuration).unwrap(), value);
    }

    #[test]
    fn model_overrides_and_endpoint_defaults_are_resolved_before_persistence() {
        let source = include_str!("../../../flows/examples/minimal-summary.flow.yaml");
        let mut plan = ExecutionPlan::from_yaml_str(&source.replace(
            "servers: []",
            "servers: [{name: browser, url: 'https://example.org/mcp'}]",
        ))
        .unwrap();
        let mut configuration = RunConfiguration {
            version: 1,
            #[cfg(feature = "hosted")]
            hosted_models: BTreeMap::new(),
            models: plan
                .models
                .keys()
                .map(|name| {
                    (
                        name.clone(),
                        ResolvedModel {
                            path: std::env::temp_dir()
                                .join("chosen.gguf")
                                .to_string_lossy()
                                .into_owned(),
                            engine: ModelEngine::default(),
                            sha256: "a".repeat(64),
                            ctx: 1024,
                            temperature: 0.4,
                            top_p: 0.8,
                        },
                    )
                })
                .collect(),
            connections: BTreeMap::new(),
        };
        configuration.validate_and_resolve(&plan).unwrap();
        assert_eq!(
            configuration.connections["browser"].url,
            "https://example.org/mcp"
        );
        configuration.connections.get_mut("browser").unwrap().url =
            "https://override.example/mcp".into();
        configuration.validate_and_resolve(&plan).unwrap();
        configuration.apply_to_plan(&mut plan);
        assert!(plan.models.values().all(|model| model.ctx == 1024));
        assert_eq!(plan.mcp.servers[0].url, "https://override.example/mcp");
        let mut missing = configuration.clone();
        missing.models.clear();
        assert!(missing.validate_and_resolve(&plan).is_err());
        for invalid in [
            "http://example.org/mcp",
            "https://user:secret@example.org/mcp",
            "https://example.org/mcp#fragment",
        ] {
            let mut credentials = configuration.clone();
            credentials.connections.get_mut("browser").unwrap().url = invalid.into();
            assert!(credentials.validate_and_resolve(&plan).is_err());
        }
        configuration.connections.insert(
            "unknown".into(),
            ResolvedConnection {
                url: "https://example.org".into(),
            },
        );
        assert!(configuration.validate_and_resolve(&plan).is_err());
    }

    #[test]
    fn bitnet_engine_roundtrips_and_old_snapshots_default_to_llama() {
        let bitnet = json!({"version":1,"models":{"reasoner":{
            "path":"/models/bitnet.gguf","engine":"bitnet","sha256":trollm_models::BITNET_SHA256,
            "ctx":2048,"temperature":0.0,"topP":0.95
        }},"connections":{}});
        let resolved: RunConfiguration = serde_json::from_value(bitnet.clone()).unwrap();
        assert_eq!(resolved.models["reasoner"].engine, ModelEngine::BitNet);
        let dir = std::env::temp_dir().join(format!(
            "trollm-bitnet-configuration-{}",
            std::process::id()
        ));
        std::fs::create_dir(&dir).unwrap();
        resolved.save(&dir).unwrap();
        let reloaded = RunConfiguration::load(&dir).unwrap().unwrap();
        assert_eq!(serde_json::to_value(reloaded).unwrap(), bitnet);
        std::fs::remove_dir_all(dir).unwrap();

        let legacy = json!({"version":1,"models":{"coder":{
            "path":"/models/coder.gguf","sha256":"a".repeat(64),
            "ctx":4096,"temperature":0.2,"topP":0.95
        }},"connections":{}});
        let resolved: RunConfiguration = serde_json::from_value(legacy.clone()).unwrap();
        assert_eq!(resolved.models["coder"].engine, ModelEngine::LlamaCpp);
        assert_eq!(serde_json::to_value(resolved).unwrap(), legacy);
    }
}
