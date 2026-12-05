//! Authenticated, write-only custody of explicitly shared evidence for a single workspace.
mod execution_metrics;
mod frozen_metrics;
mod phase_metrics;
mod wire;

use std::borrow::Cow;
use std::collections::BTreeSet;
use std::fs::{self, File, OpenOptions};
use std::io::{ErrorKind, Read, Write};
use std::os::unix::fs::OpenOptionsExt;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use anyhow::{ensure, Context, Result};
use axum::body::Bytes;
use axum::extract::{DefaultBodyLimit, Path as RoutePath, Query, Request, State};
use axum::http::{header, StatusCode};
use axum::middleware::{self, Next};
use axum::response::{IntoResponse, Response};
use axum::routing::{get, post, put};
use axum::{Extension, Json, Router};
use ring::hmac;
use rustix::fs::{flock, FlockOperation};
use serde::de::{IgnoredAny, MapAccess, Visitor};
use serde::{Deserialize, Deserializer};
use serde_json::json;
use sha2::{Digest, Sha256};
use tokio::sync::{OwnedSemaphorePermit, Semaphore};
use tower_http::timeout::TimeoutLayer;
use uuid::Uuid;
use zeroize::Zeroizing;

use crate::vault::{check_private_file, private_directory, random_array};

pub const MAX_RECEIPT: usize = 16 * 1024 * 1024;
const DEFAULT_SPACE: u64 = 1024 * 1024 * 1024;
const MAX_OBJECTS: usize = 4096;

struct Store {
    path: PathBuf,
    quota: u64,
    key: hmac::Key,
    tag: hmac::Tag,
    _owner: File,
    writer: Mutex<()>,
    requests: Arc<Semaphore>,
    destinations: BTreeSet<String>,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct Envelope<'a> {
    #[serde(borrow)]
    format: Cow<'a, str>,
    run_id: Option<Uuid>,
    #[serde(borrow)]
    flow_sha256: Option<Cow<'a, str>>,
    #[serde(borrow)]
    case_pack_sha256: Option<Cow<'a, str>>,
    level: Option<&'a str>,
    source: Option<&'a str>,
    context_tokens: Option<u32>,
    provenance: Option<GenieOrigin<'a>>,
    #[serde(default, deserialize_with = "object_present")]
    journals: bool,
    #[serde(default, deserialize_with = "object_present")]
    model_check: bool,
    pack: Option<PackHeader<'a>>,
    #[serde(default, deserialize_with = "array_present")]
    observations: bool,
}
#[derive(Deserialize)]
struct GenieOrigin<'a> {
    format: &'a str,
    runtime: GenieBackend<'a>,
    sha256: GenieHashes<'a>,
}
#[derive(Deserialize)]
struct GenieBackend<'a> {
    backend: &'a str,
}
#[derive(Deserialize)]
struct GenieHashes<'a> {
    profile: &'a str,
}

#[derive(Deserialize)]
struct PackHeader<'a> {
    format: &'a str,
}

fn object_present<'de, D: Deserializer<'de>>(d: D) -> Result<bool, D::Error> {
    struct Object;
    impl<'de> Visitor<'de> for Object {
        type Value = bool;
        fn expecting(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {
            f.write_str("an evidence object")
        }
        fn visit_map<A: MapAccess<'de>>(self, mut a: A) -> Result<bool, A::Error> {
            while a.next_entry::<IgnoredAny, IgnoredAny>()?.is_some() {}
            Ok(true)
        }
    }
    d.deserialize_map(Object)
}
fn array_present<'de, D: Deserializer<'de>>(d: D) -> Result<bool, D::Error> {
    struct Array;
    impl<'de> Visitor<'de> for Array {
        type Value = bool;
        fn expecting(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {
            f.write_str("an observation array")
        }
        fn visit_seq<A: serde::de::SeqAccess<'de>>(self, mut a: A) -> Result<bool, A::Error> {
            let mut count = 0;
            while a.next_element::<IgnoredAny>()?.is_some() {
                count += 1;
                if count > 16384 {
                    return Err(serde::de::Error::custom("too many observations"));
                }
            }
            Ok(count > 0)
        }
    }
    d.deserialize_seq(Array)
}

fn digest_name(s: &str) -> bool {
    s.len() == 64
        && s.bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

fn numeric_validator(format: &str) -> Option<fn(&[u8]) -> bool> {
    match format {
        execution_metrics::FORMAT => Some(execution_metrics::admitted),
        phase_metrics::FORMAT => Some(phase_metrics::admitted),
        frozen_metrics::FORMAT => Some(frozen_metrics::admitted),
        _ => None,
    }
}

impl Envelope<'_> {
    fn is_case_results(&self) -> bool {
        self.format == "trollm.case-results.v1"
            && self.case_pack_sha256.as_deref().is_some_and(digest_name)
            && self
                .pack
                .as_ref()
                .is_some_and(|p| p.format == "trollm.case-pack.v1")
            && self.observations
    }
}

fn admitted(bytes: &[u8]) -> bool {
    let Ok(e) = serde_json::from_slice::<Envelope>(bytes) else {
        return false;
    };
    if let Some(validate) = numeric_validator(&e.format) {
        return validate(bytes);
    }
    match e.format.as_ref() {
        "trollm.android-diagnostic.v1" => {
            e.run_id.is_some()
                && e.flow_sha256.as_deref().is_some_and(digest_name)
                && matches!(e.level, Some("receipts" | "content"))
        }
        "trollm.case-results.v1" => e.is_case_results(),
        "trollm.genie-device-profile.v1" => {
            e.source == Some("operator-attested-physical-device")
                && e.context_tokens.is_some_and(|n| n > 0)
                && e.provenance.is_some_and(|p| {
                    p.format == "trollm.genie-profile-provenance.v1"
                        && p.runtime.backend == "QnnHtp"
                        && digest_name(p.sha256.profile)
                })
        }
        _ => false,
    }
}

fn new_file(path: &Path) -> std::io::Result<File> {
    OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .custom_flags(libc::O_NOFOLLOW | libc::O_CLOEXEC)
        .open(path)
}

impl Store {
    fn open(path: &Path, token_path: &Path, quota: u64, destinations: &[&str]) -> Result<Self> {
        ensure!(
            destinations
                .iter()
                .all(|d| matches!(*d, "mlflow" | "evalhub" | "evalhub-recorded")),
            "Unknown delivery destination"
        );
        ensure!(quota > 0, "Evidence quota must be positive");
        private_directory(path)?;
        let lock = OpenOptions::new()
            .read(true)
            .write(true)
            .create(true)
            .truncate(false)
            .mode(0o600)
            .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK | libc::O_CLOEXEC)
            .open(path.join(".writer.lock"))?;
        check_private_file(&lock.metadata()?)?;
        flock(&lock, FlockOperation::NonBlockingLockExclusive)
            .context("evidence storage already in use")?;
        // Follow projected Secret symlinks, but require a bounded regular file.
        let mut raw = Zeroizing::new(Vec::new());
        let token = OpenOptions::new()
            .read(true)
            .custom_flags(libc::O_NONBLOCK | libc::O_CLOEXEC)
            .open(token_path)?;
        ensure!(
            token.metadata()?.is_file(),
            "Invalid evidence credential file"
        );
        token.take(1025).read_to_end(&mut raw)?;
        let bytes = raw.strip_suffix(b"\n").unwrap_or(&raw);
        let bytes = bytes.strip_suffix(b"\r").unwrap_or(bytes);
        ensure!(
            (32..=512).contains(&bytes.len()) && bytes.iter().all(u8::is_ascii_graphic),
            "Invalid evidence credential"
        );
        let key = hmac::Key::new(hmac::HMAC_SHA256, &random_array::<32>()?);
        let tag = hmac::sign(&key, bytes);
        // Only this process owns the workspace. Remove an incomplete upload left by a previous owner.
        let queue = path.join("queue");
        private_directory(&queue)?;
        for directory in [path, &queue] {
            match fs::remove_file(directory.join(".uploading")) {
                Err(e) if e.kind() != ErrorKind::NotFound => return Err(e.into()),
                _ => {}
            }
        }
        Ok(Self {
            path: path.to_owned(),
            quota,
            key,
            tag,
            _owner: lock,
            writer: Mutex::new(()),
            requests: Arc::new(Semaphore::new(4)),
            destinations: destinations.iter().map(|d| (*d).to_owned()).collect(),
        })
    }

    fn save(&self, name: &str, bytes: &[u8]) -> Result<StatusCode> {
        let _guard = self
            .writer
            .lock()
            .map_err(|_| anyhow::anyhow!("storage lock unavailable"))?;
        let dst = self.path.join(format!("{name}.json"));
        match OpenOptions::new()
            .read(true)
            .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
            .open(&dst)
        {
            Ok(mut old) => {
                let md = old.metadata()?;
                check_private_file(&md)?;
                ensure!(md.len() == bytes.len() as u64, "retained size differs");
                let mut hash = Sha256::new();
                std::io::copy(&mut old, &mut hash)?;
                ensure!(
                    format!("{:x}", hash.finalize()) == name,
                    "retained digest differs"
                );
                File::open(&self.path)?.sync_all()?;
                return Ok(StatusCode::OK);
            }
            Err(e) if e.kind() == ErrorKind::NotFound => {}
            Err(e) => return Err(e.into()),
        }
        let mut used = bytes.len() as u64;
        let mut count = 0usize;
        for item in fs::read_dir(&self.path)? {
            let entry = item?;
            let file = entry.file_name();
            if file
                .to_str()
                .and_then(|n| n.strip_suffix(".json"))
                .is_some_and(digest_name)
            {
                let md = fs::symlink_metadata(entry.path())?;
                check_private_file(&md)?;
                used = used.saturating_add(md.len());
                count += 1;
            }
        }
        if count >= MAX_OBJECTS || used > self.quota {
            return Ok(StatusCode::INSUFFICIENT_STORAGE);
        }
        publish(&self.path, &dst, bytes)?;
        Ok(StatusCode::CREATED)
    }
    fn enqueue(&self, digest: &str, target: &str, content: bool) -> Result<StatusCode> {
        let _guard = self
            .writer
            .lock()
            .map_err(|_| anyhow::anyhow!("storage lock unavailable"))?;
        let archive = self.path.join(format!("{digest}.json"));
        let Some(bytes) = retained(&archive, MAX_RECEIPT)? else {
            return Ok(StatusCode::NOT_FOUND);
        };
        ensure!(
            format!("{:x}", Sha256::digest(&bytes)) == digest,
            "retained object has changed"
        );
        let header: Envelope = serde_json::from_slice(&bytes)?;
        if numeric_validator(&header.format)
            .is_some_and(|validate| target != "mlflow" || content || !validate(&bytes))
            || (target == "evalhub-recorded" && (content || !header.is_case_results()))
        {
            return Ok(StatusCode::UNPROCESSABLE_ENTITY);
        }
        if content
            && (target != "mlflow"
                || header.format != "trollm.android-diagnostic.v1"
                || header.level != Some("content")
                || !header.journals)
        {
            return Ok(StatusCode::UNPROCESSABLE_ENTITY);
        }
        if (header.format == "trollm.genie-device-profile.v1" && (content || target != "mlflow"))
            || (target == "evalhub"
                && (content
                    || header.model_check
                    || !header.case_pack_sha256.as_deref().is_some_and(digest_name)))
        {
            return Ok(StatusCode::UNPROCESSABLE_ENTITY);
        }
        let queue = self.path.join("queue");
        let suffix = if content { "mlflow-content" } else { target };
        let path = queue.join(format!("{digest}.{suffix}.json"));
        let intent = serde_json::to_vec(&json!({"format":"trollm.delivery-intent.v1",
            "sha256":digest, "target":target, "includeReviewedContent":content}))?;
        if let Some(old) = retained(&path, 1024)? {
            ensure!(old == intent, "existing delivery intent differs");
            File::open(&queue)?.sync_all()?;
            return Ok(StatusCode::OK);
        }
        publish(&queue, &path, &intent)?;
        Ok(StatusCode::ACCEPTED)
    }
}

fn publish(directory: &Path, dst: &Path, bytes: &[u8]) -> Result<()> {
    let staging = directory.join(".uploading");
    let mut file = new_file(&staging)?;
    let result = (|| -> Result<()> {
        file.write_all(bytes)?;
        file.sync_all()?;
        fs::rename(&staging, dst)?;
        File::open(directory)?.sync_all()?;
        Ok(())
    })();
    if result.is_err() {
        let _ = fs::remove_file(staging);
    }
    result?;
    Ok(())
}

fn retained(path: &Path, limit: usize) -> Result<Option<Vec<u8>>> {
    let file = match OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(path)
    {
        Ok(file) => file,
        Err(e) if e.kind() == ErrorKind::NotFound => return Ok(None),
        Err(e) => return Err(e.into()),
    };
    check_private_file(&file.metadata()?)?;
    let mut bytes = Vec::new();
    file.take(limit as u64 + 1).read_to_end(&mut bytes)?;
    ensure!(bytes.len() <= limit, "retained file exceeds limit");
    Ok(Some(bytes))
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct DeliveryRequest {
    include_reviewed_content: bool,
}

async fn queue_delivery(
    State(store): State<Arc<Store>>,
    RoutePath((digest, target)): RoutePath<(String, String)>,
    Extension(permit): Extension<Arc<OwnedSemaphorePermit>>,
    Json(req): Json<DeliveryRequest>,
) -> Response {
    if !digest_name(&digest) {
        return StatusCode::BAD_REQUEST.into_response();
    }
    if !store.destinations.contains(&target) {
        return StatusCode::NOT_FOUND.into_response();
    }
    let id = digest.clone();
    let name = target.clone();
    let result = tokio::task::spawn_blocking(move || {
        let _permit = permit;
        store.enqueue(&id, &name, req.include_reviewed_content)
    })
    .await;
    match result {
        Ok(Ok(status @ (StatusCode::ACCEPTED | StatusCode::OK))) => (
            status,
            Json(json!({"sha256":digest,"target":target,"status":"accepted"})),
        )
            .into_response(),
        Ok(Ok(status)) => status.into_response(),
        _ => StatusCode::SERVICE_UNAVAILABLE.into_response(),
    }
}

#[derive(Default, Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct StatusQuery {
    #[serde(default)]
    include_reviewed_content: bool,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct WorkerState {
    format: String,
    state: String,
    intent_sha256: String,
    request_sha256: Option<String>,
    remote_id: Option<String>,
    reason_code: Option<String>,
}

async fn delivery_status(
    State(store): State<Arc<Store>>,
    RoutePath((digest, target)): RoutePath<(String, String)>,
    Query(query): Query<StatusQuery>,
    Extension(permit): Extension<Arc<OwnedSemaphorePermit>>,
) -> Response {
    if !digest_name(&digest) || (query.include_reviewed_content && target != "mlflow") {
        return StatusCode::BAD_REQUEST.into_response();
    }
    if !store.destinations.contains(&target) {
        return StatusCode::NOT_FOUND.into_response();
    }
    let mode = if query.include_reviewed_content {
        "mlflow-content"
    } else {
        &target
    };
    let file = format!("{digest}.{mode}.json");
    let result = tokio::task::spawn_blocking(move || -> Result<Option<serde_json::Value>> {
        let _permit = permit;
        let Some(intent) = retained(&store.path.join("queue").join(&file), 1024)? else {
            return Ok(None);
        };
        let mut value = json!({"sha256":digest,"target":target,"status":"queued"});
        if let Some(raw) = retained(&store.path.join("state").join(&file), 4096)? {
            let state: WorkerState = serde_json::from_slice(&raw)?;
            let mut request: serde_json::Value = serde_json::from_slice(&intent)?;
            request.sort_all_objects();
            let intent_pin = format!("{:x}", Sha256::digest(serde_json::to_vec(&request)?));
            let before_send = matches!(state.state.as_str(), "blocked" | "error");
            let valid_state = if before_send {
                state.request_sha256.is_none()
                    && state.remote_id.is_none()
                    && match (state.state.as_str(), state.reason_code.as_deref()) {
                        ("blocked", Some("invalid-evidence"))
                        | ("error", Some("target-unavailable")) => true,
                        ("blocked", Some("execution-conflict")) => {
                            target == "mlflow" && !query.include_reviewed_content
                        }
                        _ => false,
                    }
            } else {
                state.request_sha256.as_deref().is_some_and(digest_name)
                    && matches!(
                        state.state.as_str(),
                        "creating" | "fenced" | "accepted" | "completed"
                    )
            };
            ensure!(
                state.format == "trollm.delivery-state.v1"
                    && state.intent_sha256 == intent_pin
                    && valid_state,
                "Invalid delivery state"
            );
            if before_send {
                value["reasonCode"] = json!(state.reason_code);
            }
            value["status"] = json!(state.state);
            if let Some(id) = state.remote_id {
                ensure!(
                    !id.is_empty()
                        && id.len() <= 128
                        && id
                            .bytes()
                            .all(|b| b.is_ascii_alphanumeric() || b"._:-".contains(&b)),
                    "Invalid provider identifier"
                );
                value["remoteId"] = json!(id);
            }
        }
        Ok(Some(value))
    })
    .await;
    match result {
        Ok(Ok(Some(value))) => Json(value).into_response(),
        Ok(Ok(None)) => StatusCode::NOT_FOUND.into_response(),
        _ => StatusCode::SERVICE_UNAVAILABLE.into_response(),
    }
}

async fn access(State(s): State<Arc<Store>>, mut request: Request, next: Next) -> Response {
    let mut values = request.headers().get_all(header::AUTHORIZATION).iter();
    let token = values
        .next()
        .and_then(|h| h.to_str().ok())
        .and_then(|v| v.strip_prefix("Bearer "));
    if values.next().is_some()
        || !token.is_some_and(|t| {
            t.len() <= 512 && hmac::verify(&s.key, t.as_bytes(), s.tag.as_ref()).is_ok()
        })
    {
        return (
            StatusCode::UNAUTHORIZED,
            [(header::WWW_AUTHENTICATE, "Bearer")],
        )
            .into_response();
    }
    let Ok(slot) = Arc::clone(&s.requests).try_acquire_owned() else {
        return StatusCode::TOO_MANY_REQUESTS.into_response();
    };
    // Keep this permit with the disk operation even if the client or HTTP timeout cancels the handler.
    request.extensions_mut().insert(Arc::new(slot));
    next.run(request).await
}

async fn receive(
    State(s): State<Arc<Store>>,
    RoutePath(name): RoutePath<String>,
    headers: axum::http::HeaderMap,
    Extension(permit): Extension<Arc<OwnedSemaphorePermit>>,
    data: Bytes,
) -> Response {
    if headers
        .get(header::CONTENT_TYPE)
        .and_then(|v| v.to_str().ok())
        .and_then(|s| s.split(';').next())
        .is_none_or(|v| !v.trim().eq_ignore_ascii_case("application/json"))
    {
        return StatusCode::UNSUPPORTED_MEDIA_TYPE.into_response();
    }
    if !digest_name(&name) {
        return StatusCode::BAD_REQUEST.into_response();
    }
    let digest = name.clone();
    let outcome = tokio::task::spawn_blocking(move || {
        let _permit = permit;
        if format!("{:x}", Sha256::digest(&data)) != name {
            return Ok(StatusCode::UNPROCESSABLE_ENTITY);
        }
        if !admitted(&data) {
            return Ok(StatusCode::BAD_REQUEST);
        }
        s.save(&name, &data)
    })
    .await;
    match outcome {
        Ok(Ok(status @ (StatusCode::OK | StatusCode::CREATED))) => {
            (status, Json(json!({"sha256":digest,"status":"stored"}))).into_response()
        }
        Ok(Ok(status)) => status.into_response(),
        _ => StatusCode::SERVICE_UNAVAILABLE.into_response(),
    }
}

pub fn router(path: &Path, token_file: &Path, quota: u64) -> Result<Router> {
    router_with_destinations(path, token_file, quota, &[])
}

pub fn router_with_destinations(
    path: &Path,
    token_file: &Path,
    quota: u64,
    targets: &[&str],
) -> Result<Router> {
    let store = Arc::new(Store::open(path, token_file, quota, targets)?);
    let upload = Router::new()
        .route("/v1/evidence/{digest}", put(receive))
        .route(
            "/v1/evidence/{digest}/deliveries/{target}",
            post(queue_delivery)
                .get(delivery_status)
                .layer(DefaultBodyLimit::max(1024)),
        )
        .route_layer(middleware::from_fn_with_state(store.clone(), access))
        .layer(DefaultBodyLimit::max(MAX_RECEIPT))
        .layer(TimeoutLayer::with_status_code(
            StatusCode::REQUEST_TIMEOUT,
            Duration::from_secs(60),
        ));
    Ok(upload
        .route("/healthz", get(|| async { StatusCode::OK }))
        .with_state(store))
}

pub fn from_env() -> Result<Router> {
    let root = std::env::var_os("TROLLM_EVIDENCE_ROOT").context("set TROLLM_EVIDENCE_ROOT")?;
    let token =
        std::env::var_os("TROLLM_EVIDENCE_TOKEN_FILE").context("set TROLLM_EVIDENCE_TOKEN_FILE")?;
    let quota = std::env::var("TROLLM_EVIDENCE_MAX_BYTES")
        .ok()
        .map(|v| v.parse::<u64>())
        .transpose()?
        .unwrap_or(DEFAULT_SPACE);
    let configured = std::env::var("TROLLM_EVIDENCE_DESTINATIONS").unwrap_or_default();
    let targets: Vec<_> = configured
        .split(',')
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .collect();
    router_with_destinations(Path::new(&root), Path::new(&token), quota, &targets)
}
