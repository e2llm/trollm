//! Read-only, run-independent comparison for one verified installation,
//! connection and credential identity. No gateway, cache, model or journal
//! is created. This module consumes a disposable discovery client.
use super::{reviewed_descriptor, PolicySet, ServerConfig, ToolSchema};
use crate::protocol::DiscoveryFailure;
use crate::transport::HttpResponseFailure;
use anyhow::{ensure, Result};
use serde::Serialize;
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, BTreeSet};
use std::time::{SystemTime, UNIX_EPOCH};

/// One entry per distinct task granting the tool. None means open model
/// fields. A direct tool task has an explicit empty set.
#[derive(Default)]
pub struct ArgumentSources {
    pub bound: BTreeSet<String>,
    pub model_fields: Option<BTreeSet<String>>,
    pub required: BTreeSet<String>,
    pub forbidden: BTreeSet<String>,
    pub fixed: BTreeMap<String, Value>,
}

pub type Requirements = BTreeMap<String, Vec<ArgumentSources>>;

/// A narrow public projection. Visibility is unknown on *any* partial read.
/// Only names required by the flow, argument names and boolean hints leave
/// this comparison. No schema, binding value, HTTP diagnostic or URL does.
#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub struct ConnectionCheck {
    pub status: &'static str,
    pub issue: Option<&'static str>,
    pub checked_at: u64,
    pub protocol: Option<String>,
    pub expected_protocol: Option<String>,
    pub tools: Vec<ToolCheck>,
}

#[derive(Default, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct ToolCheck {
    pub name: String,
    pub visible: Option<bool>,
    pub changed: bool,
    pub invalid: bool,
    pub arguments: BTreeSet<String>,
    pub headers: Vec<String>,
    pub review: bool,
    pub hints: BTreeMap<String, bool>,
}

fn now_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_millis() as u64
}

impl ConnectionCheck {
    /// The Desktop host knows which model slots are hosted. Apply their exact
    /// read grants to a completed check without changing local or direct tools.
    pub fn require_hosted_read_hints(&mut self, server: &str, grants: &BTreeSet<String>) {
        for tool in &mut self.tools {
            if tool.visible == Some(true)
                && grants.contains(&crate::policy::policy_key(server, &tool.name))
                && !super::affirms_hosted_read(
                    tool.hints.get("readOnlyHint").copied(),
                    tool.hints.get("destructiveHint").copied(),
                )
            {
                tool.invalid = true;
                self.status = "attention";
            }
        }
    }

    pub fn unavailable(requirements: &Requirements, issue: &'static str) -> Self {
        Self {
            status: if matches!(issue, "protocol" | "capability") {
                "attention"
            } else {
                "unavailable"
            },
            issue: Some(issue),
            checked_at: now_ms(),
            protocol: None,
            expected_protocol: None,
            tools: requirements
                .keys()
                .map(|name| ToolCheck {
                    name: name.clone(),
                    ..Default::default()
                })
                .collect(),
        }
    }
}

fn failure(error: &anyhow::Error) -> &'static str {
    match error.downcast_ref::<DiscoveryFailure>() {
        Some(DiscoveryFailure::Credentials) => "login",
        Some(DiscoveryFailure::Capability) => "capability",
        Some(_) => "protocol",
        None if error
            .downcast_ref::<HttpResponseFailure>()
            .is_some_and(|http| matches!(http.status, 401 | 403)) =>
        {
            "login"
        }
        None => "incomplete",
    }
}

fn displayable(name: &str) -> bool {
    !name.is_empty() && name.len() <= 256 &&
        !name.chars().any(|ch| ch.is_control() || matches!(ch, '\u{061c}' | '\u{200e}' | '\u{200f}' | '\u{202a}'..='\u{202e}' | '\u{2066}'..='\u{2069}'))
}

impl ToolCheck {
    fn compare(
        &mut self,
        sources: &[ArgumentSources],
        input: &Value,
        raw: &Value,
        parameters: &[String],
        pin: Option<&str>,
    ) -> Result<()> {
        let descriptor = reviewed_descriptor(&self.name, input, raw)?;
        if let Some(pin) = pin {
            let digest = Sha256::digest(serde_json::to_vec(&descriptor)?);
            self.changed = format!("{digest:x}") != pin;
        }
        if let Some(hints) = descriptor.get("annotations") {
            self.hints = serde_json::from_value(hints.clone())?;
        }
        self.review = !parameters.is_empty() && pin.is_none();
        ensure!(
            parameters.len() <= 64 && parameters.iter().all(|p| displayable(p)),
            "invalid MCP header paths"
        );
        self.headers = parameters.to_vec();
        ToolSchema::compile(input)?;
        ensure!(
            input != false
                && input.get("type").is_none_or(|kind| {
                    kind == "object"
                        || kind
                            .as_array()
                            .is_some_and(|types| types.iter().any(|t| t == "object"))
                }),
            "tool schema cannot accept an argument object"
        );
        let required = input
            .get("required")
            .and_then(Value::as_array)
            .into_iter()
            .flatten()
            .filter_map(Value::as_str)
            .collect::<BTreeSet<_>>();
        for task in sources {
            for name in required
                .iter()
                .copied()
                .chain(task.required.iter().map(String::as_str))
                .chain(task.bound.iter().map(String::as_str))
            {
                // Setup constraints can forbid a field even if modelFields is
                // open. Setup constants constrain the request but do not bind it.
                let possible = task.bound.contains(name)
                    || task
                        .model_fields
                        .as_ref()
                        .is_none_or(|fields| fields.contains(name));
                let property = input["properties"].get(name);
                let rejected = property.is_some_and(|schema| schema == false)
                    || (input["additionalProperties"] == false
                        && property.is_none()
                        && input.get("patternProperties").is_none());
                let incompatible =
                    task.fixed
                        .get(name)
                        .zip(property)
                        .is_some_and(|(value, schema)| {
                            // Nested references may depend on the whole schema. Only
                            // report a definite rejection by a self-contained validator.
                            ToolSchema::compile(schema)
                                .is_ok_and(|validator| validator.validate(value).is_err())
                        });
                if !possible || rejected || incompatible || task.forbidden.contains(name) {
                    ensure!(
                        displayable(name) && self.arguments.len() < 64,
                        "invalid argument names"
                    );
                    self.arguments.insert(name.to_string());
                }
            }
        }
        Ok(())
    }
}

impl ServerConfig {
    pub fn check_connected_tools(
        mut self,
        policies: &PolicySet,
        requirements: &Requirements,
        remote_allowed: bool,
    ) -> ConnectionCheck {
        let unavailable = |issue| ConnectionCheck::unavailable(requirements, issue);
        if !remote_allowed {
            return unavailable("disabled");
        }
        if requirements.is_empty() {
            return unavailable("unused");
        }
        if policies.validate().is_err() || self.apply_policy_pins(policies).is_err() {
            return unavailable("protocol");
        }
        let expected_protocol = self.protocol_version.clone();
        let entry = match self.discovery_entry(policies) {
            Ok(entry) => entry,
            Err(error) => return unavailable(failure(&error)),
        };
        let mut seen = BTreeMap::new();
        let result = entry.require_credentials().and_then(|()| {
            entry.visit_catalog(None, |name, input, raw, parameters| {
                let Some(tasks) = requirements.get(name) else {
                    // Runtime discovery is atomic across eligible entries.
                    // Discard unrelated validators, names and diagnostics.
                    return entry.admit_schema(name, input, raw, parameters).map(|_| ());
                };
                let mut tool = ToolCheck {
                    name: name.into(),
                    visible: Some(true),
                    ..Default::default()
                };
                let pin = entry.contract_pins.get(name).map(String::as_str);
                tool.invalid = match parameters {
                    Some(parameters) => tool.compare(tasks, input, raw, parameters, pin).is_err(),
                    None => true,
                };
                seen.insert(name.to_owned(), tool);
                Ok(())
            })
        });
        if let Err(error) = result {
            let mut report = unavailable(failure(&error));
            report.expected_protocol = expected_protocol;
            return report;
        }
        let tools = requirements
            .keys()
            .map(|name| {
                seen.remove(name).unwrap_or_else(|| ToolCheck {
                    name: name.clone(),
                    visible: Some(false),
                    ..Default::default()
                })
            })
            .collect::<Vec<_>>();
        let ready = tools.iter().all(|t| {
            t.visible == Some(true)
                && !t.changed
                && !t.invalid
                && !t.review
                && t.arguments.is_empty()
        });
        ConnectionCheck {
            status: if ready { "ready" } else { "attention" },
            issue: None,
            checked_at: now_ms(),
            protocol: entry.protocol().ok(),
            expected_protocol,
            tools,
        }
    }
}
