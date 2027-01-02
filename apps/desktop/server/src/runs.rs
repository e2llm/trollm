use std::collections::{BTreeMap, BTreeSet};
use std::fs::{self, DirBuilder, File};
use std::os::unix::fs::{DirBuilderExt, PermissionsExt};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};
use std::time::UNIX_EPOCH;

use anyhow::{ensure, Context};
use axum::http::StatusCode;
use serde::{Deserialize, Serialize};
use trollm_core::{artifacts::write_atomic, plan::hex_sha256};
use trollm_uniffi::bundle::MANIFEST_NAME;
use trollm_uniffi::configuration::{
    declared_slots, validate_hosted_slots, HostedPin, HostedProfile, HostedProfiles,
    RunConfiguration, CONFIGURATION_FILE,
};
use trollm_uniffi::setup::{ConnectionAuth, DiagnosticLevel, FlowSetup};
use trollm_uniffi::{
    EventLine, PerfettoExport, RunActivityApi, RunPhaseApi, RunStatusInfo, TrollmError,
    TrollmRuntime,
};
use uuid::Uuid;

use crate::connections::{ConnectionPins, ConnectionStatus, Connections, PinRequest};
use crate::error::{ApiError, Result};
use crate::flows::{is_sha, read_bounded, supports_manual_archive, FlowDto, InstalledFlow};
use crate::models::{ModelManager, ModelStatus};
use crate::session::Sessions;

pub(crate) mod replay;
mod tool_check;

const STARTERS: &[&str] = &["text-summary.tar", "check-total.tar", "browser-summary.tar"];
const MAX_HISTORY: usize = 50;
const MAX_INPUT_BYTES: usize = 65_536;
const MAX_RECEIPT_BYTES: u64 = 2048;
const MAX_RUN_METADATA_BYTES: u64 = 2 * 1024 * 1024;
const RUN_IDENTITY_VERSION: u8 = 1;

pub const fn backend() -> &'static str {
    if cfg!(feature = "bitnet") {
        "bitnet"
    } else if cfg!(feature = "llama") {
        "llama"
    } else if cfg!(feature = "stub") {
        "stub"
    } else {
        "unavailable"
    }
}

pub struct Host {
    base: PathBuf,
    receipts: PathBuf,
    run_identities: PathBuf,
    runtime: Arc<TrollmRuntime>,
    pub(crate) connections: Arc<Connections>,
    pub(crate) models: Arc<ModelManager>,
    hosted_profiles: HostedProfiles,
    pub(crate) perfetto_viewer: Option<ViewerConfig>,
    pub(crate) sessions: Sessions,
    pub(crate) login_slot: Arc<tokio::sync::Semaphore>,
    pub(crate) tool_check_slot: Arc<tokio::sync::Semaphore>,
    pub(crate) import_slot: Arc<tokio::sync::Semaphore>,
    pub(crate) trace_slot: Arc<tokio::sync::Semaphore>,
    replay_slot: Mutex<()>,
    // Start and Resume share one admission gate. Keep the last worker's ID
    // through terminal publication until its native teardown acknowledges exit.
    current_run: Mutex<Option<String>>,
    _owner: File,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct FlowDetails {
    flow: FlowDto,
    can_start: bool,
    #[serde(flatten)]
    readiness: Readiness,
}

#[derive(Serialize)]
struct Readiness {
    models: Vec<ModelStatus>,
    connections: Vec<ConnectionStatus>,
    #[serde(rename = "toolCheckIds")]
    tool_check_ids: BTreeMap<String, String>,
    blockers: Vec<&'static str>,
    #[serde(skip)]
    hosted_pins: BTreeMap<String, HostedPin>,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct RunDto {
    id: String,
    flow_sha256: String,
    phase: Phase,
    worker_active: bool,
    can_resume: bool,
    recorded_tools: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    replay_of: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    report: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    error: Option<&'static str>,
    #[serde(skip_serializing_if = "Option::is_none")]
    activity: Option<String>,
    last_seq: u64,
}

#[derive(Clone, Copy, PartialEq, Eq, Serialize, Debug)]
#[serde(rename_all = "lowercase")]
enum Phase {
    Running,
    Paused,
    Interrupted,
    Succeeded,
    Failed,
}

#[derive(Serialize)]
pub(crate) struct EventDto {
    seq: u64,
    #[serde(rename = "type")]
    event_type: String,
    text: String,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct RunDetails {
    pub(crate) run: RunDto,
    events: Vec<EventDto>,
    has_more: bool,
    next_seq: u64,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub(crate) struct StartRequest {
    request_id: String,
    flow_sha256: String,
    input: String,
    #[serde(default)]
    record_tool_calls: bool,
    #[serde(default)]
    record_perfetto: bool,
}

impl StartRequest {
    fn fingerprint(&self) -> String {
        // Both existing request fingerprints must survive the desktop upgrade.
        let prefix: &[u8] = match (self.record_tool_calls, self.record_perfetto) {
            (false, false) => b"",
            (true, false) => b"trollm.desktop-start.record-tool-calls.v1\0",
            (false, true) => b"trollm.desktop-start.perfetto.v1\0",
            (true, true) => b"trollm.desktop-start.record-tool-calls.perfetto.v1\0",
        };
        hex_sha256(&[prefix, self.flow_sha256.as_bytes(), self.input.as_bytes()].concat())
    }
}

#[derive(Serialize)]
pub(crate) struct StartResponse {
    id: String,
    phase: Phase,
}

#[derive(Deserialize)]
#[serde(rename_all = "lowercase")]
pub(crate) enum RunAction {
    Pause,
    Resume,
    Cancel,
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Receipt {
    fingerprint: String,
    state: ReceiptState,
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct RunIdentity {
    version: u8,
    flow_sha256: String,
    connections: ConnectionPins,
    #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
    hosted_models: BTreeMap<String, HostedPin>,
}

#[derive(Serialize, Deserialize)]
#[serde(tag = "outcome", rename_all = "camelCase")]
enum ReceiptState {
    Pending,
    Started { id: String },
}

fn valid_uuid(value: &str) -> bool {
    value.len() == 36 && Uuid::parse_str(value).is_ok_and(|id| id.to_string() == value)
}

fn read_receipt(path: &Path) -> anyhow::Result<Option<Receipt>> {
    match path.try_exists()? {
        true => Ok(Some(serde_json::from_slice(&read_bounded(
            path,
            MAX_RECEIPT_BYTES,
        )?)?)),
        false => Ok(None),
    }
}

pub(crate) fn start_uncertain() -> ApiError {
    ApiError::new(
        StatusCode::CONFLICT,
        "START_UNCERTAIN",
        "Start may already have reached the runtime. Check History before starting again.",
    )
}

fn invalid_run_action() -> ApiError {
    ApiError::new(
        StatusCode::CONFLICT,
        "RUN_ACTION_UNAVAILABLE",
        "This action is unavailable in the current run state.",
    )
}

fn missing_run_identity() -> ApiError {
    ApiError::new(
        StatusCode::CONFLICT,
        "RUN_IDENTITY_UNAVAILABLE",
        "This run cannot resume because its original settings are unavailable.",
    )
}

fn validate_resume_hosted(installation: &str, pins: &BTreeMap<String, HostedPin>) -> Result<()> {
    HostedProfiles::from_environment()
        .and_then(|profiles| profiles.matches(installation, pins))
        .map_err(|_| {
            ApiError::new(
                StatusCode::CONFLICT,
                "HOSTED_PROFILE_CHANGED",
                "This run cannot resume because its original hosted model profile is unavailable or changed.",
            )
        })
}

fn occupied() -> ApiError {
    ApiError::new(
        StatusCode::CONFLICT,
        "RUN_ACTIVE",
        "Another run is still active.",
    )
}

fn unsupported_profile() -> ApiError {
    ApiError::new(
        StatusCode::UNPROCESSABLE_ENTITY,
        "UNSUPPORTED_PROFILE",
        "This flow requires an integration unavailable on desktop.",
    )
}

fn lock_desktop_data(data_dir: &Path, create: bool) -> anyhow::Result<File> {
    use rustix::fs::{flock, open, FlockOperation, Mode, OFlags};
    use std::os::unix::fs::MetadataExt;

    ensure!(
        fs::metadata(data_dir)?.permissions().mode() & 0o077 == 0,
        "desktop data directory must be private (mode 0700)",
    );
    let mut flags = OFlags::RDWR | OFlags::NOFOLLOW | OFlags::NONBLOCK | OFlags::CLOEXEC;
    if create {
        flags |= OFlags::CREATE;
    }
    let owner = File::from(open(
        data_dir.join(".desktop.lock"),
        flags,
        Mode::RUSR | Mode::WUSR,
    )?);
    let meta = owner.metadata()?;
    ensure!(
        meta.is_file() && meta.nlink() == 1,
        "invalid desktop directory lock"
    );
    flock(&owner, FlockOperation::NonBlockingLockExclusive)
        .context("acquiring desktop data directory ownership")?;
    Ok(owner)
}

#[derive(Clone)]
pub(crate) struct ViewerConfig {
    pub url: url::Url,
    pub embed: bool,
}

impl ViewerConfig {
    fn from_environment() -> anyhow::Result<Option<Self>> {
        let address = std::env::var("TROLLM_DESKTOP_PERFETTO_URL")
            .ok()
            .filter(|url| !url.is_empty());
        let embed = std::env::var("TROLLM_DESKTOP_PERFETTO_EMBED").unwrap_or_default();
        ensure!(
            matches!(embed.as_str(), "" | "0" | "1"),
            "TROLLM_DESKTOP_PERFETTO_EMBED must be 0 or 1"
        );
        let embed = embed == "1";
        let Some(address) = address else {
            ensure!(
                !embed,
                "TROLLM_DESKTOP_PERFETTO_EMBED requires a viewer URL"
            );
            return Ok(None);
        };
        let url = url::Url::parse(&viewer_address(&address)?)?;
        ensure!(
            !embed || url.path() == "/perfetto/",
            "Embedded Perfetto requires the cooperating viewer's /perfetto/ directory"
        );
        Ok(Some(Self { url, embed }))
    }
}

fn viewer_address(value: &str) -> anyhow::Result<String> {
    let url = url::Url::parse(value).context("invalid Perfetto viewer URL")?;
    let local = match url.host() {
        Some(url::Host::Domain(name)) => name == "localhost",
        Some(url::Host::Ipv4(ip)) => ip.is_loopback(),
        Some(url::Host::Ipv6(ip)) => ip.is_loopback(),
        None => false,
    };
    ensure!(
        (url.scheme() == "https" || (url.scheme() == "http" && local))
            && url.host().is_some()
            && url.username().is_empty() && url.password().is_none()
            && url.query().is_none() && url.fragment().is_none()
            && url.path().ends_with('/'),
        "Set TROLLM_DESKTOP_PERFETTO_URL to a trusted HTTPS viewer directory or loopback HTTP URL ending in /."
    );
    Ok(url.to_string())
}

impl Host {
    /// Offline operator action. Older desktop hosts hold the same lock for
    /// their lifetime. Stop any separately launched tools using this data too.
    #[cfg(target_os = "linux")]
    pub fn adopt_legacy_cache(
        data_dir: &Path,
        generations: &[String],
    ) -> anyhow::Result<trollm_mcp::cache_housekeeping::CacheAdoption> {
        let data_dir = data_dir.canonicalize()?;
        let _owner = lock_desktop_data(&data_dir, false)?;
        Ok(trollm_mcp::cache_housekeeping::adopt_legacy_offline(
            &data_dir,
            Path::new("trollm/cache/mcp"),
            generations,
        )?)
    }

    /// Open a private directory, acquire its process-lifetime lock, and verify
    /// bundled starters. Call from a synchronous thread.
    pub fn open(
        data_dir: &Path,
        starter_dir: &Path,
        callback_url: String,
    ) -> anyhow::Result<Arc<Self>> {
        DirBuilder::new()
            .recursive(true)
            .mode(0o700)
            .create(data_dir)?;
        let data_dir = data_dir.canonicalize()?;
        let owner = lock_desktop_data(&data_dir, true)?;

        let base = data_dir.join("trollm");
        let receipts = data_dir.join("start-requests");
        let run_identities = data_dir.join("run-identities");
        fs::create_dir_all(&receipts)?;
        fs::create_dir_all(&run_identities)?;
        File::open(&data_dir)?.sync_all()?;
        let connections = Connections::open(&data_dir, callback_url)?;
        let models = ModelManager::new(&data_dir)?;
        let hosted_profiles = HostedProfiles::from_environment()?;
        let perfetto_viewer = ViewerConfig::from_environment()?;
        let runtime = TrollmRuntime::new(
            data_dir
                .to_str()
                .context("desktop data directory must use UTF-8")?
                .to_owned(),
            None,
        )?;

        for name in STARTERS {
            let bytes = read_bounded(
                &starter_dir.join(name),
                trollm_uniffi::tar::MAX_BUNDLE_BYTES,
            )
            .with_context(|| format!("reading packaged starter {name}"))?;
            runtime
                .install_flow_bundle(bytes)
                .map_err(|_| anyhow::anyhow!("packaged starter {name} failed validation"))?;
        }
        Ok(Arc::new(Self {
            base,
            receipts,
            run_identities,
            runtime,
            connections,
            models,
            hosted_profiles,
            perfetto_viewer,
            sessions: Sessions::new()?,
            login_slot: Arc::new(tokio::sync::Semaphore::new(1)),
            tool_check_slot: Arc::new(tokio::sync::Semaphore::new(2)),
            import_slot: Arc::new(tokio::sync::Semaphore::new(1)),
            trace_slot: Arc::new(tokio::sync::Semaphore::new(1)),
            replay_slot: Mutex::default(),
            current_run: Mutex::default(),
            _owner: owner,
        }))
    }

    pub(crate) fn hosted_enabled(&self) -> bool {
        !self.hosted_profiles.is_empty()
    }

    pub(crate) fn load_flow(&self, sha: &str) -> Result<InstalledFlow> {
        if !is_sha(sha) {
            return Err(ApiError::flow_not_found());
        }
        if !self.base.join("bundles").join(sha).is_dir() {
            return Err(ApiError::flow_not_found());
        }
        let flow = InstalledFlow::load(&self.base, sha).map_err(|_| ApiError::storage())?;
        if !flow.supported() {
            return Err(unsupported_profile());
        }
        Ok(flow)
    }

    pub(crate) fn flows(&self) -> Result<Vec<FlowDto>> {
        let flows = self.runtime.list_flows().map_err(|_| ApiError::storage())?;
        Ok(flows
            .into_iter()
            .filter_map(|flow| self.load_flow(&flow.sha256).ok())
            .map(|flow| flow.info)
            .collect())
    }

    pub(crate) fn revisions(&self) -> Result<Vec<trollm_uniffi::PersonalRevision>> {
        self.runtime
            .personal_revisions()
            .map_err(|_| ApiError::storage())
    }

    pub(crate) fn activate_revision(&self, sha: String, installation: String) -> Result<()> {
        self.load_flow(&sha)?;
        self.runtime
            .activate_personal_revision(sha, installation)
            .map_err(|_| ApiError::invalid_request())
    }

    pub(crate) fn import(&self, bytes: Vec<u8>) -> Result<FlowDto> {
        let rejected = || {
            ApiError::new(
            StatusCode::UNPROCESSABLE_ENTITY, "BUNDLE_REJECTED",
            "The archive is not a valid installable flow bundle, or its flow conflicts with an installed bundle.",
        )
        };
        if !supports_manual_archive(&bytes).map_err(|_| rejected())? {
            return Err(unsupported_profile());
        }
        let installed = self
            .runtime
            .install_flow_bundle(bytes)
            .map_err(|_| rejected())?;
        Ok(self.load_flow(&installed.flow_sha256)?.info)
    }

    pub(crate) fn flow_details(&self, sha: &str) -> Result<FlowDetails> {
        let flow = self.load_flow(sha)?;
        let mut readiness = self.readiness(&flow)?;
        let current = self.current_run.lock().map_err(|_| ApiError::storage())?;
        if self.worker_active(current.as_deref()) {
            readiness.blockers.push("Another run is still active.");
        }
        Ok(FlowDetails {
            flow: flow.info,
            can_start: readiness.blockers.is_empty(),
            readiness,
        })
    }

    fn hosted_profiles(&self, flow: &InstalledFlow) -> Option<&BTreeMap<String, HostedProfile>> {
        self.hosted_profiles
            .for_installation(&flow.info.installation_sha256)
    }

    pub(crate) fn local_model_setup(&self, flow: &InstalledFlow) -> Option<FlowSetup> {
        let mut setup = flow.info.setup.clone()?;
        if let Some(profiles) = self.hosted_profiles(flow) {
            setup.models.retain(|slot, _| !profiles.contains_key(slot));
        }
        Some(setup)
    }

    fn readiness(&self, flow: &InstalledFlow) -> Result<Readiness> {
        let (_, servers) = flow.declarations().map_err(|_| ApiError::storage())?;
        let mut slots = BTreeMap::new();
        declared_slots(&flow.plan, &mut slots).map_err(|_| ApiError::storage())?;
        let mut blockers = Vec::new();
        let mut models = Vec::new();
        let mut connections = Vec::new();
        let mut tool_check_ids = BTreeMap::new();
        let mut hosted_pins = BTreeMap::new();
        if let Some(setup) = self.local_model_setup(flow) {
            models = self
                .models
                .status(&setup)
                .map_err(|_| ApiError::storage())?;
        }
        let local_slot_count = if let Some(profiles) = self.hosted_profiles(flow) {
            for (slot, profile) in profiles {
                if !slots.contains_key(slot) {
                    blockers
                        .push("A hosted model profile names a slot this flow does not declare.");
                    continue;
                }
                let result = validate_hosted_slots(
                    &flow.plan,
                    &flow.registry,
                    std::iter::once((slot.as_str(), profile.tool_mode())),
                )
                .and_then(|_| profile.pin(&flow.info.installation_sha256));
                let error = match result {
                    Ok(pin) => {
                        hosted_pins.insert(slot.clone(), pin);
                        None
                    }
                    Err(error) => Some(error.to_string()),
                };
                models.push(ModelStatus {
                    slot: slot.clone(),
                    name: profile.model().to_owned(),
                    url: String::new(),
                    sha256: String::new(),
                    size_bytes: 0,
                    downloaded_bytes: 0,
                    status: if error.is_some() {
                        "unsupported"
                    } else {
                        "ready"
                    },
                    hosted_revision: Some(profile.revision().to_owned()),
                    error,
                });
            }
            if models
                .iter()
                .any(|model| model.hosted_revision.is_some() && model.error.is_some())
            {
                blockers.push(
                    "A hosted model slot is incompatible or its operator settings are unavailable.",
                );
            }
            slots
                .keys()
                .filter(|slot| !profiles.contains_key(*slot))
                .count()
        } else {
            slots.len()
        };
        if local_slot_count > 0 {
            let local_models = || {
                models
                    .iter()
                    .filter(|model| model.hosted_revision.is_none())
            };
            if backend() == "unavailable" {
                blockers.push("This build has no local model backend.");
            }
            if local_models().count() != local_slot_count {
                blockers.push("This flow has no pinned model downloads for all local model slots.");
            } else if local_models().any(|model| model.status == "unsupported") {
                blockers.push("A required model engine is unavailable in this build.");
            } else if local_models().any(|model| model.status != "ready") {
                blockers.push("Download and verify the required models.");
            }
        }
        for (name, url) in servers {
            let declared = flow
                .info
                .setup
                .as_ref()
                .and_then(|setup| setup.connections.get(name));
            let status = self
                .connections
                .status(
                    name,
                    declared.map_or(url, |decl| decl.url.as_str()),
                    declared.map(|decl| decl.auth),
                )
                .map_err(|_| ApiError::storage())?;
            if declared.is_some_and(|decl| {
                matches!(decl.auth, ConnectionAuth::Oauth)
                    && decl
                        .issuer_url
                        .as_deref()
                        .is_some_and(|issuer| !supports_issuer(issuer, &status.url))
            }) {
                blockers.push("This flow requires an OAuth issuer unavailable on desktop.");
            }
            if status.connected {
                if let Ok((selection, _, endpoint)) = self.tool_check_selection(flow, name) {
                    if endpoint == status.url {
                        tool_check_ids.insert(name.to_owned(), selection);
                    }
                }
            }
            connections.push(status);
        }
        if connections.iter().any(|item| !item.connected) {
            blockers.push("Set up the required connections.");
        }
        Ok(Readiness {
            models,
            connections,
            tool_check_ids,
            blockers,
            hosted_pins,
        })
    }

    fn worker_active(&self, current: Option<&str>) -> bool {
        current.is_some_and(|id| self.runtime.run_worker_active(id))
            || self.runtime.has_active_run()
    }

    pub(crate) fn start(&self, request: StartRequest) -> Result<StartResponse> {
        if !valid_uuid(&request.request_id) || !is_sha(&request.flow_sha256) {
            return Err(ApiError::invalid_request());
        }
        if request.input.len() > MAX_INPUT_BYTES {
            return Err(ApiError::new(
                StatusCode::UNPROCESSABLE_ENTITY,
                "INVALID_INPUT",
                "Input exceeds 64 KiB.",
            ));
        }
        let fingerprint = request.fingerprint();
        let mut current = self.current_run.lock().map_err(|_| start_uncertain())?;
        if let Some(started) = self.prior_start(&request.request_id, &fingerprint)? {
            return Ok(started);
        }
        if self.worker_active(current.as_deref()) {
            return Err(occupied());
        }
        let flow = self.load_flow(&request.flow_sha256)?;
        if request.record_perfetto
            && flow
                .info
                .setup
                .as_ref()
                .and_then(|setup| setup.diagnostic_capture)
                == Some(DiagnosticLevel::Off)
        {
            return Err(ApiError::new(
                StatusCode::UNPROCESSABLE_ENTITY,
                "TRACE_DISABLED",
                "This flow disables recording a Perfetto trace.",
            ));
        }
        if let Some(input) = flow
            .info
            .setup
            .as_ref()
            .and_then(|setup| setup.input.as_ref())
        {
            input.validate_input(&request.input).map_err(|_| {
                ApiError::new(
                    StatusCode::UNPROCESSABLE_ENTITY,
                    "INVALID_INPUT",
                    "Input does not meet the flow's required fields, types or length limits.",
                )
            })?;
        }
        let readiness = self.readiness(&flow)?;
        let not_ready = || {
            ApiError::new(
                StatusCode::CONFLICT,
                "FLOW_NOT_READY",
                "Prepare the flow before starting it.",
            )
        };
        if !readiness.blockers.is_empty() {
            return Err(not_ready());
        }
        if !readiness.hosted_pins.is_empty() {
            HostedProfiles::from_environment()
                .and_then(|profiles| {
                    profiles.matches(&flow.info.installation_sha256, &readiness.hosted_pins)
                })
                .map_err(|_| not_ready())?;
        }
        let models = match self.local_model_setup(&flow) {
            Some(setup) => self
                .models
                .resolved_models(&setup)
                .map_err(|_| not_ready())?,
            None => BTreeMap::new(),
        };
        let (_, servers) = flow.declarations().map_err(|_| ApiError::storage())?;
        let requirements = servers
            .into_iter()
            .map(|(name, url)| {
                let declared = flow
                    .info
                    .setup
                    .as_ref()
                    .and_then(|setup| setup.connections.get(name));
                PinRequest {
                    name,
                    default_url: declared.map_or(url, |decl| decl.url.as_str()),
                    required_auth: declared.map(|decl| decl.auth),
                }
            })
            .collect::<Vec<_>>();
        let pins = self
            .connections
            .capture_pins(&requirements)
            .map_err(|_| not_ready())?;
        let connections = pins.resolved_connections();
        if flow.info.setup.as_ref().is_some_and(|setup| {
            setup.connections.iter().any(|(name, declared)| {
                matches!(declared.auth, ConnectionAuth::Oauth)
                    && declared.issuer_url.as_deref().is_some_and(|issuer| {
                        !connections
                            .get(name)
                            .is_some_and(|connection| supports_issuer(issuer, &connection.url))
                    })
            })
        }) {
            return Err(not_ready());
        }
        let mut configuration = RunConfiguration {
            version: 1,
            models,
            hosted_models: readiness.hosted_pins,
            connections,
        };
        configuration
            .validate_and_resolve(&flow.plan)
            .map_err(|_| not_ready())?;
        pins.validate_endpoints(&configuration.connections)
            .map_err(|_| not_ready())?;
        let identity = serde_json::to_vec(&RunIdentity {
            version: RUN_IDENTITY_VERSION,
            flow_sha256: request.flow_sha256.clone(),
            connections: pins.clone(),
            hosted_models: configuration.hosted_models.clone(),
        })
        .map_err(|_| ApiError::storage())?;
        if identity.len() as u64 > MAX_RUN_METADATA_BYTES {
            return Err(not_ready());
        }
        let provider = self.connections.pinned_provider(pins);

        self.write_receipt(
            &request.request_id,
            &Receipt {
                fingerprint: fingerprint.clone(),
                state: ReceiptState::Pending,
            },
        )
        .map_err(|_| start_uncertain())?;
        let id = self
            .runtime
            .start_run_configured_with_provider_trace(
                request.flow_sha256,
                request.input,
                configuration,
                provider,
                request.record_tool_calls,
                request.record_perfetto,
            )
            .map_err(|_| start_uncertain())?;
        *current = Some(id.clone());
        write_atomic(&self.run_identities, &id, &identity).map_err(|_| start_uncertain())?;
        self.write_receipt(
            &request.request_id,
            &Receipt {
                fingerprint,
                state: ReceiptState::Started { id: id.clone() },
            },
        )
        .map_err(|_| start_uncertain())?;

        Ok(StartResponse {
            id,
            phase: Phase::Running,
        })
    }

    fn prior_start(&self, key: &str, fingerprint: &str) -> Result<Option<StartResponse>> {
        let receipt_path = self.receipts.join(key);
        if let Some(receipt) = read_receipt(&receipt_path).map_err(|_| start_uncertain())? {
            if receipt.fingerprint != fingerprint {
                return Err(ApiError::new(
                    StatusCode::CONFLICT,
                    "REQUEST_ID_CONFLICT",
                    "This request ID already belongs to a different Start request.",
                ));
            }
            return match receipt.state {
                ReceiptState::Pending => Err(start_uncertain()),
                ReceiptState::Started { id } if valid_uuid(&id) => {
                    let phase = self
                        .runtime
                        .observe_run(id.clone(), u64::MAX)
                        .map_or(Phase::Interrupted, |view| {
                            phase_of(&view.status.phase, view.status.worker_active)
                        });
                    Ok(Some(StartResponse { id, phase }))
                }
                ReceiptState::Started { .. } => Err(start_uncertain()),
            };
        }
        Ok(None)
    }

    fn write_receipt(&self, key: &str, receipt: &Receipt) -> anyhow::Result<()> {
        write_atomic(&self.receipts, key, &serde_json::to_vec(receipt)?)?;
        Ok(())
    }

    fn run_path(&self, id: &str) -> Result<PathBuf> {
        if !valid_uuid(id) {
            return Err(ApiError::run_not_found());
        }
        let path = self.base.join("runs").join(id);
        if !path.is_dir() {
            return Err(ApiError::run_not_found());
        }
        if path.join("source-association.json").exists() || path.join("installation.json").exists()
        {
            return Err(unsupported_profile());
        }
        Ok(path)
    }

    pub(crate) fn perfetto_info(&self, id: &str) -> Result<serde_json::Value> {
        self.run_path(id)?;
        let info = self
            .runtime
            .run_perfetto_info(id.to_owned())
            .map_err(|_| ApiError::storage())?;
        serde_json::from_str(&info).map_err(|_| ApiError::storage())
    }

    pub(crate) fn open_perfetto(&self, id: &str) -> Result<Arc<PerfettoExport>> {
        self.run_path(id)?;
        self.runtime.open_run_perfetto(id.to_owned()).map_err(|_| {
            ApiError::new(
                StatusCode::CONFLICT,
                "TRACE_UNAVAILABLE",
                "This run has no readable trace or the worker is still active.",
            )
        })
    }

    pub(crate) fn delete_perfetto(&self, id: &str) -> Result<()> {
        self.run_path(id)?;
        self.runtime
            .delete_run_perfetto(id.to_owned())
            .map_err(|_| invalid_run_action())
    }

    fn recorded_identity(&self, id: &str) -> Result<RunIdentity> {
        let bytes = read_bounded(&self.run_identities.join(id), MAX_RUN_METADATA_BYTES)
            .map_err(|_| missing_run_identity())?;
        let identity: RunIdentity =
            serde_json::from_slice(&bytes).map_err(|_| missing_run_identity())?;
        if identity.version != RUN_IDENTITY_VERSION || !is_sha(&identity.flow_sha256) {
            return Err(missing_run_identity());
        }
        Ok(identity)
    }

    fn run_identity(&self, id: &str) -> String {
        if let Ok(identity) = self.recorded_identity(id) {
            return identity.flow_sha256;
        }
        if let Ok(Some(pins)) = trollm_uniffi::desktop_replay::ReplayPins::load(&self.base, id) {
            return pins.flow_sha256;
        }
        self.runtime
            .run_summary(id.to_owned())
            .ok()
            .and_then(|summary| summary.flow_sha256)
            .unwrap_or_default()
    }

    pub(crate) fn history(&self) -> Result<Vec<RunDto>> {
        let mut newest = BTreeSet::new();
        let entries = fs::read_dir(self.base.join("runs")).map_err(|_| ApiError::storage())?;
        for entry in entries.flatten() {
            let Ok(id) = entry.file_name().into_string() else {
                continue;
            };
            if self.run_path(&id).is_err() {
                continue;
            }
            let time = entry
                .metadata()
                .ok()
                .and_then(|metadata| metadata.created().or_else(|_| metadata.modified()).ok())
                .unwrap_or(UNIX_EPOCH);
            newest.insert((time, id));
            if newest.len() > MAX_HISTORY {
                newest.pop_first();
            }
        }
        let runs = newest
            .into_iter()
            .rev()
            .filter_map(|(_, id)| {
                let summary = self.runtime.run_summary(id.clone()).ok()?;
                Some(
                    self.run_dto(
                        RunStatusInfo {
                            run_id: id.clone(),
                            phase: summary.phase.unwrap_or(RunPhaseApi::Running),
                            worker_active: self.runtime.run_worker_active(&id),
                            activity: None,
                            last_seq: 0,
                            final_report: None,
                            remote_tool_denial: None,
                        },
                        summary
                            .flow_sha256
                            .unwrap_or_else(|| self.run_identity(&id)),
                    ),
                )
            })
            .collect();
        Ok(runs)
    }

    pub(crate) fn observe(&self, id: &str, after: u64) -> Result<RunDetails> {
        let path = self.run_path(id)?;
        let view = match self.runtime.observe_run(id.to_owned(), after) {
            Ok(view) => view,
            Err(TrollmError::NotFound(_)) if !path.join("state.snapshot.json").exists() => {
                return Ok(RunDetails {
                    run: self.run_dto(
                        RunStatusInfo {
                            run_id: id.into(),
                            phase: RunPhaseApi::Running,
                            worker_active: false,
                            activity: None,
                            last_seq: 0,
                            final_report: None,
                            remote_tool_denial: None,
                        },
                        self.run_identity(id),
                    ),
                    events: Vec::new(),
                    has_more: false,
                    next_seq: after,
                });
            }
            Err(_) => return Err(ApiError::storage()),
        };
        let mut events =
            Vec::with_capacity(view.events.len() + usize::from(view.older_events_omitted));
        if view.older_events_omitted {
            let sequence = view
                .events
                .first()
                .map_or(view.next_seq, |event| event.seq.saturating_sub(1));
            events.push(EventDto {
                seq: sequence,
                event_type: "events_omitted".into(),
                text: "The oldest events are outside the retained progress window.".into(),
            });
        }
        events.extend(view.events.into_iter().map(map_event));
        Ok(RunDetails {
            run: self.run_dto(view.status, self.run_identity(id)),
            events,
            has_more: view.has_more,
            next_seq: view.next_seq,
        })
    }

    pub(crate) fn action(&self, id: &str, action: RunAction) -> Result<RunDto> {
        let mut current = self.current_run.lock().map_err(|_| ApiError::storage())?;
        let run = self.observe(id, u64::MAX)?.run;
        if run.replay_of.is_some() && !matches!(action, RunAction::Cancel) {
            return Err(invalid_run_action());
        }
        match action {
            RunAction::Pause if run.worker_active && run.phase == Phase::Running => {
                self.runtime
                    .pause(id.into())
                    .map_err(|_| invalid_run_action())?;
            }
            RunAction::Resume if may_resume_phase(run.phase) => {
                if current.as_deref() != Some(id) && self.worker_active(current.as_deref()) {
                    return Err(occupied());
                }
                self.resume(id)?;
                *current = Some(id.into());
            }
            RunAction::Cancel
                if run.worker_active && matches!(run.phase, Phase::Running | Phase::Paused) =>
            {
                self.runtime
                    .cancel(id.into())
                    .map_err(|_| invalid_run_action())?;
            }
            _ => return Err(invalid_run_action()),
        }
        Ok(self.observe(id, u64::MAX)?.run)
    }

    fn run_dto(&self, status: RunStatusInfo, flow_sha256: String) -> RunDto {
        let phase = phase_of(&status.phase, status.worker_active);
        let pins = trollm_uniffi::desktop_replay::ReplayPins::load(&self.base, &status.run_id)
            .ok()
            .flatten();
        let recorded = pins
            .as_ref()
            .is_some_and(|p| p.source_run_id.is_none() && p.journal_sha256.is_some());
        let replay_of = pins.and_then(|p| p.source_run_id);
        let can_resume =
            replay_of.is_none() && may_resume_phase(phase) && self.resume_available(&status.run_id);
        map_run(status, flow_sha256, phase, can_resume, recorded, replay_of)
    }

    fn resume_available(&self, id: &str) -> bool {
        if !self.runtime.run_resume_available(id).unwrap_or(false) {
            return false;
        }
        let Ok(identity) = self.resume_identity(id) else {
            return false;
        };
        // Polling uses saved metadata only. Explicit Resume verifies the installed bundle.
        self.base
            .join("bundles")
            .join(&identity.flow_sha256)
            .join(MANIFEST_NAME)
            .is_file()
            && identity.hosted_models.values().next().is_none_or(|pin| {
                validate_resume_hosted(&pin.installation_sha256, &identity.hosted_models).is_ok()
            })
            && self
                .validate_resume_credentials(&identity.connections)
                .is_ok()
    }

    fn resume_identity(&self, id: &str) -> Result<RunIdentity> {
        let identity = self.recorded_identity(id)?;
        let summary = self
            .runtime
            .run_summary(id.to_owned())
            .map_err(|_| missing_run_identity())?;
        let identity_matches = match summary.flow_sha256.as_deref() {
            Some(sha) => sha == identity.flow_sha256.as_str(),
            // A cooperative pause can happen before the first snapshot. The
            // existing worker and its configured identity already belong together.
            None => self.runtime.run_worker_active(id),
        };
        if !identity_matches {
            return Err(missing_run_identity());
        }
        let path = self.run_path(id)?.join(CONFIGURATION_FILE);
        let bytes =
            read_bounded(&path, MAX_RUN_METADATA_BYTES).map_err(|_| missing_run_identity())?;
        let configuration: RunConfiguration =
            serde_json::from_slice(&bytes).map_err(|_| missing_run_identity())?;
        identity
            .connections
            .validate_endpoints(&configuration.connections)
            .map_err(|_| missing_run_identity())?;
        if identity.hosted_models != configuration.hosted_models {
            return Err(missing_run_identity());
        }
        Ok(identity)
    }

    fn validate_resume_credentials(&self, pins: &ConnectionPins) -> Result<()> {
        self.connections.validate_pins(pins).map_err(|_| {
            ApiError::new(
                StatusCode::CONFLICT,
                "RUN_CREDENTIALS_CHANGED",
                "This run cannot resume because its original connection credentials changed.",
            )
        })
    }

    fn resume(&self, id: &str) -> Result<()> {
        if !self
            .runtime
            .run_resume_available(id)
            .map_err(|_| invalid_run_action())?
        {
            return Err(invalid_run_action());
        }
        let identity = self.resume_identity(id)?;
        let flow = self
            .load_flow(&identity.flow_sha256)
            .map_err(|_| missing_run_identity())?;
        if let Some(setup) = &flow.info.setup {
            for (name, declaration) in &setup.connections {
                if matches!(declaration.auth, ConnectionAuth::Anonymous) {
                    identity
                        .connections
                        .validate_declared_anonymous(name, &declaration.url)
                        .map_err(|_| missing_run_identity())?;
                }
            }
        }
        if !identity.hosted_models.is_empty() {
            validate_resume_hosted(&flow.info.installation_sha256, &identity.hosted_models)?;
        }
        self.validate_resume_credentials(&identity.connections)?;
        self.runtime
            .resume_with_provider(
                id.to_owned(),
                self.connections.pinned_provider(identity.connections),
            )
            .map_err(|_| invalid_run_action())
    }
}

fn supports_issuer(issuer: &str, endpoint: &str) -> bool {
    match (url::Url::parse(issuer), url::Url::parse(endpoint)) {
        (Ok(issuer), Ok(endpoint)) => {
            issuer.origin() == endpoint.origin()
                && issuer.path() == "/"
                && issuer.query().is_none()
                && issuer.fragment().is_none()
        }
        _ => false,
    }
}

fn phase_of(phase: &RunPhaseApi, worker_active: bool) -> Phase {
    match phase {
        RunPhaseApi::Running if !worker_active => Phase::Interrupted,
        RunPhaseApi::Running => Phase::Running,
        RunPhaseApi::Paused { .. } => Phase::Paused,
        RunPhaseApi::Succeeded => Phase::Succeeded,
        RunPhaseApi::Failed { .. } => Phase::Failed,
    }
}

fn may_resume_phase(phase: Phase) -> bool {
    matches!(phase, Phase::Paused | Phase::Interrupted | Phase::Failed)
}

fn map_run(
    status: RunStatusInfo,
    flow_sha256: String,
    phase: Phase,
    can_resume: bool,
    recorded_tools: bool,
    replay_of: Option<String>,
) -> RunDto {
    let error = match status.phase {
        RunPhaseApi::Failed { reason } if reason == "cancelled" => Some("Cancelled."),
        RunPhaseApi::Failed { reason }
            if reason == "interrupted before saved progress; start a new run" =>
        {
            Some("The worker stopped before saving progress.")
        }
        RunPhaseApi::Failed { .. } => {
            Some("The runtime ended this run without a completed report.")
        }
        _ => None,
    };
    let activity = status.activity.map(|activity| match activity {
        RunActivityApi::Starting => "Starting runtime".into(),
        RunActivityApi::VerifyingModel { slot } => format!("Verifying model ({slot})"),
        RunActivityApi::LoadingModel { slot } => format!("Loading model ({slot})"),
        RunActivityApi::Generating { slot } => format!("Generating ({slot})"),
    });
    RunDto {
        id: status.run_id,
        recorded_tools,
        flow_sha256,
        phase,
        worker_active: status.worker_active,
        can_resume,
        report: if replay_of.is_none() {
            status.final_report
        } else {
            None
        },
        replay_of,
        error,
        activity,
        last_seq: status.last_seq,
    }
}

fn map_event(event: EventLine) -> EventDto {
    // The journal may contain tool arguments, endpoint descriptions and model
    // text. Expose progress using its validated type and authored node IDs.
    let text = match event.event_type.as_str() {
        "node_entered" => {
            let node = serde_json::from_str::<serde_json::Value>(&event.json)
                .ok()
                .and_then(|value| {
                    value["node"]
                        .as_str()
                        .filter(|id| {
                            id.len() <= 128
                                && id.bytes().all(|b| {
                                    b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-' | b'.')
                                })
                        })
                        .map(str::to_owned)
                });
            node.map_or_else(
                || "Entered step".into(),
                |node| format!("Entered step {node}"),
            )
        }
        kind => {
            let mut text = kind.replace('_', " ");
            if let Some(first) = text.get_mut(..1) {
                first.make_ascii_uppercase();
            }
            text
        }
    };
    EventDto {
        seq: event.seq,
        event_type: event.event_type,
        text,
    }
}

#[cfg(test)]
mod viewer_tests {
    use super::viewer_address;
    #[test]
    fn viewer_requires_an_explicit_trusted_directory() {
        for allowed in [
            "https://example.org/trollm/perfetto/",
            "http://127.0.0.1:8081/perfetto/",
            "http://[::1]:8081/",
        ] {
            assert_eq!(viewer_address(allowed).unwrap(), allowed);
        }
        for invalid in [
            "http://example.org/",
            "https://operator@example.org/",
            "https://example.org/?trace=secret",
            "https://example.org/#foo",
            "file:///tmp/",
            "https://example.org/missing-slash",
        ] {
            assert!(viewer_address(invalid).is_err());
        }
    }
}
