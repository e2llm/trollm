//! Streamable HTTP version window and request metadata. Network responses
//! can select an implemented revision but never expand this list.
use anyhow::{bail, ensure, Context, Result};
use base64::{engine::general_purpose::STANDARD, Engine as _};
use reqwest::header::{HeaderMap, HeaderName, HeaderValue};
use serde_json::{json, Value};
use std::collections::HashSet;

pub use crate::policy::versions::{accepts, CURRENT, HISTORICAL, PREVIOUS};

pub(crate) fn client_info() -> Value {
    json!({"name": "trollm-mcp", "version": env!("CARGO_PKG_VERSION")})
}

pub(crate) fn metadata() -> Value {
    json!({
        "io.modelcontextprotocol/protocolVersion": CURRENT,
        "io.modelcontextprotocol/clientInfo": client_info(),
        "io.modelcontextprotocol/clientCapabilities": {},
    })
}

#[derive(Debug)]
pub(crate) enum DiscoveryFailure {
    Protocol,
    Capability,
    Credentials,
    Legacy,
    SelectPrevious,
}

impl std::fmt::Display for DiscoveryFailure {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(match self {
            Self::Protocol | Self::Legacy | Self::SelectPrevious => {
                "MCP negotiated protocol mismatch. Review the server revision and descriptor pin."
            }
            Self::Capability => "MCP tools capability unavailable",
            Self::Credentials => {
                "MCP connection is no longer authorized; reconnect this connection"
            }
        })
    }
}

impl std::error::Error for DiscoveryFailure {}

pub(crate) fn versions_include(versions: &Value, target: &str) -> bool {
    versions.as_array().is_some_and(|entries| {
        !entries.is_empty()
            && entries.iter().all(|v| {
                v.as_str().is_some_and(|s| {
                    s.len() == 10
                        && s.bytes().enumerate().all(|(idx, c)| {
                            if matches!(idx, 4 | 7) {
                                c == b'-'
                            } else {
                                c.is_ascii_digit()
                            }
                        })
                })
            })
            && entries.iter().any(|version| version == target)
    })
}

/// Only a complete 400 response to server/discover enters this decision.
/// Header/capability errors and malformed version replies are never retried.
pub(crate) fn discover_bad_request(bytes: &[u8], id: u64) -> anyhow::Error {
    let Ok(reply) = serde_json::from_slice::<Value>(bytes) else {
        return DiscoveryFailure::Legacy.into();
    };
    let error = &reply["error"];
    match error["code"].as_i64() {
        Some(-32022) => {
            let data = &error["data"];
            if reply["jsonrpc"] == "2.0"
                && reply["id"] == id
                && reply.get("result").is_none()
                && data["requested"] == CURRENT
                && versions_include(&data["supported"], PREVIOUS)
                && !versions_include(&data["supported"], CURRENT)
            {
                DiscoveryFailure::SelectPrevious.into()
            } else {
                DiscoveryFailure::Protocol.into()
            }
        }
        Some(-32021) => DiscoveryFailure::Capability.into(),
        Some(-32020) => anyhow::anyhow!("MCP discovery headers refused"),
        _ => DiscoveryFailure::Legacy.into(),
    }
}

#[derive(Debug)]
pub(crate) struct Parameter {
    header: HeaderName,
    path: Vec<String>,
    kind: String,
}

impl Parameter {
    pub(crate) fn pointer(&self) -> String {
        self.path
            .iter()
            .map(|key| format!("/{}", key.replace('~', "~0").replace('/', "~1")))
            .collect()
    }
}

/// Only static chains of properties are permitted. Other schema branches
/// cannot project values into headers, even through a reference or an array.
pub(crate) fn parameters(input: &Value) -> Result<Vec<Parameter>> {
    fn walk(
        value: &Value,
        path: &mut Vec<String>,
        reachable: bool,
        seen: &mut HashSet<HeaderName>,
        out: &mut Vec<Parameter>,
    ) -> Result<()> {
        if let Some(object) = value.as_object() {
            if let Some(label) = object.get("x-mcp-header") {
                let label = label
                    .as_str()
                    .filter(|s| !s.is_empty() && s.len() <= 256)
                    .context("invalid MCP header name")?;
                let header = HeaderName::from_bytes(format!("mcp-param-{label}").as_bytes())?;
                let kind = value["type"].as_str().context("invalid MCP header type")?;
                ensure!(
                    reachable
                        && !path.is_empty()
                        && out.len() < 64
                        && path.iter().map(|key| key.len() + 1).sum::<usize>() <= 256
                        && matches!(kind, "integer" | "string" | "boolean")
                        && seen.insert(header.clone()),
                    "invalid MCP header annotation"
                );
                out.push(Parameter {
                    header,
                    path: path.clone(),
                    kind: kind.to_owned(),
                });
            }
            for (key, child) in object {
                if key == "properties" && child.is_object() {
                    for (property, schema) in child.as_object().expect("properties object") {
                        path.push(property.clone());
                        walk(schema, path, reachable, seen, out)?;
                        path.pop();
                    }
                } else {
                    walk(child, path, false, seen, out)?;
                }
            }
        } else if let Some(items) = value.as_array() {
            for item in items {
                walk(item, path, false, seen, out)?;
            }
        }
        Ok(())
    }
    let mut parameters = Vec::new();
    walk(
        input,
        &mut Vec::new(),
        true,
        &mut HashSet::new(),
        &mut parameters,
    )?;
    Ok(parameters)
}

fn encoded(value: &str) -> Result<HeaderValue> {
    let mut header = if value.trim() != value
        || value.bytes().any(|c| !(0x20..=0x7e).contains(&c))
        || (value.starts_with("=?base64?") && value.ends_with("?="))
    {
        HeaderValue::from_str(&format!("=?base64?{}?=", STANDARD.encode(value)))?
    } else {
        HeaderValue::from_str(value)?
    };
    header.set_sensitive(true);
    Ok(header)
}

pub(crate) fn call_headers(
    name: &str,
    args: &Value,
    parameters: &[Parameter],
) -> Result<HeaderMap> {
    let mut headers = HeaderMap::new();
    headers.insert("mcp-name", encoded(name)?);
    let mut bytes = 0usize;
    for parameter in parameters {
        let Some(value) = parameter.path.iter().try_fold(args, |v, k| v.get(k)) else {
            continue;
        };
        if value.is_null() {
            continue;
        }
        let rendered = match (parameter.kind.as_str(), value) {
            ("string", Value::String(text)) => text.to_owned(),
            ("boolean", Value::Bool(b)) => b.to_string(),
            ("integer", Value::Number(n)) => {
                let n = n
                    .as_f64()
                    .filter(|n| n.fract() == 0.0 && n.abs() <= 9_007_199_254_740_991.0)
                    .context("MCP header integer outside safe range")?;
                (n as i64).to_string()
            }
            _ => bail!("invalid MCP header argument type"),
        };
        let header = encoded(&rendered)?;
        bytes += parameter.header.as_str().len() + header.as_bytes().len() + 4;
        ensure!(bytes <= 16 * 1024, "MCP parameter headers exceed limit");
        headers.insert(parameter.header.clone(), header);
    }
    Ok(headers)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn annotations_cannot_escape_static_paths_or_reuse_case_insensitive_names() {
        let field = json!({"type":"string","x-mcp-header":"Region"});
        for schema in [
            field.clone(),
            json!({"properties":{"a":field,"b":{"type":"string","x-mcp-header":"REGION"}}}),
            json!({"properties":{"a":{"items":field}}}),
            json!({"oneOf":[{"properties":{"a":field}}]}),
            json!({"properties":{"a":{"type":"string","x-mcp-header":"invalid header"}}}),
            json!({"properties":{"a":{"type":"number","x-mcp-header":"InvalidType"}}}),
        ] {
            assert!(parameters(&schema).is_err());
        }
    }

    #[test]
    fn annotated_headers_omit_null_and_reject_lossy_integer_conversions() {
        let schema = json!({"properties":{"a/b":{"type":"integer","x-mcp-header":"Max"}}});
        let fields = parameters(&schema).unwrap();
        assert_eq!(fields[0].pointer(), "/a~1b");
        for value in [json!(1.1), json!(9_007_199_254_740_992_i64), json!("1")] {
            assert!(call_headers("find", &json!({"a/b":value}), &fields).is_err());
        }
        let headers = call_headers("find", &json!({"a/b":null}), &fields).unwrap();
        assert!(!headers.contains_key("mcp-param-max"));
        let headers = call_headers("find", &json!({"a/b":42.0}), &fields).unwrap();
        assert_eq!(headers["mcp-param-max"], "42");
        assert!(headers["mcp-param-max"].is_sensitive());
        assert_eq!(
            encoded("=?base64?literal?=").unwrap(),
            "=?base64?PT9iYXNlNjQ/bGl0ZXJhbD89?="
        );
    }
}
