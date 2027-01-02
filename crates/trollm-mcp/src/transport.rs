//! Hand-rolled MCP "streamable HTTP" transport (§9 leaves rmcp vs hand-rolled
//! to us): JSON-RPC 2.0 over POST with modern discovery or a legacy handshake, tools/list,
//! tools/call. Synchronous, on reqwest::blocking, so the public ToolGateway
//! trait stays sync.

use crate::protocol::{self, DiscoveryFailure};
use crate::trace;
use anyhow::{anyhow, bail, Context, Result};
use serde_json::{json, Value};
use std::collections::{HashMap, HashSet};
use std::io::Read;
use std::sync::Arc;
use std::time::{Duration, Instant};

// Only this bounded private projection may retain untrusted HTTP diagnostics.
// Display/Debug never include headers, response bytes, endpoint or credentials.
#[derive(Clone)]
pub(crate) struct HttpResponseCapture {
    status: u16,
    headers: Vec<(String, Vec<u8>)>,
    prefix: Vec<u8>,
    observed: usize,
    hash: sha2::Sha256,
}
impl HttpResponseCapture {
    pub(crate) fn new(status: u16, headers: &reqwest::header::HeaderMap) -> Self {
        use sha2::Digest;
        let mut selected = Vec::new();
        for name in [
            "server",
            "content-type",
            "date",
            "retry-after",
            "x-request-id",
        ] {
            for value in headers.get_all(name) {
                // A header outside this exact private subset is never retained.
                if value.as_bytes().len() <= 256 && selected.len() < 16 {
                    selected.push((name.to_string(), value.as_bytes().to_vec()));
                }
            }
        }
        Self {
            status,
            headers: selected,
            prefix: Vec::new(),
            observed: 0,
            hash: sha2::Sha256::new(),
        }
    }
    pub(crate) fn observe(&mut self, bytes: &[u8]) {
        use sha2::Digest;
        self.observed = self.observed.saturating_add(bytes.len());
        self.hash.update(bytes);
        let remaining = 65536usize.saturating_sub(self.prefix.len());
        self.prefix
            .extend_from_slice(&bytes[..bytes.len().min(remaining)]);
    }
    pub(crate) fn failure(&self, cause: &'static str, complete: bool) -> HttpResponseFailure {
        use sha2::Digest;
        HttpResponseFailure {
            status: self.status,
            cause,
            private: serde_json::json!({
                "schema": "trollm.mcp-http-response-diagnostic.v1-proposal",
                "httpMethod": "POST", "status": self.status, "cause": cause,
                "selectedHeaders": self.headers, "headerCoverage": "selected-five-name-bounded-subset",
                "bodyPrefixBytes": self.prefix,
                "bodyBytesObserved": self.observed, "bodyComplete": complete,
                "bodyPrefixSha256": format!("{:x}", sha2::Sha256::digest(&self.prefix)),
                "bodySha256": complete.then(|| format!("{:x}", self.hash.clone().finalize())),
                "bodyTruncated": !complete || self.prefix.len() != self.observed,
                "meaning": "private-transport-evidence-not-effect-settlement"
            }),
        }
    }
}
pub(crate) struct HttpResponseFailure {
    pub status: u16,
    pub cause: &'static str,
    pub private: Value,
}
impl std::fmt::Display for HttpResponseFailure {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(
            f,
            "MCP_HTTP_RESPONSE_REFUSED: HTTP {} ({})",
            self.status, self.cause
        )
    }
}
impl std::fmt::Debug for HttpResponseFailure {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        std::fmt::Display::fmt(self, f)
    }
}
impl std::error::Error for HttpResponseFailure {}

pub const MCP_SESSION_HEADER: &str = "mcp-session-id";

pub type TokenGetter = Arc<dyn Fn() -> Option<String> + Send + Sync>;

/// Operator-provisioned trust anchors, added alongside the built-in Mozilla roots.
/// Empty/default leaves the existing trust policy unchanged.
#[derive(Clone, Default)]
pub struct RootCertificates(
    Vec<reqwest::Certificate>,
    Vec<rustls::pki_types::CertificateDer<'static>>,
);

impl RootCertificates {
    #[cfg(any(target_os = "linux", target_os = "android"))]
    pub(crate) fn selected_tls_config(&self) -> Result<rustls::ClientConfig> {
        let mut store =
            rustls::RootCertStore::from_iter(webpki_roots::TLS_SERVER_ROOTS.iter().cloned());
        for certificate in &self.1 {
            store.add(certificate.clone())?;
        }
        let mut config = rustls::ClientConfig::builder_with_provider(Arc::new(
            rustls::crypto::ring::default_provider(),
        ))
        .with_safe_default_protocol_versions()?
        .with_root_certificates(store)
        .with_no_client_auth();
        config.alpn_protocols = vec![b"http/1.1".to_vec()];
        config.enable_early_data = false;
        Ok(config)
    }

    pub(crate) fn blocking_client(&self, timeout: Duration) -> Result<reqwest::blocking::Client> {
        let mut builder = reqwest::blocking::Client::builder()
            .redirect(reqwest::redirect::Policy::none())
            .timeout(timeout);
        for certificate in &self.0 {
            builder = builder.add_root_certificate(certificate.clone());
        }
        builder.build().context("building trusted HTTP client")
    }
    pub fn from_pem(pem: &[u8]) -> Result<Self> {
        let certificates = reqwest::Certificate::from_pem_bundle(pem)
            .context("invalid MCP root certificate PEM")?;
        if certificates.is_empty() {
            bail!("MCP root certificate PEM contains no certificates");
        }
        // PEM decoding alone does not validate DER in reqwest's rustls backend.
        // Building an unsent async client validates the anchors without sockets
        // or a blocking runtime. The runtime clients retain the built-in roots.
        let mut validator = reqwest::Client::builder();
        for certificate in &certificates {
            validator = validator.add_root_certificate(certificate.clone());
        }
        validator.build().context("invalid MCP root certificates")?;
        use rustls::pki_types::pem::PemObject;
        let der = rustls::pki_types::CertificateDer::pem_slice_iter(pem)
            .collect::<std::result::Result<Vec<_>, _>>()?;
        Ok(Self(certificates, der))
    }
}

/// One synchronous MCP client session against one server.
pub struct McpClient {
    url: String,
    http: reqwest::blocking::Client,
    roots: RootCertificates,
    token_getter: Option<TokenGetter>,
    require_token: bool,
    session_id: Option<String>,
    next_id: u64,
    initialized: bool,
    protocol_version: String,
    pinned: bool,
    // Rebuilt on each fresh paginated catalogue. Header data is never
    // persisted. Only the gateway can register reviewed descriptor pins.
    parameter_headers: HashMap<String, Vec<protocol::Parameter>>,
    reviewed_tools: HashSet<String>,
}

impl McpClient {
    pub fn new(url: impl Into<String>, token_getter: Option<TokenGetter>) -> Result<Self> {
        Self::with_root_certificates(url, token_getter, RootCertificates::default())
    }

    pub fn with_root_certificates(
        url: impl Into<String>,
        token_getter: Option<TokenGetter>,
        roots: RootCertificates,
    ) -> Result<Self> {
        Self::build(url.into(), token_getter, false, roots)
    }

    /// Explicit opt-in for loopback HTTP fixtures. Production uses `new`.
    pub fn for_local_test(
        url: impl Into<String>,
        token_getter: Option<TokenGetter>,
    ) -> Result<Self> {
        Self::for_local_test_with_root_certificates(url, token_getter, RootCertificates::default())
    }

    pub(crate) fn for_local_test_with_root_certificates(
        url: impl Into<String>,
        token_getter: Option<TokenGetter>,
        roots: RootCertificates,
    ) -> Result<Self> {
        Self::build(url.into(), token_getter, true, roots)
    }

    pub(crate) fn validate_url(url: &str, allow_loopback_http: bool) -> Result<()> {
        let parsed = reqwest::Url::parse(url).context("invalid MCP endpoint")?;
        let loopback = matches!(parsed.host_str(), Some("127.0.0.1" | "localhost" | "[::1]"));
        if parsed.scheme() != "https"
            && !(allow_loopback_http && parsed.scheme() == "http" && loopback)
        {
            bail!(
                "MCP endpoint must use HTTPS (HTTP permitted only for explicit loopback fixtures)"
            );
        }
        if parsed.host_str().is_none()
            || !parsed.username().is_empty()
            || parsed.password().is_some()
        {
            bail!("MCP endpoint must have a host and no embedded credentials");
        }
        Ok(())
    }

    fn build(
        url: String,
        token_getter: Option<TokenGetter>,
        allow_loopback_http: bool,
        roots: RootCertificates,
    ) -> Result<Self> {
        Self::validate_url(&url, allow_loopback_http)?;
        let mut builder = reqwest::blocking::Client::builder()
            .redirect(reqwest::redirect::Policy::none())
            .timeout(Duration::from_secs(30));
        for certificate in &roots.0 {
            builder = builder.add_root_certificate(certificate.clone());
        }
        let http = builder.build().context("building HTTP client")?;
        Ok(Self {
            url,
            http,
            roots,
            token_getter,
            require_token: false,
            session_id: None,
            next_id: 1,
            initialized: false,
            protocol_version: protocol::CURRENT.into(),
            pinned: false,
            parameter_headers: HashMap::new(),
            reviewed_tools: HashSet::new(),
        })
    }

    pub fn with_protocol_version(mut self, version: &str) -> Result<Self> {
        anyhow::ensure!(
            !self.initialized && protocol::accepts(version),
            "unsupported MCP protocol version"
        );
        self.protocol_version = version.into();
        self.pinned = true;
        Ok(self)
    }

    pub(crate) fn require_grant_credentials(mut self) -> Self {
        self.require_token = true;
        self
    }

    pub(crate) fn set_reviewed_tools(&mut self, names: impl Iterator<Item = String>) {
        self.reviewed_tools = names.collect();
    }

    // Invalid annotations exclude this tool only. Count the original
    // entry in the discovery budgets and duplicate checks before filtering.
    pub(crate) fn register_parameters(&mut self, name: &str, input: &Value) -> Option<Vec<String>> {
        if self.protocol_version != protocol::CURRENT {
            return Some(Vec::new());
        }
        self.parameter_headers.remove(name);
        let parameters = protocol::parameters(input).ok()?;
        let paths = parameters
            .iter()
            .map(protocol::Parameter::pointer)
            .collect();
        self.parameter_headers.insert(name.to_owned(), parameters);
        Some(paths)
    }

    pub fn negotiated_protocol(&self) -> Option<&str> {
        self.initialized.then_some(self.protocol_version.as_str())
    }

    /// Resolve the HTTP lifecycle once, before any call with effects.
    /// Never change a pinned version or retry a tools/call.
    pub fn ensure_session(&mut self, timeout: Option<Duration>) -> Result<()> {
        if self.initialized {
            return Ok(());
        }
        let _phase = trace::phase("transport", "Resolve MCP protocol");
        let started = Instant::now();
        let timeout = Some(timeout.unwrap_or(Duration::from_secs(30)));
        self.session_id = None;
        if !self.pinned {
            self.protocol_version = protocol::CURRENT.into();
        }
        let mut exact_previous = false;
        if self.protocol_version == protocol::CURRENT {
            match self.rpc_raw("server/discover", json!({}), timeout) {
                Ok(result) => {
                    if !protocol::versions_include(&result["supportedVersions"], protocol::CURRENT)
                    {
                        return Err(DiscoveryFailure::Protocol.into());
                    }
                    require_tools(&result)?;
                    self.initialized = true;
                    return Ok(());
                }
                Err(error) if !self.pinned => {
                    exact_previous = match error.downcast_ref::<DiscoveryFailure>() {
                        Some(DiscoveryFailure::Legacy) => false,
                        Some(DiscoveryFailure::SelectPrevious) => true,
                        _ => return Err(error),
                    };
                    self.protocol_version = protocol::PREVIOUS.into();
                }
                Err(error) => return Err(error),
            }
        }
        let result = self.rpc_raw(
            "initialize",
            json!({
                "protocolVersion": self.protocol_version,
                "capabilities": {},
                "clientInfo": protocol::client_info(),
            }),
            remaining_timeout(timeout, started)?,
        )?;
        let version = result["protocolVersion"]
            .as_str()
            .ok_or(DiscoveryFailure::Protocol)?;
        if !protocol::accepts(version)
            || version == protocol::CURRENT
            || ((self.pinned || exact_previous) && version != self.protocol_version)
        {
            return Err(DiscoveryFailure::Protocol.into());
        }
        require_tools(&result)?;
        self.protocol_version = version.into();
        self.notify(
            "notifications/initialized",
            json!({}),
            remaining_timeout(timeout, started)?,
        )?;
        self.initialized = true;
        Ok(())
    }

    pub fn list_tools(&mut self, timeout: Option<Duration>) -> Result<Value> {
        let mut page = self.list_tools_page(None, timeout)?;
        if let Some(tools) = page.get_mut("tools").and_then(Value::as_array_mut) {
            tools.retain(|tool| {
                tool["name"].as_str().is_some_and(|name| {
                    self.register_parameters(name, &tool["inputSchema"])
                        .is_some()
                })
            });
        }
        Ok(page)
    }

    pub(crate) fn list_tools_page(
        &mut self,
        cursor: Option<&str>,
        timeout: Option<Duration>,
    ) -> Result<Value> {
        let started = Instant::now();
        self.ensure_session(timeout)?;
        if cursor.is_none() {
            self.parameter_headers.clear();
        }
        self.rpc_raw(
            "tools/list",
            cursor.map_or_else(|| json!({}), |cursor| json!({ "cursor": cursor })),
            remaining_timeout(timeout, started)?,
        )
    }

    pub fn call_tool(
        &mut self,
        tool: &str,
        args: &Value,
        timeout: Option<Duration>,
    ) -> Result<Value> {
        self.call_tool_checked(tool, args, timeout, None)
    }

    /// Generic pre-method check. Prepared native effects use the separate
    /// connection-ready first-write path below.
    pub fn call_tool_checked(
        &mut self,
        tool: &str,
        args: &Value,
        timeout: Option<Duration>,
        before_send: Option<&dyn Fn() -> Result<()>>,
    ) -> Result<Value> {
        self.call_tool_using(tool, args, timeout, before_send, false, None)
    }

    #[cfg(test)]
    pub(crate) fn call_prepared_tool_checked(
        &mut self,
        tool: &str,
        args: &Value,
        timeout: Option<Duration>,
        before_write: &dyn Fn() -> Result<()>,
    ) -> Result<Value> {
        self.call_prepared_tool_acquired(tool, args, timeout, &|| Ok(()), before_write)
    }

    pub(crate) fn call_prepared_tool_acquired(
        &mut self,
        tool: &str,
        args: &Value,
        timeout: Option<Duration>,
        acquire: &dyn Fn() -> Result<()>,
        before_write: &dyn Fn() -> Result<()>,
    ) -> Result<Value> {
        self.call_tool_using(tool, args, timeout, Some(before_write), true, Some(acquire))
    }

    fn call_tool_using(
        &mut self,
        tool: &str,
        args: &Value,
        timeout: Option<Duration>,
        before_send: Option<&dyn Fn() -> Result<()>>,
        first_write: bool,
        acquire: Option<&dyn Fn() -> Result<()>>,
    ) -> Result<Value> {
        let started = Instant::now();
        self.ensure_session(timeout)?;
        let mut result = self.rpc_raw_using(
            "tools/call",
            json!({ "name": tool, "arguments": args }),
            remaining_timeout(timeout, started)?,
            before_send,
            first_write,
            acquire,
        )?;
        if result.get("isError").and_then(Value::as_bool) == Some(true) {
            let tool_context: String = tool
                .chars()
                .take(128)
                .flat_map(char::escape_default)
                .collect();
            // Measure the canonical payload once, even when MCP echoes the
            // structured result as text. Error status is carried by the type.
            if let Some(object) = result.as_object_mut() {
                object.remove("isError");
            }
            let payload = extract_tool_payload(&result);
            return Err(received_response_error(
                &payload,
                "tools/call",
                format!("MCP tool {tool_context} reported isError (remote diagnostic omitted)"),
            ));
        }
        Ok(result)
    }

    fn notify(&mut self, method: &str, params: Value, timeout: Option<Duration>) -> Result<()> {
        let _phase = trace::phase("transport", "Notify initialized");
        let started = Instant::now();
        let body = json!({ "jsonrpc": "2.0", "method": method, "params": params });
        let mut req = self
            .http
            .post(&self.url)
            .header("Accept", "application/json, text/event-stream")
            .header("Content-Type", "application/json")
            .json(&body);
        if let Some(session) = &self.session_id {
            req = req.header(MCP_SESSION_HEADER, session);
        }
        req = req.header("MCP-Protocol-Version", &self.protocol_version);
        req = self.with_auth(req)?;
        if let Some(timeout) =
            remaining_timeout(Some(timeout.unwrap_or(Duration::from_secs(30))), started)?
        {
            req = req.timeout(timeout);
        }
        let resp = req
            .send()
            .map_err(|error| post_send_error(error, "MCP notification POST failed"))?;
        if !resp.status().is_success() {
            let (status, headers, bytes) =
                read_http_response(resp, None).map_err(|error| with_rpc_method(error, method))?;
            let mut capture = HttpResponseCapture::new(status, &headers);
            capture.observe(&bytes);
            return Err(with_rpc_method(
                capture.failure("http-status", true).into(),
                method,
            ));
        }
        Ok(())
    }

    fn rpc_raw(&mut self, method: &str, params: Value, timeout: Option<Duration>) -> Result<Value> {
        self.rpc_raw_checked(method, params, timeout, None)
    }

    fn rpc_raw_checked(
        &mut self,
        method: &str,
        params: Value,
        timeout: Option<Duration>,
        before_send: Option<&dyn Fn() -> Result<()>>,
    ) -> Result<Value> {
        self.rpc_raw_using(method, params, timeout, before_send, false, None)
    }

    fn rpc_raw_using(
        &mut self,
        method: &str,
        params: Value,
        timeout: Option<Duration>,
        before_send: Option<&dyn Fn() -> Result<()>>,
        first_write: bool,
        acquire: Option<&dyn Fn() -> Result<()>>,
    ) -> Result<Value> {
        let started = Instant::now();
        let id = self.next_id;
        self.next_id += 1;
        let mut params = params;
        let modern = self.protocol_version == protocol::CURRENT;
        if modern {
            params["_meta"] = protocol::metadata();
        }
        let body = json!({ "jsonrpc": "2.0", "id": id, "method": method, "params": params });
        let mut req = self
            .http
            .post(&self.url)
            .header("Accept", "application/json, text/event-stream")
            .header("Content-Type", "application/json")
            .json(&body);
        if modern {
            req = req.header("Mcp-Method", method);
            if method == "tools/call" {
                let name = params["name"].as_str().context("missing MCP tool name")?;
                let parameters = self
                    .parameter_headers
                    .get(name)
                    .context("modern MCP tool must be discovered before dispatch")?;
                anyhow::ensure!(
                    parameters.is_empty() || self.reviewed_tools.contains(name),
                    "MCP argument headers require a reviewed descriptor pin"
                );
                req = req.headers(protocol::call_headers(
                    name,
                    &params["arguments"],
                    parameters,
                )?);
            }
        } else if let Some(session) = &self.session_id {
            req = req.header(MCP_SESSION_HEADER, session);
        }
        if method != "initialize" {
            req = req.header("MCP-Protocol-Version", &self.protocol_version);
        }
        req = self.with_auth(req)?;
        // Start before the final cancellation and timeout checks so observation
        // never inserts work between the selected-write gate and its send.
        let request = trace::phase(
            "transport",
            match method {
                "tools/list" => "List tools",
                "tools/call" => "Call tool",
                "initialize" => "Initialize",
                _ => "MCP request",
            },
        );
        if !first_write {
            if let Some(check) = before_send {
                check()?;
            }
        }
        if let Some(timeout) =
            remaining_timeout(Some(timeout.unwrap_or(Duration::from_secs(30))), started)?
        {
            req = req.timeout(timeout);
        }
        let (status, headers, bytes) = if first_write {
            #[cfg(any(target_os = "linux", target_os = "android"))]
            {
                let request = req.build().map_err(|error| {
                    post_send_error(error, "MCP selected request building failed")
                })?;
                let authorization = request
                    .headers()
                    .get(reqwest::header::AUTHORIZATION)
                    .cloned();
                let acquisition = || {
                    // A refresh or credential-store wait may occur here. Require
                    // the exact credential already bound to this request, then
                    // run native authority/clock/cancel checks after that wait.
                    let current =
                        self.with_auth(self.http.post(&self.url))?
                            .build()
                            .map_err(|error| {
                                post_send_error(
                                    error,
                                    "MCP selected credential request building failed",
                                )
                            })?;
                    anyhow::ensure!(
                        current.headers().get(reqwest::header::AUTHORIZATION)
                            == authorization.as_ref(),
                        "selected credential changed before first write"
                    );
                    if let Some(acquire) = acquire {
                        acquire()?;
                    }
                    Ok(())
                };
                let response = crate::checked_write::send_acquired(
                    request,
                    &self.roots,
                    remaining_timeout(Some(timeout.unwrap_or(Duration::from_secs(30))), started)?
                        .context("selected transport deadline unavailable")?,
                    &acquisition,
                    before_send.context("selected final write check unavailable")?,
                )
                .map_err(|error| with_rpc_method(error, method))?;
                (response.status, response.headers, response.bytes)
            }
            #[cfg(not(any(target_os = "linux", target_os = "android")))]
            {
                bail!("selected first-write transport unsupported on this platform");
            }
        } else {
            let resp = req
                .send()
                .map_err(|error| post_send_error(error, &format!("MCP {method} POST failed")))?;
            read_http_response(resp, Some(id)).map_err(|error| with_rpc_method(error, method))?
        };
        drop(request);
        let _phase = trace::phase("transport", "Process MCP response");
        if method == "server/discover" && status == 400 {
            return Err(protocol::discover_bad_request(&bytes, id));
        }
        if !(200..300).contains(&status) {
            let mut capture = HttpResponseCapture::new(status, &headers);
            capture.observe(&bytes);
            return Err(with_rpc_method(
                capture.failure("http-status", true).into(),
                method,
            ));
        }
        if method == "initialize" {
            if let Some(value) = headers.get(MCP_SESSION_HEADER) {
                let session = value.to_str().context("invalid MCP session header")?;
                anyhow::ensure!(
                    headers.get_all(MCP_SESSION_HEADER).iter().count() == 1
                        && !session.is_empty()
                        && session.bytes().all(|b| b.is_ascii_graphic()),
                    "invalid MCP session header"
                );
                self.session_id = Some(session.to_string());
            }
        }
        let streaming = event_stream(&headers);
        let body = String::from_utf8(bytes).context("MCP response is not UTF-8")?;
        let message = if streaming {
            parse_sse_response(&body, id)?
        } else {
            serde_json::from_str(&body).context("parsing MCP JSON response")?
        };
        anyhow::ensure!(
            message.get("jsonrpc").and_then(Value::as_str) == Some("2.0")
                && message.get("id").and_then(Value::as_u64) == Some(id)
                && !(message.get("result").is_some() && message.get("error").is_some()),
            "MCP response identity mismatch"
        );
        if let Some(error) = message.get("error") {
            if let Some(code) = error.get("code").and_then(Value::as_i64) {
                return Err(received_response_error(
                    error,
                    method,
                    format!("MCP {method} returned error code {code}"),
                ));
            }
            return Err(received_response_error(
                error,
                method,
                format!("MCP {method} returned error with invalid or missing code"),
            ));
        }
        let result = message
            .get("result")
            .filter(|v| v.is_object())
            .ok_or_else(|| anyhow!("MCP {method} response had no result object"))?;
        if result["resultType"] == "input_required" || result.get("inputRequests").is_some() {
            return Err(received_response_error(
                result,
                method,
                "MCP additional input requests are unsupported".into(),
            ));
        }
        anyhow::ensure!(
            result
                .get("resultType")
                .is_none_or(|kind| kind == "complete"),
            "unsupported MCP result type"
        );
        Ok(result.clone())
    }

    fn with_auth(
        &self,
        req: reqwest::blocking::RequestBuilder,
    ) -> Result<reqwest::blocking::RequestBuilder> {
        let _phase = trace::phase("transport", "Resolve credentials");
        if self.require_token {
            return Ok(req.bearer_auth(required_grant_token(self.token_getter.as_ref())?));
        }
        Ok(match &self.token_getter {
            Some(getter) => match getter() {
                Some(token) => req.bearer_auth(token),
                None => req,
            },
            None => req,
        })
    }
}

fn require_tools(result: &Value) -> Result<()> {
    let capabilities = result
        .get("capabilities")
        .and_then(Value::as_object)
        .context("invalid MCP capabilities")?;
    if !capabilities.get("tools").is_some_and(Value::is_object) {
        return Err(DiscoveryFailure::Capability.into());
    }
    Ok(())
}

pub(crate) fn required_grant_token(getter: Option<&TokenGetter>) -> Result<String> {
    getter
        .and_then(|getter| getter())
        .filter(|token| !token.trim().is_empty())
        .ok_or_else(|| DiscoveryFailure::Credentials.into())
}

/// Keep a safe category in the outer display: callers may discard source chains.
fn post_send_error(error: reqwest::Error, context: &str) -> anyhow::Error {
    let category = if error.is_timeout() {
        "timeout"
    } else if error.is_connect() {
        // A connection error alone does not distinguish DNS, TLS or socket failure.
        "connection failure"
    } else if error.is_builder() {
        "request-building failure"
    } else {
        "other transport failure"
    };
    anyhow::Error::new(error.without_url()).context(format!("{context} ({category})"))
}

fn remaining_timeout(timeout: Option<Duration>, started: Instant) -> Result<Option<Duration>> {
    match timeout {
        None => Ok(None),
        Some(timeout) => Ok(Some(
            timeout
                .checked_sub(started.elapsed())
                .filter(|t| !t.is_zero())
                .context("MCP call timeout exhausted")?,
        )),
    }
}

/// Extracts the JSON-RPC response with matching `id` from an SSE stream body.
fn parse_sse_response(body: &str, id: u64) -> Result<Value> {
    let mut data_lines: Vec<&str> = Vec::new();
    let mut events: Vec<String> = Vec::new();
    for line in body.lines() {
        if line.is_empty() {
            if !data_lines.is_empty() {
                events.push(data_lines.join("\n"));
                data_lines.clear();
            }
        } else if let Some(data) = line.strip_prefix("data:") {
            data_lines.push(data.strip_prefix(' ').unwrap_or(data));
        }
    }
    if !data_lines.is_empty() {
        events.push(data_lines.join("\n"));
    }
    for event in events {
        if let Ok(value) = serde_json::from_str::<Value>(&event) {
            if value.get("id").and_then(Value::as_u64) == Some(id) {
                return Ok(value);
            }
        }
    }
    bail!("no JSON-RPC response with id {id} found in SSE stream")
}

/// Unwraps a tools/call result into the payload the model should see: prefers
/// `structuredContent`, else parses the first text content item as JSON,
/// else returns the text as a string.
pub fn extract_tool_payload(result: &Value) -> Value {
    // Keep the status available even to callers using this helper directly.
    if result.get("isError").and_then(Value::as_bool) == Some(true) {
        return result.clone();
    }
    if let Some(structured) = result.get("structuredContent") {
        return structured.clone();
    }
    if let Some(content) = result.get("content").and_then(Value::as_array) {
        let texts: Vec<&str> = content
            .iter()
            .filter(|c| c.get("type").and_then(Value::as_str) == Some("text"))
            .filter_map(|c| c.get("text").and_then(Value::as_str))
            .collect();
        if let Some(first) = texts.first() {
            if let Ok(parsed) = serde_json::from_str::<Value>(first) {
                return parsed;
            }
        }
        if !texts.is_empty() {
            return Value::String(texts.join("\n"));
        }
    }
    result.clone()
}

/// Locates the items array inside a tool payload: the first array-of-objects
/// field of an object payload, or the payload itself if it is an array.
pub fn find_items_field(payload: &Value) -> Option<(String, Vec<Value>)> {
    match payload {
        Value::Array(items) => Some(("items".to_string(), items.clone())),
        Value::Object(map) => {
            for (key, value) in map {
                if let Value::Array(items) = value {
                    if items.iter().all(|i| i.is_object()) {
                        return Some((key.clone(), items.clone()));
                    }
                }
            }
            None
        }
        _ => None,
    }
}

fn event_stream(headers: &reqwest::header::HeaderMap) -> bool {
    headers
        .get(reqwest::header::CONTENT_TYPE)
        .and_then(|v| v.to_str().ok())
        .and_then(|value| value.split(';').next())
        .is_some_and(|mime| mime.trim().eq_ignore_ascii_case("text/event-stream"))
}

/// A server may keep the POST response open after the matching event. Scan
/// each complete event once, ignoring comments and unrelated notifications.
#[derive(Default)]
struct EventProgress {
    offset: usize,
    line: usize,
    start: usize,
}

impl EventProgress {
    fn final_event(&mut self, bytes: &[u8], id: u64) -> Option<usize> {
        while self.offset < bytes.len() {
            self.offset += 1;
            if bytes[self.offset - 1] != b'\n' {
                continue;
            }
            let line = &bytes[self.line..self.offset - 1];
            self.line = self.offset;
            if line.is_empty() || line == b"\r" {
                let event = &bytes[self.start..self.offset];
                self.start = self.offset;
                if std::str::from_utf8(event).is_ok_and(|s| parse_sse_response(s, id).is_ok()) {
                    return Some(self.offset);
                }
            }
        }
        None
    }
}

fn read_http_response(
    resp: reqwest::blocking::Response,
    id: Option<u64>,
) -> Result<(u16, reqwest::header::HeaderMap, Vec<u8>)> {
    let _phase = trace::phase("transport", "Read response body");
    let status = resp.status().as_u16();
    let headers = resp.headers().clone();
    const MAX_RESPONSE_BYTES: usize = 32 * 1024 * 1024;
    let mut capture = HttpResponseCapture::new(status, &headers);
    let mut bytes = Vec::new();
    let stream_id = id.filter(|_| resp.status().is_success() && event_stream(&headers));
    let mut events = EventProgress::default();
    let mut resp = resp;
    loop {
        let mut chunk = [0u8; 8192];
        let count = resp
            .read(&mut chunk)
            .map_err(|_| capture.failure("body-read", false))?;
        if count == 0 {
            break;
        }
        capture.observe(&chunk[..count]);
        if count > MAX_RESPONSE_BYTES.saturating_sub(bytes.len()) {
            return Err(capture.failure("response-limit", false).into());
        }
        bytes.extend_from_slice(&chunk[..count]);
        if let Some(end) = stream_id.and_then(|id| events.final_event(&bytes, id)) {
            bytes.truncate(end);
            break;
        }
    }
    Ok((status, headers, bytes))
}

fn with_rpc_method(error: anyhow::Error, method: &str) -> anyhow::Error {
    match error.downcast::<HttpResponseFailure>() {
        Ok(mut received) => {
            received.private["rpcMethod"] = Value::String(
                match method {
                    "server/discover"
                    | "initialize"
                    | "notifications/initialized"
                    | "tools/list"
                    | "tools/call" => method,
                    _ => "other",
                }
                .to_owned(),
            );
            received.into()
        }
        Err(error) => error,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::net::TcpListener;

    #[test]
    fn streamed_events_use_the_matching_response_without_waiting_for_eof() {
        let body = b": keep-alive\r\n\r\ndata: {\"id\":4}\n\ndata: {\"id\":7,\r\ndata: \"result\":{}}\r\n\r\n";
        let mut seen = EventProgress::default();
        for end in 1..body.len() {
            assert_eq!(seen.final_event(&body[..end], 7), None);
        }
        assert_eq!(seen.final_event(body, 7), Some(body.len()));
    }

    #[test]
    fn private_capture_bounds_headers_prefix_and_keeps_debug_closed() {
        let mut headers = reqwest::header::HeaderMap::new();
        headers.insert("server", "envoy".parse().unwrap());
        headers.insert("set-cookie", "private-cookie".parse().unwrap());
        headers.insert("authorization", "private-auth".parse().unwrap());
        headers.insert("mcp-session-id", "private-session".parse().unwrap());
        headers.insert("x-request-id", "x".repeat(257).parse().unwrap());
        let mut capture = HttpResponseCapture::new(421, &headers);
        capture.observe(&vec![255; 65537]);
        let error = capture.failure("http-status", true);
        assert_eq!(
            error.private["selectedHeaders"],
            json!([["server", [101, 110, 118, 111, 121]]])
        );
        assert_eq!(
            error.private["bodyPrefixBytes"].as_array().unwrap().len(),
            65536
        );
        assert_eq!(error.private["bodyBytesObserved"], 65537);
        assert_eq!(error.private["bodyComplete"], true);
        assert_eq!(error.private["bodyTruncated"], true);
        assert!(!format!("{error:?}").contains("255"));
        for secret in ["private-cookie", "private-auth", "private-session"] {
            assert!(!error.private.to_string().contains(secret));
        }
    }

    #[test]
    fn selected_tls_rpc_retains_non2xx_without_redirect_or_repeat_or_public_body() {
        use std::io::{BufRead, BufReader, Write};
        use std::sync::atomic::{AtomicUsize, Ordering};
        #[allow(dead_code)]
        mod tls {
            include!(concat!(
                env!("CARGO_MANIFEST_DIR"),
                "/tests/common/tls_fixture.rs"
            ));
        }
        for status in [421, 302] {
            let listener = TcpListener::bind("127.0.0.1:0").unwrap();
            let port = listener.local_addr().unwrap().port();
            let peer = std::thread::spawn(move || {
                let (socket, _) = listener.accept().unwrap();
                socket
                    .set_read_timeout(Some(Duration::from_secs(2)))
                    .unwrap();
                let config = rustls::ServerConfig::builder_with_provider(Arc::new(
                    rustls::crypto::ring::default_provider(),
                ))
                .with_safe_default_protocol_versions()
                .unwrap()
                .with_no_client_auth()
                .with_single_cert(
                    vec![rustls::pki_types::CertificateDer::from(
                        tls::LEAF_1_DER.to_vec(),
                    )],
                    rustls::pki_types::PrivateKeyDer::Pkcs8(
                        rustls::pki_types::PrivatePkcs8KeyDer::from(tls::LEAF_1_KEY_DER.to_vec()),
                    ),
                )
                .unwrap();
                let mut stream = rustls::StreamOwned::new(
                    rustls::ServerConnection::new(Arc::new(config)).unwrap(),
                    socket,
                );
                let mut input = BufReader::new(&mut stream);
                let mut length = 0;
                let mut head = String::new();
                loop {
                    let mut line = String::new();
                    input.read_line(&mut line).unwrap();
                    head.push_str(&line);
                    if line == "\r\n" {
                        break;
                    }
                    if let Some((name, value)) = line.split_once(':') {
                        if name.eq_ignore_ascii_case("content-length") {
                            length = value.trim().parse().unwrap();
                        }
                    }
                }
                let mut body = vec![0; length];
                input.read_exact(&mut body).unwrap();
                drop(input);
                assert!(head.starts_with("POST /mcp?selected=1 HTTP/1.1\r\n"));
                assert!(head
                    .to_ascii_lowercase()
                    .contains(&format!("host: localhost:{port}\r\n")));
                assert_eq!(stream.conn.server_name(), Some("localhost"));
                let request: Value = serde_json::from_slice(&body).unwrap();
                assert_eq!(request["method"], "tools/call");
                assert_eq!(request["params"]["arguments"], json!({"value":"original"}));
                write!(stream,"HTTP/1.1 {status} Refused\r\nContent-Length: 7\r\nContent-Type: text/plain\r\nLocation: https://foreign.invalid/private\r\nConnection: close\r\n\r\nprivate").unwrap();
                stream.flush().unwrap();
                stream.conn.send_close_notify();
                let _ = stream.flush();
                drop(stream);
                listener.set_nonblocking(true).unwrap();
                std::thread::sleep(Duration::from_millis(20));
                assert_eq!(
                    listener.accept().unwrap_err().kind(),
                    std::io::ErrorKind::WouldBlock
                );
            });
            let mut client = McpClient::with_root_certificates(
                format!("https://localhost:{port}/mcp?selected=1"),
                Some(Arc::new(|| Some("private-token".into()))),
                RootCertificates::from_pem(tls::ROOT_1_PEM).unwrap(),
            )
            .unwrap();
            // This isolates the actual prepared RPC boundary after session setup;
            // it does not substitute for genuine native authority or app/JNI tests.
            client.protocol_version = protocol::PREVIOUS.into();
            client.initialized = true;
            let checks = AtomicUsize::new(0);
            let error = client
                .call_prepared_tool_checked(
                    "act",
                    &json!({"value":"original"}),
                    Some(Duration::from_secs(2)),
                    &|| {
                        checks.fetch_add(1, Ordering::SeqCst);
                        Ok(())
                    },
                )
                .unwrap_err();
            assert!(checks.load(Ordering::SeqCst) > 0);
            let received = error.downcast_ref::<HttpResponseFailure>().unwrap();
            assert_eq!(received.status, status);
            assert_eq!(received.private["rpcMethod"], "tools/call");
            assert_eq!(
                received.private["bodyPrefixBytes"],
                json!(b"private".to_vec())
            );
            assert!(!format!("{error:?}").contains("private"));
            peer.join().unwrap();
        }
    }

    #[test]
    fn grant_callback_time_exhausts_rpc_and_notification_budget_before_network() {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        listener.set_nonblocking(true).unwrap();
        let url = format!("http://{}/mcp", listener.local_addr().unwrap());
        let getter: TokenGetter = Arc::new(|| {
            std::thread::sleep(Duration::from_millis(20));
            Some("fixture-access".into())
        });
        let mut client = McpClient::for_local_test(url, Some(getter))
            .unwrap()
            .require_grant_credentials();
        let timeout = Some(Duration::from_millis(5));
        for result in [
            client.rpc_raw("tools/list", json!({}), timeout).map(|_| ()),
            client.notify("notifications/initialized", json!({}), timeout),
        ] {
            assert!(result
                .unwrap_err()
                .to_string()
                .contains("timeout exhausted"));
        }
        assert_eq!(
            listener.accept().unwrap_err().kind(),
            std::io::ErrorKind::WouldBlock
        );
    }

    #[test]
    fn grant_notifications_and_requests_refuse_missing_or_blank_credentials() {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        listener.set_nonblocking(true).unwrap();
        let url = format!("http://{}/mcp", listener.local_addr().unwrap());
        for token in [None, Some(" \t\n".to_string())] {
            let getter: TokenGetter = Arc::new(move || token.clone());
            let mut client = McpClient::for_local_test(&url, Some(getter))
                .unwrap()
                .require_grant_credentials();
            for result in [
                client.rpc_raw("initialize", json!({}), None).map(|_| ()),
                client.notify("notifications/initialized", json!({}), None),
            ] {
                assert!(result
                    .unwrap_err()
                    .to_string()
                    .contains("reconnect this connection"));
            }
        }
        assert_eq!(
            listener.accept().unwrap_err().kind(),
            std::io::ErrorKind::WouldBlock
        );
    }

    #[test]
    fn send_error_chains_omit_endpoint_and_query_credentials() {
        // Keep the port reserved but do not serve requests, forcing a bounded
        // request timeout rather than racing another process for a closed port.
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let url = format!(
            "http://{}/private-endpoint?token=secret-query-token",
            listener.local_addr().unwrap()
        );
        let mut client = McpClient::for_local_test(&url, None).unwrap();
        let timeout = Some(Duration::from_millis(50));
        let rpc_error = client
            .rpc_raw("tools/list", json!({}), timeout)
            .unwrap_err();
        let notification_error = client
            .notify("notifications/initialized", json!({}), timeout)
            .unwrap_err();
        for (error, context) in [
            (rpc_error, "MCP tools/list POST failed"),
            (notification_error, "MCP notification POST failed"),
        ] {
            let display = error.to_string();
            assert_eq!(display, format!("{context} (timeout)"));
            let chain = format!("{error:#}");
            assert!(chain.contains(context));
            assert!(chain.contains("timed out"));
            assert!(!chain.contains(&url));
            assert!(!chain.contains("private-endpoint"));
            assert!(!chain.contains("secret-query-token"));
        }
    }

    #[test]
    fn builder_send_errors_keep_safe_category_without_session_or_endpoint() {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        listener.set_nonblocking(true).unwrap();
        let url = format!(
            "http://{}/private-endpoint?token=secret-query-token",
            listener.local_addr().unwrap()
        );
        let mut client = McpClient::for_local_test(&url, None).unwrap();
        // Invalid header syntax makes send fail before touching the socket.
        client.protocol_version = protocol::PREVIOUS.into();
        client.session_id = Some("secret-session\r\ninvalid".into());
        for (error, context) in [
            (
                client.rpc_raw("tools/call", json!({}), None).unwrap_err(),
                "MCP tools/call POST failed",
            ),
            (
                client
                    .notify("notifications/initialized", json!({}), None)
                    .unwrap_err(),
                "MCP notification POST failed",
            ),
        ] {
            assert_eq!(
                error.to_string(),
                format!("{context} (request-building failure)")
            );
            let chain = format!("{error:#}");
            for secret in [
                &url,
                "private-endpoint",
                "secret-query-token",
                "secret-session",
            ] {
                assert!(!chain.contains(secret));
            }
        }
        assert_eq!(
            listener.accept().unwrap_err().kind(),
            std::io::ErrorKind::WouldBlock
        );
    }
}

/// Preserve numeric response size while keeping remote diagnostics out of errors.
#[derive(Debug)]
pub(crate) struct ReceivedResponseError {
    pub compact_json_utf8_bytes: u64,
    pub origin: String,
    detail: String,
}
impl std::fmt::Display for ReceivedResponseError {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        formatter.write_str(&self.detail)
    }
}
impl std::error::Error for ReceivedResponseError {}
fn received_response_error(value: &Value, origin: &str, detail: String) -> anyhow::Error {
    match crate::json_size::compact_bytes(value) {
        Ok(bytes) => ReceivedResponseError {
            compact_json_utf8_bytes: bytes,
            origin: origin.to_string(),
            detail,
        }
        .into(),
        Err(error) => error.context(detail),
    }
}
