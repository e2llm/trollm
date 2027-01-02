//! Exercise the authenticated History surface and real worker with no network.
use super::*;

fn changed_binding() -> (String, Vec<u8>) {
    let (_, initial) = bundle(false, false);
    let files = trollm_uniffi::tar::extract(&initial).unwrap();
    let setup = files.iter().find(|file| file.path == "setup.json").unwrap();
    let flow = format!(
        "{}\nsetup: {{path: setup.json, sha256: {}}}\n",
        include_str!("../../../../../flows/examples/direct-calculation.flow.yaml")
            .replace("version: 1", "version: 2"),
        hex_sha256(&setup.data),
    );
    let tasks = include_str!("../../../../../flows/tasks/direct-calculation.tasks.yaml")
        .replace("right: budget", "right: left");
    let bytes = archive(vec![
        ("direct-calculation.flow.yaml", flow.as_bytes()),
        ("direct-calculation.tasks.yaml", tasks.as_bytes()),
        ("setup.json", &setup.data),
    ]);
    (hex_sha256(flow.as_bytes()), bytes)
}

async fn install(app: &Router, token: &str, package: (String, Vec<u8>)) -> Value {
    let (sha, bytes) = package;
    let (status, imported) = send(app, import_request(token, bytes)).await;
    assert_eq!(status, StatusCode::OK, "{imported}");
    assert_eq!(imported["flow"]["sha256"], sha);
    imported["flow"].clone()
}

async fn capture(app: &Router, token: &str, record: bool) -> Value {
    let flow = install(app, token, bundle(false, false)).await;
    let input = json!({"left":"39.99","right":"40.10","budget":"80"}).to_string();
    let (status, started) = send(
        app,
        request(
            "POST",
            "/api/runs",
            Some(token),
            Some(json!({
                "requestId":uuid::Uuid::new_v4(), "flowSha256":flow["sha256"],
                "input":input,"recordToolCalls":record
            })),
        ),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{started}");
    let view = wait_for_run(app, token, &started["id"]).await;
    assert_eq!(view["run"]["phase"], "succeeded", "{view}");
    assert_eq!(view["run"]["recordedTools"], record);
    view["run"]["id"].clone()
}

async fn get(app: &Router, token: &str, path: &str) -> Value {
    let (status, response) = send(app, request("GET", path, Some(token), None)).await;
    assert_eq!(status, StatusCode::OK, "{response}");
    response
}

fn selection(flow: &Value, preview: &Value) -> Value {
    json!({
        "requestId":uuid::Uuid::new_v4(),
        "flowSha256":flow["sha256"],
        "installationSha256":flow["installationSha256"],
        "sourceJournalSha256":preview["journalSha256"]
    })
}

async fn replay(app: &Router, token: &str, uri: &str, body: &Value) -> Value {
    let (status, response) = send(app, request("POST", uri, Some(token), Some(body.clone()))).await;
    assert_eq!(status, StatusCode::OK, "{response}");
    response["id"].clone()
}

fn tree(path: &Path) -> std::collections::BTreeMap<PathBuf, Vec<u8>> {
    let mut files = std::collections::BTreeMap::new();
    for child in fs::read_dir(path).unwrap() {
        let file = child.unwrap().path();
        if file.is_dir() {
            files.extend(tree(&file));
        } else {
            files.insert(file.clone(), fs::read(file).unwrap());
        }
    }
    files
}

#[tokio::test]
async fn compares_fresh_runs_after_restart_without_live_connections_and_reveals_one_call() {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path().join("desktop");
    let app = open(&root);
    let token = login(&app).await;
    let source = capture(&app, &token, true).await;
    let id = source.as_str().unwrap();
    let original = root.join("trollm/runs").join(id);
    let before = tree(&original);
    let receipt_path = root.join("trollm/desktop-replay-pins").join(id);
    let receipt: Value = serde_json::from_slice(&fs::read(&receipt_path).unwrap()).unwrap();
    assert_eq!(
        receipt["journalSha256"],
        hex_sha256(&fs::read(original.join("events.jsonl")).unwrap())
    );
    drop(app);
    let app = open(&root);
    let token = login(&app).await;
    // Ordinary Start would require a bearer. Replay cannot use this server.
    let candidate = install(
        &app,
        &token,
        calculation_bundle(false, false, Some((FIXTURE_ENDPOINT, "bearer")), None),
    )
    .await;
    let path = format!("/api/runs/{id}/replay");
    assert_eq!(
        send(&app, request("GET", &path, None, None)).await.0,
        StatusCode::UNAUTHORIZED
    );
    let preview = get(&app, &token, &path).await;
    assert_eq!(preview["journalSha256"], receipt["journalSha256"]);
    assert_ne!(
        preview["installationSha256"],
        candidate["installationSha256"]
    );
    assert_eq!(preview["revisions"].as_array().unwrap().len(), 2);
    assert!(preview["input"].as_str().unwrap().contains("39.99"));
    for secret in [
        FIXTURE_ENDPOINT,
        "80.09",
        "tool-recording",
        root.to_str().unwrap(),
    ] {
        assert!(!preview.to_string().contains(secret));
    }
    let body = selection(&candidate, &preview);
    let fresh = replay(&app, &token, &path, &body).await;
    assert_ne!(source, fresh);
    let view = wait_for_run(&app, &token, &fresh).await;
    assert_eq!(view["run"]["phase"], "succeeded", "{view}");
    assert_eq!(view["run"]["replayOf"], source);
    assert_eq!(view["run"]["canResume"], false);
    assert_eq!(replay(&app, &token, &path, &body).await, fresh);
    let replay_id = fresh.as_str().unwrap();
    let fresh_path = root.join("trollm/runs").join(replay_id);
    assert!(!fresh_path.join("proxy.events.jsonl").exists());
    let compare = format!("/api/runs/{replay_id}/comparison");
    let result = get(&app, &token, &compare).await;
    let report = &result["comparison"];
    assert_eq!(report["matchedResults"], 2);
    assert_eq!(report["unusedSourceResults"], 0);
    assert!(report["firstToolDifference"].is_null());
    assert_eq!(report["source"]["route"][0]["to"], "compare");
    assert_eq!(report["replay"]["route"][0]["to"], "compare");
    assert!(report["firstTransitionDifference"].is_null());
    assert_eq!(report["replay"]["runId"], fresh);
    assert_eq!(
        result["replayInstallationSha256"],
        candidate["installationSha256"]
    );
    for secret in [
        "39.99",
        "80.09",
        FIXTURE_ENDPOINT,
        "events.jsonl",
        "arguments",
    ] {
        assert!(!result.to_string().contains(secret));
    }
    let seq = report["matches"][0]["sourceRequestSeq"].as_u64().unwrap();
    let reveal = format!("/api/runs/{id}/recorded-calls/{seq}");
    assert_eq!(
        send(&app, request("GET", &reveal, None, None)).await.0,
        StatusCode::UNAUTHORIZED
    );
    let call = get(&app, &token, &reveal).await;
    assert!(call["arguments"]["text"]
        .as_str()
        .unwrap()
        .contains("39.99"));
    assert!(call["result"]["text"].as_str().unwrap().contains("80.09"));
    assert_eq!(before, tree(&original));
    assert_eq!(
        get(&app, &token, "/api/runs").await["runs"]
            .as_array()
            .unwrap()
            .len(),
        2
    );
    drop(app);
    let app = open(&root);
    let token = login(&app).await;
    assert_eq!(get(&app, &token, &compare).await, result);
    fs::write(fresh_path.join("events.jsonl"), b"private-marker").unwrap();
    let (status, response) = send(&app, request("GET", &compare, Some(&token), None)).await;
    assert_eq!(status, StatusCode::CONFLICT);
    assert!(!response.to_string().contains("private-marker"));
}

#[tokio::test]
async fn reports_the_first_changed_binding_and_cancels_a_parked_replay() {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path().join("desktop");
    let app = open(&root);
    let token = login(&app).await;
    let source = capture(&app, &token, true).await;
    let id = source.as_str().unwrap();
    let path = format!("/api/runs/{id}/replay");
    let changed = install(&app, &token, changed_binding()).await;
    let paused = install(&app, &token, bundle(false, true)).await;
    let preview = get(&app, &token, &path).await;
    let candidate = replay(&app, &token, &path, &selection(&changed, &preview)).await;
    let view = wait_for_run(&app, &token, &candidate).await;
    assert_eq!(view["run"]["phase"], "failed");
    let uri = format!("/api/runs/{}/comparison", candidate.as_str().unwrap());
    let result = get(&app, &token, &uri).await;
    let report = &result["comparison"];
    assert_eq!(report["matchedResults"], 1);
    assert_eq!(report["firstReplayStop"]["node"], "compare");
    assert_eq!(report["firstReplayStop"]["reason"], "changed-arguments");
    assert_eq!(report["firstToolDifference"]["position"], 2);
    assert_ne!(
        report["firstToolDifference"]["source"]["argsSha256"],
        report["firstReplayStop"]["actualArgsSha256"]
    );
    let candidate = replay(&app, &token, &path, &selection(&paused, &preview)).await;
    let uri = format!("/api/runs/{}", candidate.as_str().unwrap());
    wait_for_pause(&app, &token, &uri).await;
    let view = get(&app, &token, &uri).await;
    assert_eq!(view["run"]["canResume"], false);
    for action in ["pause", "resume"] {
        let (status, _) = send(
            &app,
            request(
                "POST",
                &format!("{uri}/action"),
                Some(&token),
                Some(json!({"action":action})),
            ),
        )
        .await;
        assert_eq!(status, StatusCode::CONFLICT);
    }
    let (status, _) = send(
        &app,
        request(
            "POST",
            &path,
            Some(&token),
            Some(selection(&paused, &preview)),
        ),
    )
    .await;
    assert_eq!(status, StatusCode::CONFLICT);
    let (status, _) = send(
        &app,
        request(
            "POST",
            &format!("{uri}/action"),
            Some(&token),
            Some(json!({"action":"cancel"})),
        ),
    )
    .await;
    assert_eq!(status, StatusCode::OK);
    let view = wait_for_run(&app, &token, &candidate).await;
    assert_eq!(view["run"]["error"], "Cancelled.");
    let result = get(&app, &token, &format!("{uri}/comparison")).await;
    assert_eq!(result["comparison"]["replay"]["outcome"], "cancelled");
    assert_eq!(
        result["comparison"]["firstTransitionDifference"]["position"],
        1
    );
}

#[tokio::test]
async fn rejects_missing_or_changed_source_material_before_creating_a_worker() {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path().join("desktop");
    let app = open(&root);
    let token = login(&app).await;
    let ordinary = capture(&app, &token, false).await;
    let uri = format!("/api/runs/{}/replay", ordinary.as_str().unwrap());
    assert_eq!(
        send(&app, request("GET", &uri, Some(&token), None)).await.0,
        StatusCode::CONFLICT
    );
    let source = capture(&app, &token, true).await;
    let id = source.as_str().unwrap();
    let path = format!("/api/runs/{id}/replay");
    let candidate = install(&app, &token, changed_binding()).await;
    let preview = get(&app, &token, &path).await;
    for key in [
        "sourceJournalSha256",
        "installationSha256",
        "flowSha256",
        "liveTool",
        "input",
        "sourceDirectory",
    ] {
        let mut body = selection(&candidate, &preview);
        body[key] = json!("0".repeat(64));
        let (status, _) = send(&app, request("POST", &path, Some(&token), Some(body))).await;
        assert!(matches!(
            status,
            StatusCode::BAD_REQUEST | StatusCode::CONFLICT
        ));
    }
    let original = root.join("trollm/runs").join(id);
    let tool_file = fs::read_dir(original.join("tool-recording"))
        .unwrap()
        .next()
        .unwrap()
        .unwrap()
        .path();
    for file in [
        original.join("user_input.txt"),
        original.join("configuration.json"),
        original.join("events.jsonl"),
        root.join("trollm/desktop-replay-pins").join(id),
        tool_file,
    ] {
        let bytes = fs::read(&file).unwrap();
        for missing in [false, true] {
            if missing {
                fs::remove_file(&file).unwrap();
            } else {
                fs::write(&file, b"private-marker").unwrap();
            }
            let (status, response) = send(
                &app,
                request(
                    "POST",
                    &path,
                    Some(&token),
                    Some(selection(&candidate, &preview)),
                ),
            )
            .await;
            assert_eq!(status, StatusCode::CONFLICT, "{file:?} {response}");
            assert!(!response.to_string().contains("private-marker"));
            fs::write(&file, &bytes).unwrap();
        }
    }
    assert_eq!(fs::read_dir(root.join("trollm/runs")).unwrap().count(), 2);
}
