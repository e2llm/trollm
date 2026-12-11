use std::{
    fs,
    future::IntoFuture,
    io::Read,
    net::TcpListener,
    path::{Path, PathBuf},
    process::{Child, Command, Stdio},
    sync::{Arc, Mutex},
    time::Duration,
};

use axum::{extract::State, http::HeaderMap, response::IntoResponse, routing::post, Json, Router};
use reqwest::{Client, StatusCode};
use serde_json::{json, Value};
use tempfile::TempDir;
use trollm_core::plan::hex_sha256;
use uuid::Uuid;

const MODEL: &str = "fixture/reasoner";
const TOKEN: &str = "synthetic-credential-for-test";
const ANSWER: &str = "The exact sum of the two items is 80.09.";

const FLOW: &str = "
schemaVersion: ledger.execution-plan.v1
id: hosted-calculation-fixture
version: 1
limits: {maxSteps: 3, maxReasonerCalls: 2, maxTokensTotal: 64, timeoutS: 120, artifactMaxMb: 1}
onLimit: abort
models: {reasoner: {ctx: 4096}}
mcp:
  servers: []
  policies:
    local.calculate: {class: read, resultArtifact: calculation}
entryStep: sum
nodes:
  sum: {kind: task, taskRef: add, onVerified: advise}
  advise: {kind: task, taskRef: advise, onVerified: {status: paused, resumeAt: report}}
  report: {kind: task, taskRef: report, onVerified: done}
  done: {kind: end, outcome: succeeded}
";

const REGISTRY: &str = "
schemaVersion: ledger.task-registry.v1
id: hosted-calculation-fixture
version: 1
tasks:
  add:
    execution: tool
    completion: tool-result
    tools: [local.calculate]
    toolArguments:
      local.calculate:
        modelFields: []
        fixed: {operation: add, left: '39.99', right: '40.10'}
    outputContract:
      outputs:
        calculation: {fromArtifact: calculation, format: json, type: object}
      requireArtifactComplete: [calculation]
  advise:
    model: reasoner
    prompt: advise.md
    tools: []
    maxOutputTokens: 128
    outputContract:
      outputs:
        advice: {from: model, type: prose}
  report:
    model: reasoner
    prompt: report.md
    tools: []
    maxOutputTokens: 128
    outputContract:
      outputs:
        report: {from: model, type: prose}
";

fn archive() -> (String, Vec<u8>) {
    let files = [
        ("hosted-calculation-fixture.flow.yaml", FLOW),
        ("hosted-calculation-fixture.tasks.yaml", REGISTRY),
        (
            "advise.md",
            "State the result from {{ sum.outputs.calculation }}. Input: {{ user_input }}",
        ),
        (
            "report.md",
            "Report {{ advise.outputs.advice }} using the exact value {{ sum.outputs.calculation }}.",
        ),
    ];
    let manifest = json!({
        "format":"trollm.flow-bundle.v1",
        "entryFlow":files[0].0,
        "taskRegistry":files[1].0,
        "files":files.map(|(path, text)| json!({"path":path,"sha256":hex_sha256(text.as_bytes())})),
    })
    .to_string();
    let mut tar = tar::Builder::new(Vec::new());
    for (path, text) in files
        .into_iter()
        .chain([("manifest.json", manifest.as_str())])
    {
        let mut header = tar::Header::new_ustar();
        header.set_mode(0o644);
        header.set_size(text.len() as u64);
        tar.append_data(&mut header, path, text.as_bytes()).unwrap();
    }
    (hex_sha256(manifest.as_bytes()), tar.into_inner().unwrap())
}

fn starters() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("../../android/app/src/main/assets/flows")
}

fn competing_bundle() -> (String, Vec<u8>) {
    let file = fs::File::open(starters().join("check-total.tar")).unwrap();
    let mut tar = tar::Archive::new(file);
    let mut files = std::collections::BTreeMap::new();
    for entry in tar.entries().unwrap() {
        let mut entry = entry.unwrap();
        let path = entry.path().unwrap().to_str().unwrap().to_owned();
        let mut bytes = Vec::new();
        entry.read_to_end(&mut bytes).unwrap();
        files.insert(path, bytes);
    }
    let mut manifest: Value = serde_json::from_slice(&files["manifest.json"]).unwrap();
    for file in manifest["files"].as_array_mut().unwrap() {
        let path = file["path"].as_str().unwrap();
        if path.ends_with(".flow.yaml") || path.ends_with(".tasks.yaml") {
            let text = std::str::from_utf8(&files[path]).unwrap().replacen(
                "id: check-total",
                "id: competing-reads-fixture",
                1,
            );
            let text = if path.ends_with(".tasks.yaml") {
                text.replacen(
                    "tools: [local.calculate]",
                    "tools: [local.calculate, local.assert_equal]",
                    1,
                )
            } else {
                text
            };
            let bytes = text.into_bytes();
            let renamed = path.replacen("check-total", "competing-reads-fixture", 1);
            files.remove(path);
            files.insert(renamed.clone(), bytes.clone());
            file["path"] = json!(renamed);
            file["sha256"] = json!(hex_sha256(&bytes));
        }
    }
    manifest["entryFlow"] = json!("competing-reads-fixture.flow.yaml");
    manifest["taskRegistry"] = json!("competing-reads-fixture.tasks.yaml");
    let manifest = manifest.to_string().into_bytes();
    let sha = hex_sha256(&manifest);
    files.insert("manifest.json".to_owned(), manifest);
    let mut tar = tar::Builder::new(Vec::new());
    for (path, bytes) in files {
        let mut header = tar::Header::new_ustar();
        header.set_mode(0o644);
        header.set_size(bytes.len() as u64);
        tar.append_data(&mut header, path, bytes.as_slice())
            .unwrap();
    }
    (sha, tar.into_inner().unwrap())
}

fn starter_manifest(file: &str) -> String {
    let file = fs::File::open(starters().join(file)).unwrap();
    let mut tar = tar::Archive::new(file);
    for entry in tar.entries().unwrap() {
        let mut entry = entry.unwrap();
        if entry.path().unwrap() == Path::new("manifest.json") {
            let mut bytes = Vec::new();
            entry.read_to_end(&mut bytes).unwrap();
            return hex_sha256(&bytes);
        }
    }
    panic!("starter has no manifest")
}

#[derive(Default, Clone)]
struct Requests {
    bodies: Arc<Mutex<Vec<Value>>>,
    release_cancelled_response: Arc<tokio::sync::Notify>,
}

impl Requests {
    fn values(&self) -> Vec<Value> {
        self.bodies.lock().unwrap().clone()
    }
}

async fn inference(
    State(requests): State<Requests>,
    headers: HeaderMap,
    Json(body): Json<Value>,
) -> impl IntoResponse {
    assert_eq!(headers["authorization"], format!("Bearer {TOKEN}"));
    assert_eq!(body["model"], MODEL);
    assert_eq!(body["stream"], false);
    assert_eq!(body["messages"][0]["role"], "user");
    assert!(body.get("tools").is_none());
    let prompt = body["messages"][0]["content"].as_str().unwrap();
    let output = if let Some(grammar) = body.get("grammar").and_then(Value::as_str) {
        assert!(grammar.contains("root ::= ws fence ws"));
        assert!(grammar.contains(r#"\"calculate\""#));
        if prompt.contains("competing read") {
            assert!(grammar.contains(r#"\"assert_equal\""#));
        }
        let call = if prompt.contains("ungranted") {
            r#"<tool_call>{"server":"local","tool":"order_records","args":{}}</tool_call>"#
        } else {
            r#"<tool_call>{"server":"local","tool":"calculate","args":{"left":"39.99","right":"40.10"}}</tool_call>"#
        };
        if prompt.contains("mixed fence case") {
            format!("Unauthored prefix {call}")
        } else {
            call.to_owned()
        }
    } else {
        assert!(prompt.contains("80.09"), "saved tool result was lost");
        ANSWER.to_owned()
    };
    let wrong_model = prompt.contains("wrong model case");
    let http_error = prompt.contains("provider error case");
    let timeout = prompt.contains("provider timeout case");
    let cancel = prompt.contains("provider cancellation case");
    let prompt_tokens = if prompt.contains("context overflow case") {
        4100
    } else {
        15
    };
    requests.bodies.lock().unwrap().push(body);
    if timeout {
        tokio::time::sleep(Duration::from_secs(4)).await;
    }
    if cancel {
        requests.release_cancelled_response.notified().await;
    }
    if http_error {
        return (StatusCode::BAD_GATEWAY, Json(json!({"error": TOKEN})));
    }
    (
        StatusCode::OK,
        Json(json!({
            "model":if wrong_model { "unapproved-model" } else { MODEL },
            "system_fingerprint":"fixture-system",
            "choices":[{"finish_reason":"stop","message":{"role":"assistant","content":output}}],
            "usage":{"prompt_tokens":prompt_tokens,"completion_tokens":8,"total_tokens":prompt_tokens + 8},
        })),
    )
}

struct Desktop {
    process: Child,
    url: String,
    client: Client,
    token: String,
}

impl Drop for Desktop {
    fn drop(&mut self) {
        let _ = self.process.kill();
        let _ = self.process.wait();
    }
}

impl Desktop {
    async fn open(temp: &TempDir) -> Self {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let address = listener.local_addr().unwrap();
        drop(listener);
        let url = format!("http://{address}");
        let process = Command::new(env!("CARGO_BIN_EXE_trollm-desktop"))
            .env("TROLLM_DESKTOP_BIND", address.to_string())
            .env("TROLLM_DESKTOP_ORIGIN", &url)
            .env_remove("TROLLM_DESKTOP_ORIGIN_ALIAS")
            .env("TROLLM_DESKTOP_DATA", temp.path().join("data"))
            .env("TROLLM_DESKTOP_WEB", temp.path().join("web"))
            .env("TROLLM_DESKTOP_STARTERS", starters())
            .env(
                "TROLLM_DESKTOP_HOSTED_MODELS_FILE",
                temp.path().join("profile.json"),
            )
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .spawn()
            .unwrap();
        let mut desktop = Self {
            process,
            url,
            client: Client::builder()
                .no_proxy()
                .timeout(Duration::from_secs(5))
                .build()
                .unwrap(),
            token: String::new(),
        };
        for _ in 0..150 {
            if desktop
                .client
                .get(format!("{}/healthz", desktop.url))
                .send()
                .await
                .is_ok_and(|r| r.status() == StatusCode::OK)
            {
                let bootstrap = desktop.get("/api/bootstrap").await;
                assert_eq!(bootstrap["hostedModelsConfigured"], true);
                let session = desktop
                    .post(
                        "/api/session",
                        json!({"passphrase":"hosted inference fixture passphrase"}),
                        StatusCode::OK,
                    )
                    .await;
                desktop.token = session["token"].as_str().unwrap().to_owned();
                return desktop;
            }
            if let Some(status) = desktop.process.try_wait().unwrap() {
                panic!("desktop exited before readiness: {status}");
            }
            tokio::time::sleep(Duration::from_millis(20)).await;
        }
        panic!("desktop did not start")
    }

    async fn get(&self, path: &str) -> Value {
        reply(
            self.client
                .get(format!("{}{path}", self.url))
                .bearer_auth(&self.token),
            StatusCode::OK,
        )
        .await
    }

    async fn post(&self, path: &str, body: Value, status: StatusCode) -> Value {
        reply(
            self.client
                .post(format!("{}{path}", self.url))
                .bearer_auth(&self.token)
                .header("Origin", &self.url)
                .json(&body),
            status,
        )
        .await
    }

    async fn import(&self, archive: Vec<u8>) -> Value {
        reply(
            self.client
                .post(format!("{}/api/flows/import", self.url))
                .bearer_auth(&self.token)
                .header("Origin", &self.url)
                .header("Content-Type", "application/x-tar")
                .body(archive),
            StatusCode::OK,
        )
        .await
    }

    async fn start(&self, flow: &str, input: &str, status: StatusCode) -> Value {
        self.post(
            "/api/runs",
            json!({
                "requestId":Uuid::new_v4().to_string(), "flowSha256":flow, "input":input,
            }),
            status,
        )
        .await
    }

    async fn wait(&self, id: &Value, phase: &str, worker: bool) -> Value {
        let path = format!("/api/runs/{}?after=0", id.as_str().unwrap());
        for _ in 0..150 {
            let response = self.get(&path).await;
            if response["run"]["phase"] == phase && response["run"]["workerActive"] == worker {
                return response;
            }
            tokio::time::sleep(Duration::from_millis(20)).await;
        }
        panic!("expected {phase}, last response: {}", self.get(&path).await)
    }
}

async fn reply(request: reqwest::RequestBuilder, status: StatusCode) -> Value {
    let response = request.send().await.unwrap();
    let actual = response.status();
    let value: Value = response.json().await.unwrap();
    assert_eq!(actual, status, "{value}");
    value
}

#[tokio::test(flavor = "multi_thread")]
async fn hosted_run_uses_desktop_api_and_pinned_profile_across_cold_resume() {
    let temp = tempfile::tempdir().unwrap();
    fs::create_dir(temp.path().join("web")).unwrap();
    fs::write(temp.path().join("web/index.html"), "hosted fixture").unwrap();
    let token_file = temp.path().join("token");
    fs::write(&token_file, format!("{TOKEN}\n")).unwrap();

    let requests = Requests::default();
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let endpoint = format!(
        "http://{}/v1/chat/completions",
        listener.local_addr().unwrap()
    );
    let upstream = tokio::spawn(
        axum::serve(
            listener,
            Router::new()
                .route("/v1/chat/completions", post(inference))
                .with_state(requests.clone()),
        )
        .into_future(),
    );

    let (manifest, bundle) = archive();
    let plan = hex_sha256(FLOW.as_bytes());
    let blocked_manifest = starter_manifest("check-total.tar");
    let profile = |revision| {
        json!({
            "endpoint":endpoint, "model":MODEL, "revision":revision,
            "tokenFile":token_file, "expectedSystemFingerprint":"fixture-system",
        "timeoutSeconds":2,
        })
    };
    let write_profiles = |revision| {
        fs::write(
            temp.path().join("profile.json"),
            json!({
                "version":1, "flows":{
                    &manifest:{"reasoner":profile(revision)},
                    &blocked_manifest:{"coder":profile("blocked")},
                },
            })
            .to_string(),
        )
        .unwrap()
    };
    write_profiles("revision-one");
    let desktop = Desktop::open(&temp).await;
    let installed = desktop.import(bundle).await;
    assert_eq!(installed["flow"]["installationSha256"], manifest);
    assert_eq!(installed["flow"]["sha256"], plan);
    let flows = desktop.get("/api/flows").await;
    let blocked = flows["flows"]
        .as_array()
        .unwrap()
        .iter()
        .find(|flow| flow["installationSha256"] == blocked_manifest)
        .unwrap()["sha256"]
        .as_str()
        .unwrap();
    let blocked_details = desktop.get(&format!("/api/flows/{blocked}")).await;
    assert_eq!(blocked_details["canStart"], false);
    assert!(blocked_details["models"]
        .as_array()
        .unwrap()
        .iter()
        .any(|slot| slot["slot"] == "coder"
            && slot["error"]
                .as_str()
                .unwrap_or("")
                .contains("grants tools")));
    let blocked_input = json!({"text":"39.99 and 40.10", "budget":"80"}).to_string();
    assert_eq!(
        desktop
            .start(blocked, &blocked_input, StatusCode::CONFLICT)
            .await["error"]["code"],
        "FLOW_NOT_READY"
    );
    let details = desktop.get(&format!("/api/flows/{plan}")).await;
    assert_eq!(details["canStart"], true);
    assert_eq!(details["models"][0]["sizeBytes"], 0);
    assert_eq!(details["models"][0]["hostedRevision"], "revision-one");
    desktop
        .post(
            &format!("/api/flows/{plan}/models/reasoner/download"),
            json!(null),
            StatusCode::NOT_FOUND,
        )
        .await;
    assert!(requests.values().is_empty());

    let started = desktop
        .start(&plan, "synthetic input", StatusCode::OK)
        .await;
    let id = &started["id"];
    let status = desktop.wait(id, "paused", true).await;
    assert_eq!(status["run"]["canResume"], true);
    assert_eq!(requests.values().len(), 1);
    assert_eq!(requests.values()[0]["max_tokens"], 64);
    drop(desktop);

    let action = format!("/api/runs/{}/action", id.as_str().unwrap());
    write_profiles("changed-revision");
    let desktop = Desktop::open(&temp).await;
    assert_eq!(
        desktop.wait(id, "paused", false).await["run"]["canResume"],
        false
    );
    assert_eq!(
        desktop
            .post(&action, json!({"action":"resume"}), StatusCode::CONFLICT)
            .await["error"]["code"],
        "HOSTED_PROFILE_CHANGED"
    );
    assert_eq!(requests.values().len(), 1);
    drop(desktop);

    write_profiles("revision-one");
    let desktop = Desktop::open(&temp).await;
    assert_eq!(
        desktop.wait(id, "paused", false).await["run"]["canResume"],
        true
    );
    desktop
        .post(&action, json!({"action":"resume"}), StatusCode::OK)
        .await;
    assert_eq!(
        desktop.wait(id, "succeeded", false).await["run"]["report"],
        ANSWER
    );
    assert_eq!(requests.values().len(), 2);
    assert_eq!(requests.values()[1]["max_tokens"], 41);

    let data = temp.path().join("data");
    assert_eq!(fs::read_dir(data.join("models")).unwrap().count(), 0);
    let runs = data.join("trollm/runs");
    let journal_for = |id: &Value| {
        let run_dir = runs.join(id.as_str().unwrap());
        let journal = fs::read_to_string(run_dir.join("events.jsonl")).unwrap();
        let saved = fs::read_to_string(run_dir.join("configuration.json")).unwrap();
        for content in [&journal, &saved] {
            assert!(!content.contains(TOKEN));
            assert!(!content.contains(&endpoint));
        }
        journal
            .lines()
            .map(|line| serde_json::from_str::<Value>(line).unwrap())
            .collect::<Vec<_>>()
    };
    let events = journal_for(id);
    let model_events: Vec<_> = events
        .iter()
        .filter(|line| line["type"] == "model_call")
        .collect();
    assert_eq!(model_events.len(), 2);
    assert_eq!(
        model_events[0]["diagnostics"]["hosted"]["declaredRevision"],
        "revision-one"
    );
    assert_eq!(
        model_events[0]["diagnostics"]["hosted"]["verifiedSystemFingerprint"],
        "fixture-system"
    );
    assert_eq!(
        model_events[0]["diagnostics"]["hosted"]["providerReportedUsage"],
        true
    );
    assert_eq!(
        model_events[0]["diagnostics"]["hosted"]["verifiedReturnedModel"],
        true
    );
    assert_eq!(model_events[0]["tokensIn"], 15);
    assert_eq!(model_events[0]["tokensOut"], 8);
    assert!(events.iter().any(|line| line["type"] == "tool_call_result"));

    for input in [
        "wrong model case",
        "provider error case",
        "provider timeout case",
    ] {
        let started = desktop.start(&plan, input, StatusCode::OK).await;
        let id = &started["id"];
        let run = desktop.wait(id, "failed", false).await;
        assert!(run["run"]["report"].is_null());
        let journal = journal_for(id);
        let call = journal
            .iter()
            .find(|line| line["type"] == "model_call")
            .unwrap();
        assert_eq!(call["failed"], true);
        assert_eq!(
            call["diagnostics"]["hosted"]["verifiedReturnedModel"],
            false
        );
        assert!(call["diagnostics"]["hosted"]["requestElapsedMs"].is_number());
        assert!(call["tokensIn"].is_null());
        assert!(call["tokensOut"].is_null());
        assert!(call["finishReason"].is_null());
        if input.ends_with("timeout case") {
            let elapsed = call["diagnostics"]["hosted"]["requestElapsedMs"]
                .as_u64()
                .unwrap();
            assert!((1900..3500).contains(&elapsed), "{elapsed}");
        }
    }
    let started = desktop
        .start(&plan, "provider cancellation case", StatusCode::OK)
        .await;
    let id = &started["id"];
    tokio::time::timeout(Duration::from_secs(2), async {
        loop {
            if requests.values().len() == 6 {
                break;
            }
            tokio::time::sleep(Duration::from_millis(10)).await;
        }
    })
    .await
    .expect("provider received the in-flight call");
    desktop
        .post(
            &format!("/api/runs/{}/action", id.as_str().unwrap()),
            json!({"action":"cancel"}),
            StatusCode::OK,
        )
        .await;
    requests.release_cancelled_response.notify_one();
    let run = desktop.wait(id, "failed", false).await;
    assert!(run["run"]["report"].is_null());
    let journal = journal_for(id);
    let call = journal
        .iter()
        .find(|event| event["type"] == "model_call")
        .unwrap();
    assert_eq!(call["failed"], true);
    assert!(call["tokensIn"].is_null());
    assert!(call["tokensOut"].is_null());
    assert!(call["finishReason"].is_null());
    assert_eq!(call["diagnostics"]["hosted"]["verifiedReturnedModel"], true);
    assert_eq!(call["diagnostics"]["hosted"]["providerReportedUsage"], true);
    assert_eq!(journal.last().unwrap()["outcome"], "cancelled");
    assert_eq!(requests.values().len(), 6);
    drop(desktop);

    let mut coder = profile("grammar-coder");
    coder["toolMode"] = json!("llamaCppGbnf");
    let (competing_manifest, competing_archive) = competing_bundle();
    fs::write(
        temp.path().join("profile.json"),
        json!({
            "version":1, "flows":{
                &blocked_manifest:{"coder":coder,"reasoner":profile("prose-reasoner")},
                &competing_manifest:{"coder":coder,"reasoner":profile("prose-reasoner")},
            },
        })
        .to_string(),
    )
    .unwrap();
    let desktop = Desktop::open(&temp).await;
    assert_eq!(
        desktop.get(&format!("/api/flows/{blocked}")).await["canStart"],
        true
    );
    let started = desktop.start(blocked, &blocked_input, StatusCode::OK).await;
    let id = &started["id"];
    assert_eq!(
        desktop.wait(id, "succeeded", false).await["run"]["report"],
        ANSWER
    );
    let events = journal_for(id);
    let tool = events
        .iter()
        .find(|event| event["type"] == "model_call")
        .unwrap();
    assert_eq!(tool["diagnostics"]["hosted"]["toolGrammarSent"], true);
    assert!(tool["grammarSha256"].is_string());
    assert!(events
        .iter()
        .any(|event| event["type"] == "tool_call_result"));
    assert_eq!(requests.values().len(), 9);

    for text in [
        "ungranted call case",
        "mixed fence case",
        "context overflow case",
    ] {
        let input = json!({"text": text, "budget":"80"}).to_string();
        let started = desktop.start(blocked, &input, StatusCode::OK).await;
        desktop.wait(&started["id"], "failed", false).await;
        let journal = journal_for(&started["id"]);
        assert!(!journal
            .iter()
            .any(|event| event["type"] == "tool_call_result"));
        assert!(!journal
            .iter()
            .any(|event| event["type"] == "tool_call_intent"));
        if text == "context overflow case" {
            let call = journal
                .iter()
                .find(|event| event["type"] == "model_call")
                .unwrap();
            assert_eq!(call["tokensIn"], 4100);
            assert_eq!(call["diagnostics"]["hosted"]["authoredContextTokens"], 4096);
            assert_eq!(call["diagnostics"]["hosted"]["contextLimitExceeded"], true);
            assert_eq!(call["finishReason"], "length");
        }
    }
    assert_eq!(requests.values().len(), 12);

    let imported = desktop.import(competing_archive).await;
    assert_eq!(imported["flow"]["installationSha256"], competing_manifest);
    let competing = imported["flow"]["sha256"].as_str().unwrap();
    assert_eq!(
        desktop.get(&format!("/api/flows/{competing}")).await["canStart"],
        true
    );
    let input = json!({"text":"Two items cost 39.99 and 40.10 (competing read).","budget":"80"});
    let started = desktop
        .start(competing, &input.to_string(), StatusCode::OK)
        .await;
    let id = &started["id"];
    assert_eq!(
        desktop.wait(id, "succeeded", false).await["run"]["report"],
        ANSWER
    );
    let events = journal_for(id);
    let result = events
        .iter()
        .find(|event| event["type"] == "tool_call_result")
        .unwrap();
    assert_eq!(result["tool"], "calculate");
    assert_eq!(result["node"], "sum");

    let input = json!({"text":"ungranted competing read","budget":"80"}).to_string();
    let started = desktop.start(competing, &input, StatusCode::OK).await;
    desktop.wait(&started["id"], "failed", false).await;
    assert!(!journal_for(&started["id"]).iter().any(|event| {
        event["type"] == "tool_call_intent" || event["type"] == "tool_call_result"
    }));
    assert_eq!(requests.values().len(), 16);
    assert_eq!(fs::read_dir(data.join("models")).unwrap().count(), 0);
    upstream.abort();
}
