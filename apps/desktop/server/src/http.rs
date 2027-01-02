use std::path::PathBuf;
use std::sync::Arc;
use std::time::Duration;

use anyhow::{ensure, Context};
use axum::body::{Body, Bytes};
use axum::extract::rejection::{JsonRejection, PathRejection, QueryRejection};
use axum::extract::{DefaultBodyLimit, Extension, FromRequest, Path, Query, Request, State};
use axum::http::{header, HeaderMap, HeaderValue, StatusCode};
use axum::middleware::{self, Next};
use axum::response::{IntoResponse, Redirect, Response};
use axum::routing::{any, get, post, put};
use axum::{Json, Router};
use futures_util::stream;
use serde::de::DeserializeOwned;
use serde::Deserialize;
use serde_json::{json, Value};
use tower_http::services::ServeDir;
use zeroize::Zeroizing;

use crate::connections::ManualMode;
use crate::error::{ApiError, Result};
use crate::flows::is_sha;
use crate::runs::{backend, start_uncertain, Host, RunAction, StartRequest, ViewerConfig};

const JSON_LIMIT: usize = 512 * 1024;
const MAX_PASSPHRASE: usize = 1024;

#[derive(Clone)]
pub struct Origins {
    primary: SiteOrigin,
    alias: Option<SiteOrigin>,
}

#[derive(Clone)]
struct SiteOrigin {
    value: String,
    authority: String,
    scheme: String,
}

impl SiteOrigin {
    fn parse(value: &str) -> anyhow::Result<Self> {
        let url = url::Url::parse(value).context("invalid desktop origin")?;
        ensure!(
            matches!(url.scheme(), "http" | "https")
                && url.host_str().is_some()
                && url.origin().ascii_serialization() == value,
            "desktop origin must be an exact HTTP(S) origin without a path or credentials"
        );
        let (_, authority) = value
            .split_once("://")
            .context("missing desktop authority")?;
        Ok(Self {
            value: value.to_owned(),
            authority: authority.to_owned(),
            scheme: url.scheme().to_owned(),
        })
    }
}

impl Origins {
    pub fn new(primary: &str, alias: Option<&str>) -> anyhow::Result<Self> {
        let primary = SiteOrigin::parse(primary)?;
        let alias = alias.map(SiteOrigin::parse).transpose()?;
        if let Some(alias) = &alias {
            let primary_url = url::Url::parse(&primary.value)?;
            let alias_url = url::Url::parse(&alias.value)?;
            let loopback = |url: &url::Url| match url.host() {
                Some(url::Host::Domain(host)) => host == "localhost",
                Some(url::Host::Ipv4(ip)) => ip.is_loopback(),
                Some(url::Host::Ipv6(ip)) => ip.is_loopback(),
                None => false,
            };
            ensure!(
                loopback(&primary_url)
                    && loopback(&alias_url)
                    && primary_url.scheme() == alias_url.scheme()
                    && primary_url.port_or_known_default() == alias_url.port_or_known_default()
                    && primary.value != alias.value,
                "desktop origin alias must identify the same loopback listener"
            );
        }
        Ok(Self { primary, alias })
    }

    pub fn authority(&self) -> &str {
        &self.primary.authority
    }

    pub fn callback_url(&self) -> String {
        format!("{}/oauth/callback", self.primary.value)
    }

    fn perfetto_viewer(&self, configured: Option<&ViewerConfig>) -> ViewerAdmission {
        let Some(viewer) = configured else {
            return ViewerAdmission::default();
        };
        // Session isolation needs distinct hostnames, even on different
        // ports. Include all accepted Desktop aliases in this check.
        if std::iter::once(&self.primary)
            .chain(self.alias.iter())
            .filter_map(|site| url::Url::parse(&site.value).ok())
            .any(|site| site.host_str() == viewer.url.host_str())
        {
            return ViewerAdmission::default();
        }
        ViewerAdmission {
            url: Some(viewer.url.to_string()),
            frame_source: (viewer.embed && viewer.url.path() == "/perfetto/")
                .then(|| format!("{}/perfetto/", viewer.url.origin().ascii_serialization())),
        }
    }

    fn admits(&self, request: &Request) -> bool {
        let mut hosts = request.headers().get_all(header::HOST).iter();
        let host = match hosts.next() {
            Some(host) => host.to_str().ok(),
            None => request
                .uri()
                .authority()
                .map(|authority| authority.as_str()),
        };
        let Some(host) = host else {
            return false;
        };
        if hosts.next().is_some() {
            return false;
        }
        let Some(site) = std::iter::once(&self.primary)
            .chain(self.alias.iter())
            .find(|site| site.authority.eq_ignore_ascii_case(host))
        else {
            return false;
        };
        if request
            .uri()
            .authority()
            .is_some_and(|authority| !authority.as_str().eq_ignore_ascii_case(host))
            || request
                .uri()
                .scheme_str()
                .is_some_and(|scheme| scheme != site.scheme)
        {
            return false;
        }
        let mut origins = request.headers().get_all(header::ORIGIN).iter();
        match origins.next() {
            Some(origin) => origin.as_bytes() == site.value.as_bytes() && origins.next().is_none(),
            None => true,
        }
    }
}

#[derive(Clone, Debug, Default)]
struct ViewerAdmission {
    url: Option<String>,
    frame_source: Option<String>,
}

impl ViewerAdmission {
    fn content_security_policy(&self) -> HeaderValue {
        let policy = "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'";
        let Some(source) = &self.frame_source else {
            // The default policy does not allow any cross-origin frames.
            return HeaderValue::from_static(policy);
        };
        HeaderValue::from_str(&format!("{policy}; frame-src {source}"))
            .unwrap_or_else(|_| HeaderValue::from_static(policy))
    }

    fn add_info(&self, result: &mut Value) {
        if let Some(url) = &self.url {
            result["viewerUrl"] = json!(url);
            result["viewerEmbedded"] = json!(self.frame_source.is_some());
        }
    }
}

pub fn router(host: Arc<Host>, origins: Origins, static_dir: PathBuf) -> Router {
    let viewer = origins.perfetto_viewer(host.perfetto_viewer.as_ref());
    Router::new()
        .route("/healthz", get(health))
        .route("/api/bootstrap", get(bootstrap))
        .route("/api/session", post(unlock).delete(sign_out))
        .route(
            "/oauth/callback/{issuer}",
            get(finish_oauth).head(|| async { StatusCode::METHOD_NOT_ALLOWED }),
        )
        .route("/api/flows", get(flows))
        .route(
            "/api/flows/import",
            post(import).layer(DefaultBodyLimit::max(
                trollm_uniffi::tar::MAX_BUNDLE_BYTES as usize,
            )),
        )
        .route("/api/flows/{sha}", get(flow))
        .route("/api/flows/{sha}/inspect", get(inspect))
        .route("/api/flows/{sha}/check-tools", post(check_tools))
        .route("/api/flows/{sha}/activate", post(activate))
        .route("/api/flows/{sha}/models/{slot}/download", post(download))
        .route("/api/flows/{sha}/models/{slot}/pause", post(pause_download))
        .route("/api/connections", get(connections))
        .route(
            "/api/connections/{name}",
            put(save_connection).delete(delete_connection),
        )
        .route("/api/connections/{name}/oauth/start", post(begin_oauth))
        .route("/api/runs", get(history).post(start_run))
        .route("/api/runs/{id}", get(observe_run))
        .route("/api/runs/{id}/action", post(run_action))
        .route(
            "/api/runs/{id}/replay",
            get(preview_replay).post(start_replay),
        )
        .route("/api/runs/{id}/comparison", get(replay_comparison))
        .route("/api/runs/{id}/recorded-calls/{seq}", get(reveal_call))
        .route("/api/runs/{id}/perfetto/info", get(perfetto_info))
        .route(
            "/api/runs/{id}/perfetto",
            get(download_perfetto).delete(delete_perfetto),
        )
        .route("/api", any(api_not_found))
        .route("/api/{*path}", any(api_not_found))
        .method_not_allowed_fallback(|| async {
            ApiError::new(
                StatusCode::METHOD_NOT_ALLOWED,
                "METHOD_NOT_ALLOWED",
                "This method is unavailable.",
            )
        })
        .fallback_service(ServeDir::new(static_dir))
        .layer(DefaultBodyLimit::max(JSON_LIMIT))
        .layer(Extension(viewer.clone()))
        .layer(middleware::from_fn_with_state(
            (origins, host.clone(), viewer),
            browser_boundary,
        ))
        .with_state(host)
}

async fn browser_boundary(
    State((origins, host, viewer)): State<(Origins, Arc<Host>, ViewerAdmission)>,
    request: Request,
    next: Next,
) -> Response {
    let path = request.uri().path();
    let api = path == "/api" || path.starts_with("/api/");
    let needs_session = api && !matches!(path, "/api/bootstrap" | "/api/session");
    let no_cache = api || path == "/oauth/callback" || path.starts_with("/oauth/callback/");
    let mut response = if !origins.admits(&request) {
        ApiError::new(
            StatusCode::FORBIDDEN,
            "ORIGIN_DENIED",
            "This request is outside the configured desktop origin.",
        )
        .into_response()
    } else if needs_session {
        match host.sessions.require(request.headers()) {
            Ok(()) => next.run(request).await,
            Err(error) => error.into_response(),
        }
    } else {
        next.run(request).await
    };
    let headers = response.headers_mut();
    headers.insert(
        "x-content-type-options",
        HeaderValue::from_static("nosniff"),
    );
    headers.insert("x-frame-options", HeaderValue::from_static("DENY"));
    headers.insert("referrer-policy", HeaderValue::from_static("no-referrer"));
    headers.insert("content-security-policy", viewer.content_security_policy());
    if no_cache {
        headers.insert(header::CACHE_CONTROL, HeaderValue::from_static("no-store"));
    }
    response
}

async fn api_not_found() -> ApiError {
    ApiError::new(
        StatusCode::NOT_FOUND,
        "NOT_FOUND",
        "This API endpoint is unavailable.",
    )
}

fn body<T: DeserializeOwned>(request: std::result::Result<Json<T>, JsonRejection>) -> Result<T> {
    request.map(|Json(value)| value).map_err(|rejection| {
        if rejection.status() == StatusCode::PAYLOAD_TOO_LARGE {
            ApiError::new(
                StatusCode::PAYLOAD_TOO_LARGE,
                "REQUEST_TOO_LARGE",
                "The request exceeds its size limit.",
            )
        } else {
            ApiError::invalid_request()
        }
    })
}

fn path<T>(request: std::result::Result<Path<T>, PathRejection>) -> Result<T> {
    request
        .map(|Path(value)| value)
        .map_err(|_| ApiError::invalid_request())
}

fn query<T>(request: std::result::Result<Query<T>, QueryRejection>) -> Result<T> {
    request
        .map(|Query(value)| value)
        .map_err(|_| ApiError::invalid_request())
}

async fn blocking<T: Send + 'static>(
    task: impl FnOnce() -> Result<T> + Send + 'static,
) -> Result<T> {
    tokio::task::spawn_blocking(task)
        .await
        .map_err(|_| ApiError::storage())?
}

fn service_error(code: &'static str, message: &'static str) -> ApiError {
    ApiError::new(StatusCode::UNPROCESSABLE_ENTITY, code, message)
}

async fn health() -> Json<Value> {
    Json(json!({ "status": "ok", "backend": backend() }))
}

async fn bootstrap(State(host): State<Arc<Host>>) -> Result<Json<Value>> {
    blocking(move || {
        Ok(Json(json!({
            "version": env!("CARGO_PKG_VERSION"),
            "backend": backend(),
            "hostedModelsConfigured": host.hosted_enabled(),
            "needsSetup": !host.connections.initialized(),
        })))
    })
    .await
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct UnlockRequest {
    passphrase: String,
}

async fn unlock(
    State(host): State<Arc<Host>>,
    request: std::result::Result<Json<UnlockRequest>, JsonRejection>,
) -> Result<Json<Value>> {
    let passphrase = Zeroizing::new(body(request)?.passphrase);
    if passphrase.is_empty() || passphrase.len() > MAX_PASSPHRASE {
        return Err(ApiError::invalid_request());
    }
    let permit = host.login_slot.clone().try_acquire_owned().map_err(|_| {
        ApiError::new(
            StatusCode::TOO_MANY_REQUESTS,
            "UNLOCK_BUSY",
            "A sign-in attempt is already in progress.",
        )
    })?;
    host.sessions.admit_unlock()?;
    blocking(move || {
        let _permit = permit;
        host.connections.unlock(&passphrase).map_err(|_| {
            ApiError::new(
                StatusCode::UNAUTHORIZED,
                "UNLOCK_FAILED",
                "The vault could not be unlocked with this passphrase.",
            )
        })?;
        Ok(Json(json!({ "token": host.sessions.issue()? })))
    })
    .await
}

async fn sign_out(State(host): State<Arc<Host>>, headers: HeaderMap) -> Result<Json<Value>> {
    host.sessions.revoke(&headers)?;
    Ok(Json(json!({})))
}

async fn flows(State(host): State<Arc<Host>>) -> Result<Json<Value>> {
    blocking(move || {
        Ok(Json(
            json!({ "flows": host.flows()?, "revisions": host.revisions()? }),
        ))
    })
    .await
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Activation {
    installation_sha256: String,
}

async fn activate(
    State(host): State<Arc<Host>>,
    params: std::result::Result<Path<String>, PathRejection>,
    request: std::result::Result<Json<Activation>, JsonRejection>,
) -> Result<Json<Value>> {
    let sha = path(params)?;
    let revision = body(request)?;
    blocking(move || {
        host.activate_revision(sha, revision.installation_sha256)?;
        Ok(Json(json!({"active":true})))
    })
    .await
}

async fn import(State(host): State<Arc<Host>>, request: Request) -> Result<Json<Value>> {
    if request
        .headers()
        .get(header::CONTENT_TYPE)
        .and_then(|value| value.to_str().ok())
        != Some("application/x-tar")
    {
        return Err(ApiError::new(
            StatusCode::UNSUPPORTED_MEDIA_TYPE,
            "BUNDLE_MEDIA_TYPE",
            "Upload an application/x-tar flow bundle.",
        ));
    }
    let permit = host.import_slot.clone().try_acquire_owned().map_err(|_| {
        ApiError::new(
            StatusCode::TOO_MANY_REQUESTS,
            "IMPORT_BUSY",
            "Another import is in progress.",
        )
    })?;
    let upload = tokio::time::timeout(Duration::from_secs(30), Bytes::from_request(request, &()))
        .await
        .map_err(|_| {
            ApiError::new(
                StatusCode::REQUEST_TIMEOUT,
                "IMPORT_TIMEOUT",
                "The archive upload timed out.",
            )
        })?;
    let bytes = upload.map_err(|rejection| {
        if rejection.status() == StatusCode::PAYLOAD_TOO_LARGE {
            ApiError::new(
                StatusCode::PAYLOAD_TOO_LARGE,
                "BUNDLE_TOO_LARGE",
                "The archive exceeds its size limit.",
            )
        } else {
            ApiError::invalid_request()
        }
    })?;
    blocking(move || {
        let _permit = permit;
        Ok(Json(json!({ "flow": host.import(bytes.to_vec())? })))
    })
    .await
}

async fn flow(
    State(host): State<Arc<Host>>,
    request: std::result::Result<Path<String>, PathRejection>,
) -> Result<Json<crate::runs::FlowDetails>> {
    let sha = path(request)?;
    blocking(move || Ok(Json(host.flow_details(&sha)?))).await
}

async fn inspect(
    State(host): State<Arc<Host>>,
    request: std::result::Result<Path<String>, PathRejection>,
) -> Result<Json<Value>> {
    let sha = path(request)?;
    blocking(move || {
        Ok(Json(
            host.load_flow(&sha)?
                .inspect()
                .map_err(|_| ApiError::storage())?,
        ))
    })
    .await
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ToolCheckRequest {
    name: String,
    selection: String,
}

async fn check_tools(
    State(host): State<Arc<Host>>,
    params: std::result::Result<Path<String>, PathRejection>,
    request: std::result::Result<Json<ToolCheckRequest>, JsonRejection>,
) -> Result<Json<trollm_mcp::gateway::preflight::ConnectionCheck>> {
    let sha = path(params)?;
    let request = body(request)?;
    if !is_sha(&request.selection) || request.name.len() > 128 {
        return Err(ApiError::invalid_request());
    }
    let permit = host
        .tool_check_slot
        .clone()
        .try_acquire_owned()
        .map_err(|_| {
            ApiError::new(
                StatusCode::TOO_MANY_REQUESTS,
                "CHECK_BUSY",
                "Could not check",
            )
        })?;
    blocking(move || {
        let _permit = permit;
        host.check_tools(&sha, &request.name, &request.selection)
            .map(Json)
    })
    .await
}

async fn download(
    State(host): State<Arc<Host>>,
    request: std::result::Result<Path<(String, String)>, PathRejection>,
) -> Result<Json<Value>> {
    model_action(host, path(request)?, false).await
}

async fn pause_download(
    State(host): State<Arc<Host>>,
    request: std::result::Result<Path<(String, String)>, PathRejection>,
) -> Result<Json<Value>> {
    model_action(host, path(request)?, true).await
}

async fn model_action(
    host: Arc<Host>,
    (sha, slot): (String, String),
    pause: bool,
) -> Result<Json<Value>> {
    blocking(move || {
        let flow = host.load_flow(&sha)?;
        let setup = host
            .local_model_setup(&flow)
            .filter(|setup| setup.models.contains_key(&slot))
            .ok_or_else(|| {
                ApiError::new(
                    StatusCode::NOT_FOUND,
                    "MODEL_NOT_FOUND",
                    "This model slot is unavailable.",
                )
            })?;
        let statuses = if pause {
            host.models.pause(&setup, &slot)
        } else {
            host.models.start(&setup, &slot)
        }
        .map_err(|_| {
            service_error(
                "MODEL_ACTION_FAILED",
                "The model download could not be updated. Check storage and try again.",
            )
        })?;
        Ok(Json(json!({ "models": statuses })))
    })
    .await
}

async fn connections(State(host): State<Arc<Host>>) -> Result<Json<Value>> {
    blocking(move || {
        Ok(Json(json!({
            "connections": host.connections.list().map_err(|_| ApiError::storage())?
        })))
    })
    .await
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ConnectionRequest {
    url: String,
    mode: ManualMode,
    token: Option<String>,
}

async fn save_connection(
    State(host): State<Arc<Host>>,
    params: std::result::Result<Path<String>, PathRejection>,
    request: std::result::Result<Json<ConnectionRequest>, JsonRejection>,
) -> Result<Json<Value>> {
    let name = path(params)?;
    let request = body(request)?;
    let token = request.token.map(Zeroizing::new);
    blocking(move || {
        let connection = host.connections.save_manual(&name, &request.url, request.mode, token.as_ref().map(|token| token.as_str()))
            .map_err(|_| service_error("CONNECTION_REJECTED", "The connection could not be saved. Check its name, HTTPS endpoint and credentials."))?;
        Ok(Json(json!({ "connection": connection })))
    }).await
}

async fn delete_connection(
    State(host): State<Arc<Host>>,
    params: std::result::Result<Path<String>, PathRejection>,
) -> Result<Json<Value>> {
    let name = path(params)?;
    blocking(move || {
        host.connections.delete(&name).map_err(|_| {
            service_error(
                "CONNECTION_REJECTED",
                "The connection could not be removed.",
            )
        })?;
        Ok(Json(json!({})))
    })
    .await
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct OAuthRequest {
    url: String,
}

async fn begin_oauth(
    State(host): State<Arc<Host>>,
    params: std::result::Result<Path<String>, PathRejection>,
    request: std::result::Result<Json<OAuthRequest>, JsonRejection>,
) -> Result<Json<Value>> {
    let name = path(params)?;
    let request = body(request)?;
    blocking(move || {
        let url = host.connections.begin_oauth(&name, &request.url)
            .map_err(|_| service_error("OAUTH_UNAVAILABLE", "OAuth requires a publicly trusted HTTPS provider that accepts the desktop callback."))?;
        Ok(Json(json!({ "authorizationUrl": url })))
    }).await
}

#[derive(Deserialize)]
struct OAuthCallback {
    state: String,
    #[serde(default)]
    code: String,
    iss: Option<String>,
}

async fn finish_oauth(
    State(host): State<Arc<Host>>,
    issuer: std::result::Result<Path<String>, PathRejection>,
    request: std::result::Result<Query<OAuthCallback>, QueryRejection>,
) -> Redirect {
    if let (Ok(issuer), Ok(request)) = (path(issuer), query(request)) {
        if is_sha(&issuer) && !request.state.is_empty() && request.state.len() <= 512 {
            let connected = blocking(move || {
                let state = Zeroizing::new(request.state);
                let code = Zeroizing::new(request.code);
                let code = if code.len() <= 4096 {
                    code.as_str()
                } else {
                    ""
                };
                let iss =
                    request
                        .iss
                        .as_deref()
                        .map(|issuer| if issuer.len() <= 4096 { issuer } else { "" });
                Ok(host
                    .connections
                    .finish_oauth(&issuer, &state, code, iss)
                    .is_ok())
            })
            .await
            .unwrap_or(false);
            if connected {
                return Redirect::to("/?oauth=connected");
            }
        }
    }
    Redirect::to("/?oauth=failed")
}

async fn history(State(host): State<Arc<Host>>) -> Result<Json<Value>> {
    blocking(move || Ok(Json(json!({ "runs": host.history()? })))).await
}

async fn start_run(
    State(host): State<Arc<Host>>,
    request: std::result::Result<Json<StartRequest>, JsonRejection>,
) -> Result<Json<crate::runs::StartResponse>> {
    let request = body(request)?;
    // The task owns completion of the durable receipt even if the browser
    // loses its response or disconnects while the runtime is starting.
    tokio::task::spawn_blocking(move || host.start(request).map(Json))
        .await
        .map_err(|_| start_uncertain())?
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Cursor {
    #[serde(default)]
    after: u64,
}

async fn observe_run(
    State(host): State<Arc<Host>>,
    params: std::result::Result<Path<String>, PathRejection>,
    request: std::result::Result<Query<Cursor>, QueryRejection>,
) -> Result<Json<crate::runs::RunDetails>> {
    let id = path(params)?;
    let cursor = query(request)?;
    blocking(move || Ok(Json(host.observe(&id, cursor.after)?))).await
}

async fn preview_replay(
    State(host): State<Arc<Host>>,
    params: std::result::Result<Path<String>, PathRejection>,
) -> Result<Json<Value>> {
    let id = path(params)?;
    blocking(move || host.preview_replay(&id).map(Json)).await
}

async fn start_replay(
    State(host): State<Arc<Host>>,
    params: std::result::Result<Path<String>, PathRejection>,
    request: std::result::Result<Json<crate::runs::replay::ReplayRequest>, JsonRejection>,
) -> Result<Json<crate::runs::StartResponse>> {
    let id = path(params)?;
    let request = body(request)?;
    tokio::task::spawn_blocking(move || host.start_replay(&id, request).map(Json))
        .await
        .map_err(|_| start_uncertain())?
}

async fn replay_comparison(
    State(host): State<Arc<Host>>,
    params: std::result::Result<Path<String>, PathRejection>,
) -> Result<Json<Value>> {
    let id = path(params)?;
    blocking(move || host.replay_comparison(&id).map(Json)).await
}

async fn reveal_call(
    State(host): State<Arc<Host>>,
    params: std::result::Result<Path<(String, u64)>, PathRejection>,
) -> Result<Json<Value>> {
    let (id, seq) = path(params)?;
    blocking(move || host.reveal_call(&id, seq).map(Json)).await
}

async fn perfetto_info(
    State(host): State<Arc<Host>>,
    Extension(viewer): Extension<ViewerAdmission>,
    params: std::result::Result<Path<String>, PathRejection>,
) -> Result<Json<Value>> {
    let id = path(params)?;
    blocking(move || {
        let mut info = host.perfetto_info(&id)?;
        viewer.add_info(&mut info);
        Ok(Json(info))
    })
    .await
}

async fn download_perfetto(
    State(host): State<Arc<Host>>,
    params: std::result::Result<Path<String>, PathRejection>,
) -> Result<Response> {
    let id = path(params)?;
    // Each reader owns open timeline segments and an encoder until EOF or disconnect.
    let permit = host.trace_slot.clone().try_acquire_owned().map_err(|_| {
        ApiError::new(
            StatusCode::TOO_MANY_REQUESTS,
            "TRACE_BUSY",
            "A trace download is in progress. Try again when it finishes.",
        )
    })?;
    let export = blocking(move || host.open_perfetto(&id)).await?;
    // Encode only as fast as the client reads. A read failure aborts the transfer.
    let chunks = stream::try_unfold((export, permit), |(export, permit)| async move {
        tokio::task::spawn_blocking(move || {
            let bytes = export
                .next_chunk()
                .map_err(|_| std::io::Error::other("trace export interrupted"))?;
            Ok::<_, std::io::Error>((!bytes.is_empty()).then_some((bytes, (export, permit))))
        })
        .await
        .map_err(std::io::Error::other)?
    });
    Ok((
        [
            (header::CONTENT_TYPE, "application/octet-stream"),
            (
                header::CONTENT_DISPOSITION,
                "attachment; filename=\"trollm.pftrace\"",
            ),
        ],
        Body::from_stream(chunks),
    )
        .into_response())
}

async fn delete_perfetto(
    State(host): State<Arc<Host>>,
    params: std::result::Result<Path<String>, PathRejection>,
) -> Result<Json<Value>> {
    let id = path(params)?;
    blocking(move || {
        host.delete_perfetto(&id)?;
        Ok(Json(json!({ "deleted": true })))
    })
    .await
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct RunActionRequest {
    action: RunAction,
}

async fn run_action(
    State(host): State<Arc<Host>>,
    params: std::result::Result<Path<String>, PathRejection>,
    request: std::result::Result<Json<RunActionRequest>, JsonRejection>,
) -> Result<Json<Value>> {
    let id = path(params)?;
    let request = body(request)?;
    blocking(move || Ok(Json(json!({ "run": host.action(&id, request.action)? })))).await
}

#[cfg(test)]
mod viewer_policy_tests {
    use super::*;

    fn config(address: &str, embed: bool) -> ViewerConfig {
        ViewerConfig {
            url: url::Url::parse(address).unwrap(),
            embed,
        }
    }

    #[test]
    fn viewer_frame_policy_requires_an_explicit_separate_hostname() {
        let origins = Origins::new("https://desktop.example.test", None).unwrap();
        let default = origins.perfetto_viewer(None);
        assert!(!default
            .content_security_policy()
            .to_str()
            .unwrap()
            .contains("frame-src"));
        let independent =
            origins.perfetto_viewer(Some(&config("https://viewer.example.org/perfetto/", false)));
        let mut info = json!({});
        independent.add_info(&mut info);
        assert_eq!(info["viewerEmbedded"], false);
        assert_eq!(info["viewerUrl"], "https://viewer.example.org/perfetto/");
        assert!(!independent
            .content_security_policy()
            .to_str()
            .unwrap()
            .contains("frame-src"));

        let paired =
            origins.perfetto_viewer(Some(&config("https://viewer.example.org/perfetto/", true)));
        assert!(paired
            .content_security_policy()
            .to_str()
            .unwrap()
            .contains("frame-src https://viewer.example.org/perfetto/"));
        assert!(paired
            .content_security_policy()
            .to_str()
            .unwrap()
            .contains("frame-ancestors 'none'"));
        paired.add_info(&mut info);
        assert_eq!(info["viewerEmbedded"], true);

        let same_host = origins.perfetto_viewer(Some(&config(
            "https://desktop.example.test:8443/perfetto/",
            true,
        )));
        assert!(same_host.url.is_none());
        assert!(same_host.frame_source.is_none());
        let loopback =
            Origins::new("http://127.0.0.1:8080", Some("http://localhost:8080")).unwrap();
        let alias =
            loopback.perfetto_viewer(Some(&config("http://localhost:8081/perfetto/", true)));
        assert!(alias.url.is_none());
        assert!(alias.frame_source.is_none());
        let isolated = Origins::new("http://127.0.0.1:8080", None).unwrap();
        assert!(isolated
            .perfetto_viewer(Some(&config("http://localhost:8081/perfetto/", true)))
            .frame_source
            .is_some());
        // An arbitrary path can remain an independent manual link, but it
        // does not gain a frame admission.
        assert!(isolated
            .perfetto_viewer(Some(&config("https://viewer.example.org/other/", true)))
            .frame_source
            .is_none());
    }
}
