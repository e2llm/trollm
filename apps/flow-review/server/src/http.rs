use crate::{
    import::{self, SourceFile, SourceRequest, MAX_BYTES},
    inspect::{self, Inspection},
};
use axum::{
    body::Bytes,
    extract::{DefaultBodyLimit, Path as ApiPath, Query, State},
    http::{header, HeaderMap, HeaderValue, StatusCode, Uri},
    response::{IntoResponse, Response},
    routing::{get, post},
    Json, Router,
};
use serde::{Deserialize, Serialize};
use serde_json::json;
use std::{fs, path::PathBuf, sync::Arc, time::Duration};
use tokio::sync::Semaphore;
use tower_http::{services::ServeDir, set_header::SetResponseHeaderLayer, timeout::TimeoutLayer};

#[derive(Clone)]
pub struct Config {
    pub packages: PathBuf,
    pub temp: PathBuf,
    pub static_dir: PathBuf,
}
#[derive(Clone)]
struct AppState {
    config: Config,
    imports: Arc<Semaphore>,
}
#[derive(Serialize)]
struct CatalogItem {
    id: String,
    name: String,
    kind: &'static str,
}
#[derive(Default, Deserialize)]
#[serde(rename_all = "camelCase")]
struct Selection {
    entry_flow: Option<String>,
    task_registry: Option<String>,
}

type ApiResult<T> = Result<Json<T>, ApiError>;
struct ApiError(StatusCode, &'static str);
impl IntoResponse for ApiError {
    fn into_response(self) -> Response {
        (self.0, Json(json!({"error":self.1}))).into_response()
    }
}
fn bad() -> ApiError {
    ApiError(
        StatusCode::BAD_REQUEST,
        "Package is unreadable or violates the safe text package limits",
    )
}

fn catalog(config: &Config) -> anyhow::Result<Vec<(CatalogItem, PathBuf)>> {
    if !config.packages.exists() {
        return Ok(Vec::new());
    }
    let mut out = Vec::new();
    for (index, entry) in fs::read_dir(&config.packages)?.enumerate() {
        if index >= 1024 {
            anyhow::bail!("catalog limit exceeded");
        }
        let entry = entry?;
        let meta = fs::symlink_metadata(entry.path())?;
        if meta.file_type().is_symlink() {
            continue;
        }
        let kind = if meta.is_dir() {
            "source"
        } else if meta.is_file() && entry.path().extension().is_some_and(|e| e == "tar") {
            "bundle"
        } else {
            continue;
        };
        let name = entry.file_name().to_string_lossy().into_owned();
        let id = trollm_core::plan::hex_sha256(name.as_bytes());
        out.push((CatalogItem { id, name, kind }, entry.path()));
        if out.len() > 1024 {
            anyhow::bail!("catalog limit exceeded");
        }
    }
    out.sort_by(|a, b| a.0.name.cmp(&b.0.name));
    Ok(out)
}

/// Configured only on a separate self-hosted viewer. The default policy
/// remains unchanged for Camp, local editing and unpaired services.
#[derive(Clone)]
pub struct PerfettoPairing {
    viewer_authority: String,
    parent_origin: String,
}

fn secure_origin(value: &str) -> anyhow::Result<(String, String)> {
    let uri: Uri = value.parse()?;
    let authority = uri
        .authority()
        .ok_or_else(|| anyhow::anyhow!("missing origin authority"))?;
    anyhow::ensure!(
        !authority.as_str().contains('@'),
        "origin must not include credentials"
    );
    let host = authority.host();
    let literal = host.trim_start_matches('[').trim_end_matches(']');
    let loopback = literal == "localhost"
        || literal
            .parse::<std::net::IpAddr>()
            .is_ok_and(|ip| ip.is_loopback());
    let scheme = uri.scheme_str().unwrap_or_default();
    let canonical = authority
        .port_u16()
        .map_or_else(|| host.to_owned(), |port| format!("{host}:{port}"));
    anyhow::ensure!(
        !host.is_empty()
            && (scheme == "https" || scheme == "http" && loopback)
            && canonical == authority.as_str()
            && canonical == canonical.to_ascii_lowercase()
            && authority.port_u16().is_none_or(|port| port != 0
                && !(port == 443 && scheme == "https")
                && !(port == 80 && scheme == "http"))
            && value == format!("{scheme}://{canonical}"),
        "use an exact HTTPS or loopback HTTP origin without a trailing slash"
    );
    Ok((canonical, host.to_owned()))
}

impl PerfettoPairing {
    pub fn new(viewer_origin: &str, parent_origin: &str) -> anyhow::Result<Self> {
        let (viewer_authority, viewer_host) = secure_origin(viewer_origin)?;
        let (_, parent_host) = secure_origin(parent_origin)?;
        anyhow::ensure!(
            viewer_host != parent_host,
            "Perfetto viewer and Desktop must use different hostnames, even across ports"
        );
        Ok(Self {
            viewer_authority,
            parent_origin: parent_origin.to_owned(),
        })
    }

    pub fn from_environment() -> anyhow::Result<Option<Self>> {
        match (
            std::env::var("FLOW_REVIEW_PERFETTO_ORIGIN").ok(),
            std::env::var("FLOW_REVIEW_PERFETTO_PARENT_ORIGIN").ok(),
        ) {
            (None, None) => Ok(None),
            (Some(viewer), Some(parent)) => Self::new(&viewer, &parent).map(Some),
            _ => anyhow::bail!(
                "configure both FLOW_REVIEW_PERFETTO_ORIGIN and FLOW_REVIEW_PERFETTO_PARENT_ORIGIN"
            ),
        }
    }

    fn permits(&self, path: &str, headers: &HeaderMap, uri: &Uri) -> bool {
        if !matches!(path, "/perfetto/" | "/perfetto/index.html") {
            return false;
        }
        let mut hosts = headers.get_all(header::HOST).iter();
        let host = hosts.next().and_then(|host| host.to_str().ok());
        host == Some(self.viewer_authority.as_str())
            && hosts.next().is_none()
            && uri
                .authority()
                .is_none_or(|authority| authority.as_str() == self.viewer_authority)
    }
}

pub fn router(config: Config) -> Router {
    router_with_personal(config, None)
}

pub fn router_with_personal(
    config: Config,
    personal: Option<Arc<crate::personal::PersonalService>>,
) -> Router {
    router_with_services(config, personal, None)
}

pub fn router_with_services(
    config: Config,
    personal: Option<Arc<crate::personal::PersonalService>>,
    perfetto: Option<PerfettoPairing>,
) -> Router {
    let assets = ServeDir::new(config.static_dir.clone()).append_index_html_on_directories(true);
    let state = AppState {
        config,
        imports: Arc::new(Semaphore::new(2)),
    };
    Router::new()
        .route("/healthz", get(|| async { Json(json!({"status":"ok"})) }))
        .route("/api/packages", get(packages))
        .route("/api/packages/{id}", get(mapped))
        .route("/api/inspect", post(source))
        .route("/api/upload", post(upload))
        .nest("/api/personal/v1", crate::personal::router(personal))
        .fallback_service(assets)
        .layer(axum::middleware::from_fn_with_state(
            Arc::new(Semaphore::new(2)),
            admission,
        ))
        .layer(DefaultBodyLimit::max(MAX_BYTES))
        .layer(tower_http::limit::RequestBodyLimitLayer::new(MAX_BYTES))
        .layer(TimeoutLayer::with_status_code(
            StatusCode::REQUEST_TIMEOUT,
            Duration::from_secs(60),
        ))
        .layer(axum::middleware::from_fn(json_errors))
        .layer(SetResponseHeaderLayer::if_not_present(
            header::X_CONTENT_TYPE_OPTIONS,
            HeaderValue::from_static("nosniff"),
        ))
        .layer(SetResponseHeaderLayer::if_not_present(
            header::REFERRER_POLICY,
            HeaderValue::from_static("no-referrer"),
        ))
        .layer(axum::middleware::from_fn_with_state(
            perfetto,
            browser_policy,
        ))
        .with_state(state)
}

async fn browser_policy(
    State(pairing): State<Option<PerfettoPairing>>,
    request: axum::extract::Request,
    next: axum::middleware::Next,
) -> Response {
    // The pinned local viewer is the only frame destination. Its bootstrap
    // script is externalized at build time to avoid inline scripts.
    let path = request.uri().path();
    let policy = if path.starts_with("/perfetto/") {
        let ancestor = pairing
            .as_ref()
            .filter(|pairing| pairing.permits(path, request.headers(), request.uri()))
            .map_or_else(
                || "'self'".to_owned(),
                |pairing| format!("'self' {}", pairing.parent_origin),
            );
        format!("default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; worker-src 'self' blob:; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; connect-src 'self' blob:; object-src 'none'; base-uri 'none'; frame-ancestors {ancestor}; form-action 'none'")
    } else {
        "default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; worker-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'".to_owned()
    };
    let mut response = next.run(request).await;
    response.headers_mut().insert(
        header::CONTENT_SECURITY_POLICY,
        HeaderValue::from_str(&policy).unwrap_or_else(|_| {
            HeaderValue::from_static("default-src 'none'; frame-ancestors 'none'")
        }),
    );
    response
}

async fn packages(State(state): State<AppState>) -> ApiResult<serde_json::Value> {
    let config = state.config;
    let items = tokio::task::spawn_blocking(move || catalog(&config))
        .await
        .map_err(|_| bad())?
        .map_err(|_| bad())?;
    Ok(Json(
        json!({ "packages": items.into_iter().map(|(item,_)| item).collect::<Vec<_>>() }),
    ))
}

async fn inspect_job<F>(state: AppState, job: F) -> ApiResult<Inspection>
where
    F: FnOnce(&Config) -> anyhow::Result<(SourceRequest, String)> + Send + 'static,
{
    // Fail fast: bounded work and no unbounded queue of in-memory uploads.
    let permit = state.imports.try_acquire_owned().map_err(|_| {
        ApiError(
            StatusCode::TOO_MANY_REQUESTS,
            "Two inspections are already in progress; retry shortly",
        )
    })?;
    let config = state.config;
    tokio::task::spawn_blocking(move || {
        let _permit = permit;
        let (request, name) = job(&config)?;
        inspect::inspect(request, &config.temp, &name)
    })
    .await
    .map_err(|_| bad())?
    .map(Json)
    .map_err(|_| bad())
}
async fn mapped(
    State(state): State<AppState>,
    ApiPath(id): ApiPath<String>,
    Query(selection): Query<Selection>,
) -> ApiResult<Inspection> {
    inspect_job(state, move |config| {
        let (item, path) = catalog(config)?
            .into_iter()
            .find(|(item, _)| item.id == id)
            .ok_or_else(|| anyhow::anyhow!("unknown package"))?;
        let files = if item.kind == "source" {
            import::directory(&path)?
        } else {
            let meta = fs::symlink_metadata(&path)?;
            if meta.file_type().is_symlink() || !meta.is_file() || meta.len() > MAX_BYTES as u64 {
                anyhow::bail!("unsafe mapped archive");
            }
            use std::io::Read;
            let mut bytes = Vec::new();
            import::open_regular(&path)?
                .take((MAX_BYTES + 1) as u64)
                .read_to_end(&mut bytes)?;
            import::archive(&bytes)?
        };
        Ok((
            SourceRequest {
                files: files
                    .into_iter()
                    .map(|(path, content)| SourceFile { path, content })
                    .collect(),
                entry_flow: selection.entry_flow,
                task_registry: selection.task_registry,
            },
            item.name,
        ))
    })
    .await
}
async fn source(State(state): State<AppState>, body: Bytes) -> ApiResult<Inspection> {
    inspect_job(state, move |_| {
        Ok((serde_json::from_slice(&body)?, "Imported sources".into()))
    })
    .await
}
async fn upload(
    State(state): State<AppState>,
    headers: HeaderMap,
    body: Bytes,
) -> ApiResult<Inspection> {
    if headers
        .get(header::CONTENT_TYPE)
        .and_then(|h| h.to_str().ok())
        != Some("application/octet-stream")
    {
        return Err(ApiError(
            StatusCode::BAD_REQUEST,
            "Upload requires application/octet-stream uncompressed tar",
        ));
    }
    inspect_job(state, move |_| {
        Ok((
            SourceRequest {
                files: import::archive(&body)?
                    .into_iter()
                    .map(|(path, content)| SourceFile { path, content })
                    .collect(),
                ..Default::default()
            },
            "Imported bundle".into(),
        ))
    })
    .await
}

async fn json_errors(request: axum::extract::Request, next: axum::middleware::Next) -> Response {
    let path = request.uri().path();
    let api = path.starts_with("/api/");
    let personal = path.starts_with("/api/personal/v1");
    let response = next.run(request).await;
    let mut response = match response.status() {
        StatusCode::PAYLOAD_TOO_LARGE => ApiError(
            StatusCode::PAYLOAD_TOO_LARGE,
            if personal {
                "Personal request exceeds its byte limit"
            } else {
                "Request exceeds 64 MiB limit"
            },
        )
        .into_response(),
        StatusCode::REQUEST_TIMEOUT => ApiError(
            StatusCode::REQUEST_TIMEOUT,
            if personal {
                "Personal request timed out"
            } else {
                "Inspection request timed out"
            },
        )
        .into_response(),
        status
            if api
                && status.is_client_error()
                && response
                    .headers()
                    .get(header::CONTENT_TYPE)
                    .is_none_or(|value| value != "application/json") =>
        {
            ApiError(status, "Invalid API request").into_response()
        }
        _ => response,
    };
    if personal {
        response
            .headers_mut()
            .insert(header::CACHE_CONTROL, HeaderValue::from_static("no-store"));
    }
    response
}

async fn admission(
    State(slots): State<Arc<Semaphore>>,
    request: axum::extract::Request,
    next: axum::middleware::Next,
) -> Response {
    let path = request.uri().path();
    if path == "/api/inspect" || path == "/api/upload" || path.starts_with("/api/packages/") {
        let Ok(_permit) = slots.try_acquire_owned() else {
            return ApiError(
                StatusCode::TOO_MANY_REQUESTS,
                "Two inspections are already in progress; retry shortly",
            )
            .into_response();
        };
        next.run(request).await
    } else {
        next.run(request).await
    }
}
