use axum::{
    body::Body,
    http::{HeaderMap, Request, StatusCode},
    Router,
};
use http_body_util::BodyExt;
use serde_json::{json, Value};
use std::{fs, os::unix::fs::PermissionsExt, sync::Arc};
use tower::ServiceExt;
use trollm_flow::editor;
use trollm_flow_review::{
    http::{router, router_with_personal, Config},
    personal::PersonalService,
};

const STARTER: &[u8] =
    include_bytes!("../../../../apps/android/app/src/main/assets/flows/text-summary.tar");
const PREFIX: &str = "/api/personal/v1";
const HOST: &str = "personal.example.test:8443";
const ORIGIN: &str = "https://personal.example.test:8443";
const PROJECT: &str = "personal-0123456789abcdef0123456789abcdef";
const OTHER: &str = "personal-1123456789abcdef0123456789abcdef";

struct Fixture {
    root: tempfile::TempDir,
    config: Config,
    owner: String,
}

impl Fixture {
    fn new() -> Self {
        let root = tempfile::tempdir().unwrap();
        let config = Config {
            packages: root.path().join("packages"),
            temp: root.path().join("staging"),
            static_dir: root.path().join("web"),
        };
        fs::create_dir(&config.static_dir).unwrap();
        let data = root.path().join("data");
        fs::create_dir(&data).unwrap();
        fs::set_permissions(data, fs::Permissions::from_mode(0o700)).unwrap();
        let owner = "a".repeat(64);
        let path = root.path().join("owner");
        fs::write(&path, format!("{owner}\n")).unwrap();
        fs::set_permissions(path, fs::Permissions::from_mode(0o600)).unwrap();
        Self {
            root,
            config,
            owner,
        }
    }

    fn service(&self) -> Arc<PersonalService> {
        Arc::new(
            PersonalService::open(
                &self.config,
                &self.root.path().join("data"),
                ORIGIN.into(),
                &self.root.path().join("owner"),
                Some("c".repeat(64)),
                None,
            )
            .unwrap(),
        )
    }

    fn router(&self) -> Router {
        router_with_personal(self.config.clone(), Some(self.service()))
    }
}

fn copy(id: &str) -> Vec<u8> {
    let starter = editor::open(STARTER).unwrap();
    starter.export(id, &starter.settings).unwrap()
}

fn sibling(bytes: &[u8], prompt: &str) -> Vec<u8> {
    let doc = editor::open(bytes).unwrap();
    let mut settings = doc.settings.clone();
    settings.before = prompt.into();
    doc.export(&doc.id, &settings).unwrap()
}

struct Reply {
    status: StatusCode,
    headers: HeaderMap,
    body: Vec<u8>,
}

impl Reply {
    fn json(&self) -> Value {
        serde_json::from_slice(&self.body).unwrap()
    }
}

async fn request(
    app: &Router,
    method: &str,
    path: &str,
    token: Option<&str>,
    device: Option<&str>,
    headers: &[(&str, &str)],
    body: Vec<u8>,
) -> Reply {
    let mut builder = Request::builder()
        .method(method)
        .uri(format!("{PREFIX}{path}"));
    if !headers.iter().any(|(name, _)| *name == "host") {
        builder = builder.header("host", HOST);
    }
    if let Some(token) = token {
        builder = builder.header("authorization", format!("Bearer {token}"));
    }
    if let Some(device) = device {
        builder = builder.header("x-trollm-device", device);
    }
    for (name, value) in headers {
        builder = builder.header(*name, *value);
    }
    let response = app
        .clone()
        .oneshot(builder.body(Body::from(body)).unwrap())
        .await
        .unwrap();
    let (parts, body) = response.into_parts();
    Reply {
        status: parts.status,
        headers: parts.headers,
        body: body.collect().await.unwrap().to_bytes().to_vec(),
    }
}

async fn publish(
    app: &Router,
    owner: &str,
    project: &str,
    parent: Option<&str>,
    key: &str,
    bytes: &[u8],
) -> Reply {
    let if_match;
    let precondition = if let Some(parent) = parent {
        if_match = format!("\"{parent}\"");
        ("if-match", if_match.as_str())
    } else {
        ("if-none-match", "*")
    };
    request(
        app,
        "POST",
        &format!("/projects/{project}"),
        Some(owner),
        None,
        &[
            ("content-type", "application/octet-stream"),
            ("idempotency-key", key),
            precondition,
        ],
        bytes.to_vec(),
    )
    .await
}

async fn pair(app: &Router, owner: &str, project_id: &str) -> Value {
    let response = request(
        app,
        "POST",
        "/pairings",
        Some(owner),
        None,
        &[("content-type", "application/json")],
        serde_json::to_vec(&json!({"projectId":project_id})).unwrap(),
    )
    .await;
    assert_eq!(response.status, StatusCode::OK);
    response.json()
}

async fn redeem(app: &Router, code: &str, device: &str) -> Reply {
    request(
        app,
        "POST",
        "/pairings/redeem",
        None,
        None,
        &[("content-type", "application/json")],
        serde_json::to_vec(&json!({"code":code,"deviceId":device})).unwrap(),
    )
    .await
}

#[tokio::test]
async fn explicit_opt_in_origin_boundary_and_private_storage() {
    let fixture = Fixture::new();
    let disabled = router(fixture.config.clone());
    let reply = request(&disabled, "GET", "/status", None, None, &[], vec![]).await;
    assert_eq!(reply.status, StatusCode::NOT_FOUND);
    let app = fixture.router();
    let reply = request(&app, "GET", "/status", None, None, &[], vec![]).await;
    assert_eq!(reply.status, StatusCode::OK);
    let id = reply.json()["instanceId"].as_str().unwrap().to_owned();
    assert_eq!(id.len(), 64);
    assert_eq!(
        reply.json(),
        json!({"version":1,"origin":ORIGIN,"certificateSha256":"c".repeat(64),"publicKeySha256":null,"instanceId":id})
    );
    assert_eq!(reply.headers["cache-control"], "no-store");
    assert!(!reply.headers.contains_key("access-control-allow-origin"));
    for header in [
        ("host", "wrong.example.test"),
        ("origin", "https://other.example.test"),
        ("origin", "null"),
    ] {
        assert_eq!(
            request(&app, "GET", "/status", None, None, &[header], vec![])
                .await
                .status,
            StatusCode::FORBIDDEN
        );
    }
    assert_eq!(
        request(&app, "GET", "/status?token=secret", None, None, &[], vec![])
            .await
            .status,
        StatusCode::FORBIDDEN
    );
    assert_eq!(
        request(&app, "GET", "/projects", None, None, &[], vec![])
            .await
            .status,
        StatusCode::UNAUTHORIZED
    );
    assert_ne!(
        request(
            &app,
            "GET",
            "/../../owner",
            Some(&fixture.owner),
            None,
            &[],
            vec![]
        )
        .await
        .status,
        StatusCode::OK
    );
    // The configured process must have sole ownership of the private store.
    assert!(PersonalService::open(
        &fixture.config,
        &fixture.root.path().join("data"),
        ORIGIN.into(),
        &fixture.root.path().join("owner"),
        None,
        Some("c".repeat(64)),
    )
    .is_err());
    drop(app);
    let data = fixture.root.path().join("data");
    let owner = fixture.root.path().join("owner");
    assert!(PersonalService::open(
        &fixture.config,
        &data,
        "http://example.test".into(),
        &owner,
        None,
        Some("c".repeat(64))
    )
    .is_err());
    fs::set_permissions(&owner, fs::Permissions::from_mode(0o644)).unwrap();
    assert!(PersonalService::open(
        &fixture.config,
        &data,
        ORIGIN.into(),
        &owner,
        None,
        Some("c".repeat(64))
    )
    .is_err());
    fs::set_permissions(&owner, fs::Permissions::from_mode(0o600)).unwrap();
    let exposed = fixture.config.static_dir.join("private");
    fs::create_dir(&exposed).unwrap();
    fs::set_permissions(&exposed, fs::Permissions::from_mode(0o700)).unwrap();
    assert!(PersonalService::open(
        &fixture.config,
        &exposed,
        ORIGIN.into(),
        &owner,
        None,
        Some("c".repeat(64))
    )
    .is_err());
}

#[tokio::test]
async fn immutable_publication_retry_conflicts_and_concurrent_parent_selection() {
    let fixture = Fixture::new();
    let app = fixture.router();
    let first = copy(PROJECT);
    let key = "1".repeat(32);
    let first_reply = publish(&app, &fixture.owner, PROJECT, None, &key, &first).await;
    assert_eq!(first_reply.status, StatusCode::OK);
    let descriptor = first_reply.json();
    let root = descriptor["revision"].as_str().unwrap();
    assert_eq!(descriptor["parent"], Value::Null);
    assert_eq!(descriptor["projectId"], PROJECT);
    assert_eq!(descriptor["byteSize"], first.len());
    assert_eq!(
        descriptor["archiveSha256"],
        trollm_core::plan::hex_sha256(&first)
    );
    let second = publish(&app, &fixture.owner, PROJECT, None, &key, &first).await;
    assert_eq!(second.status, StatusCode::OK);
    assert_eq!(second.json(), descriptor);
    let left = sibling(&first, "Only owners");
    let right = sibling(&first, "Only deadlines");
    assert_eq!(
        publish(&app, &fixture.owner, PROJECT, Some(root), &key, &left)
            .await
            .status,
        StatusCode::CONFLICT
    );
    let mut repacked = first.clone();
    repacked[136] = b'1';
    assert_eq!(
        publish(
            &app,
            &fixture.owner,
            PROJECT,
            None,
            &"2".repeat(32),
            &repacked
        )
        .await
        .status,
        StatusCode::CONFLICT
    );
    let key_left = "3".repeat(32);
    let key_right = "4".repeat(32);
    let (a, b) = tokio::join!(
        publish(&app, &fixture.owner, PROJECT, Some(root), &key_left, &left),
        publish(
            &app,
            &fixture.owner,
            PROJECT,
            Some(root),
            &key_right,
            &right
        )
    );
    let (winner, loser, rejected_bytes, rejected_key) = if a.status == StatusCode::OK {
        (a, b, right, key_right)
    } else {
        (b, a, left, key_left)
    };
    assert_eq!(winner.status, StatusCode::OK);
    assert_eq!(loser.status, StatusCode::CONFLICT);
    let head = winner.json();
    assert_eq!(head["parent"], root);
    let head_digest = head["revision"].as_str().unwrap();
    let published_loser = publish(
        &app,
        &fixture.owner,
        PROJECT,
        Some(head_digest),
        &rejected_key,
        &rejected_bytes,
    )
    .await;
    assert_eq!(published_loser.status, StatusCode::OK);
    assert_eq!(published_loser.json()["version"], head["version"]);
    let reply = request(
        &app,
        "GET",
        &format!("/projects/{PROJECT}"),
        Some(&fixture.owner),
        None,
        &[],
        vec![],
    )
    .await;
    assert_eq!(reply.json()["revisions"].as_array().unwrap().len(), 3);
    assert_eq!(
        publish(&app, &fixture.owner, PROJECT, None, &key, &first)
            .await
            .json(),
        descriptor
    );
    assert_eq!(
        publish(&app, &fixture.owner, OTHER, None, &"5".repeat(32), &first)
            .await
            .status,
        StatusCode::BAD_REQUEST
    );
    assert_eq!(
        publish(&app, &fixture.owner, OTHER, None, &"6".repeat(32), STARTER)
            .await
            .status,
        StatusCode::BAD_REQUEST
    );
    assert_eq!(
        request(
            &app,
            "POST",
            &format!("/projects/{PROJECT}"),
            Some(&fixture.owner),
            None,
            &[
                ("content-type", "application/octet-stream"),
                ("content-length", "2097153"),
                ("if-none-match", "*"),
                ("idempotency-key", &"7".repeat(32))
            ],
            vec![0; editor::MAX_EDIT_BYTES + 1]
        )
        .await
        .status,
        StatusCode::PAYLOAD_TOO_LARGE
    );
    // Restart preserves head and exact immutable bytes.
    drop(app);
    let app = fixture.router();
    let old = request(
        &app,
        "GET",
        &format!("/projects/{PROJECT}/revisions/{root}/bundle"),
        Some(&fixture.owner),
        None,
        &[],
        vec![],
    )
    .await;
    assert_eq!(old.status, StatusCode::OK);
    assert_eq!(old.headers["content-type"], "application/octet-stream");
    assert_eq!(old.body, first);
}

#[tokio::test]
async fn two_devices_pull_only_pairing_replay_rotation_and_revocation() {
    let fixture = Fixture::new();
    let app = fixture.router();
    let first = copy(PROJECT);
    let descriptor = publish(&app, &fixture.owner, PROJECT, None, &"1".repeat(32), &first)
        .await
        .json();
    assert_eq!(
        publish(
            &app,
            &fixture.owner,
            OTHER,
            None,
            &"2".repeat(32),
            &copy(OTHER)
        )
        .await
        .status,
        StatusCode::OK
    );
    let p1 = pair(&app, &fixture.owner, PROJECT).await;
    let p2 = pair(&app, &fixture.owner, PROJECT).await;
    assert_eq!(p1["origin"], ORIGIN);
    assert_eq!(p1["certificateSha256"], "c".repeat(64));
    let code1 = p1["code"].as_str().unwrap();
    let code2 = p2["code"].as_str().unwrap();
    assert_eq!(code1.len(), 16);
    assert_ne!(code1, code2);
    let device1 = "a".repeat(32);
    let device2 = "b".repeat(32);
    let g1 = redeem(&app, code1, &device1).await.json();
    let g2 = redeem(&app, code2, &device2).await.json();
    let token1 = g1["token"].as_str().unwrap();
    let token2 = g2["token"].as_str().unwrap();
    let grant2 = g2["grantId"].as_str().unwrap();
    assert_eq!(
        redeem(&app, code1, &device1).await.status,
        StatusCode::UNAUTHORIZED
    );
    let path = format!("/projects/{PROJECT}");
    assert_eq!(
        request(
            &app,
            "GET",
            &path,
            Some(token1),
            Some(&device2),
            &[],
            vec![]
        )
        .await
        .status,
        StatusCode::UNAUTHORIZED
    );
    assert_eq!(
        request(&app, "GET", &path, Some(token1), None, &[], vec![])
            .await
            .status,
        StatusCode::UNAUTHORIZED
    );
    assert_eq!(
        request(
            &app,
            "GET",
            &format!("/projects/{OTHER}"),
            Some(token1),
            Some(&device1),
            &[],
            vec![]
        )
        .await
        .status,
        StatusCode::FORBIDDEN
    );
    assert_eq!(
        request(
            &app,
            "GET",
            "/projects",
            Some(token1),
            Some(&device1),
            &[],
            vec![]
        )
        .await
        .status,
        StatusCode::UNAUTHORIZED
    );
    assert_eq!(
        request(
            &app,
            "POST",
            &path,
            Some(token1),
            Some(&device1),
            &[
                ("content-type", "application/octet-stream"),
                ("if-none-match", "*"),
                ("idempotency-key", &"3".repeat(32))
            ],
            first.clone()
        )
        .await
        .status,
        StatusCode::UNAUTHORIZED
    );
    let digest = descriptor["revision"].as_str().unwrap();
    let bundle_path = format!("{path}/revisions/{digest}/bundle");
    let pulled = request(
        &app,
        "GET",
        &bundle_path,
        Some(token2),
        Some(&device2),
        &[],
        vec![],
    )
    .await;
    assert_eq!(pulled.status, StatusCode::OK);
    assert_eq!(pulled.body, first);
    assert_eq!(
        request(
            &app,
            "DELETE",
            &format!("/grants/{grant2}"),
            Some(token1),
            Some(&device1),
            &[],
            vec![]
        )
        .await
        .status,
        StatusCode::FORBIDDEN
    );
    // Neither bearer nor pairing challenge is persisted in clear text.
    let index = fs::read_to_string(fixture.root.path().join("data/index.json")).unwrap();
    for secret in [token1, token2, code1, code2, &fixture.owner] {
        assert!(!index.contains(secret));
    }
    drop(app);
    let app = fixture.router();
    assert_eq!(
        request(
            &app,
            "GET",
            &path,
            Some(token2),
            Some(&device2),
            &[],
            vec![]
        )
        .await
        .status,
        StatusCode::OK
    );
    let rotate = pair(&app, &fixture.owner, PROJECT).await;
    let rotated = redeem(&app, rotate["code"].as_str().unwrap(), &device1)
        .await
        .json();
    assert_eq!(
        request(
            &app,
            "GET",
            &path,
            Some(token1),
            Some(&device1),
            &[],
            vec![]
        )
        .await
        .status,
        StatusCode::UNAUTHORIZED
    );
    let token_rotated = rotated["token"].as_str().unwrap();
    assert_eq!(
        request(
            &app,
            "GET",
            &path,
            Some(token_rotated),
            Some(&device1),
            &[],
            vec![]
        )
        .await
        .status,
        StatusCode::OK
    );
    assert_eq!(
        request(
            &app,
            "DELETE",
            &format!("/grants/{grant2}"),
            Some(&fixture.owner),
            None,
            &[],
            vec![]
        )
        .await
        .status,
        StatusCode::NO_CONTENT
    );
    assert_eq!(
        request(
            &app,
            "GET",
            &bundle_path,
            Some(token2),
            Some(&device2),
            &[],
            vec![]
        )
        .await
        .status,
        StatusCode::UNAUTHORIZED
    );
    let grant = rotated["grantId"].as_str().unwrap();
    assert_eq!(
        request(
            &app,
            "DELETE",
            &format!("/grants/{grant}"),
            Some(token_rotated),
            Some(&device1),
            &[],
            vec![]
        )
        .await
        .status,
        StatusCode::NO_CONTENT
    );
    let list = request(
        &app,
        "GET",
        "/grants",
        Some(&fixture.owner),
        None,
        &[],
        vec![],
    )
    .await;
    assert_eq!(list.json(), json!({"grants":[]}));
}

#[tokio::test]
async fn instance_changes_invalidate_pending_invitations_and_grants_without_losing_archive() {
    let fixture = Fixture::new();
    let owner_file = fixture.root.path().join("owner");
    let directory = fixture.root.path().join("data");
    let open = |origin: &str, public_pin: &str| {
        Arc::new(
            PersonalService::open(
                &fixture.config,
                &directory,
                origin.into(),
                &owner_file,
                None,
                Some(public_pin.repeat(64)),
            )
            .unwrap(),
        )
    };
    let authority = || router_with_personal(fixture.config.clone(), Some(open(ORIGIN, "e")));
    let app = authority();
    let doc = publish(
        &app,
        &fixture.owner,
        PROJECT,
        None,
        &"2".repeat(32),
        &copy(PROJECT),
    )
    .await
    .json();
    assert_eq!(doc["reader"], "trollm.editor.text.v1");
    let project = format!("/projects/{PROJECT}");
    let invite = pair(&app, &fixture.owner, PROJECT).await;
    let old = invite["instanceId"].as_str().unwrap().to_string();
    assert_eq!(invite["publicKeySha256"], "e".repeat(64));
    let id = "a".repeat(32);
    let grant = redeem(&app, invite["code"].as_str().unwrap(), &id)
        .await
        .json();
    let token = grant["token"].as_str().unwrap();
    let outstanding = pair(&app, &fixture.owner, PROJECT).await;
    drop(app);
    let app = authority();
    assert_eq!(
        request(&app, "GET", &project, Some(token), Some(&id), &[], vec![])
            .await
            .status,
        StatusCode::OK
    );
    assert_eq!(
        request(&app, "GET", "/status", None, None, &[], vec![])
            .await
            .json()["instanceId"],
        old
    );
    drop(app);
    // Rotate and restore each input. No previous permission should be resurrected.
    for change in ["public-key", "origin", "owner", "trust-mode"] {
        let app = authority();
        let pending = pair(&app, &fixture.owner, PROJECT).await;
        let fresh = pair(&app, &fixture.owner, PROJECT).await;
        let auth = redeem(&app, fresh["code"].as_str().unwrap(), &id)
            .await
            .json();
        let previous = auth["token"].as_str().unwrap();
        drop(app);
        match change {
            "public-key" => drop(open(ORIGIN, "f")),
            "origin" => drop(open("https://different.example", "e")),
            "owner" => {
                fs::write(&owner_file, "c".repeat(64)).unwrap();
                drop(open(ORIGIN, "e"));
                fs::write(&owner_file, &fixture.owner).unwrap();
            }
            _ => drop(fixture.service()),
        }
        let app = authority();
        let current = request(&app, "GET", "/status", None, None, &[], vec![])
            .await
            .json();
        assert_ne!(current["instanceId"], pending["instanceId"]);
        assert_ne!(current["instanceId"], old);
        assert_eq!(
            request(
                &app,
                "GET",
                &project,
                Some(previous),
                Some(&id),
                &[],
                vec![]
            )
            .await
            .status,
            StatusCode::UNAUTHORIZED
        );
        assert_ne!(
            redeem(&app, pending["code"].as_str().unwrap(), &id)
                .await
                .status,
            StatusCode::OK
        );
        assert_ne!(
            redeem(&app, outstanding["code"].as_str().unwrap(), &id)
                .await
                .status,
            StatusCode::OK
        );
        assert_eq!(
            request(
                &app,
                "GET",
                &project,
                Some(&fixture.owner),
                None,
                &[],
                vec![]
            )
            .await
            .json()["head"],
            doc
        );
    }
}
