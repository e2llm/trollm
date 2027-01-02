//! Explicit connection check. Both hosts use the checked installation and
//! the same credential callbacks they use at Start. There is no run directory.
use super::{load_mcp_roots, load_run_plan};
use crate::authentication::{endpoint, require_anonymous_endpoint, ConnectionAuth};
use crate::{setup::FlowSetup, SharedTokenProvider, TokenProvider, TrollmError, TrollmRuntime};
use anyhow::{ensure, Context, Result};
use std::collections::BTreeSet;
use std::sync::Arc;
use trollm_core::{ExecutionPlan, NodeKind, TaskExecution, TaskRegistry};
use trollm_mcp::gateway::preflight::{ArgumentSources, ConnectionCheck, Requirements};
use trollm_mcp::{PolicySet, ServerConfig};

fn requirements(
    root: &ExecutionPlan,
    registry: &TaskRegistry,
    setup: Option<&FlowSetup>,
    alias: &str,
) -> Requirements {
    let mut plans = vec![root];
    let mut tasks = BTreeSet::new();
    let mut required = Requirements::new();
    while let Some(plan) = plans.pop() {
        plans.extend(plan.subflows.values());
        for node in plan
            .nodes
            .values()
            .filter(|node| node.kind == NodeKind::Task)
        {
            let Some(key) = node.task_ref.as_ref() else {
                continue;
            };
            if !tasks.insert(key) {
                continue;
            }
            let task = &registry.tasks[key];
            for grant in &task.tools {
                let Some((server, name)) = grant.split_once('.') else {
                    continue;
                };
                if server != alias || matches!(server, "local" | "flow") {
                    continue;
                }
                let mut sources = ArgumentSources::default();
                if let Some(rule) = task
                    .tool_arguments
                    .as_ref()
                    .and_then(|rules| rules.get(grant))
                {
                    sources.bound.extend(
                        rule.fixed
                            .keys()
                            .chain(rule.from_input.keys())
                            .chain(rule.from_vars.keys())
                            .cloned(),
                    );
                    sources.fixed.clone_from(&rule.fixed);
                    sources.model_fields = rule
                        .model_fields
                        .as_ref()
                        .map(|fields| fields.iter().cloned().collect());
                }
                if task.execution == TaskExecution::Tool {
                    sources.model_fields = Some(BTreeSet::new());
                }
                if let Some(rule) = setup
                    .and_then(|s| s.input.as_ref())
                    .and_then(|input| input.tool_arguments.get(grant))
                {
                    sources.required.extend(
                        rule.require
                            .iter()
                            .chain(rule.from_input.keys())
                            .chain(rule.fixed.keys())
                            .cloned(),
                    );
                    sources.forbidden.extend(rule.forbid.iter().cloned());
                    for (field, value) in &rule.fixed {
                        if sources
                            .fixed
                            .insert(field.clone(), value.clone())
                            .is_some_and(|v| &v != value)
                        {
                            sources.forbidden.insert(field.clone());
                        }
                    }
                }
                required.entry(name.to_owned()).or_default().push(sources);
            }
        }
    }
    required
}

/// Bind this one in-memory client to the current credential. A manual key
/// replacement, grant replacement, revoked token or changed mode stops the
/// check, including between pages. Anonymous declarations never query a vault.
fn bind(
    config: ServerConfig,
    provider: Option<SharedTokenProvider>,
    login_required: bool,
) -> Result<ServerConfig> {
    let name = config.name.clone();
    let url = endpoint(&config.url)?;
    let provider = provider.context("missing connection provider")?;
    let identity = provider.connection_auth(name.clone(), url.clone());
    let bearer = match &identity {
        ConnectionAuth::Anonymous if !login_required => return Ok(config),
        ConnectionAuth::Bearer => Some(
            provider
                .bearer_token(name.clone(), url.clone())
                .filter(|t| !t.trim().is_empty())
                .context("missing manual key")?,
        ),
        ConnectionAuth::Oauth { .. } => None,
        _ => anyhow::bail!("connection unavailable"),
    };
    Ok(config.with_grant_token_getter(Arc::new(move || {
        if provider.connection_auth(name.clone(), url.clone()) != identity {
            return None;
        }
        match &identity {
            ConnectionAuth::Bearer => provider
                .bearer_token(name.clone(), url.clone())
                .filter(|t| Some(t) == bearer.as_ref()),
            ConnectionAuth::Oauth { grant_id } => {
                provider.oauth_token(name.clone(), url.clone(), grant_id.clone())
            }
            _ => None,
        }
    })))
}

#[uniffi::export]
impl TrollmRuntime {
    /// Android setup always passes the owner's effective remote permission.
    /// The returned JSON contains only display-safe comparison fields.
    pub fn check_connected_tools(
        &self,
        flow_sha256: String,
        installation_sha256: String,
        server: String,
        url: String,
        remote_allowed: bool,
    ) -> Result<String, TrollmError> {
        let provider = self
            .token_provider
            .lock()
            .map_err(|_| TrollmError::Run("connection unavailable".into()))?
            .clone();
        let report = self
            .check_connection(
                &flow_sha256,
                &installation_sha256,
                &server,
                &url,
                remote_allowed,
                provider,
            )
            .map_err(|_| TrollmError::Run("connection check unavailable".into()))?;
        serde_json::to_string(&report)
            .map_err(|_| TrollmError::Run("connection check unavailable".into()))
    }
}

impl TrollmRuntime {
    /// Desktop captures only the selected connection under its own vault lock.
    pub fn check_connected_tools_with_provider(
        &self,
        flow: &str,
        installation: &str,
        server: &str,
        url: &str,
        provider: Box<dyn TokenProvider>,
    ) -> Result<ConnectionCheck> {
        self.check_connection(
            flow,
            installation,
            server,
            url,
            true,
            Some(Arc::new(provider)),
        )
    }

    fn check_connection(
        &self,
        flow: &str,
        installation: &str,
        server: &str,
        url: &str,
        remote_allowed: bool,
        provider: Option<SharedTokenProvider>,
    ) -> Result<ConnectionCheck> {
        ensure!(
            trollm_mcp::local::shared_files::valid_digest(flow)
                && trollm_mcp::local::shared_files::valid_digest(installation),
            "invalid flow identity"
        );
        let (run, setup) = load_run_plan(&self.base, flow, None)?;
        ensure!(
            run.installation_sha256 == installation,
            "installation changed"
        );
        let required = requirements(&run.plan, &run.registry, setup.as_ref(), server);
        let refuse = |issue| Ok(ConnectionCheck::unavailable(&required, issue));
        if !remote_allowed {
            return refuse("disabled");
        }
        if required.is_empty() {
            return refuse("unused");
        }
        ensure!(
            run.plan.mcp.servers.iter().any(|s| s.name == server),
            "undeclared server"
        );
        let policies = PolicySet::from_yaml_value(&serde_yaml::to_value(&run.plan.mcp.policies)?)?;
        let url = endpoint(url)?;
        let config =
            ServerConfig::new(server, &url).with_root_certificates(load_mcp_roots(&self.base)?);
        let config = if let Some(anonymous) = run.anonymous_connections.get(server) {
            require_anonymous_endpoint(server, &url, anonymous)?;
            config
        } else {
            let login_required = setup
                .as_ref()
                .is_some_and(|s| s.connections.contains_key(server));
            let Ok(bound) = bind(config, provider, login_required) else {
                return refuse("login");
            };
            bound
        };
        let result = config.check_connected_tools(&policies, &required, remote_allowed);
        // A replacement during network I/O cannot publish a result for the new installation.
        ensure!(
            super::verified_installation(&self.base, flow)?.0 == installation,
            "installation changed"
        );
        Ok(result)
    }
}
