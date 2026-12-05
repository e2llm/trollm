//! Read one remote contract for offline flow authoring. Credentials are read from a file.
use anyhow::{ensure, Context, Result};
use reqwest::Url;
use std::collections::BTreeMap;
use std::fs::OpenOptions;
use std::io::{Read, Write};
use std::os::unix::fs::OpenOptionsExt;
use std::sync::Arc;
use trollm_mcp::{RootCertificates, ServerConfig};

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
    let mut args = std::env::args().skip(1);
    let mut opts = BTreeMap::new();
    let mut include_catalog = false;
    while let Some(key) = args.next() {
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
        ensure!(
            opts.insert(key, args.next().context("missing argument")?)
                .is_none(),
            "duplicate argument"
        );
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
    let url = Url::parse(opts.get("--endpoint").context("missing endpoint")?)?;
    ensure!(
        url.scheme() == "https"
            && url.username().is_empty()
            && url.password().is_none()
            && url.query().is_none()
            && url.fragment().is_none(),
        "expected HTTPS endpoint"
    );
    let mut server = ServerConfig::new(alias, opts.get("--endpoint").context("missing endpoint")?)
        .with_protocol_version(
            opts.get("--protocol")
                .map(String::as_str)
                .unwrap_or("2025-06-18"),
        )?;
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
            eprintln!("Catalog inspection failed. Check the selected tool, endpoint, credentials and protocol.");
            std::process::ExitCode::FAILURE
        }
    }
}
