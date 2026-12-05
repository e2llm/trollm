//! Reconstruct the grammar of bounded, locally authored coder decisions.

use anyhow::{ensure, Context, Result};
use serde::{Deserialize, Serialize};
use serde_json::json;
use std::collections::BTreeMap;
use trollm_mcp::local;
use trollm_models::fence::{tool_call_grammar_with_argument_schemas, ToolCallGrammarMode};

#[derive(Clone, Copy, Deserialize, Serialize)]
#[serde(rename_all = "kebab-case")]
pub enum Mode {
    Prose,
    Calculate,
    FlowRoute,
    ToolOrRoute,
}

impl Mode {
    pub fn grants_calculate(self) -> bool {
        matches!(self, Self::Calculate | Self::ToolOrRoute)
    }

    pub fn grants_route(self) -> bool {
        matches!(self, Self::FlowRoute | Self::ToolOrRoute)
    }
}

fn route_identifier(name: &str) -> bool {
    let mut bytes = name.bytes();
    name.len() <= 64
        && matches!(bytes.next(), Some(b'a'..=b'z' | b'A'..=b'Z' | b'_'))
        && bytes.all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'_' | b'-'))
}

/// Only the calculator, authored routes, and tool-free prose are supported.
/// The grant order is significant, as are the closed model-owned field names.
pub fn authored_grammar(
    mode: Mode,
    tools: &[String],
    routes: Option<&[String]>,
    model_fields: Option<&[String]>,
) -> Result<Option<String>> {
    let grants: Vec<_> = tools.iter().map(String::as_str).collect();
    ensure!(
        matches!(
            (mode, grants.as_slice()),
            (Mode::Prose, [])
                | (Mode::Calculate, ["local.calculate"])
                | (Mode::FlowRoute, ["flow.choose"])
                | (Mode::ToolOrRoute, ["flow.choose", "local.calculate"])
                | (Mode::ToolOrRoute, ["local.calculate", "flow.choose"])
        ),
        "unsupported ordered tool grants"
    );
    ensure!(
        model_fields.is_none_or(|fields| {
            mode.grants_calculate()
                && fields.len() == 3
                && ["operation", "left", "right"]
                    .iter()
                    .all(|name| fields.iter().any(|field| field == name))
        }),
        "unsupported model field ownership"
    );
    ensure!(
        routes.is_some() == mode.grants_route(),
        "invalid authored route contract"
    );
    let mut schemas = BTreeMap::new();
    if let Some(routes) = routes {
        ensure!(
            (1..=16).contains(&routes.len())
                && routes.iter().all(|route| route_identifier(route))
                && routes.windows(2).all(|pair| pair[0] < pair[1]),
            "invalid authored routes"
        );
        schemas.insert(
            ("flow".into(), "choose".into()),
            json!({
                "type": "object",
                "properties": {"route": {"type": "string", "enum": routes}},
                "required": ["route"],
                "additionalProperties": false
            }),
        );
    }
    if mode.grants_calculate() {
        let calc = local::descriptor();
        let schema = match model_fields {
            Some(fields) => {
                crate::exec::closed_model_argument_schema(&calc.input_schema, &[], fields)?
            }
            None => crate::exec::model_owned_argument_schema(&calc.input_schema, &[])
                .context("invalid calculator schema")?,
        };
        schemas.insert((calc.server, calc.name), schema);
    }
    if tools.is_empty() {
        return Ok(None);
    }
    let pairs = tools
        .iter()
        .filter_map(|grant| grant.split_once('.'))
        .map(|(server, tool)| (server.into(), tool.into()))
        .collect::<Vec<_>>();
    Ok(Some(tool_call_grammar_with_argument_schemas(
        &pairs,
        &schemas,
        ToolCallGrammarMode::SingleToolCall,
    )))
}
