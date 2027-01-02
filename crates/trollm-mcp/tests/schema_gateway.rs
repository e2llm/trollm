//! Schema enforcement at the real MCP gateway boundary, using local wire fixtures.
mod common;

use common::{MockMcpServer, TempDir};
use serde_json::{json, Value};
use std::sync::{Arc, Mutex};
use trollm_mcp::{EventSink, McpGateway, PolicySet, ServerConfig, ToolCall, ToolGateway};

fn call(server: &str, tool: &str, args: Value) -> ToolCall {
    ToolCall {
        server: server.into(),
        tool: tool.into(),
        args,
    }
}

fn schema_server(tool: &str, schema: Value) -> MockMcpServer {
    MockMcpServer::start_with_tools_response(json!({"result": {"tools": [
        {"name": tool, "inputSchema": schema}
    ]}}))
}

fn integer_id_schema() -> Value {
    json!({"type":"object", "properties":{"id":{"type":"integer"}},
        "required":["id"], "additionalProperties":false})
}

#[test]
fn cold_final_validation_is_network_free_and_explicit_discovery_is_separate() {
    let server = schema_server("close_issue", integer_id_schema());
    let dirs = TempDir::new("local-final-validation");
    let gw = gateway(&server, &dirs, "{}", None);
    let call = call("tracker", "close_issue", json!({"id":1}));
    assert!(gw.validate_call(&call).is_err());
    assert!(server.counts.lock().unwrap().is_empty());
    gw.list_tools().unwrap();
    let before = server.counts.lock().unwrap().clone();
    gw.validate_call(&call).unwrap();
    assert_eq!(*server.counts.lock().unwrap(), before);
}

fn gateway(
    server: &MockMcpServer,
    dirs: &TempDir,
    policies: &str,
    sink: Option<EventSink>,
) -> McpGateway {
    McpGateway::new(
        vec![ServerConfig::for_local_test("tracker", &server.url)],
        PolicySet::from_yaml_str(policies).unwrap(),
        dirs.path().join("cache"),
        dirs.path().join("artifacts"),
        sink,
    )
    .unwrap()
}

#[test]
fn local_guidance_and_dispatch_ignore_an_irrelevant_failing_server() {
    let server = MockMcpServer::start_with_tools_response(json!({
        "error": {"code": -32603, "message": "fixture discovery failure"}
    }));
    let dirs = TempDir::new("local-guidance-no-discovery");
    let mut gw = gateway(&server, &dirs, "{}", None);
    let tools = gw.available_tools(&[
        "local.calculate".into(),
        "tracker.get_issue".into(),
        "local.calculate_extra".into(),
    ]);
    assert_eq!(tools.len(), 1);
    assert_eq!(tools[0].server, "local");
    assert_eq!(tools[0].name, "calculate");
    assert_eq!(tools[0].input_schema["type"], "object");
    assert!(gw.available_tools(&[]).is_empty());
    let result = gw
        .call(&call(
            "local",
            "calculate",
            json!({"operation":"add", "left":"0.1", "right":"0.2"}),
        ))
        .unwrap();
    assert_eq!(result.content_for_model["result"], "0.3");
    assert!(server.counts.lock().unwrap().is_empty());
}

#[test]
fn remote_guidance_uses_only_catalogs_discovered_by_dispatch() {
    let schema = integer_id_schema();
    let server = schema_server("get_issue", schema.clone());
    let dirs = TempDir::new("cached-guidance");
    let mut gw = gateway(&server, &dirs, "{}", None);
    let grants = vec!["tracker.get_issue".into(), "tracker.get_issue_extra".into()];
    assert!(gw.available_tools(&grants).is_empty());
    assert!(server.counts.lock().unwrap().is_empty());

    gw.call(&call("tracker", "get_issue", json!({"id":1})))
        .unwrap();
    assert_eq!(server.count("list"), 1);
    assert_eq!(server.count("call:get_issue"), 1);
    let before = server.counts.lock().unwrap().clone();
    let tools = gw.available_tools(&grants);
    assert_eq!(tools.len(), 1);
    assert_eq!(tools[0].server, "tracker");
    assert_eq!(tools[0].name, "get_issue");
    assert_eq!(tools[0].input_schema, schema);
    assert!(gw
        .available_tools(&["tracker.get_issue_extra".into()])
        .is_empty());
    assert_eq!(*server.counts.lock().unwrap(), before);

    // Guidance does not replace final wire-schema enforcement.
    assert!(gw
        .call(&call("tracker", "get_issue", json!({"id":"1"})))
        .is_err());
    assert_eq!(server.count("call:get_issue"), 1);
}

#[test]
fn invalid_mutation_is_rejected_before_dispatch_or_intent_and_valid_mutation_calls_once() {
    let server = schema_server("close_issue", integer_id_schema());
    let dirs = TempDir::new("schema-mutation");
    let events = Arc::new(Mutex::new(Vec::new()));
    let captured = events.clone();
    let sink: EventSink = Box::new(move |event| {
        captured.lock().unwrap().push(event.kind().to_owned());
        Ok(())
    });
    let mut gw = gateway(
        &server,
        &dirs,
        "tracker.close_issue: {class: mutation, passthrough: true}",
        Some(sink),
    );
    let invalid = call("tracker", "close_issue", json!({"id":"3"}));
    assert!(gw.validate_call(&invalid).is_err());
    assert!(
        gw.call(&invalid).is_err(),
        "direct call must enforce validation too"
    );
    assert_eq!(server.count("call:close_issue"), 0);
    assert!(
        events.lock().unwrap().is_empty(),
        "invalid mutations emit no intent"
    );
    let valid = call("tracker", "close_issue", json!({"id":3}));
    gw.validate_call(&valid).unwrap();
    gw.call(&valid).unwrap();
    assert_eq!(server.count("call:close_issue"), 1);
    assert_eq!(
        *events.lock().unwrap(),
        vec![
            "mutation_passthrough",
            "response_size",
            "live_call",
            "response_size"
        ]
    );
    assert_eq!(server.count("list"), 1);
}

#[test]
fn direct_call_without_preflight_cannot_bypass_schema() {
    let server = schema_server("close_issue", integer_id_schema());
    let dirs = TempDir::new("schema-direct");
    let mut gw = gateway(
        &server,
        &dirs,
        "tracker.close_issue: {class: mutation}",
        None,
    );
    assert!(gw.call(&call("tracker", "close_issue", json!({}))).is_err());
    assert_eq!(server.count("call:close_issue"), 0);
    assert_eq!(server.count("list"), 1);
}

#[test]
fn repeated_validation_listing_and_calls_reuse_one_catalog() {
    let server = schema_server("close_issue", integer_id_schema());
    let dirs = TempDir::new("schema-frozen");
    let mut gw = gateway(
        &server,
        &dirs,
        "tracker.close_issue: {class: mutation}",
        None,
    );
    let c = call("tracker", "close_issue", json!({"id":1}));
    gw.list_tools().unwrap();
    for _ in 0..3 {
        gw.validate_call(&c).unwrap();
        gw.list_tools().unwrap();
        gw.call(&c).unwrap();
    }
    assert_eq!(server.count("list"), 1);
    assert_eq!(server.count("call:close_issue"), 3);
}

#[test]
fn malformed_catalogs_fail_listing_validation_and_direct_calls_closed() {
    let tool = json!({"name":"close_issue", "inputSchema":integer_id_schema()});
    let cases = [
        (
            "missing-schema",
            json!({"result":{"tools":[{"name":"close_issue"}]}}),
        ),
        (
            "malformed-schema",
            json!({"result":{"tools":[{"name":"close_issue", "inputSchema":{"type":"not-a-type"}}]}}),
        ),
        (
            "duplicate-tool",
            json!({"result":{"tools":[tool.clone(),tool]}}),
        ),
        (
            "discovery-error",
            json!({"error":{"code":-32603,"message":"fixture discovery failure"}}),
        ),
        ("missing-tools", json!({"result":{}})),
    ];
    for (tag, response) in cases {
        let server = MockMcpServer::start_with_tools_response(response);
        let dirs = TempDir::new(tag);
        let mut gw = gateway(
            &server,
            &dirs,
            "tracker.close_issue: {class: mutation}",
            None,
        );
        let c = call("tracker", "close_issue", json!({"id":1}));
        assert!(gw.list_tools().is_err(), "{tag}");
        assert!(gw.validate_call(&c).is_err(), "{tag}");
        assert!(gw.call(&c).is_err(), "{tag}");
        assert_eq!(server.count("call:close_issue"), 0, "{tag}");
    }
}

#[test]
fn unknown_tools_never_dispatch_even_with_a_policy() {
    let server = MockMcpServer::start();
    let dirs = TempDir::new("schema-unknown");
    let mut gw = gateway(&server, &dirs, "tracker.unknown: {class: mutation}", None);
    let c = call("tracker", "unknown", json!({}));
    assert!(gw.validate_call(&c).is_err());
    assert!(gw.call(&c).is_err());
    assert_eq!(server.count("call:unknown"), 0);
}

#[test]
fn equal_tool_names_on_distinct_servers_do_not_share_schemas() {
    let first = schema_server("close_issue", integer_id_schema());
    let second = schema_server(
        "close_issue",
        json!({"type":"object", "properties":{"id":{"type":"string"}}, "required":["id"], "additionalProperties":false}),
    );
    let dirs = TempDir::new("schema-servers");
    let mut gw = McpGateway::new(
        vec![
            ServerConfig::for_local_test("first", &first.url),
            ServerConfig::for_local_test("second", &second.url),
        ],
        PolicySet::from_yaml_str(
            "first.close_issue: {class: mutation}\nsecond.close_issue: {class: mutation}",
        )
        .unwrap(),
        dirs.path().join("cache"),
        dirs.path().join("artifacts"),
        None,
    )
    .unwrap();
    let number = call("first", "close_issue", json!({"id":1}));
    let text = call("second", "close_issue", json!({"id":"one"}));
    gw.list_tools().unwrap();
    gw.validate_call(&number).unwrap();
    gw.validate_call(&text).unwrap();
    assert!(gw
        .call(&call("first", "close_issue", text.args.clone()))
        .is_err());
    assert!(gw
        .call(&call("second", "close_issue", number.args.clone()))
        .is_err());
    gw.call(&number).unwrap();
    gw.call(&text).unwrap();
    assert_eq!(first.count("list"), 1);
    assert_eq!(second.count("list"), 1);
    assert_eq!(first.count("call:close_issue"), 1);
    assert_eq!(second.count("call:close_issue"), 1);
}

fn cursor_schema() -> Value {
    json!({"type":"object", "properties":{"query":{"type":"string"},"cursor":{"type":"integer","minimum":1,"maximum":1}}, "additionalProperties":false})
}
const PAGINATION: &str = "tracker.list_issues: {class: read, cache: {key: [query], ttlS: 900}, paginate: {param: cursor, deliver: first_page, backgroundFetch: all}}";

#[test]
fn synthesized_cursor_must_validate_before_the_next_request() {
    let server = schema_server("list_issues", cursor_schema());
    let dirs = TempDir::new("schema-cursor");
    let mut gw = gateway(&server, &dirs, PAGINATION, None);
    let c = call("tracker", "list_issues", json!({"query":"open"}));
    gw.list_tools().unwrap();
    gw.validate_call(&c).unwrap();
    assert!(
        gw.call(&c).is_err(),
        "server cursor 2 violates the discovered maximum"
    );
    assert_eq!(server.count("call:list_issues"), 1);
    assert!(!dirs
        .path()
        .join("artifacts/tracker.list_issues.latest.jsonl")
        .exists());
}

#[test]
fn model_page_selector_must_be_a_positive_integer_before_dispatch() {
    let server = schema_server("list_issues", json!({"type":"object"}));
    let dirs = TempDir::new("schema-page-selector");
    let mut gw = gateway(&server, &dirs, PAGINATION, None);
    for cursor in [json!(0), json!(-1), json!("2"), json!(1.5), json!(null)] {
        let c = call(
            "tracker",
            "list_issues",
            json!({"query":"open", "cursor":cursor}),
        );
        assert!(gw.validate_call(&c).is_err());
        assert!(gw.call(&c).is_err());
    }
    assert_eq!(server.count("call:list_issues"), 0);
}

#[test]
fn catalog_tool_count_is_bounded_before_any_dispatch() {
    let tools: Vec<Value> = (0..1025)
        .map(|i| json!({"name":format!("tool_{i}"),"inputSchema":{"type":"object"}}))
        .collect();
    let server = MockMcpServer::start_with_tools_response(json!({"result":{"tools":tools}}));
    let dirs = TempDir::new("schema-tool-bound");
    let mut gw = gateway(&server, &dirs, "tracker.tool_0: {class: mutation}", None);
    assert!(gw.list_tools().is_err());
    assert!(gw.call(&call("tracker", "tool_0", json!({}))).is_err());
    assert_eq!(server.count("call:tool_0"), 0);
}

#[test]
fn positive_model_page_is_stripped_before_validating_the_first_wire_arguments() {
    let server = schema_server("list_issues", cursor_schema());
    let dirs = TempDir::new("schema-page-strip");
    let mut gw = gateway(&server, &dirs, PAGINATION, None);
    let c = call(
        "tracker",
        "list_issues",
        json!({"query":"open", "cursor":2}),
    );
    // This 2 is a local requested page, not the cursor of the first wire request.
    gw.list_tools().unwrap();
    gw.validate_call(&c).unwrap();
    assert!(
        gw.call(&c).is_err(),
        "the subsequent server cursor must still validate"
    );
    assert_eq!(server.count("call:list_issues"), 1);
}

#[test]
fn paged_catalog_routes_cursor_and_freezes_second_page_tools() {
    let server = MockMcpServer::start_with_tools_responses(vec![
        json!({"result":{"tools":[{"name":"summarize","inputSchema":{"type":"object"}}],"nextCursor":"more"}}),
        json!({"result":{"tools":[{"name":"close_issue","inputSchema":integer_id_schema()}]}}),
    ]);
    let dirs = TempDir::new("schema-list-pages");
    let mut gw = gateway(
        &server,
        &dirs,
        "tracker.close_issue: {class: mutation}",
        None,
    );
    let tools = gw.list_tools().unwrap();
    assert_eq!(
        tools.iter().filter(|tool| tool.server == "tracker").count(),
        2
    );
    assert_eq!(
        tools
            .iter()
            .filter(|tool| tool.name == "close_issue")
            .count(),
        1
    );
    let c = call("tracker", "close_issue", json!({"id":1}));
    gw.validate_call(&c).unwrap();
    gw.call(&c).unwrap();
    gw.list_tools().unwrap();
    assert_eq!(server.count("list"), 2);
    assert_eq!(server.count("call:close_issue"), 1);
    assert_eq!(
        *server.list_params.lock().unwrap(),
        vec![json!({}), json!({"cursor":"more"})]
    );
}

#[test]
fn repeated_catalog_cursor_fails_before_another_request() {
    let server = MockMcpServer::start_with_tools_response(
        json!({"result":{"tools":[],"nextCursor":"same"}}),
    );
    let dirs = TempDir::new("schema-list-cycle");
    let gw = gateway(&server, &dirs, "{}", None);
    assert!(gw.list_tools().is_err());
    assert_eq!(server.count("list"), 2);
    assert_eq!(
        *server.list_params.lock().unwrap(),
        vec![json!({}), json!({"cursor":"same"})]
    );
}

#[test]
fn non_string_catalog_cursor_fails_before_another_request() {
    let server =
        MockMcpServer::start_with_tools_response(json!({"result":{"tools":[],"nextCursor":2}}));
    let dirs = TempDir::new("schema-list-cursor-type");
    let gw = gateway(&server, &dirs, "{}", None);
    assert!(gw.list_tools().is_err());
    assert_eq!(server.count("list"), 1);
}

#[test]
fn catalog_page_limit_prevents_a_seventeenth_request() {
    let responses = (1..=16)
        .map(|page| json!({"result":{"tools":[],"nextCursor":format!("page-{page}")}}))
        .collect();
    let server = MockMcpServer::start_with_tools_responses(responses);
    let dirs = TempDir::new("schema-list-page-bound");
    let gw = gateway(&server, &dirs, "{}", None);
    assert!(gw.list_tools().is_err());
    assert_eq!(server.count("list"), 16);
    let params = server.list_params.lock().unwrap();
    assert_eq!(params[0], json!({}));
    for page in 1..16 {
        assert_eq!(params[page], json!({"cursor":format!("page-{page}")}));
    }
}

#[test]
fn oversized_catalog_is_rejected_even_when_only_description_is_large() {
    let server = MockMcpServer::start_with_tools_response(json!({"result":{"tools":[
        {"name":"close_issue","inputSchema":integer_id_schema(),"description":"x".repeat(4 * 1024 * 1024)}
    ]}}));
    let dirs = TempDir::new("schema-list-byte-bound");
    let mut gw = gateway(
        &server,
        &dirs,
        "tracker.close_issue: {class: mutation}",
        None,
    );
    assert!(gw.list_tools().is_err());
    assert!(gw
        .call(&call("tracker", "close_issue", json!({"id":1})))
        .is_err());
    assert_eq!(server.count("call:close_issue"), 0);
}

#[test]
fn reviewed_descriptor_pins_schemas_and_hints_before_an_upstream_call() {
    let fixture = |output: Value, read_only: bool| {
        MockMcpServer::start_with_tools_response(json!({"result":{"tools":[
            {"name":"get_issue","inputSchema":integer_id_schema(),"outputSchema": output,
             "annotations":{"readOnlyHint":read_only},"description":"A local fixture description"}
        ]}}))
    };
    let original = fixture(json!({"type":"object"}), true);
    let inspected = ServerConfig::for_local_test("tracker", &original.url)
        .with_protocol_version("2025-03-26")
        .unwrap()
        .inspect_tool_contract("get_issue")
        .unwrap();
    let pin = inspected["descriptorSha256"].as_str().unwrap();
    let bytes = inspected["descriptorJson"].as_str().unwrap();
    use sha2::{Digest, Sha256};
    assert_eq!(format!("{:x}", Sha256::digest(bytes)), pin);
    assert_eq!(inspected["visibleTools"], 1);
    let descriptor: Value = serde_json::from_str(bytes).unwrap();
    assert_eq!(inspected["format"], "trollm.mcp-discovery.v1");
    assert_eq!(inspected.as_object().unwrap().len(), 7);
    assert!(inspected.get("catalog").is_none());
    assert_eq!(descriptor["annotations"]["readOnlyHint"], true);
    assert!(descriptor.get("description").is_none());
    assert_eq!(original.count("call:get_issue"), 0);
    let policies = format!("tracker.get_issue:\n  class: read\n  descriptorSha256: {pin}\n  descriptorProtocolVersion: 2025-03-26\n");
    assert_eq!(
        inspected["endpointSha256"],
        format!("{:x}", Sha256::digest(original.url.as_bytes()))
    );
    let wrong_version = policies.replace("2025-03-26", "2025-06-18");
    let wrong_root = TempDir::new("contract-protocol");
    let mut wrong = gateway(&original, &wrong_root, &wrong_version, None);
    assert!(wrong
        .call(&call("tracker", "get_issue", json!({"id":1})))
        .is_err());
    assert_eq!(original.count("call:get_issue"), 0);
    let dirs = TempDir::new("contract-accepted");
    let mut gw = gateway(&original, &dirs, &policies, None);
    gw.call(&call("tracker", "get_issue", json!({"id":1})))
        .unwrap();
    assert_eq!(original.count("call:get_issue"), 1);
    for other in [
        fixture(json!({"type":"object","required":["status"]}), true),
        fixture(json!({"type":"object"}), false),
        schema_server("get_issue", json!({"type":"object","required":["another"]})),
    ] {
        let d = TempDir::new("contract-drift");
        let mut gateway = gateway(&other, &d, &policies, None);
        assert!(gateway
            .call(&call("tracker", "get_issue", json!({"id":1})))
            .is_err());
        assert_eq!(other.count("call:get_issue"), 0);
    }
}

#[test]
fn opt_in_discovery_summarizes_all_pages_in_one_session_without_sibling_schemas() {
    let server = MockMcpServer::start_with_tools_responses(vec![
        json!({"result":{"tools":[
            {"name":"search","inputSchema":integer_id_schema(),"annotations":{"readOnlyHint":true}},
            {"name":"z_last","inputSchema":{"type":"object"}}
        ],"nextCursor":"more"}}),
        json!({"result":{"tools":[
            {"name":"a_first","inputSchema":{"type":"object","properties":{"hidden":{"default":"private-default"}}},
             "outputSchema":{"$schema":"urn:unsupported-sibling-schema"},
             "description":"fixture description omitted from scope review",
             "annotations":{"title":"omitted hint","destructiveHint":true}}
        ]}}),
    ]);
    let discovered = ServerConfig::for_local_test("tracker", &server.url)
        .with_protocol_version("2025-03-26")
        .unwrap()
        .inspect_tool_contract_with_catalog("search")
        .unwrap();
    assert_eq!(discovered["format"], "trollm.mcp-discovery.v2");
    assert_eq!(discovered["visibleTools"], 3);
    assert_eq!(discovered.as_object().unwrap().len(), 8);
    let catalog = discovered["catalog"].as_array().unwrap();
    assert_eq!(
        catalog
            .iter()
            .map(|tool| tool["name"].as_str().unwrap())
            .collect::<Vec<_>>(),
        ["a_first", "search", "z_last"]
    );
    assert!(catalog
        .iter()
        .all(|tool| tool.as_object().unwrap().len() == 3));
    assert_eq!(catalog[0]["annotations"], json!({"destructiveHint":true}));
    assert_eq!(catalog[2]["annotations"], json!({}));
    let selected: Value =
        serde_json::from_str(discovered["descriptorJson"].as_str().unwrap()).unwrap();
    assert_eq!(catalog[1]["annotations"], selected["annotations"]);
    assert_eq!(
        catalog[1]["descriptorSha256"],
        discovered["descriptorSha256"]
    );
    let output = discovered.to_string();
    for hidden in [
        "private-default",
        "unsupported-sibling-schema",
        "fixture description",
        "omitted hint",
    ] {
        assert!(!output.contains(hidden));
    }
    assert_eq!(server.count("initialize"), 1);
    assert_eq!(
        *server.list_params.lock().unwrap(),
        [json!({}), json!({"cursor":"more"})]
    );
    assert_eq!(server.count("call:search"), 0);
}

#[test]
fn opt_in_discovery_detects_same_count_sibling_schema_and_hint_drift() {
    let discover = |sibling_schema: Value, annotations: Value| {
        let server = MockMcpServer::start_with_tools_response(json!({"result":{"tools":[
            {"name":"search","inputSchema":integer_id_schema(),"annotations":{"readOnlyHint":true}},
            {"name":"sibling","inputSchema":sibling_schema,"annotations":annotations}
        ]}}));
        ServerConfig::for_local_test("tracker", &server.url)
            .with_protocol_version("2025-03-26")
            .unwrap()
            .inspect_tool_contract_with_catalog("search")
    };
    let original_hints = json!({"readOnlyHint":true,"destructiveHint":false});
    let original = discover(integer_id_schema(), original_hints.clone()).unwrap();
    let changed_schema = discover(json!({"type":"object"}), original_hints).unwrap();
    let changed_hints = discover(
        integer_id_schema(),
        json!({"readOnlyHint":true,"destructiveHint":true}),
    )
    .unwrap();
    for changed in [changed_schema, changed_hints] {
        assert_eq!(changed["visibleTools"], original["visibleTools"]);
        assert_eq!(changed["descriptorSha256"], original["descriptorSha256"]);
        assert_ne!(
            changed["catalog"][1]["descriptorSha256"],
            original["catalog"][1]["descriptorSha256"]
        );
    }
    assert!(discover(integer_id_schema(), json!({"readOnlyHint":"yes"})).is_err());
}

#[test]
fn complete_catalog_requires_a_portable_selected_descriptor_and_alias() {
    for (input, output) in [
        (json!(true), json!({"type":"object"})),
        (json!({"type":"object"}), json!(false)),
    ] {
        let server = MockMcpServer::start_with_tools_response(json!({"result":{"tools":[
            {"name":"lookup", "inputSchema":input, "outputSchema":output}
        ]}}));
        let config = || {
            ServerConfig::for_local_test("docs", &server.url)
                .with_protocol_version("2025-03-26")
                .unwrap()
        };
        assert!(config().inspect_tool_contract("lookup").is_ok());
        let failure = config()
            .inspect_tool_contract_with_catalog("lookup")
            .unwrap_err();
        assert!(failure.to_string().contains("object schemas"));
        assert_eq!(server.count("call:lookup"), 0);
    }
    let server = schema_server("lookup", integer_id_schema());
    for (alias, selected) in [("flow", "lookup"), ("_docs", "lookup"), ("docs", "a/b")] {
        let config = ServerConfig::for_local_test(alias, &server.url)
            .with_protocol_version("2025-03-26")
            .unwrap();
        assert!(config.inspect_tool_contract_with_catalog(selected).is_err());
    }
    for endpoint in [
        server.url.replacen("http://", "HTTP://", 1),
        format!("{}/{}", server.url, "x".repeat(2048)),
        format!("{}?version=1", server.url),
        "https://@127.0.0.1/mcp".to_string(),
        "https:///mcp".to_string(),
    ] {
        let config = ServerConfig::for_local_test("docs", endpoint)
            .with_protocol_version("2025-03-26")
            .unwrap();
        let error = config
            .inspect_tool_contract_with_catalog("lookup")
            .unwrap_err();
        assert!(error.to_string().contains("address accepted for exchange"));
    }
    assert!(server.counts.lock().unwrap().is_empty());
}

#[test]
fn invalid_or_local_descriptor_pin_is_refused() {
    for (key, pin) in [
        ("tracker.get_issue", "wrong".to_owned()),
        ("local.calculate", "f".repeat(64)),
    ] {
        assert!(PolicySet::from_yaml_str(&format!(
            "{key}: {{ class: read, descriptorSha256: '{pin}' }}"
        ))
        .is_err());
    }
}

#[test]
fn hosted_pinned_remote_read_requires_an_affirmative_catalog_hint_and_valid_arguments() {
    use trollm_mcp::gateway::preflight::{ArgumentSources, Requirements};

    for annotations in [
        json!({"readOnlyHint": true, "destructiveHint": false}),
        json!({"readOnlyHint": true}),
        json!({"readOnlyHint": false}),
        json!({"readOnlyHint": true, "destructiveHint": true}),
        json!({}),
        Value::Null,
    ] {
        let allowed = annotations["readOnlyHint"] == true && annotations["destructiveHint"] != true;
        let mut tool = json!({"name":"get_issue","inputSchema":integer_id_schema()});
        if !annotations.is_null() {
            tool["annotations"] = annotations;
        }
        let server = MockMcpServer::start_with_tools_response(json!({"result":{"tools":[tool]}}));
        let pin = ServerConfig::for_local_test("tracker", &server.url)
            .with_protocol_version("2025-03-26")
            .unwrap()
            .inspect_tool_contract("get_issue")
            .unwrap();
        let digest = pin["descriptorSha256"].as_str().unwrap();
        let policies = format!("tracker.get_issue:\n  class: read\n  descriptorSha256: {digest}\n  descriptorProtocolVersion: 2025-03-26\n");
        let requirements =
            Requirements::from([("get_issue".into(), vec![ArgumentSources::default()])]);
        let mut report = ServerConfig::for_local_test("tracker", &server.url)
            .check_connected_tools(
                &PolicySet::from_yaml_str(&policies).unwrap(),
                &requirements,
                true,
            );
        // The same reviewed descriptor remains usable by a local coder, even
        // when another server grants a hosted tool with the same name.
        assert_eq!(report.status, "ready");
        report.require_hosted_read_hints("tracker", &["other.get_issue".into()].into());
        assert_eq!(report.status, "ready");
        assert!(!report.tools[0].invalid);
        report.require_hosted_read_hints("tracker", &["tracker.get_issue".into()].into());
        assert_eq!(report.status, if allowed { "ready" } else { "attention" });
        assert_eq!(report.tools[0].invalid, !allowed);
        assert_eq!(report.tools[0].visible, Some(true));
        assert!(!report.tools[0].changed);
        assert_eq!(server.count("call:get_issue"), 0);
        // The ordinary contract suite checks advisory reports. With hosted
        // execution enabled, verify dispatch reaches the same decision.
        #[cfg(feature = "hosted-reads")]
        {
            let dirs = TempDir::new("hosted-remote-read");
            let mut gw = gateway(&server, &dirs, &policies, None)
                .with_hosted_read_grants(["tracker.get_issue".to_owned()])
                .unwrap();
            assert!(gw
                .call(&call("tracker", "get_issue", json!({"id":"invalid"})))
                .is_err());
            assert_eq!(server.count("call:get_issue"), 0);
            assert_eq!(
                gw.call(&call("tracker", "get_issue", json!({"id":1})))
                    .is_ok(),
                allowed
            );
            assert_eq!(server.count("call:get_issue"), usize::from(allowed));
        }
    }
}
