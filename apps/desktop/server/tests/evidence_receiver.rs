//! The app-facing receiver accepts an explicitly shared immutable object and serves no raw reads.
use axum::body::Body;
use axum::http::{Method, Request, StatusCode};
use axum::Router;
use serde_json::json;
use sha2::{Digest, Sha256};
use std::fs;
use std::os::unix::fs::PermissionsExt;
use tempfile::tempdir;
use tower::ServiceExt;
use trollm_desktop::evidence_receiver::{router, MAX_RECEIPT};

const TOKEN: &str = "example-offline-private-workspace-token-for-tests";
const PHASE_METRICS: &[u8] = include_bytes!("fixtures/android-phase-metrics-v1.json");

fn bytes() -> Vec<u8> {
    serde_json::to_vec(&json!({
        "format":"trollm.android-diagnostic.v1",
        "runId":"dafcefed-2ae8-48f2-8073-b563dad943a1",
        "flowSha256":"a".repeat(64),"level":"receipts","modelCalls":[]
    }))
    .unwrap()
}

async fn send(
    app: &Router,
    method: Method,
    digest: &str,
    body: &[u8],
    bearer: Option<&str>,
) -> StatusCode {
    let mut request = Request::builder()
        .method(method)
        .uri(format!("/v1/evidence/{digest}"))
        .header("content-type", "application/json");
    if let Some(t) = bearer {
        request = request.header("authorization", format!("Bearer {t}"));
    }
    app.clone()
        .oneshot(request.body(Body::from(body.to_owned())).unwrap())
        .await
        .unwrap()
        .status()
}

#[tokio::test]
async fn authenticated_retry_survives_restart_and_storage_pressure() {
    let base = tempdir().unwrap();
    let auth = base.path().join("credential");
    fs::write(&auth, format!("{TOKEN}\n")).unwrap();
    let root = base.path().join("evidence");
    let original = bytes();
    let sha = format!("{:x}", Sha256::digest(&original));
    let app = router(&root, &auth, original.len() as u64).unwrap();
    assert!(router(&root, &auth, 1000).is_err());
    assert_eq!(
        send(&app, Method::PUT, &sha, &original, None).await,
        StatusCode::UNAUTHORIZED
    );
    assert_eq!(
        send(&app, Method::PUT, &"1".repeat(64), &original, Some(TOKEN)).await,
        StatusCode::UNPROCESSABLE_ENTITY
    );
    let (one, two) = tokio::join!(
        send(&app, Method::PUT, &sha, &original, Some(TOKEN)),
        send(&app, Method::PUT, &sha, &original, Some(TOKEN))
    );
    assert!(matches!(
        (one, two),
        (StatusCode::CREATED, StatusCode::OK) | (StatusCode::OK, StatusCode::CREATED)
    ));
    assert_eq!(
        send(&app, Method::GET, &sha, &[], Some(TOKEN)).await,
        StatusCode::METHOD_NOT_ALLOWED
    );
    let retained = root.join(format!("{sha}.json"));
    assert_eq!(fs::read(&retained).unwrap(), original);
    assert_eq!(
        fs::metadata(&retained).unwrap().permissions().mode() & 0o777,
        0o600
    );
    let mut different = original.clone();
    different.push(b' ');
    let other = format!("{:x}", Sha256::digest(&different));
    assert_eq!(
        send(&app, Method::PUT, &other, &different, Some(TOKEN)).await,
        StatusCode::INSUFFICIENT_STORAGE
    );
    drop(app);
    fs::write(root.join(".uploading"), b"incomplete").unwrap();
    let reopened = router(&root, &auth, original.len() as u64).unwrap();
    assert!(!root.join(".uploading").exists());
    assert_eq!(
        send(&reopened, Method::PUT, &sha, &original, Some(TOKEN)).await,
        StatusCode::OK
    );
    fs::write(&retained, vec![b'x'; original.len()]).unwrap();
    assert_eq!(
        send(&reopened, Method::PUT, &sha, &original, Some(TOKEN)).await,
        StatusCode::SERVICE_UNAVAILABLE
    );
}

#[tokio::test]
async fn rejects_ambiguous_or_oversized_content_and_accepts_no_arbitrary_format() {
    let dir = tempdir().unwrap();
    let auth = dir.path().join("cred");
    fs::write(&auth, TOKEN).unwrap();
    let app = router(&dir.path().join("archive"), &auth, MAX_RECEIPT as u64).unwrap();
    for raw in [
        br#"{"format":"other"}"#.to_vec(),
        br#"{"format":"trollm.case-results.v1","format":"other"}"#.to_vec(),
        b"no".to_vec(),
    ] {
        let sha = format!("{:x}", Sha256::digest(&raw));
        assert_eq!(
            send(&app, Method::PUT, &sha, &raw, Some(TOKEN)).await,
            StatusCode::BAD_REQUEST
        );
    }
    assert_eq!(
        send(
            &app,
            Method::PUT,
            &"f".repeat(64),
            &vec![b'x'; MAX_RECEIPT + 1],
            Some(TOKEN)
        )
        .await,
        StatusCode::PAYLOAD_TOO_LARGE
    );
}

#[tokio::test]
async fn phase_metrics_are_retained_unchanged_and_queue_only_numeric_mlflow() {
    let dir = tempdir().unwrap();
    let token = dir.path().join("credential");
    fs::write(&token, TOKEN).unwrap();
    let root = dir.path().join("private");
    let app = trollm_desktop::evidence_receiver::router_with_destinations(
        &root,
        &token,
        100000,
        &["mlflow", "evalhub"],
    )
    .unwrap();
    let sha = format!("{:x}", Sha256::digest(PHASE_METRICS));
    assert_eq!(
        send(&app, Method::PUT, &sha, PHASE_METRICS, Some(TOKEN)).await,
        StatusCode::CREATED
    );
    assert_eq!(
        fs::read(root.join(format!("{sha}.json"))).unwrap(),
        PHASE_METRICS
    );
    assert_eq!(fs::read_dir(root.join("queue")).unwrap().count(), 0);
    for (target, content, expected) in [
        ("evalhub", false, StatusCode::UNPROCESSABLE_ENTITY),
        ("mlflow", true, StatusCode::UNPROCESSABLE_ENTITY),
        ("mlflow", false, StatusCode::ACCEPTED),
        ("mlflow", false, StatusCode::OK),
    ] {
        let request = Request::builder()
            .method("POST")
            .uri(format!("/v1/evidence/{sha}/deliveries/{target}"))
            .header("authorization", format!("Bearer {TOKEN}"))
            .header("content-type", "application/json")
            .body(Body::from(
                json!({"includeReviewedContent":content}).to_string(),
            ))
            .unwrap();
        assert_eq!(
            app.clone().oneshot(request).await.unwrap().status(),
            expected
        );
    }
    let queue = root.join("queue");
    assert_eq!(fs::read_dir(&queue).unwrap().count(), 1);
    let intent: serde_json::Value =
        serde_json::from_slice(&fs::read(queue.join(format!("{sha}.mlflow.json"))).unwrap())
            .unwrap();
    assert_eq!(intent["includeReviewedContent"], false);

    let source = std::str::from_utf8(PHASE_METRICS).unwrap();
    let escaped = source.replace("trollm.android-phase-", r"trollm.\u0061ndroid-phase-");
    assert_ne!(escaped, source);
    let escaped_sha = format!("{:x}", Sha256::digest(escaped.as_bytes()));
    assert_eq!(
        send(
            &app,
            Method::PUT,
            &escaped_sha,
            escaped.as_bytes(),
            Some(TOKEN)
        )
        .await,
        StatusCode::CREATED
    );
    let signed_zero = source.replacen(r#""trackId": 0"#, r#""trackId": -0"#, 1);
    assert_ne!(signed_zero, source);
    let zero_sha = format!("{:x}", Sha256::digest(signed_zero.as_bytes()));
    assert_eq!(
        send(
            &app,
            Method::PUT,
            &zero_sha,
            signed_zero.as_bytes(),
            Some(TOKEN)
        )
        .await,
        StatusCode::BAD_REQUEST
    );
}

#[tokio::test]
async fn malformed_phase_metrics_never_enter_immutable_storage() {
    let dir = tempdir().unwrap();
    let auth = dir.path().join("cred");
    fs::write(&auth, TOKEN).unwrap();
    let root = dir.path().join("archive");
    let app = router(&root, &auth, MAX_RECEIPT as u64).unwrap();
    let source = std::str::from_utf8(PHASE_METRICS).unwrap();
    for (field, replacement) in [
        (
            "\"traceSha256\":",
            "\"prompt\":\"private\",\"traceSha256\":",
        ),
        (
            "\"receiptSeq\": null",
            "\"receiptSeq\": null, \"receiptSeq\": null",
        ),
        ("\"receiptSeq\": null,", ""),
        (
            "\"markerThread\": {",
            "\"markerThread\": {\"path\":\"private\",",
        ),
        (
            "\"coveredNs\": null",
            "\"coveredNs\": null, \"coveredNs\": null",
        ),
        (
            "\"durationNs\": 60000000",
            "\"durationNs\": 9007199254740992",
        ),
        ("\"durationNs\": 60000000", "\"durationNs\": 60000000.0"),
        ("\"seq\": 4", "\"seq\": true"),
        ("\"seq\": 4", "\"seq\": 0"),
        ("\"matched\": 1", "\"matched\": 0"),
        ("\"absent\": 2", "\"absent\": 768"),
        ("\"phase\": null", "\"phase\": \"prefill\""),
        ("\"receiptSeq\": null", "\"receiptSeq\": 5"),
        ("\"railEnergy\": true", "\"railEnergy\": false"),
        (
            "\"observedRunningNs\": 34000000",
            "\"observedRunningNs\": 60000001",
        ),
        (
            "\"observedRunningNs\": 80000000",
            "\"observedRunningNs\": 33999999",
        ),
        ("\"overlapSliceCount\": 3", "\"overlapSliceCount\": 1"),
        (
            "\"overlapSliceCount\": 3",
            "\"overlapSliceCount\": 80000001",
        ),
        ("\"trackId\": 1", "\"trackId\": 0"),
        ("\"trackId\": 1", "\"trackId\": 4294967296"),
        ("\"coveredNs\": 50000000", "\"coveredNs\": 60000001"),
        ("\"energyDeltaUj\": null", "\"energyDeltaUj\": 0"),
        (
            "\"energyDeltaUj\": 28",
            "\"energyDeltaUj\": 9007199254740992",
        ),
    ] {
        let raw = source.replacen(field, replacement, 1);
        assert_ne!(raw, source);
        let sha = format!("{:x}", Sha256::digest(raw.as_bytes()));
        assert_eq!(
            send(&app, Method::PUT, &sha, raw.as_bytes(), Some(TOKEN)).await,
            StatusCode::BAD_REQUEST,
            "accepted mutation of {field}"
        );
        assert!(!root.join(format!("{sha}.json")).exists());
    }
    let mut doc: serde_json::Value = serde_json::from_slice(PHASE_METRICS).unwrap();
    let mut repeated = doc.clone();
    repeated["coverage"]["matched"] = json!(2);
    repeated["phases"] = json!([doc["phases"][0], doc["phases"][0]]);
    doc["coverage"] = json!([1, 2, 0, 0]);
    let mut oversized = PHASE_METRICS.to_vec();
    oversized.resize(1024 * 1024 + 1, b' ');
    for raw in [
        serde_json::to_vec(&repeated).unwrap(),
        serde_json::to_vec(&doc).unwrap(),
        oversized,
    ] {
        let sha = format!("{:x}", Sha256::digest(&raw));
        assert_eq!(
            send(&app, Method::PUT, &sha, &raw, Some(TOKEN)).await,
            StatusCode::BAD_REQUEST
        );
        assert!(!root.join(format!("{sha}.json")).exists());
    }
    doc["coverage"] = json!({"matched":0,"absent":3,"ambiguous":0,"unfinished":0});
    doc["phases"] = json!([]);
    let coverage_only = serde_json::to_vec(&doc).unwrap();
    let sha = format!("{:x}", Sha256::digest(&coverage_only));
    assert_eq!(
        send(&app, Method::PUT, &sha, &coverage_only, Some(TOKEN)).await,
        StatusCode::CREATED
    );
}

#[tokio::test]
async fn device_model_check_keeps_its_local_scorer_even_if_a_case_pack_is_attached() {
    let dir = tempdir().unwrap();
    let token = dir.path().join("credential");
    fs::write(&token, TOKEN).unwrap();
    let root = dir.path().join("private");
    let app = trollm_desktop::evidence_receiver::router_with_destinations(
        &root,
        &token,
        100000,
        &["mlflow", "evalhub"],
    )
    .unwrap();
    let mut doc: serde_json::Value = serde_json::from_slice(&bytes()).unwrap();
    doc["modelCheck"] = json!({"format":"trollm.android-model-check.v1"});
    doc["casePackSha256"] = json!("2".repeat(64));
    let raw = serde_json::to_vec(&doc).unwrap();
    let sha = format!("{:x}", Sha256::digest(&raw));
    assert_eq!(
        send(&app, Method::PUT, &sha, &raw, Some(TOKEN)).await,
        StatusCode::CREATED
    );
    for (target, expected, queued) in [
        ("evalhub", StatusCode::UNPROCESSABLE_ENTITY, 0),
        ("mlflow", StatusCode::ACCEPTED, 1),
    ] {
        let request = Request::builder()
            .method("POST")
            .uri(format!("/v1/evidence/{sha}/deliveries/{target}"))
            .header("authorization", format!("Bearer {TOKEN}"))
            .header("content-type", "application/json")
            .body(Body::from(r#"{"includeReviewedContent":false}"#))
            .unwrap();
        assert_eq!(
            app.clone().oneshot(request).await.unwrap().status(),
            expected
        );
        assert_eq!(fs::read_dir(root.join("queue")).unwrap().count(), queued);
    }
}

#[tokio::test]
async fn upload_does_not_imply_delivery_and_raw_sharing_has_its_own_intent() {
    let dir = tempdir().unwrap();
    let token = dir.path().join("credential");
    fs::write(&token, TOKEN).unwrap();
    let root = dir.path().join("private");
    let app = trollm_desktop::evidence_receiver::router_with_destinations(
        &root,
        &token,
        100000,
        &["mlflow", "evalhub"],
    )
    .unwrap();
    let all = bytes();
    let sha = format!("{:x}", Sha256::digest(&all));
    let queue = |target: &str, content: bool| {
        let req = Request::builder()
            .method("POST")
            .uri(format!("/v1/evidence/{sha}/deliveries/{target}"))
            .header("content-type", "application/json")
            .header("authorization", format!("Bearer {TOKEN}"))
            .body(Body::from(
                json!({"includeReviewedContent":content}).to_string(),
            ))
            .unwrap();
        app.clone().oneshot(req)
    };
    assert_eq!(
        queue("mlflow", false).await.unwrap().status(),
        StatusCode::NOT_FOUND
    );
    assert_eq!(
        send(&app, Method::PUT, &sha, &all, Some(TOKEN)).await,
        StatusCode::CREATED
    );
    assert_eq!(fs::read_dir(root.join("queue")).unwrap().count(), 0);
    assert_eq!(
        queue("mlflow", false).await.unwrap().status(),
        StatusCode::ACCEPTED
    );
    assert_eq!(
        queue("mlflow", false).await.unwrap().status(),
        StatusCode::OK
    );
    assert_eq!(
        queue("mlflow", true).await.unwrap().status(),
        StatusCode::UNPROCESSABLE_ENTITY
    );
    assert_eq!(
        queue("evalhub", false).await.unwrap().status(),
        StatusCode::UNPROCESSABLE_ENTITY
    );
    assert_eq!(
        queue("training", true).await.unwrap().status(),
        StatusCode::NOT_FOUND
    );
    assert_eq!(fs::read_dir(root.join("queue")).unwrap().count(), 1);
    let status = || {
        let request = Request::builder()
            .uri(format!("/v1/evidence/{sha}/deliveries/mlflow"))
            .header("authorization", format!("Bearer {TOKEN}"))
            .body(Body::empty())
            .unwrap();
        app.clone().oneshot(request)
    };
    let before = status().await.unwrap();
    assert_eq!(before.status(), StatusCode::OK);
    let json: serde_json::Value = serde_json::from_slice(
        &axum::body::to_bytes(before.into_body(), 4096)
            .await
            .unwrap(),
    )
    .unwrap();
    assert_eq!(json["status"], "queued");
    fs::create_dir(root.join("state")).unwrap();
    let name = format!("{sha}.mlflow.json");
    let intent: serde_json::Value =
        serde_json::from_slice(&fs::read(root.join("queue").join(&name)).unwrap()).unwrap();
    let intent_sha = format!("{:x}", Sha256::digest(serde_json::to_vec(&intent).unwrap()));
    let state = root.join("state").join(&name);
    fs::write(
        &state,
        serde_json::to_vec(
            &json!({"format":"trollm.delivery-state.v1","state":"completed",
        "intentSha256":intent_sha,"requestSha256":"d".repeat(64),"remoteId":"trial-123"}),
        )
        .unwrap(),
    )
    .unwrap();
    fs::set_permissions(&state, fs::Permissions::from_mode(0o600)).unwrap();
    let completed = status().await.unwrap();
    let body: serde_json::Value = serde_json::from_slice(
        &axum::body::to_bytes(completed.into_body(), 4096)
            .await
            .unwrap(),
    )
    .unwrap();
    assert_eq!(
        body,
        json!({"status":"completed","target":"mlflow","sha256":sha,"remoteId":"trial-123"})
    );
    let mut reviewed: serde_json::Value = serde_json::from_slice(&all).unwrap();
    reviewed["level"] = json!("content");
    reviewed["journals"] = json!({"main":{}, "proxy":{}});
    let raw = serde_json::to_vec(&reviewed).unwrap();
    let h = format!("{:x}", Sha256::digest(&raw));
    assert_eq!(
        send(&app, Method::PUT, &h, &raw, Some(TOKEN)).await,
        StatusCode::CREATED
    );
    let req = Request::builder()
        .method("POST")
        .uri(format!("/v1/evidence/{h}/deliveries/mlflow"))
        .header("authorization", format!("Bearer {TOKEN}"))
        .header("content-type", "application/json")
        .body(Body::from(r#"{"includeReviewedContent":true}"#))
        .unwrap();
    assert_eq!(
        app.clone().oneshot(req).await.unwrap().status(),
        StatusCode::ACCEPTED
    );
    assert!(root
        .join("queue")
        .join(format!("{h}.mlflow-content.json"))
        .is_file());
}

const FROZEN_METRICS: &[u8] = include_bytes!("fixtures/frozen-session-metrics-v1.json");

async fn delivery(
    app: &Router,
    method: Method,
    sha: &str,
    target: &str,
    content: bool,
    authorized: bool,
) -> axum::response::Response {
    let mut request = Request::builder()
        .method(method)
        .uri(format!("/v1/evidence/{sha}/deliveries/{target}"))
        .header("content-type", "application/json");
    if authorized {
        request = request.header("authorization", format!("Bearer {TOKEN}"));
    }
    app.clone()
        .oneshot(
            request
                .body(Body::from(
                    json!({"includeReviewedContent":content}).to_string(),
                ))
                .unwrap(),
        )
        .await
        .unwrap()
}

#[tokio::test]
async fn frozen_metrics_require_authenticated_custody_and_numeric_mlflow_authorization() {
    let dir = tempdir().unwrap();
    let token = dir.path().join("credential");
    fs::write(&token, TOKEN).unwrap();
    let root = dir.path().join("private");
    let app = trollm_desktop::evidence_receiver::router_with_destinations(
        &root,
        &token,
        100000,
        &["mlflow", "evalhub", "evalhub-recorded"],
    )
    .unwrap();
    let sha = format!("{:x}", Sha256::digest(FROZEN_METRICS));

    assert_eq!(
        send(&app, Method::PUT, &sha, FROZEN_METRICS, None).await,
        StatusCode::UNAUTHORIZED
    );
    assert_eq!(
        send(
            &app,
            Method::PUT,
            &"1".repeat(64),
            FROZEN_METRICS,
            Some(TOKEN)
        )
        .await,
        StatusCode::UNPROCESSABLE_ENTITY
    );
    assert_eq!(
        send(&app, Method::PUT, &sha, FROZEN_METRICS, Some(TOKEN)).await,
        StatusCode::CREATED
    );
    assert_eq!(
        fs::read(root.join(format!("{sha}.json"))).unwrap(),
        FROZEN_METRICS
    );
    assert_eq!(
        send(&app, Method::GET, &sha, &[], Some(TOKEN)).await,
        StatusCode::METHOD_NOT_ALLOWED
    );
    assert_eq!(fs::read_dir(root.join("queue")).unwrap().count(), 0);

    for (target, content, authorized, expected) in [
        ("mlflow", false, false, StatusCode::UNAUTHORIZED),
        ("evalhub", false, true, StatusCode::UNPROCESSABLE_ENTITY),
        (
            "evalhub-recorded",
            false,
            true,
            StatusCode::UNPROCESSABLE_ENTITY,
        ),
        ("mlflow", true, true, StatusCode::UNPROCESSABLE_ENTITY),
        ("mlflow", false, true, StatusCode::ACCEPTED),
        ("mlflow", false, true, StatusCode::OK),
    ] {
        assert_eq!(
            delivery(&app, Method::POST, &sha, target, content, authorized)
                .await
                .status(),
            expected
        );
    }
    assert_eq!(fs::read_dir(root.join("queue")).unwrap().count(), 1);
    assert!(root
        .join("queue")
        .join(format!("{sha}.mlflow.json"))
        .is_file());
    let golden: serde_json::Value = serde_json::from_slice(FROZEN_METRICS).unwrap();
    let pin = golden["casePackSha256"].as_str().unwrap();
    let quoted = format!(r#""casePackSha256":"{pin}""#);
    let escaped = format!(
        r#""casePackSha256":"\u{:04x}{}""#,
        pin.as_bytes()[0],
        &pin[1..]
    );
    let bytes = std::str::from_utf8(FROZEN_METRICS)
        .unwrap()
        .replacen(&quoted, &escaped, 1);
    assert_ne!(bytes.as_bytes(), FROZEN_METRICS);
    let alt = format!("{:x}", Sha256::digest(bytes.as_bytes()));
    assert_eq!(
        send(&app, Method::PUT, &alt, bytes.as_bytes(), Some(TOKEN)).await,
        StatusCode::CREATED
    );
    assert_eq!(
        delivery(&app, Method::POST, &alt, "mlflow", false, true)
            .await
            .status(),
        StatusCode::ACCEPTED
    );
}

#[tokio::test]
async fn frozen_metrics_reject_malformed_members_before_storage_or_requeue() {
    let dir = tempdir().unwrap();
    let token = dir.path().join("credential");
    fs::write(&token, TOKEN).unwrap();
    let root = dir.path().join("private");
    let app = trollm_desktop::evidence_receiver::router_with_destinations(
        &root,
        &token,
        2 * 1024 * 1024,
        &["mlflow"],
    )
    .unwrap();
    let source = std::str::from_utf8(FROZEN_METRICS).unwrap();
    let golden: serde_json::Value = serde_json::from_str(source).unwrap();
    let mut invalid = Vec::new();

    for (pointer, value) in [
        ("/executionPlatform", json!({"android": null})),
        ("/deviceProfileSha256", json!(null)),
        ("/engine", json!("llamaCpp")),
        ("/modelSha256", json!("a".repeat(64))),
        ("/state", json!("succeeded")),
        ("/workerElapsedMs", json!(0)),
        ("/preparation/loadMs", json!(-1)),
        ("/preparation/weightVerifyMs", json!(312.0)),
        ("/hardware/batteryVoltageMinMv", json!(-1)),
        ("/hardware/batteryVoltageSamples", json!(1)),
        ("/hardware/batteryCurrentMinUa", json!(i32::MIN)),
        ("/hardware/batteryChargeCounterFirstUah", json!(i32::MIN)),
        ("/hardware/batteryEnergyCounterLastNwh", json!(1_u64 << 53)),
        ("/hardware/batteryEnergyCounterLastOffsetMs", json!(1801)),
        ("/hardware/batteryEnergyCounterEndpoints", json!(2)),
        ("/hardware/batteryChargingSamples", json!(4)),
        ("/hardware/processCpuLastOffsetMs", json!(1801)),
        ("/hardware/thermalHeadroomMin", json!(true)),
        (
            "/hardware/thermalHeadroomMax",
            json!(9_007_199_254_740_993_u64),
        ),
        ("/hardware/profileSampleCount", json!(1)),
        ("/hardware/omittedSampleCount", json!(1)),
        ("/cases/0/metrics", json!([])),
        ("/cases/0/outcome", json!("missing")),
        ("/cases/1/metrics/generationMs", json!(134)),
        ("/cases/1/metrics/inputTokens", json!(4090)),
        ("/cases/1/modelState", json!("reused-model")),
        ("/cases/1/index", json!(1)),
        ("/cases/1/assessment", json!("failed")),
        ("/cases/1/observedSettingsSha256", json!("A".repeat(64))),
        (
            "/cases/2/metrics",
            json!({"executorCallMs":49,"outputTokens":0}),
        ),
        (
            "/cases/2/caseIdSha256",
            golden["cases"][1]["caseIdSha256"].clone(),
        ),
        (
            "/cases/2/sourceLinkSha256",
            golden["cases"][1]["sourceLinkSha256"].clone(),
        ),
    ] {
        let mut envelope = golden.clone();
        *envelope.pointer_mut(pointer).unwrap() = value;
        invalid.push((pointer, serde_json::to_vec(&envelope).unwrap(), true));
    }
    for (pointer, field) in [
        ("/preparation", "loadMs"),
        ("/hardware", "batteryPluggedFirst"),
        ("/cases/1", "observedSettingsSha256"),
        ("", "failure"),
    ] {
        let mut envelope = golden.clone();
        envelope
            .pointer_mut(pointer)
            .unwrap()
            .as_object_mut()
            .unwrap()
            .remove(field)
            .unwrap();
        invalid.push((field, serde_json::to_vec(&envelope).unwrap(), true));
    }
    for (label, old, new, prepopulate) in [
        (
            "escaped duplicate hardware field",
            r#""sampleCount":3"#,
            r#""sampleCount":3,"sample\u0043ount":3"#,
            true,
        ),
        (
            "duplicate top level",
            r#""engine":"bitnet""#,
            r#""engine":"bitnet","engine":"bitnet""#,
            true,
        ),
        (
            "duplicate format",
            r#""format":"trollm."#,
            r#""format":"trollm.frozen-session-metrics.v1","format":"trollm."#,
            false,
        ),
        (
            "duplicate call measurement",
            r#""executorCallMs":133"#,
            r#""executorCallMs":133,"executorCallMs":133"#,
            true,
        ),
        (
            "exponent in token total",
            r#""inputTokens":118"#,
            r#""inputTokens":118e0"#,
            true,
        ),
        (
            "null optional measurement",
            r#""generationMs":112"#,
            r#""generationMs":null"#,
            true,
        ),
        (
            "content in metrics",
            r#""generationMs":112"#,
            r#""generationMs":112,"output":"private""#,
            true,
        ),
        (
            "mixed precision thermal ordering",
            r#""thermalHeadroomMax":0.4,"thermalHeadroomMin":0.25"#,
            r#""thermalHeadroomMax":9007199254740992.0,"thermalHeadroomMin":9007199254740993"#,
            true,
        ),
    ] {
        let envelope = source.replacen(old, new, 1);
        assert_ne!(envelope, source);
        invalid.push((label, envelope.into_bytes(), prepopulate));
    }
    let mut exact_limit = FROZEN_METRICS.to_owned();
    exact_limit.resize(64 * 1024, b' ');
    invalid.push(("byte limit", [exact_limit.as_slice(), b" "].concat(), true));

    for (label, raw, prepopulate) in invalid {
        let sha = format!("{:x}", Sha256::digest(&raw));
        let retained = root.join(format!("{sha}.json"));
        assert_eq!(
            send(&app, Method::PUT, &sha, &raw, Some(TOKEN)).await,
            StatusCode::BAD_REQUEST,
            "{label}"
        );
        assert!(!retained.exists(), "{label}");
        if prepopulate {
            fs::write(&retained, raw).unwrap();
            fs::set_permissions(&retained, fs::Permissions::from_mode(0o600)).unwrap();
            assert_eq!(
                delivery(&app, Method::POST, &sha, "mlflow", false, true)
                    .await
                    .status(),
                StatusCode::UNPROCESSABLE_ENTITY,
                "{label}"
            );
            fs::remove_file(&retained).unwrap();
        }
    }
    assert_eq!(fs::read_dir(root.join("queue")).unwrap().count(), 0);

    let mut linux = golden.clone();
    linux["executionPlatform"] = json!("linux");
    linux["hardware"] = json!(null);
    linux["cases"][1]["assessment"] = json!("incorrect");
    linux["classifierSha256"] = json!(null);
    let mut completed = golden;
    completed["state"] = json!("cancelled");
    completed["failure"] = json!(null);
    completed["workerElapsedMs"] = json!(1800);
    let signed_zero = source.replacen(r#""prefillMs":0"#, r#""prefillMs":-0"#, 1);
    assert_ne!(signed_zero, source);
    for valid in [
        exact_limit,
        serde_json::to_vec(&linux).unwrap(),
        serde_json::to_vec(&completed).unwrap(),
        signed_zero.into_bytes(),
    ] {
        let sha = format!("{:x}", Sha256::digest(&valid));
        assert_eq!(
            send(&app, Method::PUT, &sha, &valid, Some(TOKEN)).await,
            StatusCode::CREATED
        );
        assert_eq!(
            delivery(&app, Method::POST, &sha, "mlflow", false, true)
                .await
                .status(),
            StatusCode::ACCEPTED
        );
    }
}

#[tokio::test]
async fn recorded_evalhub_and_live_evalhub_have_independent_queues_and_status() {
    let dir = tempdir().unwrap();
    let token = dir.path().join("credential");
    fs::write(&token, TOKEN).unwrap();
    let root = dir.path().join("private");
    let raw = serde_json::to_vec(&json!({
        "format":"trollm.case-results.v1",
        "casePackSha256":"a".repeat(64),
        "pack":{"format":"trollm.case-pack.v1"},
        "observations":[{}],
    }))
    .unwrap();
    let sha = format!("{:x}", Sha256::digest(&raw));
    let app = trollm_desktop::evidence_receiver::router_with_destinations(
        &root,
        &token,
        100000,
        &["evalhub"],
    )
    .unwrap();
    assert_eq!(
        send(&app, Method::PUT, &sha, &raw, Some(TOKEN)).await,
        StatusCode::CREATED
    );
    for method in [Method::POST, Method::GET] {
        assert_eq!(
            delivery(&app, method, &sha, "evalhub-recorded", false, true)
                .await
                .status(),
            StatusCode::NOT_FOUND
        );
    }
    assert_eq!(
        delivery(&app, Method::POST, &sha, "evalhub", false, true)
            .await
            .status(),
        StatusCode::ACCEPTED
    );
    drop(app);

    let app = trollm_desktop::evidence_receiver::router_with_destinations(
        &root,
        &token,
        100000,
        &["evalhub", "evalhub-recorded"],
    )
    .unwrap();
    assert_eq!(
        delivery(&app, Method::GET, &sha, "evalhub-recorded", false, true)
            .await
            .status(),
        StatusCode::NOT_FOUND
    );
    assert_eq!(
        delivery(&app, Method::POST, &sha, "evalhub-recorded", true, true)
            .await
            .status(),
        StatusCode::UNPROCESSABLE_ENTITY
    );
    for other in [bytes(), PHASE_METRICS.to_owned()] {
        let other_sha = format!("{:x}", Sha256::digest(&other));
        assert_eq!(
            send(&app, Method::PUT, &other_sha, &other, Some(TOKEN)).await,
            StatusCode::CREATED
        );
        assert_eq!(
            delivery(
                &app,
                Method::POST,
                &other_sha,
                "evalhub-recorded",
                false,
                true
            )
            .await
            .status(),
            StatusCode::UNPROCESSABLE_ENTITY
        );
    }
    assert_eq!(
        delivery(&app, Method::POST, &sha, "evalhub-recorded", false, true)
            .await
            .status(),
        StatusCode::ACCEPTED
    );
    assert_eq!(
        delivery(&app, Method::POST, &sha, "evalhub-recorded", false, true)
            .await
            .status(),
        StatusCode::OK
    );
    assert_eq!(fs::read_dir(root.join("queue")).unwrap().count(), 2);

    fs::create_dir(root.join("state")).unwrap();
    let file = format!("{sha}.evalhub-recorded.json");
    let intent: serde_json::Value =
        serde_json::from_slice(&fs::read(root.join("queue").join(&file)).unwrap()).unwrap();
    assert_eq!(intent["target"], "evalhub-recorded");
    let intent_sha = format!("{:x}", Sha256::digest(serde_json::to_vec(&intent).unwrap()));
    let state = root.join("state").join(&file);
    fs::write(
        &state,
        serde_json::to_vec(&json!({
            "format":"trollm.delivery-state.v1",
            "state":"completed",
            "intentSha256":intent_sha,
            "requestSha256":"b".repeat(64),
            "remoteId":"recorded-123",
        }))
        .unwrap(),
    )
    .unwrap();
    fs::set_permissions(&state, fs::Permissions::from_mode(0o600)).unwrap();

    for (target, status, remote_id) in [
        ("evalhub", "queued", json!(null)),
        ("evalhub-recorded", "completed", json!("recorded-123")),
    ] {
        let response = delivery(&app, Method::GET, &sha, target, false, true).await;
        assert_eq!(response.status(), StatusCode::OK);
        let body: serde_json::Value = serde_json::from_slice(
            &axum::body::to_bytes(response.into_body(), 4096)
                .await
                .unwrap(),
        )
        .unwrap();
        assert_eq!(body["status"], status);
        assert_eq!(body["remoteId"], remote_id);
    }
}

const EXECUTION_METRICS: &[u8] = include_bytes!("fixtures/execution-metrics-v1.json");

#[tokio::test]
async fn execution_metrics_require_explicit_numeric_delivery_and_survive_restart() {
    use trollm_desktop::evidence_receiver::router_with_destinations;

    let dir = tempdir().unwrap();
    let token = dir.path().join("credential");
    fs::write(&token, TOKEN).unwrap();
    let root = dir.path().join("private");
    let targets = ["mlflow", "evalhub", "evalhub-recorded"];
    let app = router_with_destinations(&root, &token, 100_000, &targets).unwrap();
    let evidence: serde_json::Value = serde_json::from_slice(EXECUTION_METRICS).unwrap();
    assert_eq!(evidence["outcome"], "partial");
    let sha = format!("{:x}", Sha256::digest(EXECUTION_METRICS));
    assert_eq!(
        send(&app, Method::PUT, &sha, EXECUTION_METRICS, None).await,
        StatusCode::UNAUTHORIZED
    );
    assert_eq!(
        send(&app, Method::PUT, &sha, EXECUTION_METRICS, Some(TOKEN)).await,
        StatusCode::CREATED
    );
    assert_eq!(
        send(&app, Method::GET, &sha, &[], Some(TOKEN)).await,
        StatusCode::METHOD_NOT_ALLOWED
    );
    assert_eq!(fs::read_dir(root.join("queue")).unwrap().count(), 0);
    for (target, content, authorized, expected) in [
        ("mlflow", false, false, StatusCode::UNAUTHORIZED),
        ("evalhub", false, true, StatusCode::UNPROCESSABLE_ENTITY),
        (
            "evalhub-recorded",
            false,
            true,
            StatusCode::UNPROCESSABLE_ENTITY,
        ),
        ("mlflow", true, true, StatusCode::UNPROCESSABLE_ENTITY),
        ("mlflow", false, true, StatusCode::ACCEPTED),
    ] {
        assert_eq!(
            delivery(&app, Method::POST, &sha, target, content, authorized)
                .await
                .status(),
            expected
        );
    }
    drop(app);

    let app = router_with_destinations(&root, &token, 100_000, &targets).unwrap();
    assert_eq!(
        send(&app, Method::PUT, &sha, EXECUTION_METRICS, Some(TOKEN)).await,
        StatusCode::OK
    );
    assert_eq!(
        fs::read(root.join(format!("{sha}.json"))).unwrap(),
        EXECUTION_METRICS
    );
    assert_eq!(
        delivery(&app, Method::POST, &sha, "mlflow", false, true)
            .await
            .status(),
        StatusCode::OK
    );
    let queue = root.join("queue");
    assert_eq!(fs::read_dir(&queue).unwrap().count(), 1);
    let file = format!("{sha}.mlflow.json");
    let intent = fs::read(queue.join(&file)).unwrap();
    assert_eq!(
        serde_json::from_slice::<serde_json::Value>(&intent).unwrap(),
        json!({"format":"trollm.delivery-intent.v1", "sha256":sha, "target":"mlflow", "includeReviewedContent":false})
    );

    let mut intent: serde_json::Value = serde_json::from_slice(&intent).unwrap();
    intent.sort_all_objects();
    let intent_sha = format!("{:x}", Sha256::digest(serde_json::to_vec(&intent).unwrap()));
    fs::create_dir(root.join("state")).unwrap();
    let state = root.join("state").join(&file);
    fs::write(
        &state,
        serde_json::to_vec(&json!({
            "format":"trollm.delivery-state.v1",
            "state":"blocked",
            "intentSha256":intent_sha,
            "reasonCode":"execution-conflict",
        }))
        .unwrap(),
    )
    .unwrap();
    fs::set_permissions(&state, fs::Permissions::from_mode(0o600)).unwrap();
    let response = delivery(&app, Method::GET, &sha, "mlflow", false, true).await;
    assert_eq!(response.status(), StatusCode::OK);
    let status: serde_json::Value = serde_json::from_slice(
        &axum::body::to_bytes(response.into_body(), 4096)
            .await
            .unwrap(),
    )
    .unwrap();
    assert_eq!(status["status"], "blocked");
    assert_eq!(status["reasonCode"], "execution-conflict");
}

#[tokio::test]
async fn execution_metrics_reject_malformed_wire_and_unsafe_values_before_storage_or_queue() {
    use trollm_desktop::evidence_receiver::router_with_destinations;

    let dir = tempdir().unwrap();
    let token = dir.path().join("credential");
    fs::write(&token, TOKEN).unwrap();
    let root = dir.path().join("private");
    let app = router_with_destinations(&root, &token, 100_000, &["mlflow"]).unwrap();
    let golden: serde_json::Value = serde_json::from_slice(EXECUTION_METRICS).unwrap();
    let mut wrong = Vec::new();
    for (key, extra) in [
        ("", json!({"events":[{"private":"journal"}]})),
        ("/main", json!({"path":"private-path"})),
        ("/mutations", json!({"toolName":"private-tool"})),
        ("/summary/counts", json!({"unknownMetric":0})),
        ("/summary/model", json!({"prompt":"private-prompt"})),
        ("/summary/model/ms", json!({"other":0})),
    ] {
        let mut value = golden.clone();
        value
            .pointer_mut(key)
            .unwrap()
            .as_object_mut()
            .unwrap()
            .extend(extra.as_object().unwrap().clone());
        wrong.push(serde_json::to_vec(&value).unwrap());
    }
    for (key, replacement) in [
        ("/outcome", json!("private free text")),
        ("/flowSha256", json!("A".repeat(64))),
        ("/main/firstSeq", json!(null)),
        ("/main/sequenceDiscontinuities", json!(9007199254740991_u64)),
        (
            "/mutations/linkedResultRecords",
            json!(9007199254740991_u64),
        ),
        ("/summary/schemaVersion", json!(2)),
        ("/summary/model/ms/known", json!(9007199254740992_u64)),
        ("/summary/model/ms/min", json!(null)),
        ("/summary/model/ms", json!([1, 0, 0, 1, 1, 1])),
    ] {
        let mut value = golden.clone();
        *value.pointer_mut(key).unwrap() = replacement;
        wrong.push(serde_json::to_vec(&value).unwrap());
    }
    let mut missing = golden.clone();
    missing.as_object_mut().unwrap().remove("proxy");
    wrong.push(serde_json::to_vec(&missing).unwrap());
    let mut partial = golden.clone();
    partial["summary"]["counts"]
        .as_object_mut()
        .unwrap()
        .remove("unknownDirectIdentity");
    wrong.push(serde_json::to_vec(&partial).unwrap());

    let compact = golden.to_string();
    for (original, replacement) in [
        (r#""schemaVersion":1"#, r#""schemaVersion":1.0"#),
        (r#""schemaVersion":1"#, r#""schemaVersion":1e0"#),
        (r#""malformedRecords":0"#, r#""malformedRecords":-0"#),
        (r#""malformedRecords":0"#, r#""malformedRecords":-1"#),
        (
            r#""malformedRecords":0"#,
            r#""malformedRecords":0,"malformedRecord\u0073":0"#,
        ),
        (
            r#""schemaVersion":1"#,
            r#""schemaVersion":1,"schemaVersion":1"#,
        ),
        (r#""known":"#, r#""known":0,"known":"#),
        (
            r#""format":"#,
            r#""format":"trollm.execution-metrics.v1","format":"#,
        ),
    ] {
        let changed = compact.replacen(original, replacement, 1);
        assert_ne!(changed, compact);
        wrong.push(changed.into_bytes());
    }
    let mut maximum = golden;
    let max = (1_u64 << 53) - 1;
    maximum["summary"]["model"]["ms"] = json!({
        "known":1, "unknown":0, "zero":0, "sum":max, "min":max, "max":max,
    });
    let maximum = maximum.to_string();
    let escaped = maximum.replacen(r#""flowSha256":"a"#, r#""flowSha256":"\u0061"#, 1);
    assert_ne!(escaped, maximum);
    let mut padded = escaped.into_bytes();
    padded.resize(65_536, b' ');
    let sha = format!("{:x}", Sha256::digest(&padded));
    assert_eq!(
        send(&app, Method::PUT, &sha, &padded, Some(TOKEN)).await,
        StatusCode::CREATED
    );
    padded.push(b' ');
    wrong.push(padded);

    for (index, raw) in wrong.iter().enumerate() {
        let sha = format!("{:x}", Sha256::digest(raw));
        assert_eq!(
            send(&app, Method::PUT, &sha, raw, Some(TOKEN)).await,
            StatusCode::BAD_REQUEST,
            "malformed case {index}"
        );
        assert!(!root.join(format!("{sha}.json")).exists());
    }
    let raw = &wrong[0];
    let sha = format!("{:x}", Sha256::digest(raw));
    let unvalidated = root.join(format!("{sha}.json"));
    fs::write(&unvalidated, raw).unwrap();
    fs::set_permissions(&unvalidated, fs::Permissions::from_mode(0o600)).unwrap();
    assert_eq!(
        delivery(&app, Method::POST, &sha, "mlflow", false, true)
            .await
            .status(),
        StatusCode::UNPROCESSABLE_ENTITY
    );
    assert_eq!(fs::read_dir(root.join("queue")).unwrap().count(), 0);
}

#[tokio::test]
async fn execution_metrics_accept_missing_or_empty_proxy_and_unobserved_optional_stats() {
    let dir = tempdir().unwrap();
    let token = dir.path().join("credential");
    fs::write(&token, TOKEN).unwrap();
    let root = dir.path().join("private");
    let app = router(&root, &token, 100_000).unwrap();
    let mut evidence: serde_json::Value = serde_json::from_slice(EXECUTION_METRICS).unwrap();
    let main_records = evidence["main"]["records"].as_u64().unwrap();
    let summary = &mut evidence["summary"];
    let counts = summary["counts"].as_object_mut().unwrap();
    let main_calls = counts["mainCallsWithoutProxy"].as_u64().unwrap()
        + counts["matchedMainProxyCalls"].as_u64().unwrap();
    counts.insert("records".into(), json!(main_records));
    counts.insert("mainCallsWithoutProxy".into(), json!(main_calls));
    for key in [
        "proxyObservations",
        "unknownProxyIdentity",
        "unknownSizeStages",
        "matchedMainProxyCalls",
        "proxyCallsWithoutMain",
    ] {
        counts.insert(key.into(), json!(0));
    }
    for key in [
        "directToolSteps",
        "duplicateDirectToolSteps",
        "unknownDirectIdentity",
    ] {
        counts.remove(key);
    }
    summary["model"]
        .as_object_mut()
        .unwrap()
        .remove("firstSampledTokenMs");
    let zero = json!({"known":0,"unknown":0,"zero":0,"sum":0,"min":null,"max":null});
    for key in ["proxySize", "gateway"] {
        for stat in summary[key].as_object_mut().unwrap().values_mut() {
            *stat = zero.clone();
        }
    }
    evidence["flowSha256"] = json!(null);
    evidence["outcome"] = json!("other");
    let empty = json!({
        "sha256":format!("{:x}", Sha256::digest(b"")),
        "records":0, "firstSeq":null, "lastSeq":null, "sequenceDiscontinuities":0,
    });
    for proxy in [json!(null), empty] {
        evidence["proxy"] = proxy;
        let raw = serde_json::to_vec(&evidence).unwrap();
        let sha = format!("{:x}", Sha256::digest(&raw));
        assert_eq!(
            send(&app, Method::PUT, &sha, &raw, Some(TOKEN)).await,
            StatusCode::CREATED
        );
        assert_eq!(fs::read(root.join(format!("{sha}.json"))).unwrap(), raw);
    }
}

#[tokio::test]
async fn execution_metrics_validate_raw_record_and_partial_attempt_coverage() {
    let dir = tempdir().unwrap();
    let token = dir.path().join("credential");
    fs::write(&token, TOKEN).unwrap();
    let root = dir.path().join("private");
    let app = router(&root, &token, 100_000).unwrap();
    let evidence: serde_json::Value = serde_json::from_slice(EXECUTION_METRICS).unwrap();
    for (counts, mutations) in [
        (json!({"unknownToolIntentIdentity":1}), json!({})),
        (
            json!({"incompleteToolCalls":0, "mainCallsWithoutProxy":0}),
            json!({}),
        ),
        (json!({}), json!({"linkedResultRecords":2})),
        (json!({"toolFailures":1}), json!({})),
        (
            json!({"unknownAttemptIdentity":1, "attempts":0, "duplicateAttemptMeasurements":1}),
            json!({}),
        ),
        (
            json!({"unknownAttemptIdentity":1, "attempts":0, "unknownModelIdentity":1}),
            json!({}),
        ),
        (
            json!({"unknownAttemptIdentity":1, "attempts":0, "unknownDirectIdentity":1}),
            json!({}),
        ),
        (
            json!({"unknownModelIdentity":1, "duplicateModelCalls":1}),
            json!({}),
        ),
        (
            json!({"unknownToolIdentity":1, "duplicateToolCalls":1, "incompleteToolCalls":2}),
            json!({"linkedResultRecords":0}),
        ),
        (
            json!({"unknownDirectIdentity":1, "duplicateDirectToolSteps":1}),
            json!({}),
        ),
        (json!({"duplicateModelCalls":2}), json!({})),
        (json!({"duplicateAttemptMeasurements":2}), json!({})),
    ] {
        let mut invalid = evidence.clone();
        for (key, edits) in [("/summary/counts", &counts), ("/mutations", &mutations)] {
            invalid
                .pointer_mut(key)
                .unwrap()
                .as_object_mut()
                .unwrap()
                .extend(edits.as_object().unwrap().clone());
        }
        let raw = serde_json::to_vec(&invalid).unwrap();
        let sha = format!("{:x}", Sha256::digest(&raw));
        assert_eq!(
            send(&app, Method::PUT, &sha, &raw, Some(TOKEN)).await,
            StatusCode::BAD_REQUEST,
            "{counts} {mutations}",
        );
        assert!(!root.join(format!("{sha}.json")).exists());
    }
    for field in ["activeNs", "attemptInclusiveNs"] {
        let mut invalid = evidence.clone();
        invalid["summary"]["attempt"][field] =
            json!({"known":1,"unknown":0,"zero":1,"sum":0,"min":0,"max":0});
        let raw = serde_json::to_vec(&invalid).unwrap();
        let sha = format!("{:x}", Sha256::digest(&raw));
        assert_eq!(
            send(&app, Method::PUT, &sha, &raw, Some(TOKEN)).await,
            StatusCode::BAD_REQUEST,
            "{field}",
        );
        assert!(!root.join(format!("{sha}.json")).exists());
    }

    // The first row for a call was an error, and two subsequent rows link to
    // separate intent records sharing the same call identity.
    let mut duplicate_results = evidence;
    duplicate_results["main"]["records"] = json!(9);
    duplicate_results["main"]["sequenceDiscontinuities"] = json!(0);
    duplicate_results["mutations"]["linkedResultRecords"] = json!(2);
    let counts = &mut duplicate_results["summary"]["counts"];
    counts["records"] = json!(12);
    counts["toolFailures"] = json!(1);
    counts["duplicateToolCalls"] = json!(2);
    counts["toolIntents"] = json!(1);
    counts["incompleteToolCalls"] = json!(0);
    counts["mainCallsWithoutProxy"] = json!(0);
    let raw = serde_json::to_vec(&duplicate_results).unwrap();
    let sha = format!("{:x}", Sha256::digest(&raw));
    assert_eq!(
        send(&app, Method::PUT, &sha, &raw, Some(TOKEN)).await,
        StatusCode::CREATED,
    );
}
