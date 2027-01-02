//! Independent HTTP transcripts. The loopback peers implement only the
//! methods needed for each test. No weights, real accounts or external MCP.
#[allow(dead_code, unused_imports)]
mod common;

use common::TempDir;
use serde_json::{json, Value};
use std::collections::BTreeMap;
use std::io::{BufRead, BufReader, Read, Write};
use std::net::{TcpListener, TcpStream};
use std::sync::{Arc, Mutex};
use std::thread::{self, JoinHandle};
use std::time::Duration;
use trollm_mcp::gateway::preflight::{ArgumentSources, Requirements};
use trollm_mcp::transport::{extract_tool_payload, McpClient};
use trollm_mcp::{McpGateway, PolicySet, ServerConfig, ToolCall, ToolGateway};

const CURRENT: &str = "2026-07-28";
const PREVIOUS: &str = "2025-11-25";

struct Request {
    body: Value,
    headers: BTreeMap<String, String>,
}

impl Request {
    fn read(stream: &mut TcpStream) -> Option<Self> {
        let mut reader = BufReader::new(stream);
        let mut headers = BTreeMap::new();
        loop {
            let mut line = String::new();
            if reader.read_line(&mut line).ok()? == 0 {
                return None;
            }
            if line == "\r\n" {
                break;
            }
            if let Some((key, value)) = line.split_once(':') {
                headers.insert(key.to_lowercase(), value.trim().to_owned());
            } else {
                assert_eq!(line, "POST /mcp HTTP/1.1\r\n");
            }
        }
        let mut bytes = vec![0; headers["content-length"].parse().unwrap()];
        reader.read_exact(&mut bytes).unwrap();
        Some(Self {
            body: serde_json::from_slice(&bytes).unwrap(),
            headers,
        })
    }

    fn method(&self) -> &str {
        self.body["method"].as_str().unwrap()
    }
}

enum Reply {
    Json(Value),
    Event(Value),
    Status(u16, Value),
    Lost,
}

struct Server {
    url: String,
    requests: Arc<Mutex<Vec<Request>>>,
    worker: Option<JoinHandle<()>>,
}

impl Server {
    fn new(respond: impl Fn(&Request) -> Reply + Send + 'static) -> Self {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let url = format!("http://{}/mcp", listener.local_addr().unwrap());
        let requests = Arc::new(Mutex::new(Vec::new()));
        let log = requests.clone();
        let worker = thread::spawn(move || {
            for stream in listener.incoming() {
                let mut stream = stream.unwrap();
                stream
                    .set_read_timeout(Some(Duration::from_secs(2)))
                    .unwrap();
                let Some(request) = Request::read(&mut stream) else {
                    return;
                };
                let id = request.body["id"].clone();
                let reply = respond(&request);
                log.lock().unwrap().push(request);
                let rpc =
                    |result: Value| json!({"jsonrpc":"2.0","id":id,"result":result}).to_string();
                let (status, kind, body) = match reply {
                    Reply::Lost => continue,
                    Reply::Json(result) => (200, "application/json", rpc(result)),
                    Reply::Event(result) => (200, "text/event-stream",
                        format!(": ping\n\ndata: {{\"jsonrpc\":\"2.0\",\"method\":\"notifications/progress\"}}\n\ndata: {}\n\n", rpc(result))),
                    Reply::Status(status, body) => (status, "application/json",
                        if body.is_null() { String::new() } else { body.to_string() }),
                };
                // Deliberately offer a session on every response. A modern
                // client must never send it, a legacy client must send it.
                let _ = write!(stream, "HTTP/1.1 {status} Fixture\r\nContent-Type: {kind}\r\nMcp-Session-Id: fixture-session\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}", body.len());
            }
        });
        Self {
            url,
            requests,
            worker: Some(worker),
        }
    }

    fn config(&self) -> ServerConfig {
        ServerConfig::for_local_test("docs", &self.url)
    }
    fn methods(&self) -> Vec<String> {
        self.requests
            .lock()
            .unwrap()
            .iter()
            .map(|r| r.method().to_owned())
            .collect()
    }
}

impl Drop for Server {
    fn drop(&mut self) {
        let _ = TcpStream::connect(
            self.url
                .trim_start_matches("http://")
                .trim_end_matches("/mcp"),
        );
        if let Some(worker) = self.worker.take() {
            let result = worker.join();
            if !thread::panicking() {
                result.unwrap()
            }
        }
    }
}

fn discovery() -> Reply {
    Reply::Json(
        json!({"resultType":"complete","supportedVersions":[CURRENT],"capabilities":{"tools":{}}}),
    )
}

fn requirements() -> Requirements {
    BTreeMap::from([(
        "find".into(),
        vec![ArgumentSources {
            bound: ["query".into()].into(),
            model_fields: Some(["region".into()].into()),
            ..Default::default()
        }],
    )])
}

fn tool() -> Value {
    json!({"name":"find","annotations":{"readOnlyHint":true,"destructiveHint":false},
    "inputSchema":{"type":"object","required":["region","query"],"properties":{
        "region":{"type":"string"},"query":{"type":"string"}
    }}})
}

#[test]
fn stateless_discovery_pages_are_fresh_scoped_and_never_dispatch() {
    let server = Server::new(|request| {
        if request.method() == "server/discover" {
            return discovery();
        }
        if request.body["params"].get("cursor").is_none() {
            return Reply::Json(
                json!({"tools":[{"name":"unrelated","inputSchema":{"type":"object"}}],"nextCursor":"last"}),
            );
        }
        let tools = if request.headers["authorization"] == "Bearer account-a" {
            vec![tool()]
        } else {
            Vec::new()
        };
        Reply::Event(json!({"resultType":"complete","tools":tools}))
    });
    let check = |account: &'static str| {
        server
            .config()
            .with_grant_token_getter(Arc::new(move || Some(account.to_owned())))
            .check_connected_tools(&PolicySet::default(), &requirements(), true)
    };
    let first = check("account-a");
    assert_eq!(first.status, "ready");
    assert_eq!(first.protocol.as_deref(), Some(CURRENT));
    assert!(first.checked_at > 0);
    assert!(first.tools[0].hints["readOnlyHint"]);
    let second = check("account-b");
    assert_eq!(second.status, "attention");
    assert_eq!(second.tools[0].visible, Some(false));
    let text = serde_json::to_string(&first).unwrap();
    for private in [
        "unrelated",
        "account-a",
        "fixture-session",
        &server.url,
        "inputSchema",
    ] {
        assert!(!text.contains(private));
    }
    assert_eq!(
        server.methods(),
        ["server/discover", "tools/list", "tools/list"].repeat(2)
    );
    for (i, request) in server.requests.lock().unwrap().iter().enumerate() {
        assert!(!request.headers.contains_key("mcp-session-id"));
        assert_eq!(request.headers["mcp-method"], request.method());
        assert_eq!(request.headers["mcp-protocol-version"], CURRENT);
        let meta = &request.body["params"]["_meta"];
        assert_eq!(meta["io.modelcontextprotocol/protocolVersion"], CURRENT);
        assert_eq!(
            meta["io.modelcontextprotocol/clientCapabilities"],
            json!({})
        );
        assert_eq!(
            meta["io.modelcontextprotocol/clientInfo"]["name"],
            "trollm-mcp"
        );
        assert_eq!(request.body["params"].get("cursor").is_some(), i % 3 == 2);
    }
}

fn legacy(request: &Request) -> Reply {
    match request.method() {
        "server/discover" => Reply::Status(400, Value::Null),
        "initialize" => Reply::Json(
            json!({"protocolVersion":PREVIOUS,"capabilities":{"tools":{}},"serverInfo":{"name":"fixture","version":"1"}}),
        ),
        "notifications/initialized" => Reply::Status(202, Value::Null),
        "tools/list" => Reply::Json(json!({"tools":[tool()]})),
        "tools/call" => Reply::Event(json!({"content":[{"type":"text","text":"legacy answer"}]})),
        _ => Reply::Lost,
    }
}

#[test]
fn legacy_probe_or_explicit_negotiation_precedes_one_call() {
    for supported_error in [false, true] {
        let server = Server::new(move |request| {
            if supported_error && request.method() == "server/discover" {
                return Reply::Status(
                    400,
                    json!({"jsonrpc":"2.0","id":request.body["id"],"error":{
                    "code":-32022,"message":"version","data":{"supported":[PREVIOUS],"requested":CURRENT}}}),
                );
            }
            legacy(request)
        });
        let mut client = McpClient::for_local_test(&server.url, None).unwrap();
        client.list_tools(None).unwrap();
        assert_eq!(client.negotiated_protocol(), Some(PREVIOUS));
        let result = client
            .call_tool("find", &json!({"region":"x","query":"q"}), None)
            .unwrap();
        assert_eq!(extract_tool_payload(&result), "legacy answer");
        assert_eq!(
            server.methods(),
            [
                "server/discover",
                "initialize",
                "notifications/initialized",
                "tools/list",
                "tools/call"
            ]
        );
        let transcript = server.requests.lock().unwrap();
        assert_eq!(transcript[1].body["params"]["protocolVersion"], PREVIOUS);
        assert_eq!(transcript[1].body["params"]["capabilities"], json!({}));
        assert!(!transcript[1].headers.contains_key("mcp-session-id"));
        for request in &transcript[2..] {
            assert_eq!(request.headers["mcp-session-id"], "fixture-session");
            assert_eq!(request.headers["mcp-protocol-version"], PREVIOUS);
            assert!(!request.headers.contains_key("mcp-method"));
            assert!(request.body["params"].get("_meta").is_none());
        }
    }
}

#[test]
fn no_fallback_on_authentication_modern_errors_malformed_version_or_disconnect() {
    let cases = [
        (401, Value::Null, "login"),
        (403, Value::Null, "login"),
        (500, Value::Null, "incomplete"),
        (400, json!({"error":{"code":-32020}}), "incomplete"),
        (400, json!({"error":{"code":-32021}}), "capability"),
        (
            400,
            json!({"error":{"code":-32022,"data":{"supported":[PREVIOUS]}}}),
            "protocol",
        ),
        (
            400,
            json!({"jsonrpc":"2.0","id":1,"error":{"code":-32022,"data":{"supported":["2099-09-09"],"requested":CURRENT}}}),
            "protocol",
        ),
        (
            200,
            json!({"jsonrpc":"2.0","id":1,"result":{"supportedVersions":[CURRENT,42],"capabilities":{"tools":{}}}}),
            "protocol",
        ),
        (
            200,
            json!({"jsonrpc":"2.0","id":2,"result":{"supportedVersions":[CURRENT],"capabilities":{"tools":{}}}}),
            "incomplete",
        ),
        (
            200,
            json!({"jsonrpc":"2.0","id":1,"result":{"supportedVersions":[CURRENT],"capabilities":{}}}),
            "capability",
        ),
    ];
    for (status, reply, expected) in cases {
        let server = Server::new(move |_| Reply::Status(status, reply.clone()));
        let result =
            server
                .config()
                .check_connected_tools(&PolicySet::default(), &requirements(), true);
        assert_eq!(result.issue, Some(expected));
        assert_eq!(result.tools[0].visible, None);
        assert_eq!(server.methods(), ["server/discover"]);
    }
    let peer = Server::new(|_| Reply::Lost);
    assert_eq!(
        peer.config()
            .check_connected_tools(&PolicySet::default(), &requirements(), true)
            .issue,
        Some("incomplete")
    );
    assert_eq!(peer.methods(), ["server/discover"]);
}

#[test]
fn pin_and_argument_drift_are_actionable_but_never_rewrite_authority() {
    let server = Server::new(|request| {
        if request.method() == "server/discover" {
            return discovery();
        }
        let mut changed = tool();
        changed["inputSchema"]["required"] = json!(["query", "region", "tenant"]);
        changed["inputSchema"]["properties"]["region"]["x-mcp-header"] = json!("Region");
        Reply::Json(json!({"tools":[changed]}))
    });
    let pin = "0".repeat(64);
    let policies = PolicySet::from_yaml_str(&format!("docs.find: {{class: read, descriptorSha256: '{pin}', descriptorProtocolVersion: {CURRENT}}}")).unwrap();
    let check = server
        .config()
        .check_connected_tools(&policies, &requirements(), true);
    assert_eq!(check.status, "attention");
    assert!(check.tools[0].changed);
    assert_eq!(check.tools[0].headers, ["/region"]);
    assert_eq!(
        check.tools[0]
            .arguments
            .iter()
            .map(String::as_str)
            .collect::<Vec<_>>(),
        ["tenant"]
    );
    assert_eq!(
        policies
            .get("docs", "find")
            .unwrap()
            .descriptor_sha256
            .as_deref(),
        Some(pin.as_str())
    );
    let check = server
        .config()
        .check_connected_tools(&PolicySet::default(), &requirements(), true);
    assert!(check.tools[0].review);
    assert_eq!(
        server.methods(),
        ["server/discover", "tools/list"].repeat(2)
    );
}

#[test]
fn check_and_runtime_agree_when_a_later_page_has_an_unrelated_bad_tool() {
    let pin = "0".repeat(64);
    for (input, pinned, ready) in [
        (json!({"type":"bogus"}), false, false),
        (json!({"type":"object"}), true, false),
        // Excluded tools never reach the runtime schema compiler.
        (
            json!({"type":"bogus","properties":{"key":{"type":"string","x-mcp-header":"Region"}}}),
            false,
            true,
        ),
        (
            json!({"type":"bogus","properties":{"key":{"type":"string","x-mcp-header":"bad name"}}}),
            false,
            true,
        ),
    ] {
        let server = Server::new(move |request| match request.method() {
            "server/discover" => discovery(),
            "tools/list" if request.body["params"].get("cursor").is_none() => {
                Reply::Json(json!({"tools":[tool()],"nextCursor":"more"}))
            }
            "tools/list" => Reply::Json(json!({"tools":[{
                "name":"private_tool","inputSchema":input,"description":"private description"
            }]})),
            _ => panic!("unexpected business call"),
        });
        let policies = if pinned {
            PolicySet::from_yaml_str(&format!(
                "docs.private_tool: {{class: read, descriptorSha256: '{pin}', descriptorProtocolVersion: {CURRENT}}}"
            )).unwrap()
        } else {
            PolicySet::default()
        };
        let report = server
            .config()
            .check_connected_tools(&policies, &requirements(), true);
        assert_eq!(report.tools.len(), 1);
        assert_eq!(report.tools[0].name, "find");
        if ready {
            assert_eq!(report.status, "ready");
            assert_eq!(report.tools[0].visible, Some(true));
        } else {
            assert_eq!(report.status, "unavailable");
            assert_eq!(report.issue, Some("incomplete"));
            assert_eq!(report.tools[0].visible, None);
            assert!(report.tools[0].hints.is_empty());
        }
        let text = serde_json::to_string(&report).unwrap();
        for private in [
            "private_tool",
            "private description",
            "bogus",
            "inputSchema",
        ] {
            assert!(!text.contains(private));
        }

        let dir = TempDir::new("catalog-agreement");
        let gateway = McpGateway::new(
            vec![server.config()],
            policies,
            dir.path().join("cache"),
            dir.path().join("evidence"),
            None,
        )
        .unwrap();
        assert_eq!(gateway.list_tools().is_ok(), ready);
        let call = ToolCall {
            server: "docs".into(),
            tool: "find".into(),
            args: json!({"query":"x","region":"eu"}),
        };
        assert_eq!(gateway.validate_call(&call).is_ok(), ready);
        assert_eq!(
            server.methods(),
            ["server/discover", "tools/list", "tools/list"].repeat(2)
        );
    }
}

#[test]
fn incomplete_page_never_claims_absence_or_publishes_partial_visibility() {
    let server = Server::new(|request| match request.method() {
        "server/discover" => discovery(),
        _ if request.body["params"].get("cursor").is_some() => {
            Reply::Status(401, json!({"message":"private"}))
        }
        _ => Reply::Json(json!({"tools":[tool()],"nextCursor":"page-2"})),
    });
    let check = server
        .config()
        .check_connected_tools(&PolicySet::default(), &requirements(), true);
    assert_eq!(check.issue, Some("login"));
    assert_eq!(check.tools[0].visible, None);
    assert!(check.tools[0].hints.is_empty());
    assert_eq!(
        server.methods(),
        ["server/discover", "tools/list", "tools/list"]
    );
}

#[test]
fn denied_unused_and_conflicting_selections_are_offline() {
    let server = Server::new(legacy);
    let config = || {
        server
            .config()
            .with_grant_token_getter(Arc::new(|| panic!("no credential lookup")))
    };
    assert_eq!(
        config()
            .check_connected_tools(&PolicySet::default(), &requirements(), false)
            .issue,
        Some("disabled")
    );
    assert_eq!(
        config()
            .check_connected_tools(&PolicySet::default(), &Requirements::new(), true)
            .issue,
        Some("unused")
    );
    let pin = "1".repeat(64);
    let policies = PolicySet::from_yaml_str(&format!("docs.find: {{descriptorSha256: '{pin}', descriptorProtocolVersion: {CURRENT}}}\ndocs.other: {{descriptorSha256: '{pin}', descriptorProtocolVersion: {PREVIOUS}}}")).unwrap();
    assert_eq!(
        config()
            .check_connected_tools(&policies, &requirements(), true)
            .issue,
        Some("protocol")
    );
    assert_eq!(server.methods().len(), 0);
    let mismatch = server
        .config()
        .with_protocol_version(CURRENT)
        .unwrap()
        .check_connected_tools(&PolicySet::default(), &requirements(), true);
    assert_eq!(mismatch.issue, Some("protocol"));
    assert_eq!(server.methods(), ["server/discover"]);
}

#[test]
fn extra_input_and_lost_acknowledgement_never_resend_a_write() {
    for lost in [false, true] {
        let server = Server::new(move |request| match request.method() {
            "server/discover" => discovery(),
            "tools/list" => Reply::Json(json!({"tools":[tool()]})),
            _ if lost => Reply::Lost,
            _ => Reply::Json(
                json!({"resultType":"input_required","inputRequests":{"x":{"method":"elicitation/create","params":{"message":"private"}}}}),
            ),
        });
        let dir = TempDir::new("modern-write");
        let mut gateway = McpGateway::new(
            vec![server.config()],
            PolicySet::from_yaml_str("docs.find: {class: mutation, passthrough: true}").unwrap(),
            dir.path().join("cache"),
            dir.path().join("evidence"),
            None,
        )
        .unwrap();
        let error = gateway
            .call(&ToolCall {
                server: "docs".into(),
                tool: "find".into(),
                args: json!({"query":"x","region":"eu"}),
            })
            .unwrap_err();
        if !lost {
            assert!(format!("{error:#}").contains("additional input"))
        }
        assert!(!format!("{error:#}").contains("private"));
        assert_eq!(
            server.methods(),
            ["server/discover", "tools/list", "tools/call"]
        );
    }
}

#[test]
fn pinned_headers_are_extracted_only_from_declared_paths_and_encoded_safely() {
    let server = Server::new(|request| match request.method() {
        "server/discover" => discovery(),
        "tools/list" => Reply::Json(json!({"tools":[
            {"name":"bad","inputSchema":{"type":"object","properties":{"bad":{"type":"number","x-mcp-header":"bad"}}}},
            {"name":"find","inputSchema":{"type":"object","properties":{
                "nested":{"type":"object","properties":{"code":{"type":"string","x-mcp-header":"Region"}}},
                "limit":{"type":"integer","x-mcp-header":"Limit"},
                "flag":{"type":"boolean","x-mcp-header":"Flag"},
                "absent":{"type":"string","x-mcp-header":"Absent"}
            }}}
        ]})),
        _ => Reply::Json(json!({"resultType":"complete","structuredContent":[42],"content":[]})),
    });
    let receipt = server
        .config()
        .inspect_tool_contract_with_catalog("find")
        .unwrap();
    assert_eq!(receipt["visibleTools"], 1);
    assert_eq!(receipt["protocolVersion"], CURRENT);
    let pin = &receipt["descriptorSha256"];
    let policy = PolicySet::from_yaml_str(&format!(
        "docs.find: {{class: read, descriptorSha256: {pin}, descriptorProtocolVersion: {CURRENT}}}"
    ))
    .unwrap();
    let dir = TempDir::new("modern-header");
    let call = ToolCall {
        server: "docs".into(),
        tool: "find".into(),
        args: json!({
            "nested":{"code":" hello\n"},"code":"private","limit":42,"flag":true
        }),
    };
    for (policies, reviewed) in [(PolicySet::default(), false), (policy, true)] {
        let mut gateway = McpGateway::new(
            vec![server.config()],
            policies,
            dir.path().join("cache"),
            dir.path().join("evidence"),
            None,
        )
        .unwrap();
        let result = gateway.call(&call);
        if reviewed {
            assert_eq!(result.unwrap().content_for_model, json!([42]))
        } else {
            assert!(result.is_err())
        }
    }
    assert_eq!(
        server
            .methods()
            .iter()
            .filter(|method| *method == "tools/call")
            .count(),
        1
    );
    let log = server.requests.lock().unwrap();
    let headers = &log.last().unwrap().headers;
    assert_eq!(headers["mcp-method"], "tools/call");
    assert_eq!(headers["mcp-name"], "find");
    assert_eq!(headers["mcp-param-region"], "=?base64?IGhlbGxvCg==?=");
    assert_eq!(headers["mcp-param-limit"], "42");
    assert_eq!(headers["mcp-param-flag"], "true");
    assert!(!headers.contains_key("mcp-param-absent"));
    assert!(!headers.values().any(|v| v.contains("private")));
}

#[test]
fn cancellation_and_request_deadline_stop_before_any_mutation_or_downgrade() {
    let server = Server::new(|request| match request.method() {
        "server/discover" => discovery(),
        _ => Reply::Json(json!({"tools":[tool()]})),
    });
    let mut client = McpClient::for_local_test(&server.url, None).unwrap();
    client.list_tools(None).unwrap();
    assert!(client
        .call_tool_checked(
            "find",
            &json!({}),
            None,
            Some(&|| anyhow::bail!("cancelled"))
        )
        .is_err());
    assert_eq!(server.methods(), ["server/discover", "tools/list"]);
    let stalled = Server::new(|_| {
        thread::sleep(Duration::from_millis(200));
        discovery()
    });
    let mut timed = McpClient::for_local_test(&stalled.url, None).unwrap();
    assert!(timed.list_tools(Some(Duration::from_millis(30))).is_err());
    assert_eq!(timed.negotiated_protocol(), None);
}

#[test]
fn revoked_grant_between_pages_is_unknown_and_does_not_send_anonymous_requests() {
    use std::sync::atomic::{AtomicBool, Ordering};
    let signed_in = Arc::new(AtomicBool::new(true));
    let logout = signed_in.clone();
    let server = Server::new(move |request| {
        if request.method() == "server/discover" {
            return discovery();
        }
        logout.store(false, Ordering::SeqCst);
        Reply::Json(json!({"tools":[tool()],"nextCursor":"more"}))
    });
    let config = server.config().with_grant_token_getter(Arc::new(move || {
        signed_in.load(Ordering::SeqCst).then(|| "fixture".into())
    }));
    let check = config.check_connected_tools(&PolicySet::default(), &requirements(), true);
    assert_eq!(check.issue, Some("login"));
    assert_eq!(check.tools[0].visible, None);
    assert_eq!(server.methods(), ["server/discover", "tools/list"]);
    let reset = server.config().with_token_getter(Arc::new(|| None));
    assert_eq!(
        reset
            .check_connected_tools(&PolicySet::default(), &requirements(), true)
            .issue,
        Some("login")
    );
    assert_eq!(server.methods(), ["server/discover", "tools/list"]);
}

#[test]
fn an_invalid_header_definition_is_visible_but_unusable_and_counted_for_duplicates() {
    for duplicate in [false, true] {
        let server = Server::new(move |request| {
            if request.method() == "server/discover" {
                return discovery();
            }
            let mut bad = tool();
            bad["inputSchema"]["properties"]["region"]["x-mcp-header"] = json!("not valid");
            let mut tools = vec![bad];
            if duplicate {
                tools.push(tool());
            }
            Reply::Json(json!({"tools":tools}))
        });
        let report =
            server
                .config()
                .check_connected_tools(&PolicySet::default(), &requirements(), true);
        if duplicate {
            assert_eq!(report.issue, Some("incomplete"));
            assert_eq!(report.tools[0].visible, None);
        } else {
            assert_eq!(report.status, "attention");
            assert_eq!(report.tools[0].visible, Some(true));
            assert!(report.tools[0].invalid);
        }
        assert_eq!(server.methods(), ["server/discover", "tools/list"]);
    }
}

#[test]
fn check_accounts_for_all_tasks_setup_constraints_and_fixed_types() {
    let server = Server::new(|request| match request.method() {
        "server/discover" => discovery(),
        _ => Reply::Json(json!({"tools":[tool()]})),
    });
    let mut tasks = requirements();
    tasks.get_mut("find").unwrap().push(ArgumentSources {
        bound: ["region".into()].into(),
        fixed: [("region".into(), json!(42))].into(),
        forbidden: ["query".into()].into(),
        // This task otherwise permits any model-supplied field.
        ..Default::default()
    });
    let report = server
        .config()
        .check_connected_tools(&PolicySet::default(), &tasks, true);
    assert_eq!(report.status, "attention");
    assert_eq!(
        report.tools[0].arguments,
        std::collections::BTreeSet::from(["query".to_owned(), "region".to_owned()])
    );
    assert_eq!(server.methods(), ["server/discover", "tools/list"]);
}
