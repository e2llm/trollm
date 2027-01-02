use std::fs;
use std::path::{Path, PathBuf};
use std::time::Duration;

use axum::body::Body;
use axum::http::{header, Request, StatusCode};
use axum::Router;
use http_body_util::BodyExt;
use serde_json::{json, Value};
use tower::ServiceExt;
use trollm_core::plan::hex_sha256;
use trollm_desktop::{router, Host, Origins};

const ORIGIN: &str = "http://127.0.0.1:8080";
const AUTHORITY: &str = "127.0.0.1:8080";
const PASSPHRASE: &str = "integration test passphrase";
const START_ID: &str = "4f40c9d9-9d34-4ec3-8708-6453743ec071";
const PENDING_ID: &str = "4f40c9d9-9d34-4ec3-8708-6453743ec073";
const JOURNAL_ID: &str = "4f40c9d9-9d34-4ec3-8708-6453743ec075";
const FIXTURE_ENDPOINT: &str = "https://example.invalid/mcp";

fn starters() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("../../android/app/src/main/assets/flows")
}

fn open(path: &Path) -> Router {
    let origins = Origins::new(ORIGIN, Some("http://localhost:8080")).unwrap();
    let path = path.to_owned();
    let host = std::thread::spawn(move || {
        Host::open(&path, &starters(), format!("{ORIGIN}/oauth/callback")).unwrap()
    })
    .join()
    .unwrap();
    router(host, origins, PathBuf::new())
}

fn request(method: &str, path: &str, token: Option<&str>, value: Option<Value>) -> Request<Body> {
    let mut request = Request::builder()
        .method(method)
        .uri(path)
        .header(header::HOST, AUTHORITY);
    if let Some(token) = token {
        request = request.header(header::AUTHORIZATION, format!("Bearer {token}"));
    }
    let body = if let Some(value) = value {
        request = request.header(header::CONTENT_TYPE, "application/json");
        Body::from(value.to_string())
    } else {
        Body::empty()
    };
    request.body(body).unwrap()
}

async fn send(app: &Router, request: Request<Body>) -> (StatusCode, Value) {
    let response = app.clone().oneshot(request).await.unwrap();
    assert_eq!(response.headers()[header::CACHE_CONTROL], "no-store");
    let status = response.status();
    let body = response.into_body().collect().await.unwrap().to_bytes();
    (
        status,
        serde_json::from_slice(&body).unwrap_or_else(|_| panic!("expected JSON for {status}")),
    )
}

async fn login(app: &Router) -> String {
    let (status, value) = send(
        app,
        request(
            "POST",
            "/api/session",
            None,
            Some(json!({"passphrase":PASSPHRASE})),
        ),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{value}");
    value["token"].as_str().unwrap().to_owned()
}

fn bundle(selected: bool, pausing: bool) -> (String, Vec<u8>) {
    calculation_bundle(selected, pausing, None, None)
}

fn calculation_bundle(
    selected: bool,
    pausing: bool,
    connection: Option<(&str, &str)>,
    diagnostic_capture: Option<&str>,
) -> (String, Vec<u8>) {
    let mut setup = json!({"format":"trollm.flow-setup.v1","title":"Direct calculation fixture","models":{},"input":{"fields":[{"key":"left","label":"Left","required":true},{"key":"right","label":"Right","required":true},{"key":"budget","label":"Budget","required":true}]}});
    let mut plan =
        include_str!("../../../../flows/examples/direct-calculation.flow.yaml").to_owned();
    if let Some(level) = diagnostic_capture {
        setup["diagnosticCapture"] = json!(level);
    }
    if let Some((endpoint, auth)) = connection {
        setup["connections"] = json!({"fixture":{"url":endpoint,"auth":auth}});
        plan = plan.replace(
            "servers: []",
            &format!("servers: [{{name: fixture, url: '{endpoint}'}}]"),
        );
    }
    let setup = setup.to_string();
    let mut flow = format!(
        "{}\nsetup: {{path: setup.json, sha256: {}}}\n",
        plan,
        hex_sha256(setup.as_bytes()),
    );
    if pausing {
        flow = flow.replace(
            "onVerified: compare",
            "onVerified: {status: paused, resumeAt: compare}",
        );
    }
    let mut files: Vec<(&str, &[u8])> = vec![
        ("direct-calculation.flow.yaml", flow.as_bytes()),
        (
            "direct-calculation.tasks.yaml",
            include_bytes!("../../../../flows/tasks/direct-calculation.tasks.yaml"),
        ),
        ("setup.json", setup.as_bytes()),
    ];
    if selected {
        files.push(("collection-profile.json", b"{}"));
    }
    (hex_sha256(flow.as_bytes()), archive(files))
}

fn archive(files: Vec<(&str, &[u8])>) -> Vec<u8> {
    let manifest = json!({
        "format": "trollm.flow-bundle.v1",
        "entryFlow": files[0].0,
        "taskRegistry": files[1].0,
        "files": files.iter().map(|(path, bytes)| json!({"path": path, "sha256":hex_sha256(bytes)})).collect::<Vec<_>>(),
    }).to_string();
    let mut tar = tar::Builder::new(Vec::new());
    let mut append = |path: &str, bytes: &[u8]| {
        let mut header = tar::Header::new_ustar();
        header.set_mode(0o644);
        header.set_size(bytes.len() as u64);
        tar.append_data(&mut header, path, bytes).unwrap();
    };
    for (path, bytes) in files {
        append(path, bytes);
    }
    append("manifest.json", manifest.as_bytes());
    tar.into_inner().unwrap()
}

fn import_request(token: &str, bytes: Vec<u8>) -> Request<Body> {
    Request::builder()
        .method("POST")
        .uri("/api/flows/import")
        .header(header::HOST, AUTHORITY)
        .header(header::AUTHORIZATION, format!("Bearer {token}"))
        .header(header::CONTENT_TYPE, "application/x-tar")
        .body(Body::from(bytes))
        .unwrap()
}

async fn wait_for_run(app: &Router, token: &str, id: &Value) -> Value {
    let uri = format!("/api/runs/{}?after=0", id.as_str().unwrap());
    for _ in 0..200 {
        let (status, value) = send(app, request("GET", &uri, Some(token), None)).await;
        assert_eq!(status, StatusCode::OK, "{value}");
        if value["run"]["workerActive"] == false {
            return value;
        }
        tokio::time::sleep(Duration::from_millis(20)).await;
    }
    panic!("fixture did not stop within four seconds")
}

async fn wait_for_pause(app: &Router, token: &str, uri: &str) {
    for _ in 0..200 {
        let (status, view) = send(app, request("GET", uri, Some(token), None)).await;
        assert_eq!(status, StatusCode::OK, "{view}");
        if view["run"]["phase"] == "paused" {
            return;
        }
        tokio::time::sleep(Duration::from_millis(20)).await;
    }
    panic!("fixture did not pause");
}

#[tokio::test]
async fn rejects_cross_origin_and_requires_an_active_local_session() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("desktop");
    let app = open(&path);
    assert!(Host::open(&path, &starters(), format!("{ORIGIN}/oauth/callback")).is_err());

    for (host, origin) in [
        ("rebinding.example", None),
        (AUTHORITY, Some("https://other.example")),
        (AUTHORITY, Some("http://localhost:8080")),
        (AUTHORITY, Some("null")),
    ] {
        let mut probe = request("GET", "/api/bootstrap", None, None);
        probe
            .headers_mut()
            .insert(header::HOST, host.parse().unwrap());
        if let Some(origin) = origin {
            probe
                .headers_mut()
                .insert(header::ORIGIN, origin.parse().unwrap());
        }
        let (status, value) = send(&app, probe).await;
        assert_eq!(status, StatusCode::FORBIDDEN);
        assert_eq!(value["error"]["code"], "ORIGIN_DENIED");
    }
    let mut alias = request("GET", "/api/bootstrap", None, None);
    alias
        .headers_mut()
        .insert(header::HOST, "localhost:8080".parse().unwrap());
    alias
        .headers_mut()
        .insert(header::ORIGIN, "http://localhost:8080".parse().unwrap());
    assert_eq!(send(&app, alias).await.1["needsSetup"], true);
    assert_eq!(
        send(&app, request("GET", "/api/flows", None, None)).await.0,
        StatusCode::UNAUTHORIZED
    );
    let token = login(&app).await;
    let other = login(&app).await;
    let (status, flows) = send(&app, request("GET", "/api/flows", Some(&token), None)).await;
    assert_eq!(status, StatusCode::OK, "{flows}");
    assert_eq!(flows["flows"].as_array().unwrap().len(), 3);
    assert_eq!(
        send(&app, request("DELETE", "/api/session", Some(&token), None))
            .await
            .0,
        StatusCode::OK
    );
    assert_eq!(
        send(&app, request("GET", "/api/flows", Some(&token), None))
            .await
            .0,
        StatusCode::UNAUTHORIZED
    );
    assert_eq!(
        send(&app, request("GET", "/api/flows", Some(&other), None))
            .await
            .0,
        StatusCode::OK
    );
    let (status, value) = send(
        &app,
        request(
            "POST",
            "/api/session",
            None,
            Some(json!({"passphrase":"different secret"})),
        ),
    )
    .await;
    assert_eq!(status, StatusCode::UNAUTHORIZED);
    assert!(!value.to_string().contains("different secret"));

    let callback_url = format!(
        "/oauth/callback/{}?state=bad-state&code=private-code&iss=https%3A%2F%2Fexample.invalid",
        "a".repeat(64),
    );
    let head = app
        .clone()
        .oneshot(request("HEAD", &callback_url, None, None))
        .await
        .unwrap();
    assert_eq!(head.status(), StatusCode::METHOD_NOT_ALLOWED);
    assert!(!head.headers().contains_key(header::LOCATION));
    let callback = app
        .oneshot(request("GET", &callback_url, None, None))
        .await
        .unwrap();
    assert_eq!(callback.status(), StatusCode::SEE_OTHER);
    assert_eq!(callback.headers()[header::LOCATION], "/?oauth=failed");
    assert_eq!(callback.headers()[header::REFERRER_POLICY], "no-referrer");
}

#[tokio::test]
async fn legacy_adoption_requires_the_offline_desktop_lock() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("desktop");
    let app = open(&path);
    let cache = path.join("trollm/cache/mcp");
    let name = "gateway-5-7-3";
    let legacy = trollm_mcp::CacheStore::new(cache.join(name));
    legacy
        .write_single(
            "server",
            "tool",
            &"a".repeat(64),
            &json!(42),
            100,
            &json!({}),
        )
        .unwrap();
    let ids = [name.to_owned()];
    let active = Host::adopt_legacy_cache(&path, &ids).unwrap_err();
    assert!(active
        .to_string()
        .contains("desktop data directory ownership"));
    assert!(!cache.join(name).join(".trollm-cache-owner-v1").exists());
    drop(app);

    let adopted = Host::adopt_legacy_cache(&path, &ids).unwrap();
    assert_eq!(adopted.adopted, 1);
    let app = open(&path);
    assert!(
        cache.join(name).is_dir(),
        "opening the app does not collect"
    );
    let token = login(&app).await;
    let (sha, archive) = bundle(false, false);
    let (status, imported) = send(&app, import_request(&token, archive)).await;
    assert_eq!(status, StatusCode::OK, "{imported}");
    let input = r#"{"left":"39.99","right":"40.10","budget":"80"}"#;
    let start = json!({"requestId":START_ID,"flowSha256":sha,"input":input});
    let (status, started) = send(
        &app,
        request("POST", "/api/runs", Some(&token), Some(start)),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{started}");
    let result = wait_for_run(&app, &token, &started["id"]).await;
    assert_eq!(result["run"]["phase"], "succeeded");
    assert!(
        !cache.join(name).exists(),
        "the next Start reclaims adopted scratch"
    );
}

#[tokio::test]
async fn starts_verified_direct_flow_once_and_fences_pending_receipts_after_restart() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("desktop");
    let app = open(&path);
    let token = login(&app).await;

    let (_, selected) = bundle(true, false);
    let (status, error) = send(&app, import_request(&token, selected)).await;
    assert_eq!(status, StatusCode::UNPROCESSABLE_ENTITY);
    assert_eq!(error["error"]["code"], "UNSUPPORTED_PROFILE");

    let (sha, archive) = bundle(false, false);
    let (status, imported) = send(&app, import_request(&token, archive)).await;
    assert_eq!(status, StatusCode::OK, "{imported}");
    assert_eq!(imported["flow"]["sha256"], sha);
    let detail_url = format!("/api/flows/{sha}");
    let (_, detail) = send(&app, request("GET", &detail_url, Some(&token), None)).await;
    assert_eq!(detail["canStart"], true, "{detail}");
    let (_, inspect) = send(
        &app,
        request("GET", &format!("{detail_url}/inspect"), Some(&token), None),
    )
    .await;
    assert_eq!(inspect["plans"][0]["nodes"]["sum"]["taskRef"], "add-inputs");
    assert_eq!(
        inspect["registry"]["tasks"]["add-inputs"]["tools"][0],
        "local.calculate"
    );

    let invalid = json!({"requestId":START_ID,"flowSha256":sha,"input":"{}"});
    let (status, error) = send(
        &app,
        request("POST", "/api/runs", Some(&token), Some(invalid)),
    )
    .await;
    assert_eq!(status, StatusCode::UNPROCESSABLE_ENTITY);
    assert_eq!(error["error"]["code"], "INVALID_INPUT");
    assert_eq!(
        fs::read_dir(path.join("start-requests")).unwrap().count(),
        0
    );
    assert_eq!(fs::read_dir(path.join("trollm/runs")).unwrap().count(), 0);

    let calculating = json!({"left":"39.99","right":"40.10","budget":"80"}).to_string();
    let start = json!({"requestId":START_ID,"flowSha256":sha,"input":calculating});
    let first = send(
        &app,
        request("POST", "/api/runs", Some(&token), Some(start.clone())),
    );
    let mut explicit_off = start.clone();
    explicit_off["recordToolCalls"] = json!(false);
    explicit_off["recordPerfetto"] = json!(false);
    let duplicate = send(
        &app,
        request("POST", "/api/runs", Some(&token), Some(explicit_off)),
    );
    let ((first_status, first), (second_status, duplicate)) = tokio::join!(first, duplicate);
    assert_eq!(first_status, StatusCode::OK, "{first}");
    assert_eq!(second_status, StatusCode::OK, "{duplicate}");
    assert_eq!(first["id"], duplicate["id"]);
    let result = wait_for_run(&app, &token, &first["id"]).await;
    assert_eq!(result["run"]["phase"], "succeeded", "{result}");
    assert_eq!(result["run"]["flowSha256"], sha);
    assert_eq!(result["hasMore"], false);
    assert_eq!(result["nextSeq"], result["run"]["lastSeq"]);
    assert!(result["events"]
        .as_array()
        .unwrap()
        .iter()
        .any(|event| event["type"] == "direct_tool_step"));
    assert_eq!(fs::read_dir(path.join("trollm/runs")).unwrap().count(), 1);
    let mut conflict = start.clone();
    conflict["input"] = json!("different input");
    let (status, value) = send(
        &app,
        request("POST", "/api/runs", Some(&token), Some(conflict)),
    )
    .await;
    assert_eq!(status, StatusCode::CONFLICT);
    assert_eq!(value["error"]["code"], "REQUEST_ID_CONFLICT");
    let run_dir = path.join("trollm/runs").join(first["id"].as_str().unwrap());
    let unrecorded = fs::read_to_string(run_dir.join("events.jsonl")).unwrap();
    assert!(!unrecorded.contains("toolRecording"));
    assert!(!run_dir.join("tool-recording").exists());
    let trace = format!("/api/runs/{}/perfetto", first["id"].as_str().unwrap());
    let (_, info) = send(
        &app,
        request("GET", &format!("{trace}/info"), Some(&token), None),
    )
    .await;
    assert_eq!(info["workers"], 0);
    let mut trace_request = start.clone();
    trace_request["recordPerfetto"] = json!(true);
    let (status, value) = send(
        &app,
        request("POST", "/api/runs", Some(&token), Some(trace_request)),
    )
    .await;
    assert_eq!(status, StatusCode::CONFLICT);
    assert_eq!(value["error"]["code"], "REQUEST_ID_CONFLICT");
    let mut request_with_consent = start.clone();
    request_with_consent["recordToolCalls"] = json!(true);
    let (status, value) = send(
        &app,
        request(
            "POST",
            "/api/runs",
            Some(&token),
            Some(request_with_consent),
        ),
    )
    .await;
    assert_eq!(status, StatusCode::CONFLICT);
    assert_eq!(value["error"]["code"], "REQUEST_ID_CONFLICT");
    drop(app);

    let fingerprint = hex_sha256(format!("{sha}{calculating}").as_bytes());
    fs::write(
        path.join("start-requests").join(PENDING_ID),
        json!({
            "fingerprint": fingerprint,
            "state": {"outcome":"pending"},
        })
        .to_string(),
    )
    .unwrap();
    let app = open(&path);
    assert_eq!(
        send(&app, request("GET", "/api/runs", Some(&token), None))
            .await
            .0,
        StatusCode::UNAUTHORIZED
    );
    let token = login(&app).await;
    let (status, replay) = send(
        &app,
        request("POST", "/api/runs", Some(&token), Some(start)),
    )
    .await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(replay["id"], first["id"]);
    let uncertain = json!({"requestId":PENDING_ID,"flowSha256":sha,"input":calculating});
    let (status, error) = send(
        &app,
        request("POST", "/api/runs", Some(&token), Some(uncertain)),
    )
    .await;
    assert_eq!(status, StatusCode::CONFLICT);
    assert_eq!(error["error"]["code"], "START_UNCERTAIN");
    let (_, history) = send(&app, request("GET", "/api/runs", Some(&token), None)).await;
    assert_eq!(history["runs"].as_array().unwrap().len(), 1);
    assert_eq!(history["runs"][0]["id"], first["id"]);
}

#[tokio::test]
async fn start_consent_records_verified_calls_and_is_restored_on_cold_resume() {
    use trollm_core::recorded_tools::Recording;

    let dir = tempfile::tempdir().unwrap();
    let live = dir.path().join("live");
    let restart = dir.path().join("restart");
    let app = open(&live);
    let token = login(&app).await;
    let (sha, archive) = bundle(false, true);
    let (status, imported) = send(&app, import_request(&token, archive)).await;
    assert_eq!(status, StatusCode::OK, "{imported}");
    let input = json!({"left":"39.99","right":"40.10","budget":"80"}).to_string();
    let start = json!({"requestId":START_ID,"flowSha256":sha,"input":input,"recordToolCalls":true,"recordPerfetto":true});
    let (status, started) = send(
        &app,
        request("POST", "/api/runs", Some(&token), Some(start.clone())),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{started}");
    let id = started["id"].as_str().unwrap();
    let uri = format!("/api/runs/{id}");
    let action = format!("{uri}/action");
    let (status, duplicate) = send(
        &app,
        request("POST", "/api/runs", Some(&token), Some(start.clone())),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{duplicate}");
    assert_eq!(duplicate["id"], id);
    let mut changed = start.clone();
    changed["recordToolCalls"] = json!(false);
    let (status, value) = send(
        &app,
        request("POST", "/api/runs", Some(&token), Some(changed)),
    )
    .await;
    assert_eq!(status, StatusCode::CONFLICT);
    assert_eq!(value["error"]["code"], "REQUEST_ID_CONFLICT");
    wait_for_pause(&app, &token, &uri).await;
    let trace = format!("{uri}/perfetto");
    for method in ["GET", "DELETE"] {
        let (status, _) = send(&app, request(method, &trace, Some(&token), None)).await;
        assert_eq!(status, StatusCode::CONFLICT);
    }

    // Copy the parked run to reproduce a cold worker without killing the test host.
    copy_tree(&live, &restart);
    let (status, value) = send(
        &app,
        request(
            "POST",
            &action,
            Some(&token),
            Some(json!({"action":"cancel"})),
        ),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{value}");
    wait_for_run(&app, &token, &started["id"]).await;
    drop(app);

    let app = open(&restart);
    let token = login(&app).await;
    let (status, duplicate) = send(
        &app,
        request("POST", "/api/runs", Some(&token), Some(start)),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{duplicate}");
    assert_eq!(duplicate["id"], id);
    let (status, value) = send(
        &app,
        request(
            "POST",
            &action,
            Some(&token),
            Some(json!({"action":"resume"})),
        ),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{value}");
    let finished = wait_for_run(&app, &token, &started["id"]).await;
    assert_eq!(finished["run"]["phase"], "succeeded", "{finished}");
    assert!(!finished.to_string().contains("tool-recording"));
    let source = restart.join("trollm/runs").join(id);
    let digest = Recording::journal_sha256(&source).unwrap();
    let summary = Recording::load(&source, &digest).unwrap().summary();
    assert_eq!(summary["capturedCalls"], 2);
    assert_eq!(summary["completeResults"], 2);
    assert_eq!(summary["uncertainMutation"], false);

    let info_uri = format!("{trace}/info");
    for (method, path) in [("GET", &info_uri), ("GET", &trace), ("DELETE", &trace)] {
        let (status, _) = send(&app, request(method, path, None, None)).await;
        assert_eq!(status, StatusCode::UNAUTHORIZED);
    }
    let (_, info) = send(&app, request("GET", &info_uri, Some(&token), None)).await;
    assert_eq!(info["workers"], 2, "{info}");
    assert_eq!(info["incompleteWorkers"], 1, "{info}");
    let download = app
        .clone()
        .oneshot(request("GET", &trace, Some(&token), None))
        .await
        .unwrap();
    assert_eq!(download.status(), StatusCode::OK);
    assert_eq!(
        download.headers()[header::CONTENT_TYPE],
        "application/octet-stream"
    );
    assert_eq!(download.headers()[header::CACHE_CONTROL], "no-store");
    assert!(download.headers()[header::CONTENT_DISPOSITION]
        .to_str()
        .unwrap()
        .contains(".pftrace"));
    let (status, error) = send(&app, request("GET", &trace, Some(&token), None)).await;
    assert_eq!(status, StatusCode::TOO_MANY_REQUESTS);
    assert_eq!(error["error"]["code"], "TRACE_BUSY");
    let bytes = download.into_body().collect().await.unwrap().to_bytes();
    assert_eq!(bytes.first(), Some(&10)); // Trace.packet field
    let trace_text = String::from_utf8_lossy(&bytes);
    assert!(trace_text.contains("local.calculate"));
    assert!(!trace_text.contains("39.99"));
    let (status, _) = send(&app, request("DELETE", &trace, Some(&token), None)).await;
    assert_eq!(status, StatusCode::OK);
    let (_, info) = send(&app, request("GET", &info_uri, Some(&token), None)).await;
    assert_eq!(info["workers"], 0);
    assert_eq!(Recording::journal_sha256(&source).unwrap(), digest);
    assert!(Recording::load(&source, &digest).is_ok());
}

#[tokio::test]
async fn perfetto_capture_obeys_flow_ceiling_before_starting() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("desktop");
    let app = open(&path);
    let token = login(&app).await;
    let (sha, archive) = calculation_bundle(false, false, None, Some("off"));
    let (status, imported) = send(&app, import_request(&token, archive)).await;
    assert_eq!(status, StatusCode::OK, "{imported}");
    let start = json!({
        "requestId": START_ID, "flowSha256": sha,
        "input": r#"{"left":"39.99","right":"40.10","budget":"80"}"#,
        "recordPerfetto": true,
    });
    let (status, error) = send(
        &app,
        request("POST", "/api/runs", Some(&token), Some(start)),
    )
    .await;
    assert_eq!(status, StatusCode::UNPROCESSABLE_ENTITY);
    assert_eq!(error["error"]["code"], "TRACE_DISABLED");
    assert_eq!(
        fs::read_dir(path.join("start-requests")).unwrap().count(),
        0
    );
    assert_eq!(fs::read_dir(path.join("trollm/runs")).unwrap().count(), 0);
}

#[tokio::test]
async fn actual_worker_gates_a_second_run_independently_of_saved_events() {
    use trollm_core::{EventLog, EventType};

    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("desktop");
    let app = open(&path);
    let token = login(&app).await;
    let (sha, archive) = bundle(false, true);
    let (status, imported) = send(&app, import_request(&token, archive)).await;
    assert_eq!(status, StatusCode::OK, "{imported}");
    let calculating = json!({"left":"39.99","right":"40.10","budget":"80"}).to_string();
    let start = json!({"requestId":START_ID,"flowSha256":sha,"input":calculating});
    let (status, started) = send(
        &app,
        request("POST", "/api/runs", Some(&token), Some(start)),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{started}");
    let id = started["id"].as_str().unwrap();
    let uri = format!("/api/runs/{id}");
    let mut paused = false;
    for _ in 0..200 {
        let (_, view) = send(&app, request("GET", &uri, Some(&token), None)).await;
        if view["run"]["phase"] == "paused" {
            assert_eq!(view["run"]["workerActive"], true);
            assert_eq!(view["run"]["canResume"], true);
            paused = true;
            break;
        }
        tokio::time::sleep(Duration::from_millis(20)).await;
    }
    assert!(paused, "expected a live authored pause");

    let next_start = json!({"requestId":PENDING_ID,"flowSha256":sha,"input":calculating});
    let (status, value) = send(
        &app,
        request("POST", "/api/runs", Some(&token), Some(next_start.clone())),
    )
    .await;
    assert_eq!(status, StatusCode::CONFLICT);
    assert_eq!(value["error"]["code"], "RUN_ACTIVE");
    let (status, resumed) = send(
        &app,
        request(
            "POST",
            &format!("{uri}/action"),
            Some(&token),
            Some(json!({ "action":"resume" })),
        ),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{resumed}");
    let finished = wait_for_run(&app, &token, &started["id"]).await;
    assert_eq!(finished["run"]["phase"], "succeeded");
    assert_eq!(finished["run"]["canResume"], false);

    let synthetic_run = path.join("trollm/runs").join(JOURNAL_ID);
    fs::create_dir(&synthetic_run).unwrap();
    let mut log = EventLog::open(&synthetic_run.join("events.jsonl"), JOURNAL_ID).unwrap();
    for _ in 0..400 {
        log.append(
            EventType::NodeEntered,
            json!({"node":"example", "detail":"private-tool-argument"}),
        )
        .unwrap();
    }
    drop(log);
    let uri = format!("/api/runs/{JOURNAL_ID}");
    let (status, first) = send(&app, request("GET", &uri, Some(&token), None)).await;
    assert_eq!(status, StatusCode::OK, "{first}");
    assert_eq!(first["events"].as_array().unwrap().len(), 129);
    assert_eq!(first["events"][0]["type"], "events_omitted");
    assert_eq!(first["hasMore"], true);
    assert!(!first.to_string().contains("private-tool-argument"));
    let second_uri = format!("{uri}?after={}", first["nextSeq"]);
    let (_, second) = send(&app, request("GET", &second_uri, Some(&token), None)).await;
    assert_eq!(second["events"].as_array().unwrap().len(), 128);
    assert_eq!(second["hasMore"], false);
    assert_eq!(second["nextSeq"], 400);

    // Evict the completed run's cached observation. Its corrupt journal must
    // make that run unreadable without blocking admission for another run.
    let runs = path.join("trollm/runs");
    for index in 0..16 {
        let other_id = format!("b05aa43f-2f82-4643-9f7a-{index:012x}");
        fs::create_dir(runs.join(&other_id)).unwrap();
        fs::write(runs.join(&other_id).join("events.jsonl"), b"").unwrap();
        let other_uri = format!("/api/runs/{other_id}");
        assert_eq!(
            send(&app, request("GET", &other_uri, Some(&token), None))
                .await
                .0,
            StatusCode::OK
        );
    }
    fs::write(runs.join(id).join("events.jsonl"), b"not a run journal\n").unwrap();
    let old_uri = format!("/api/runs/{id}");
    let (status, _) = send(&app, request("GET", &old_uri, Some(&token), None)).await;
    assert_eq!(status, StatusCode::SERVICE_UNAVAILABLE);
    let flow_uri = format!("/api/flows/{sha}");
    let (status, ready) = send(&app, request("GET", &flow_uri, Some(&token), None)).await;
    assert_eq!(status, StatusCode::OK, "{ready}");
    assert_eq!(ready["canStart"], true);
    let (status, next) = send(
        &app,
        request("POST", "/api/runs", Some(&token), Some(next_start)),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{next}");
    assert_ne!(next["id"], started["id"]);
    let cancel_uri = format!("/api/runs/{}/action", next["id"].as_str().unwrap());
    let (status, cancelled) = send(
        &app,
        request(
            "POST",
            &cancel_uri,
            Some(&token),
            Some(json!({"action":"cancel"})),
        ),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{cancelled}");
    assert_eq!(
        wait_for_run(&app, &token, &next["id"]).await["run"]["canResume"],
        false
    );
}

#[cfg(all(feature = "stub", not(feature = "llama")))]
#[tokio::test]
async fn returns_the_shared_runtimes_saved_report_with_the_stub_backend() {
    use std::io::Write;
    use std::os::unix::fs::OpenOptionsExt;

    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("desktop");
    let app = open(&path);
    let token = login(&app).await;

    // The desktop verifies its model pin even with the deterministic test
    // backend. This fixture exists only for the stub and needs no GGUF weights.
    let model = b"synthetic pinned bytes for the stub";
    let model_sha = hex_sha256(model);
    let file = path
        .join("models")
        .join(format!("{model_sha}-{}.gguf", model.len()));
    fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(&file)
        .unwrap()
        .write_all(model)
        .unwrap();
    let setup = json!({
        "format":"trollm.flow-setup.v1",
        "title":"Stub summary",
        "models":{"coder":{"label":"Stub","url":"https://example.invalid/model.gguf","sha256":model_sha,"sizeBytes":model.len(),"ctx":4096}}
    }).to_string();
    let flow = format!(
        "{}\nsetup: {{path: setup.json, sha256: {}}}\n",
        include_str!("../../../../flows/examples/minimal-summary.flow.yaml"),
        hex_sha256(setup.as_bytes()),
    );
    let sha = hex_sha256(flow.as_bytes());
    let fixture = archive(vec![
        ("minimal-summary.flow.yaml", flow.as_bytes()),
        (
            "minimal-summary.tasks.yaml",
            include_bytes!("../../../../flows/tasks/minimal-summary.tasks.yaml"),
        ),
        ("prompts/minimal-summary.md", b"Summarize {{ user_input }}"),
        ("setup.json", setup.as_bytes()),
    ]);
    let (status, value) = send(&app, import_request(&token, fixture)).await;
    assert_eq!(status, StatusCode::OK, "{value}");
    let mut verified = false;
    for _ in 0..200 {
        let (status, value) = send(
            &app,
            request("GET", &format!("/api/flows/{sha}"), Some(&token), None),
        )
        .await;
        assert_eq!(status, StatusCode::OK, "{value}");
        if value["canStart"] == true {
            verified = true;
            break;
        }
        tokio::time::sleep(Duration::from_millis(20)).await;
    }
    assert!(verified, "stub model fixture did not verify");
    let start = json!({"requestId":START_ID,"flowSha256":sha,"input":"A short article.","recordToolCalls":true});
    let (status, started) = send(
        &app,
        request("POST", "/api/runs", Some(&token), Some(start)),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{started}");
    let view = wait_for_run(&app, &token, &started["id"]).await;
    assert_eq!(view["run"]["phase"], "succeeded", "{view}");
    assert_eq!(view["run"]["report"], "stub model response");
    let source = started["id"].as_str().unwrap();
    let replay = format!("/api/runs/{source}/replay");
    let (status, preview) = send(&app, request("GET", &replay, Some(&token), None)).await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(preview["models"][0]["sha256"], model_sha);
    assert_eq!(preview["models"][0]["ctx"], 4096);
    assert_eq!(preview["modelsReady"], true);
    assert!(!preview.to_string().contains(file.to_str().unwrap()));
    let start = || {
        json!({
            "requestId":uuid::Uuid::new_v4(), "flowSha256":sha,
            "installationSha256":preview["installationSha256"],
            "sourceJournalSha256":preview["journalSha256"]
        })
    };
    let (status, replayed) =
        send(&app, request("POST", &replay, Some(&token), Some(start()))).await;
    assert_eq!(status, StatusCode::OK, "{replayed}");
    let fresh = wait_for_run(&app, &token, &replayed["id"]).await;
    assert_eq!(fresh["run"]["phase"], "succeeded");
    assert!(
        fresh["run"]["report"].is_null(),
        "show reports only with verified comparisons"
    );
    let uri = format!("/api/runs/{}/comparison", replayed["id"].as_str().unwrap());
    let (status, result) = send(&app, request("GET", &uri, Some(&token), None)).await;
    assert_eq!(status, StatusCode::OK, "{result}");
    assert_eq!(result["sourceReport"], "stub model response");
    assert_eq!(result["replayReport"], "stub model response");
    assert_eq!(result["comparison"]["replay"]["modelCalls"], 1);
    assert_eq!(result["comparison"]["replay"]["tokensOut"], 4);
    fs::remove_file(file).unwrap();
    let (_, unavailable) = send(&app, request("GET", &replay, Some(&token), None)).await;
    assert_eq!(unavailable["modelsReady"], false);
    let (status, rejected) =
        send(&app, request("POST", &replay, Some(&token), Some(start()))).await;
    assert_eq!(status, StatusCode::CONFLICT);
    assert_eq!(rejected["error"]["code"], "REPLAY_MODELS");
}

fn copy_tree(source: &Path, destination: &Path) {
    fs::create_dir(destination).unwrap();
    fs::set_permissions(destination, fs::metadata(source).unwrap().permissions()).unwrap();
    for entry in fs::read_dir(source).unwrap().map(Result::unwrap) {
        let target = destination.join(entry.file_name());
        if entry.file_type().unwrap().is_dir() {
            copy_tree(&entry.path(), &target);
        } else if entry.file_type().unwrap().is_file() {
            fs::copy(entry.path(), target).unwrap();
        }
    }
}

async fn save_fixture_bearer(app: &Router, session: &str) {
    let (status, value) = send(
        app,
        request(
            "PUT",
            "/api/connections/fixture",
            Some(session),
            Some(json!({"mode":"bearer","url":FIXTURE_ENDPOINT,"token":"test-bearer-secret"})),
        ),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{value}");
    assert!(!value.to_string().contains("test-bearer-secret"));
}

#[tokio::test]
async fn check_tools_requires_the_current_selection_and_skips_unused_connections() {
    let dir = tempfile::tempdir().unwrap();
    let app = open(&dir.path().join("live"));
    let token = login(&app).await;
    save_fixture_bearer(&app, &token).await;
    let (sha, archive) = calculation_bundle(false, true, Some((FIXTURE_ENDPOINT, "bearer")), None);
    let (status, imported) = send(&app, import_request(&token, archive)).await;
    assert_eq!(status, StatusCode::OK, "{imported}");
    let view = format!("/api/flows/{sha}");
    let check = format!("{view}/check-tools");
    let (_, detail) = send(&app, request("GET", &view, Some(&token), None)).await;
    let selection = &detail["toolCheckIds"]["fixture"];
    assert_eq!(selection.as_str().unwrap().len(), 64);
    let body = json!({"name":"fixture","selection":selection});
    let (status, _) = send(&app, request("POST", &check, None, Some(body.clone()))).await;
    assert_eq!(status, StatusCode::UNAUTHORIZED);
    let mut override_url = body.clone();
    override_url["url"] = json!("https://different.example.invalid/mcp");
    let (status, _) = send(
        &app,
        request("POST", &check, Some(&token), Some(override_url)),
    )
    .await;
    assert_eq!(status, StatusCode::BAD_REQUEST);
    let (status, result) = send(
        &app,
        request("POST", &check, Some(&token), Some(body.clone())),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{result}");
    assert_eq!(result["issue"], "unused");
    assert_eq!(result["tools"], json!([]));
    assert!(!result.to_string().contains("test-bearer-secret"));
    assert!(!result.to_string().contains(FIXTURE_ENDPOINT));
    let (_, same) = send(&app, request("GET", &view, Some(&token), None)).await;
    assert_eq!(&same["toolCheckIds"]["fixture"], selection);
    assert_eq!(same["canStart"], true);
    save_fixture_bearer(&app, &token).await;
    let (status, _) = send(&app, request("POST", &check, Some(&token), Some(body))).await;
    assert_eq!(status, StatusCode::BAD_REQUEST);
    let (_, changed) = send(&app, request("GET", &view, Some(&token), None)).await;
    assert_ne!(&changed["toolCheckIds"]["fixture"], selection);
    let (_, history) = send(&app, request("GET", "/api/runs", Some(&token), None)).await;
    assert_eq!(history["runs"], json!([]));
}

#[tokio::test]
async fn cold_resume_uses_the_original_manual_generation_and_refuses_a_replacement() {
    let dir = tempfile::tempdir().unwrap();
    let live = dir.path().join("live");
    let app = open(&live);
    let token = login(&app).await;
    save_fixture_bearer(&app, &token).await;
    let (sha, archive) = calculation_bundle(false, true, Some((FIXTURE_ENDPOINT, "bearer")), None);
    let (status, imported) = send(&app, import_request(&token, archive)).await;
    assert_eq!(status, StatusCode::OK, "{imported}");
    let start = json!({
        "requestId": START_ID,
        "flowSha256": sha,
        "input": r#"{"left":"39.99","right":"40.10","budget":"80"}"#,
    });
    let (status, started) = send(
        &app,
        request("POST", "/api/runs", Some(&token), Some(start)),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{started}");
    let id = started["id"].as_str().unwrap();
    let uri = format!("/api/runs/{id}");
    let action = format!("{uri}/action");
    wait_for_pause(&app, &token, &uri).await;

    // Copy the durable, parked run into two independent host roots. Each
    // reopened host has a fresh worker registry but the same persisted pins.
    let same = dir.path().join("same");
    let changed = dir.path().join("changed");
    copy_tree(&live, &same);
    copy_tree(&live, &changed);
    let identity_path = Path::new("run-identities").join(id);
    let identity = fs::read_to_string(changed.join(&identity_path)).unwrap();
    assert!(!identity.contains("test-bearer-secret"));
    let (status, value) = send(
        &app,
        request(
            "POST",
            &action,
            Some(&token),
            Some(json!({"action":"cancel"})),
        ),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{value}");
    let terminal = wait_for_run(&app, &token, &started["id"]).await;
    assert_eq!(terminal["run"]["error"], "Cancelled.");
    assert_eq!(terminal["run"]["canResume"], false);
    drop(app);

    // Simulate loss of a worker after saving its recoverable snapshot.
    fs::write(
        same.join("trollm/runs")
            .join(id)
            .join(trollm_uniffi::run::WORKER_FAILURE_FILE),
        br#"{"reason":"synthetic interrupted worker"}"#,
    )
    .unwrap();
    let app = open(&same);
    let token = login(&app).await;
    let (_, view) = send(&app, request("GET", &uri, Some(&token), None)).await;
    assert_eq!(view["run"]["phase"], "failed");
    assert_eq!(view["run"]["workerActive"], false);
    assert_eq!(view["run"]["canResume"], true);
    let resume = json!({"action":"resume"});
    let (status, value) = send(
        &app,
        request("POST", &action, Some(&token), Some(resume.clone())),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{value}");
    assert_eq!(
        wait_for_run(&app, &token, &started["id"]).await["run"]["phase"],
        "succeeded"
    );

    let app = open(&changed);
    let token = login(&app).await;
    let removed = request("DELETE", "/api/connections/fixture", Some(&token), None);
    assert_eq!(send(&app, removed).await.0, StatusCode::OK);
    let (status, value) = send(
        &app,
        request("POST", &action, Some(&token), Some(resume.clone())),
    )
    .await;
    assert_eq!(status, StatusCode::CONFLICT);
    assert_eq!(value["error"]["code"], "RUN_CREDENTIALS_CHANGED");

    // Saving the same bytes again still establishes a new credential identity.
    save_fixture_bearer(&app, &token).await;
    let (status, value) = send(
        &app,
        request("POST", &action, Some(&token), Some(resume.clone())),
    )
    .await;
    assert_eq!(status, StatusCode::CONFLICT);
    assert_eq!(value["error"]["code"], "RUN_CREDENTIALS_CHANGED");
    let (_, view) = send(&app, request("GET", &uri, Some(&token), None)).await;
    assert_eq!(view["run"]["phase"], "paused");
    assert_eq!(view["run"]["workerActive"], false);
    assert_eq!(view["run"]["canResume"], false);

    fs::remove_file(changed.join(identity_path)).unwrap();
    let (status, value) = send(&app, request("POST", &action, Some(&token), Some(resume))).await;
    assert_eq!(status, StatusCode::CONFLICT);
    assert_eq!(value["error"]["code"], "RUN_IDENTITY_UNAVAILABLE");
}

#[tokio::test]
async fn configured_public_endpoint_starts_and_resumes_without_the_saved_bearer() {
    const PUBLIC_ENDPOINT: &str = "https://public.example.invalid/mcp";
    let dir = tempfile::tempdir().unwrap();
    let live = dir.path().join("live");
    let app = open(&live);
    let token = login(&app).await;
    save_fixture_bearer(&app, &token).await;
    let (sha, archive) =
        calculation_bundle(false, true, Some((PUBLIC_ENDPOINT, "anonymous")), None);
    let (status, imported) = send(&app, import_request(&token, archive)).await;
    assert_eq!(status, StatusCode::OK, "{imported}");
    let (status, details) = send(
        &app,
        request("GET", &format!("/api/flows/{sha}"), Some(&token), None),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{details}");
    assert_eq!(details["canStart"], true);
    assert_eq!(
        details["connections"],
        json!([{
            "name":"fixture", "url":PUBLIC_ENDPOINT, "mode":"anonymous", "connected":true,
            "pending":false, "status":"No sign-in required",
        }])
    );
    let (status, started) = send(
        &app,
        request(
            "POST",
            "/api/runs",
            Some(&token),
            Some(json!({
                "requestId": START_ID, "flowSha256": sha,
                "input": r#"{"left":"39.99","right":"40.10","budget":"80"}"#,
            })),
        ),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{started}");
    let id = started["id"].as_str().unwrap();
    let uri = format!("/api/runs/{id}");
    let action = format!("{uri}/action");
    wait_for_pause(&app, &token, &uri).await;

    let reopened = dir.path().join("reopened");
    copy_tree(&live, &reopened);
    let (status, _) = send(
        &app,
        request(
            "POST",
            &action,
            Some(&token),
            Some(json!({"action":"cancel"})),
        ),
    )
    .await;
    assert_eq!(status, StatusCode::OK);
    wait_for_run(&app, &token, &started["id"]).await;
    let identity_path = reopened.join("run-identities").join(id);
    let configuration_path = reopened
        .join("trollm/runs")
        .join(id)
        .join(trollm_uniffi::configuration::CONFIGURATION_FILE);
    let identity: Value = serde_json::from_slice(&fs::read(&identity_path).unwrap()).unwrap();
    let configuration: Value =
        serde_json::from_slice(&fs::read(&configuration_path).unwrap()).unwrap();
    assert_eq!(
        identity["connections"],
        json!({"fixture":{
            "url":PUBLIC_ENDPOINT, "authentication":{"mode":"anonymous"},
        }})
    );
    assert_eq!(
        configuration["connections"]["fixture"]["url"],
        PUBLIC_ENDPOINT
    );

    let app = open(&reopened);
    let token = login(&app).await;
    let (status, saved) = send(&app, request("GET", "/api/connections", Some(&token), None)).await;
    assert_eq!(status, StatusCode::OK, "{saved}");
    assert_eq!(saved["connections"][0]["mode"], "bearer");
    assert_eq!(saved["connections"][0]["url"], FIXTURE_ENDPOINT);

    let resume = json!({"action":"resume"});
    let installed_registry = reopened
        .join("trollm/bundles")
        .join(&sha)
        .join("direct-calculation.tasks.yaml");
    let verified_registry = fs::read(&installed_registry).unwrap();
    fs::write(&installed_registry, b"corrupt bundle member").unwrap();
    let (status, history) = send(&app, request("GET", "/api/runs", Some(&token), None)).await;
    assert_eq!(status, StatusCode::OK, "{history}");
    assert_eq!(history["runs"][0]["id"], id);
    assert_eq!(history["runs"][0]["canResume"], true);
    let (status, value) = send(
        &app,
        request("POST", &action, Some(&token), Some(resume.clone())),
    )
    .await;
    assert_eq!(status, StatusCode::CONFLICT);
    assert_eq!(value["error"]["code"], "RUN_IDENTITY_UNAVAILABLE");
    fs::write(&installed_registry, verified_registry).unwrap();

    for (pins, endpoints) in [
        (json!({}), json!({})),
        (
            json!({"fixture":{"url":FIXTURE_ENDPOINT,"authentication":{"mode":"anonymous"}}}),
            json!({"fixture":{"url":FIXTURE_ENDPOINT}}),
        ),
        (
            json!({"fixture":{"url":PUBLIC_ENDPOINT,"authentication":{"mode":"bearer","id":START_ID}}}),
            configuration["connections"].clone(),
        ),
    ] {
        let mut bad_identity = identity.clone();
        let mut bad_configuration = configuration.clone();
        bad_identity["connections"] = pins;
        bad_configuration["connections"] = endpoints;
        fs::write(&identity_path, bad_identity.to_string()).unwrap();
        fs::write(&configuration_path, bad_configuration.to_string()).unwrap();
        let (status, value) = send(
            &app,
            request("POST", &action, Some(&token), Some(resume.clone())),
        )
        .await;
        assert_eq!(status, StatusCode::CONFLICT);
        assert_eq!(value["error"]["code"], "RUN_IDENTITY_UNAVAILABLE");
    }

    fs::write(&identity_path, identity.to_string()).unwrap();
    fs::write(&configuration_path, configuration.to_string()).unwrap();
    let (status, value) = send(&app, request("POST", &action, Some(&token), Some(resume))).await;
    assert_eq!(status, StatusCode::OK, "{value}");
    assert_eq!(
        wait_for_run(&app, &token, &started["id"]).await["run"]["phase"],
        "succeeded"
    );
}

#[cfg(feature = "bitnet")]
#[tokio::test]
#[ignore = "requires TROLLM_TEST_BITNET_MODEL and TROLLM_TEST_BITNET_BUNDLE"]
async fn desktop_import_verifies_the_pinned_bitnet_file_and_generates_prose() {
    use std::os::unix::fs::OpenOptionsExt;
    use std::time::Instant;

    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("desktop");
    let app = open(&path);
    let token = login(&app).await;
    let (_, bootstrap) = send(&app, request("GET", "/api/bootstrap", None, None)).await;
    assert_eq!(bootstrap["backend"], "bitnet");
    let bytes = fs::read(std::env::var_os("TROLLM_TEST_BITNET_BUNDLE").unwrap()).unwrap();
    let (status, imported) = send(&app, import_request(&token, bytes)).await;
    assert_eq!(status, StatusCode::OK, "{imported}");
    let sha = imported["flow"]["sha256"].as_str().unwrap();
    let url = format!("/api/flows/{sha}");
    let (_, detail) = send(&app, request("GET", &url, Some(&token), None)).await;
    let model = &detail["models"][0];
    assert_eq!(model["status"], "missing");
    assert_eq!(model["slot"], "reasoner");
    let hash = model["sha256"].as_str().unwrap();
    let size = model["sizeBytes"].as_u64().unwrap();
    // Use a private, independent cache. The real transfer verifier rehashes this
    // pre-provisioned file before either readiness or a configured run can succeed.
    let mut weights =
        fs::File::open(std::env::var_os("TROLLM_TEST_BITNET_MODEL").unwrap()).unwrap();
    let file = path.join("models").join(format!("{hash}-{size}.gguf"));
    let mut cached = fs::OpenOptions::new()
        .create_new(true)
        .write(true)
        .mode(0o600)
        .open(file)
        .unwrap();
    assert_eq!(std::io::copy(&mut weights, &mut cached).unwrap(), size);
    drop(cached);
    let limit = Instant::now() + Duration::from_secs(180);
    loop {
        let (_, detail) = send(&app, request("GET", &url, Some(&token), None)).await;
        if detail["canStart"] == true {
            break;
        }
        assert!(
            detail["models"][0]["error"].is_null() && Instant::now() < limit,
            "{detail}"
        );
        tokio::time::sleep(Duration::from_millis(100)).await;
    }

    let (status, start) = send(&app, request("POST", "/api/runs", Some(&token),
        Some(json!({"requestId":START_ID,"flowSha256":sha,"input":"The receipt is 80.09 and the budget is 80.00. Is it over budget? Answer yes or no."})))).await;
    assert_eq!(status, StatusCode::OK, "{start}");
    let id = start["id"].as_str().unwrap();
    let detail = format!("/api/runs/{id}?after=0");
    let limit = Instant::now() + Duration::from_secs(180);
    loop {
        let (_, view) = send(&app, request("GET", &detail, Some(&token), None)).await;
        if view["run"]["workerActive"] == false {
            assert_eq!(view["run"]["phase"], "succeeded", "{view}");
            assert!(view["run"]["report"]
                .as_str()
                .is_some_and(|s| !s.trim().is_empty()));
            break;
        }
        assert!(Instant::now() < limit, "{view}");
        tokio::time::sleep(Duration::from_millis(100)).await;
    }
    let run = path.join("trollm/runs").join(id);
    let config: Value =
        serde_json::from_slice(&fs::read(run.join("configuration.json")).unwrap()).unwrap();
    assert_eq!(config["models"]["reasoner"]["engine"], "bitnet");
    assert_eq!(config["models"]["reasoner"]["sha256"], hash);
    let call = fs::read_to_string(run.join("events.jsonl"))
        .unwrap()
        .lines()
        .map(|s| serde_json::from_str::<Value>(s).unwrap())
        .find(|v| v["type"] == "model_call")
        .unwrap();
    assert_eq!(call["diagnostics"]["settings"]["engine"], "bitnet-i2s");
    assert!(
        call.get("modelIo").is_none(),
        "desktop must keep optional receipts off"
    );
}

#[tokio::test]
async fn active_revision_is_an_authenticated_exact_manifest_choice() {
    let base = tempfile::tempdir().unwrap();
    let app = open(&base.path().join("data"));
    let token = login(&app).await;
    let starter = fs::read(starters().join("text-summary.tar")).unwrap();
    let doc = trollm_flow::editor::open(&starter).unwrap();
    let id = "personal-1234567890abcdef1234567890abcdef";
    let first = doc.export(id, &doc.settings).unwrap();
    let copy = trollm_flow::editor::open(&first).unwrap();
    let mut change = copy.settings.clone();
    change.before = "Only dates\n".into();
    let second = copy.export(id, &change).unwrap();
    let (status, one) = send(&app, import_request(&token, first)).await;
    assert_eq!(status, StatusCode::OK, "{one}");
    let (status, two) = send(&app, import_request(&token, second)).await;
    assert_eq!(status, StatusCode::OK, "{two}");
    let sha = two["flow"]["sha256"].as_str().unwrap();
    let endpoint = format!("/api/flows/{sha}/activate");
    let selection =
        |source: &Value| Some(json!({"installationSha256":source["flow"]["installationSha256"]}));
    assert_eq!(
        send(&app, request("POST", &endpoint, None, selection(&two)))
            .await
            .0,
        StatusCode::UNAUTHORIZED
    );
    assert_eq!(
        send(
            &app,
            request("POST", &endpoint, Some(&token), selection(&one))
        )
        .await
        .0,
        StatusCode::BAD_REQUEST
    );
    let active = |body: &Value| {
        body["revisions"]
            .as_array()
            .unwrap()
            .iter()
            .filter(|r| r["active"] == true)
            .map(|r| r["flowSha256"].clone())
            .collect::<Vec<_>>()
    };
    let list = || request("GET", "/api/flows", Some(&token), None);
    assert_eq!(
        active(&send(&app, list()).await.1),
        [one["flow"]["sha256"].clone()]
    );
    assert_eq!(
        send(
            &app,
            request("POST", &endpoint, Some(&token), selection(&two))
        )
        .await
        .0,
        StatusCode::OK
    );
    assert_eq!(
        active(&send(&app, list()).await.1),
        [two["flow"]["sha256"].clone()]
    );
    let original = one["flow"]["sha256"].as_str().unwrap();
    assert_eq!(
        send(
            &app,
            request("GET", &format!("/api/flows/{original}"), Some(&token), None)
        )
        .await
        .0,
        StatusCode::OK
    );
}

#[path = "http/replay.rs"]
mod replay;
