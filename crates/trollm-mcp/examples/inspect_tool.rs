//! Read one remote contract for offline flow authoring. Credentials are read from a file.
use anyhow::{ensure, Context, Result};
use reqwest::Url;
use std::collections::BTreeMap;
use std::fs::OpenOptions;
use std::io::{Read, Write};
use std::os::unix::fs::OpenOptionsExt;
use std::sync::Arc;
use trollm_mcp::{protocol, RootCertificates, ServerConfig};

fn usage() -> Result<()> {
    writeln!(
        std::io::stdout().lock(),
        "inspect_tool --server ALIAS --tool NAME --endpoint HTTPS_URL [--protocol DATE] [--token-file FILE] [--ca-file FILE] [--include-catalog]
Example: inspect_tool --server docs --tool search --endpoint https://example.org/mcp

Read the tool catalog only. No tool calls. Without a token file discovery is anonymous.
Use the default TLS roots, optionally augmented by a PEM file.
Automatic discovery tries {} then {}. Supplying a date pins that exact revision.
Historical pins {} and {} are best effort.
Write one JSON discovery receipt to stdout (v1, or v2 with --include-catalog).
Exit 0 on success, 1 for input, connection, review or output errors.",
        protocol::CURRENT, protocol::PREVIOUS, protocol::HISTORICAL[0], protocol::HISTORICAL[1]
    )?;
    Ok(())
}

fn read_file(path: &str, limit: u64) -> Result<Vec<u8>> {
    let file = OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NONBLOCK)
        .open(path)?;
    ensure!(file.metadata()?.is_file(), "expected credential file");
    let mut bytes = Vec::new();
    file.take(limit + 1).read_to_end(&mut bytes)?;
    ensure!(bytes.len() as u64 <= limit, "input exceeds bound");
    Ok(bytes)
}

fn inspect() -> Result<()> {
    let mut args = std::env::args_os()
        .skip(1)
        .map(|arg| arg.into_string().ok());
    if args.len() == 1 {
        match args.next().flatten().as_deref() {
            Some("--help" | "-h") => return usage(),
            Some("--version" | "version") => {
                writeln!(
                    std::io::stdout().lock(),
                    "inspect_tool {}",
                    env!("CARGO_PKG_VERSION")
                )?;
                return Ok(());
            }
            _ => anyhow::bail!("missing required arguments"),
        }
    }
    let mut opts = BTreeMap::new();
    let mut include_catalog = false;
    while let Some(key) = args.next() {
        let key = key.context("invalid flag")?;
        if key == "--include-catalog" {
            ensure!(!include_catalog, "duplicate argument");
            include_catalog = true;
            continue;
        }
        ensure!(
            matches!(
                key.as_str(),
                "--server" | "--tool" | "--endpoint" | "--protocol" | "--token-file" | "--ca-file"
            ),
            "unknown argument"
        );
        let value = args
            .next()
            .flatten()
            .filter(|v| !v.is_empty() && !v.starts_with("--"))
            .context("expected an option value")?;
        ensure!(opts.insert(key, value).is_none(), "duplicate argument");
    }
    let alias = opts.get("--server").context("missing server alias")?;
    ensure!(
        !alias.is_empty()
            && alias.len() <= 64
            && alias
                .bytes()
                .all(|c| c.is_ascii_alphanumeric() || b"_-".contains(&c)),
        "invalid alias"
    );
    let tool = opts.get("--tool").context("missing tool")?;
    ensure!(
        tool.len() <= 128 && !tool.trim().is_empty() && !tool.chars().any(char::is_control),
        "invalid tool name"
    );
    let url = Url::parse(opts.get("--endpoint").context("missing endpoint")?)?;
    ensure!(
        url.scheme() == "https"
            && url.username().is_empty()
            && url.password().is_none()
            && url.query().is_none()
            && url.fragment().is_none(),
        "expected HTTPS endpoint"
    );
    let endpoint = opts.get("--endpoint").context("missing endpoint")?;
    trollm_mcp::canonical_mcp_endpoint(endpoint)?;
    ensure!(
        endpoint.len() <= 2048 && url.port() != Some(0),
        "invalid endpoint"
    );
    let mut server = ServerConfig::new(alias, endpoint);
    if let Some(version) = opts.get("--protocol") {
        server = server.with_protocol_version(version)?;
    }
    if let Some(ca) = opts.get("--ca-file") {
        server =
            server.with_root_certificates(RootCertificates::from_pem(&read_file(ca, 128 * 1024)?)?);
    }
    if let Some(path) = opts.get("--token-file") {
        let raw = String::from_utf8(read_file(path, 8192)?)?;
        let token = raw.trim_end_matches(['\r', '\n']).to_owned();
        ensure!(
            !token.is_empty() && token.bytes().all(|b| b.is_ascii_graphic()),
            "invalid credential"
        );
        server = server.with_grant_token_getter(Arc::new(move || Some(token.clone())));
    }
    let selected = if include_catalog {
        server.inspect_tool_contract_with_catalog(tool)?
    } else {
        server.inspect_tool_contract(tool)?
    };
    let mut out = std::io::stdout().lock();
    serde_json::to_writer_pretty(&mut out, &selected)?;
    writeln!(out)?;
    Ok(())
}

fn main() -> std::process::ExitCode {
    match inspect() {
        Ok(()) => std::process::ExitCode::SUCCESS,
        Err(_) => {
            let _ = writeln!(std::io::stderr().lock(), "Catalog inspection failed. Check the selected tool, HTTPS endpoint, credentials and protocol. See inspect_tool --help for an example.");
            std::process::ExitCode::FAILURE
        }
    }
}
