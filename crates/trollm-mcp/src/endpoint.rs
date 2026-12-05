//! Canonical HTTPS identity for MCP connections.

use anyhow::{bail, Context, Result};

/// Preserve the raw resource path and query while normalizing the endpoint authority.
pub fn canonical_mcp_endpoint(value: &str) -> Result<String> {
    // Url validates the network destination, but its serialization rewrites dot
    // segments, IP spellings and Unicode. Those are distinct credential pins in
    // Android's URI-based identity; do not feed rewritten values to callbacks.
    if value.chars().any(|c| {
        c.is_whitespace()
            || c.is_control()
            || matches!(c, '\\' | '"' | '<' | '>' | '`' | '^' | '{' | '}' | '|')
    }) {
        bail!("invalid MCP endpoint characters");
    }
    let bytes = value.as_bytes();
    for (index, byte) in bytes.iter().enumerate() {
        if *byte == b'%'
            && !(bytes.get(index + 1).is_some_and(u8::is_ascii_hexdigit)
                && bytes.get(index + 2).is_some_and(u8::is_ascii_hexdigit))
        {
            bail!("invalid MCP endpoint escape");
        }
    }
    let parsed = url::Url::parse(value).context("invalid MCP endpoint")?;
    if parsed.scheme() != "https"
        || parsed.host_str().is_none()
        || !parsed.username().is_empty()
        || parsed.password().is_some()
        || parsed.fragment().is_some()
    {
        bail!("MCP endpoint must use HTTPS without credentials or fragments");
    }
    let (scheme, rest) = value.split_once("://").context("missing MCP authority")?;
    if !scheme.eq_ignore_ascii_case("https") {
        bail!("MCP endpoint must use HTTPS");
    }
    let boundary = rest.find(['/', '?']).unwrap_or(rest.len());
    let (authority, suffix) = rest.split_at(boundary);
    let path = suffix.split_once('?').map_or(suffix, |(path, _)| path);
    if path.contains(['[', ']']) {
        bail!("invalid MCP endpoint path");
    }
    if authority.is_empty() || !authority.is_ascii() || authority.contains(['@', '%']) {
        bail!("invalid MCP endpoint authority");
    }
    let (host, port) = if authority.starts_with('[') {
        let end = authority.find(']').context("invalid MCP IPv6 authority")? + 1;
        if !matches!(parsed.host(), Some(url::Host::Ipv6(_))) {
            bail!("invalid MCP IPv6 host");
        }
        let (host, remainder) = authority.split_at(end);
        let port = if remainder.is_empty() {
            ""
        } else {
            remainder.strip_prefix(':').context("invalid MCP port")?
        };
        (host, port)
    } else {
        let (host, port) = authority.split_once(':').unwrap_or((authority, ""));
        // Match URI's ASCII server-host syntax without adopting Url's numeric
        // host aliases (e.g. 127.1) or decoding percent-encoded DNS names.
        let labels: Vec<_> = host.strip_suffix('.').unwrap_or(host).split('.').collect();
        if labels.iter().any(|label| {
            label.is_empty()
                || !label
                    .bytes()
                    .all(|c| c.is_ascii_alphanumeric() || c == b'-')
                || !label.as_bytes()[0].is_ascii_alphanumeric()
                || !label.as_bytes()[label.len() - 1].is_ascii_alphanumeric()
        }) {
            bail!("invalid MCP hostname");
        }
        if labels.len() > 1
            && !labels.last().unwrap().as_bytes()[0].is_ascii_alphabetic()
            && (host.ends_with('.')
                || labels.len() != 4
                || labels.iter().any(|label| label.parse::<u8>().is_err()))
        {
            bail!("invalid MCP numeric hostname");
        }
        (host, port)
    };
    let port = if port.is_empty() {
        None
    } else {
        if !port.bytes().all(|c| c.is_ascii_digit()) {
            bail!("invalid MCP port");
        }
        Some(port.parse::<u16>().context("invalid MCP port")?)
    };
    let port = match port {
        None | Some(443) => String::new(),
        Some(port) => format!(":{port}"),
    };
    let suffix = if suffix.is_empty() || suffix.starts_with('?') {
        format!("/{suffix}")
    } else {
        suffix.to_owned()
    };
    Ok(format!(
        "https://{}{port}{suffix}",
        host.to_ascii_lowercase()
    ))
}
