//! Opt-in private, single-owner publication service. The only exposed objects
//! are verified tool-free editor archives and their immutable descriptors.
//! Owner credentials and device grants are independent of runtime/MCP access.
use crate::http::Config;
use anyhow::{ensure, Context};
use axum::{
    body::Bytes,
    extract::{DefaultBodyLimit, Path as ApiPath, Request, State},
    http::{header, HeaderMap, HeaderValue, StatusCode, Uri},
    middleware::Next,
    response::{IntoResponse, Response},
    routing::{delete, get, post},
    Json, Router,
};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::{
    collections::{BTreeMap, BTreeSet},
    fs,
    os::unix::fs::{DirBuilderExt, MetadataExt, OpenOptionsExt, PermissionsExt},
    path::{Path, PathBuf},
    sync::{Arc, Mutex},
    time::{SystemTime, UNIX_EPOCH},
};
use tokio::sync::Semaphore;
use trollm_core::{artifacts::write_private_atomic, plan::hex_sha256};
use trollm_flow::{archive, editor, tar};
use trollm_mcp::local::shared_files::{read_regular, valid_digest};

const READER: &str = "trollm.editor.text.v1";
const MAX_PROJECTS: usize = 16;
const MAX_REVISIONS_PER_PROJECT: usize = 64;
const MAX_PUBLICATIONS: usize = 128;
const MAX_STORED_BYTES: u64 = 128 * 1024 * 1024;
const MAX_IDEMPOTENCY_KEYS: usize = 256;
const MAX_INDEX_BYTES: u64 = 1024 * 1024;
const MAX_PAIRINGS: usize = 16;
const MAX_GRANTS: usize = 64;
const PAIRING_SECONDS: u64 = 300;
const MAX_FAILED_REDEMPTIONS: u32 = 32;

type ApiResult<T> = Result<T, ApiError>;
type PersonalState = Option<Arc<PersonalService>>;

#[derive(Debug)]
struct ApiError(StatusCode, &'static str);

impl IntoResponse for ApiError {
    fn into_response(self) -> Response {
        (self.0, Json(json!({"error":self.1}))).into_response()
    }
}

fn unavailable() -> ApiError {
    ApiError(StatusCode::NOT_FOUND, "Personal publication unavailable")
}

fn unauthorized() -> ApiError {
    ApiError(StatusCode::UNAUTHORIZED, "Authorization required")
}

fn forbidden() -> ApiError {
    ApiError(
        StatusCode::FORBIDDEN,
        "Operation is outside the approved scope",
    )
}

fn bad() -> ApiError {
    ApiError(
        StatusCode::BAD_REQUEST,
        "Invalid personal publication request",
    )
}

fn conflict() -> ApiError {
    ApiError(
        StatusCode::CONFLICT,
        "Publication conflict; review the current head",
    )
}

fn capacity() -> ApiError {
    ApiError(
        StatusCode::CONFLICT,
        "Personal publication capacity reached",
    )
}

fn storage() -> ApiError {
    ApiError(
        StatusCode::INTERNAL_SERVER_ERROR,
        "Personal storage unavailable",
    )
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Descriptor {
    project_id: String,
    version: u32,
    title: String,
    revision: String,
    archive_sha256: String,
    flow_sha256: String,
    byte_size: u64,
    // Previous head at publication and exact source revision can differ for offline siblings.
    parent: Option<String>,
    authored_base: Option<String>,
    reader: String,
}

#[derive(Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Project {
    // Newest first; the first descriptor is the current head.
    revisions: Vec<Descriptor>,
}

#[derive(Debug, Serialize, Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Receipt {
    project_id: String,
    revision: String,
}

#[derive(Debug, Serialize, Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Pairing {
    project_id: String,
    expires_at: u64,
}

#[derive(Debug, Serialize, Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Grant {
    project_id: String,
    device_id: String,
    token_sha256: String,
}

#[derive(Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Index {
    version: u32,
    authority_sha256: String,
    instance_id: String,
    projects: BTreeMap<String, Project>,
    receipts: BTreeMap<String, Receipt>,
    pairings: BTreeMap<String, Pairing>,
    grants: BTreeMap<String, Grant>,
    failed_window: u64,
    failed_redemptions: u32,
}

impl Default for Index {
    fn default() -> Self {
        Self {
            version: 1,
            authority_sha256: String::new(),
            instance_id: String::new(),
            projects: BTreeMap::new(),
            receipts: BTreeMap::new(),
            pairings: BTreeMap::new(),
            grants: BTreeMap::new(),
            failed_window: 0,
            failed_redemptions: 0,
        }
    }
}

impl Index {
    fn descriptor(&self, project: &str, revision: &str) -> Option<&Descriptor> {
        self.projects
            .get(project)?
            .revisions
            .iter()
            .find(|d| d.revision == revision)
    }

    fn inventory(&self) -> (usize, u64) {
        self.projects
            .values()
            .flat_map(|p| &p.revisions)
            .fold((0, 0), |(count, bytes), d| {
                (count + 1, bytes.saturating_add(d.byte_size))
            })
    }

    fn validate(&self) -> anyhow::Result<()> {
        let (count, bytes) = self.inventory();
        ensure!(
            self.version == 1
                && valid_digest(&self.authority_sha256)
                && valid_digest(&self.instance_id)
                && self.projects.len() <= MAX_PROJECTS
                && count <= MAX_PUBLICATIONS
                && bytes <= MAX_STORED_BYTES
                && self.receipts.len() <= MAX_IDEMPOTENCY_KEYS
                && self.grants.len() <= MAX_GRANTS
                && self.pairings.len() <= MAX_PAIRINGS
                && self.failed_redemptions <= MAX_FAILED_REDEMPTIONS,
            "personal storage exceeds bounds"
        );
        let mut revisions = BTreeSet::new();
        for (id, project) in &self.projects {
            ensure!(
                editor::personal_id(id)
                    && !project.revisions.is_empty()
                    && project.revisions.len() <= MAX_REVISIONS_PER_PROJECT,
                "invalid personal project"
            );
            for (index, d) in project.revisions.iter().enumerate() {
                ensure!(
                    d.project_id == *id
                        && d.version > 0
                        && d.reader == READER
                        && d.authored_base
                            .as_deref()
                            .is_none_or(|base| valid_digest(base) && base != d.revision)
                        && !d.title.trim().is_empty()
                        && d.title.len() <= 512
                        && valid_digest(&d.revision)
                        && valid_digest(&d.archive_sha256)
                        && valid_digest(&d.flow_sha256)
                        && revisions.insert(&d.revision)
                        && (1..=editor::MAX_EDIT_BYTES as u64).contains(&d.byte_size)
                        && d.parent.as_deref()
                            == project
                                .revisions
                                .get(index + 1)
                                .map(|p| p.revision.as_str()),
                    "invalid stored publication descriptor"
                );
            }
        }
        for (key, receipt) in &self.receipts {
            ensure!(
                hex_id(key)
                    && self
                        .descriptor(&receipt.project_id, &receipt.revision)
                        .is_some(),
                "invalid publication receipt"
            );
        }
        for (hash, pairing) in &self.pairings {
            ensure!(
                valid_digest(hash) && self.projects.contains_key(&pairing.project_id),
                "invalid pairing"
            );
        }
        let mut devices = BTreeSet::new();
        let mut tokens = BTreeSet::new();
        for (id, grant) in &self.grants {
            ensure!(
                hex_id(id)
                    && hex_id(&grant.device_id)
                    && valid_digest(&grant.token_sha256)
                    && self.projects.contains_key(&grant.project_id)
                    && devices.insert((&grant.project_id, &grant.device_id))
                    && tokens.insert(&grant.token_sha256),
                "invalid device grant"
            );
        }
        Ok(())
    }
}

fn hex_id(value: &str) -> bool {
    value.len() == 32
        && value
            .bytes()
            .all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
}

fn random_hex<const N: usize>() -> ApiResult<String> {
    let mut bytes = [0_u8; N];
    getrandom::fill(&mut bytes).map_err(|_| storage())?;
    use std::fmt::Write;
    let mut hex = String::with_capacity(N * 2);
    for byte in bytes {
        write!(hex, "{byte:02x}").map_err(|_| storage())?;
    }
    Ok(hex)
}

fn pairing_code() -> ApiResult<String> {
    let mut bytes = [0_u8; 10];
    getrandom::fill(&mut bytes).map_err(|_| storage())?;
    // 80 bits, represented as 16 base32 characters with no padding.
    const ALPHABET: &[u8] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZ234567";
    let mut result = String::with_capacity(16);
    for group in bytes.chunks_exact(5) {
        let value = group
            .iter()
            .fold(0_u64, |bits, byte| (bits << 8) | u64::from(*byte));
        for shift in (0..8).rev() {
            result.push(ALPHABET[((value >> (shift * 5)) & 31) as usize] as char);
        }
    }
    Ok(result)
}

fn now_seconds() -> ApiResult<u64> {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs())
        .map_err(|_| storage())
}

fn digest_eq(left: &str, right: &str) -> bool {
    left.len() == right.len()
        && left
            .bytes()
            .zip(right.bytes())
            .fold(0, |difference, (a, b)| difference | (a ^ b))
            == 0
}

fn single_header<'a>(headers: &'a HeaderMap, name: &str) -> Option<&'a str> {
    let mut values = headers.get_all(name).iter();
    let value = values.next()?.to_str().ok()?;
    values.next().is_none().then_some(value)
}

fn bearer(headers: &HeaderMap) -> Option<&str> {
    single_header(headers, "authorization")?
        .strip_prefix("Bearer ")
        .filter(|token| valid_digest(token))
}

fn private_dir(path: &Path) -> anyhow::Result<PathBuf> {
    let meta = fs::symlink_metadata(path)?;
    ensure!(
        meta.is_dir() && meta.permissions().mode() & 0o077 == 0,
        "personal directory must be private (0700)"
    );
    Ok(path.canonicalize()?)
}

fn private_file(path: &Path, owner: u32) -> anyhow::Result<()> {
    let meta = fs::symlink_metadata(path)?;
    ensure!(
        meta.is_file() && meta.uid() == owner && meta.permissions().mode() & 0o077 == 0,
        "personal file must be private and owned by the service user"
    );
    Ok(())
}

/// Check all configured exposure paths, including when a mapped package or
/// temporary directory has not been created yet.
fn resolve_path(path: &Path) -> anyhow::Result<PathBuf> {
    let mut existing = std::path::absolute(path)?;
    let mut suffix = Vec::new();
    while !existing.exists() {
        suffix.push(
            existing
                .file_name()
                .context("invalid exposure path")?
                .to_owned(),
        );
        ensure!(existing.pop(), "invalid exposure path");
    }
    let mut resolved = existing.canonicalize()?;
    resolved.extend(suffix.into_iter().rev());
    Ok(resolved)
}

pub struct PersonalService {
    directory: PathBuf,
    owner_uid: u32,
    origin: String,
    authority: String,
    certificate_sha256: Option<String>,
    public_key_sha256: Option<String>,
    instance_id: String,
    authority_sha256: String,
    owner_sha256: String,
    // One process owns the store, and one operation observes or changes the
    // index at a time. Every operation reopens the durable index.
    _process_lock: fs::File,
    lock: Mutex<()>,
    admission: Semaphore,
    jobs: Arc<Semaphore>,
}

impl PersonalService {
    pub fn from_env(config: &Config) -> anyhow::Result<Option<Arc<Self>>> {
        let directory = std::env::var_os("TROLLM_PERSONAL_DIR");
        let origin = std::env::var_os("TROLLM_PERSONAL_ORIGIN");
        let owner = std::env::var_os("TROLLM_PERSONAL_OWNER_FILE");
        let certificate = std::env::var_os("TROLLM_PERSONAL_CERT_SHA256");
        let public_key = std::env::var_os("TROLLM_PERSONAL_SPKI_SHA256");
        if directory.is_none()
            && origin.is_none()
            && owner.is_none()
            && certificate.is_none()
            && public_key.is_none()
        {
            return Ok(None);
        }
        let service = Self::open(
            config,
            &PathBuf::from(directory.context("TROLLM_PERSONAL_DIR required")?),
            origin
                .context("TROLLM_PERSONAL_ORIGIN required")?
                .into_string()
                .map_err(|_| anyhow::anyhow!("invalid personal origin"))?,
            &PathBuf::from(owner.context("TROLLM_PERSONAL_OWNER_FILE required")?),
            certificate
                .map(|value| {
                    value
                        .into_string()
                        .map_err(|_| anyhow::anyhow!("invalid personal certificate pin"))
                })
                .transpose()?,
            public_key
                .map(|v| {
                    v.into_string()
                        .map_err(|_| anyhow::anyhow!("invalid personal public key pin"))
                })
                .transpose()?,
        )?;
        Ok(Some(Arc::new(service)))
    }

    pub fn open(
        config: &Config,
        directory: &Path,
        origin: String,
        owner_file: &Path,
        certificate_sha256: Option<String>,
        public_key_sha256: Option<String>,
    ) -> anyhow::Result<Self> {
        let uri: Uri = origin
            .parse()
            .context("personal origin must be an HTTPS authority")?;
        let authority = uri
            .authority()
            .context("personal origin requires an authority")?;
        ensure!(
            uri.scheme_str() == Some("https")
                && origin == format!("https://{authority}")
                && !authority.as_str().contains('@')
                && authority.as_str() == authority.as_str().to_ascii_lowercase()
                && authority.port().is_none_or(|port| port.as_u16() != 0 && port.as_u16() != 443)
                && (certificate_sha256.is_some() ^ public_key_sha256.is_some())
                && certificate_sha256.as_deref().is_none_or(valid_digest)
                && public_key_sha256.as_deref().is_none_or(valid_digest),
            "personal service requires an exact HTTPS origin and either a public TLS key pin or a private certificate pin"
        );
        let directory = private_dir(directory)?;
        let owner_uid = directory.metadata()?.uid();
        private_file(owner_file, owner_uid)?;
        let owner_file = owner_file.canonicalize()?;
        for exposed in [&config.static_dir, &config.packages, &config.temp] {
            let exposed = resolve_path(exposed)?;
            ensure!(
                !directory.starts_with(&exposed)
                    && !exposed.starts_with(&directory)
                    && !owner_file.starts_with(&exposed),
                "personal storage and owner bearer must be outside served and staged directories"
            );
        }
        let owner_bytes = read_regular(&owner_file, 65)?;
        let owner = std::str::from_utf8(&owner_bytes)?.trim_end_matches('\n');
        ensure!(
            valid_digest(owner),
            "owner bearer file requires 64 lowercase hexadecimal characters"
        );

        let lock_path = directory.join("service.lock");
        // Private directory ownership limits writers; reject a substituted
        // lock file and acquire one exclusive process lock.
        match fs::symlink_metadata(&lock_path) {
            Ok(_) => private_file(&lock_path, owner_uid)?,
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => {}
            Err(error) => return Err(error.into()),
        }
        let process_lock = fs::OpenOptions::new()
            .create(true)
            .truncate(false)
            .write(true)
            .mode(0o600)
            .open(&lock_path)?;
        rustix::fs::flock(
            &process_lock,
            rustix::fs::FlockOperation::NonBlockingLockExclusive,
        )
        .context("personal store already in use")?;

        let bundles = directory.join("bundles");
        if !bundles.exists() {
            fs::DirBuilder::new().mode(0o700).create(&bundles)?;
            fs::File::open(&directory)?.sync_all()?;
        }
        ensure!(
            private_dir(&bundles)? == bundles,
            "invalid personal bundle directory"
        );
        ensure!(
            bundles.metadata()?.uid() == owner_uid,
            "personal bundle directory owner differs"
        );
        let owner_sha256 = hex_sha256(owner.as_bytes());
        let authority_sha256 = hex_sha256(&serde_json::to_vec(&(
            "personal-authority-v1",
            &origin,
            &owner_sha256,
            &certificate_sha256,
            &public_key_sha256,
        ))?);
        let mut service = Self {
            directory,
            owner_uid,
            origin: origin.clone(),
            authority: authority.to_string(),
            certificate_sha256,
            public_key_sha256,
            owner_sha256,
            authority_sha256,
            instance_id: String::new(),
            _process_lock: process_lock,
            lock: Mutex::new(()),
            admission: Semaphore::new(4),
            jobs: Arc::new(Semaphore::new(4)),
        };
        if !service.directory.join("index.json").exists() {
            ensure!(
                fs::read_dir(service.directory.join("bundles"))?
                    .next()
                    .is_none(),
                "personal index missing for existing bundles"
            );
            service
                .save(&Index {
                    instance_id: random_hex::<32>()
                        .map_err(|_| anyhow::anyhow!("cannot initialize personal identity"))?,
                    authority_sha256: service.authority_sha256.clone(),
                    ..Index::default()
                })
                .map_err(|_| anyhow::anyhow!("cannot initialize private personal index"))?;
        }
        let mut index = service
            .read_index()
            .map_err(|_| anyhow::anyhow!("invalid private personal index"))?;
        // Changing any trust root permanently invalidates invitations and grants.
        // Returning to a previous key must not resurrect them.
        if index.authority_sha256 != service.authority_sha256 {
            index.pairings.clear();
            index.grants.clear();
            index.authority_sha256 = service.authority_sha256.clone();
            index.instance_id = random_hex::<32>()
                .map_err(|_| anyhow::anyhow!("cannot rotate personal identity"))?;
            service
                .save(&index)
                .map_err(|_| anyhow::anyhow!("cannot revoke prior grants"))?;
        }
        service.instance_id = index.instance_id.clone();
        service
            .clean_orphans(&index)
            .map_err(|_| anyhow::anyhow!("cannot reconcile private personal storage"))?;
        for descriptor in index
            .projects
            .values()
            .flat_map(|project| &project.revisions)
        {
            service.read_archive(descriptor).map_err(|_| {
                anyhow::anyhow!("stored publication archive differs from descriptor")
            })?;
        }
        Ok(service)
    }

    fn load(&self) -> ApiResult<Index> {
        let index = self.read_index()?;
        if index.authority_sha256 != self.authority_sha256 || index.instance_id != self.instance_id
        {
            return Err(storage());
        }
        Ok(index)
    }

    fn read_index(&self) -> ApiResult<Index> {
        let path = self.directory.join("index.json");
        private_file(&path, self.owner_uid).map_err(|_| storage())?;
        let bytes = read_regular(&path, MAX_INDEX_BYTES).map_err(|_| storage())?;
        let index: Index = serde_json::from_slice(&bytes).map_err(|_| storage())?;
        index.validate().map_err(|_| storage())?;
        Ok(index)
    }

    fn write(&self, dir: &Path, name: &str, bytes: &[u8]) -> ApiResult<()> {
        let tmp = dir.join(format!(".{name}.tmp"));
        match fs::remove_file(tmp) {
            Ok(()) => {}
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => {}
            Err(_) => return Err(storage()),
        }
        write_private_atomic(dir, name, bytes).map_err(|_| storage())?;
        Ok(())
    }

    fn save(&self, index: &Index) -> ApiResult<()> {
        index.validate().map_err(|_| storage())?;
        let bytes = serde_json::to_vec(index).map_err(|_| storage())?;
        if bytes.len() as u64 > MAX_INDEX_BYTES {
            return Err(capacity());
        }
        self.write(&self.directory, "index.json", &bytes)
    }

    fn bundle_dir(&self) -> PathBuf {
        self.directory.join("bundles")
    }

    fn clean_orphans(&self, index: &Index) -> ApiResult<()> {
        let revisions: BTreeSet<_> = index
            .projects
            .values()
            .flat_map(|project| &project.revisions)
            .map(|d| format!("{}.tar", d.revision))
            .collect();
        let directory = self.bundle_dir();
        // The only possible unreferenced files are writes interrupted before
        // the atomic index update. No unrecognized names are touched.
        for (i, entry) in fs::read_dir(&directory).map_err(|_| storage())?.enumerate() {
            if i >= MAX_PUBLICATIONS + 2 {
                return Err(storage());
            }
            let entry = entry.map_err(|_| storage())?;
            let name = entry.file_name().into_string().map_err(|_| storage())?;
            if revisions.contains(&name) {
                continue;
            }
            let revision = name.strip_suffix(".tar").or_else(|| {
                name.strip_prefix('.')
                    .and_then(|name| name.strip_suffix(".tar.tmp"))
            });
            if revision.is_none_or(|revision| !valid_digest(revision)) {
                return Err(storage());
            }
            private_file(&entry.path(), self.owner_uid).map_err(|_| storage())?;
            fs::remove_file(entry.path()).map_err(|_| storage())?;
        }
        fs::File::open(directory)
            .and_then(|dir| dir.sync_all())
            .map_err(|_| storage())
    }

    fn read_archive(&self, descriptor: &Descriptor) -> ApiResult<Vec<u8>> {
        let path = self
            .bundle_dir()
            .join(format!("{}.tar", descriptor.revision));
        private_file(&path, self.owner_uid).map_err(|_| storage())?;
        let bytes = read_regular(&path, editor::MAX_EDIT_BYTES as u64).map_err(|_| storage())?;
        if bytes.len() as u64 != descriptor.byte_size
            || hex_sha256(&bytes) != descriptor.archive_sha256
        {
            return Err(storage());
        }
        Ok(bytes)
    }

    fn owner(&self, headers: &HeaderMap) -> bool {
        bearer(headers)
            .is_some_and(|token| digest_eq(&hex_sha256(token.as_bytes()), &self.owner_sha256))
    }

    fn require_owner(&self, headers: &HeaderMap) -> ApiResult<()> {
        if self.owner(headers) {
            Ok(())
        } else {
            Err(unauthorized())
        }
    }

    fn device_grant<'a>(
        &self,
        index: &'a Index,
        headers: &HeaderMap,
    ) -> ApiResult<(&'a str, &'a Grant)> {
        let token = bearer(headers).ok_or_else(unauthorized)?;
        let device = single_header(headers, "x-trollm-device")
            .filter(|device| hex_id(device))
            .ok_or_else(unauthorized)?;
        let hash = hex_sha256(token.as_bytes());
        index
            .grants
            .iter()
            .find(|(_, grant)| grant.device_id == device && digest_eq(&hash, &grant.token_sha256))
            .map(|(id, grant)| (id.as_str(), grant))
            .ok_or_else(unauthorized)
    }

    fn authorize_project(
        &self,
        index: &Index,
        headers: &HeaderMap,
        project_id: &str,
    ) -> ApiResult<()> {
        if self.owner(headers) {
            return Ok(());
        }
        let (_, grant) = self.device_grant(index, headers)?;
        if grant.project_id != project_id {
            return Err(forbidden());
        }
        Ok(())
    }

    fn projects(&self, headers: &HeaderMap) -> ApiResult<Value> {
        self.require_owner(headers)?;
        let _lock = self.lock.lock().map_err(|_| storage())?;
        let index = self.load()?;
        Ok(
            json!({"projects":index.projects.iter().map(|(id, p)| json!({"projectId":id,"head":p.revisions[0]})).collect::<Vec<_>>() }),
        )
    }

    fn project(&self, headers: &HeaderMap, id: &str) -> ApiResult<Value> {
        let _lock = self.lock.lock().map_err(|_| storage())?;
        let index = self.load()?;
        self.authorize_project(&index, headers, id)?;
        let project = index.projects.get(id).ok_or_else(unavailable)?;
        Ok(json!({"head":project.revisions[0],"revisions":project.revisions}))
    }

    fn revision(&self, headers: &HeaderMap, id: &str, revision: &str) -> ApiResult<Descriptor> {
        let _lock = self.lock.lock().map_err(|_| storage())?;
        let index = self.load()?;
        self.authorize_project(&index, headers, id)?;
        index
            .descriptor(id, revision)
            .cloned()
            .ok_or_else(unavailable)
    }

    fn download(&self, headers: &HeaderMap, id: &str, revision: &str) -> ApiResult<Vec<u8>> {
        let _lock = self.lock.lock().map_err(|_| storage())?;
        let index = self.load()?;
        self.authorize_project(&index, headers, id)?;
        self.read_archive(index.descriptor(id, revision).ok_or_else(unavailable)?)
    }

    fn publish(&self, headers: &HeaderMap, id: &str, bytes: &[u8]) -> ApiResult<Descriptor> {
        self.require_owner(headers)?;
        if single_header(headers, "content-type") != Some("application/octet-stream") {
            return Err(bad());
        }
        let key = single_header(headers, "idempotency-key")
            .filter(|key| hex_id(key))
            .ok_or_else(bad)?;
        let parent = parent_header(headers)?;
        let mut descriptor = describe(id, parent, bytes)?;
        if headers.contains_key("x-trollm-authored-base") {
            let base = single_header(headers, "x-trollm-authored-base")
                .filter(|v| valid_digest(v) && *v != descriptor.revision)
                .ok_or_else(bad)?;
            descriptor.authored_base = Some(base.into());
        }
        let _lock = self.lock.lock().map_err(|_| storage())?;
        let mut index = self.load()?;
        if let Some(receipt) = index.receipts.get(key) {
            let existing = index
                .descriptor(&receipt.project_id, &receipt.revision)
                .ok_or_else(storage)?;
            if *existing != descriptor {
                return Err(conflict());
            }
            self.read_archive(existing)?;
            return Ok(existing.clone());
        }
        if index.receipts.len() >= MAX_IDEMPOTENCY_KEYS {
            return Err(capacity());
        }
        // A repeated immutable descriptor may also be published with a new
        // idempotency key. Record the alias so that key can never be reused
        // to accept different bytes on a later request.
        if let Some(existing) = index.descriptor(id, &descriptor.revision) {
            if *existing != descriptor {
                return Err(conflict());
            }
            self.read_archive(existing)?;
        } else {
            let project = index.projects.get(id);
            if project.map(|p| p.revisions[0].revision.as_str()) != descriptor.parent.as_deref() {
                return Err(conflict());
            }
            let (count, stored_bytes) = index.inventory();
            if count >= MAX_PUBLICATIONS
                || stored_bytes + descriptor.byte_size > MAX_STORED_BYTES
                || project.is_some_and(|p| p.revisions.len() >= MAX_REVISIONS_PER_PROJECT)
                || (project.is_none() && index.projects.len() >= MAX_PROJECTS)
            {
                return Err(capacity());
            }
            self.clean_orphans(&index)?;
            self.write(
                &self.bundle_dir(),
                &format!("{}.tar", descriptor.revision),
                bytes,
            )?;
            let project = index
                .projects
                .entry(id.to_owned())
                .or_insert_with(|| Project {
                    revisions: Vec::new(),
                });
            project.revisions.insert(0, descriptor.clone());
        }
        index.receipts.insert(
            key.to_owned(),
            Receipt {
                project_id: id.to_owned(),
                revision: descriptor.revision.clone(),
            },
        );
        self.save(&index)?;
        Ok(descriptor)
    }

    fn pair(&self, headers: &HeaderMap, id: &str, now: u64) -> ApiResult<Value> {
        self.require_owner(headers)?;
        let _lock = self.lock.lock().map_err(|_| storage())?;
        let mut index = self.load()?;
        if !index.projects.contains_key(id) {
            return Err(unavailable());
        }
        index
            .pairings
            .retain(|_, pairing| pairing_current(pairing, now));
        if index.pairings.len() >= MAX_PAIRINGS {
            return Err(capacity());
        }
        let code = pairing_code()?;
        let hash = hex_sha256(code.as_bytes());
        if index.pairings.contains_key(&hash) {
            return Err(storage());
        }
        let expires_at = now.checked_add(PAIRING_SECONDS).ok_or_else(storage)?;
        index.pairings.insert(
            hash,
            Pairing {
                project_id: id.to_owned(),
                expires_at,
            },
        );
        self.save(&index)?;
        Ok(json!({
            "origin":self.origin, "certificateSha256":self.certificate_sha256,
            "instanceId":self.instance_id, "publicKeySha256":self.public_key_sha256, "code":code,
            "expiresAt":expires_at, "projectId":id
        }))
    }

    fn redeem(&self, code: &str, device: &str, now: u64) -> ApiResult<Value> {
        let _lock = self.lock.lock().map_err(|_| storage())?;
        let mut index = self.load()?;
        if now < index.failed_window || now - index.failed_window >= PAIRING_SECONDS {
            index.failed_window = now;
            index.failed_redemptions = 0;
        }
        if index.failed_redemptions >= MAX_FAILED_REDEMPTIONS {
            return Err(ApiError(
                StatusCode::TOO_MANY_REQUESTS,
                "Pairing temporarily unavailable",
            ));
        }
        let valid_code = code.len() == 16
            && code
                .bytes()
                .all(|c| c.is_ascii_uppercase() || (b'2'..=b'7').contains(&c));
        index
            .pairings
            .retain(|_, pairing| pairing_current(pairing, now));
        let hash = hex_sha256(code.as_bytes());
        if !valid_code || !hex_id(device) || !index.pairings.contains_key(&hash) {
            index.failed_redemptions += 1;
            self.save(&index)?;
            return Err(unauthorized());
        }
        let pairing = index.pairings.remove(&hash).ok_or_else(storage)?;
        // A new approval for the same device and project rotates that grant.
        index
            .grants
            .retain(|_, grant| grant.project_id != pairing.project_id || grant.device_id != device);
        if index.grants.len() >= MAX_GRANTS {
            return Err(capacity());
        }
        let grant_id = random_hex::<16>()?;
        let token = random_hex::<32>()?;
        let token_sha256 = hex_sha256(token.as_bytes());
        if index.grants.contains_key(&grant_id)
            || index
                .grants
                .values()
                .any(|g| g.token_sha256 == token_sha256)
        {
            return Err(storage());
        }
        let project = pairing.project_id;
        index.grants.insert(
            grant_id.clone(),
            Grant {
                project_id: project.clone(),
                device_id: device.to_owned(),
                token_sha256,
            },
        );
        self.save(&index)?;
        Ok(json!({"projectId":project,"grantId":grant_id,"token":token}))
    }

    fn grants(&self, headers: &HeaderMap) -> ApiResult<Value> {
        self.require_owner(headers)?;
        let _lock = self.lock.lock().map_err(|_| storage())?;
        let index = self.load()?;
        Ok(
            json!({"grants":index.grants.iter().map(|(id,g)| json!({"projectId":g.project_id,"grantId":id,"deviceId":g.device_id})).collect::<Vec<_>>() }),
        )
    }

    fn revoke(&self, headers: &HeaderMap, grant_id: &str) -> ApiResult<()> {
        let _lock = self.lock.lock().map_err(|_| storage())?;
        let mut index = self.load()?;
        if !self.owner(headers) && self.device_grant(&index, headers)?.0 != grant_id {
            return Err(forbidden());
        }
        if !hex_id(grant_id) {
            return Err(bad());
        }
        if index.grants.remove(grant_id).is_some() {
            self.save(&index)?;
        }
        Ok(())
    }
}

fn pairing_current(pairing: &Pairing, now: u64) -> bool {
    pairing.expires_at > now && pairing.expires_at - now <= PAIRING_SECONDS
}

fn parent_header(headers: &HeaderMap) -> ApiResult<Option<String>> {
    let first = single_header(headers, "if-none-match");
    let parent = single_header(headers, "if-match");
    if !headers.contains_key("if-match") && first == Some("*") {
        return Ok(None);
    }
    if !headers.contains_key("if-none-match") {
        if let Some(parent) = parent
            .and_then(|value| value.strip_prefix('"'))
            .and_then(|value| value.strip_suffix('"'))
            .filter(|value| valid_digest(value))
        {
            return Ok(Some(parent.to_owned()));
        }
    }
    Err(bad())
}

fn describe(id: &str, parent: Option<String>, bytes: &[u8]) -> ApiResult<Descriptor> {
    let document = editor::open(bytes).map_err(|_| bad())?;
    if !document.personal || document.id != id {
        return Err(bad());
    }
    let entries = tar::extract(bytes).map_err(|_| bad())?;
    let (manifest, files) = archive::verify(&entries).map_err(|_| bad())?;
    let root = files[&manifest.entry_flow];
    let plan =
        trollm_core::ExecutionPlan::from_yaml_str(std::str::from_utf8(root).map_err(|_| bad())?)
            .map_err(|_| bad())?;
    if plan.setup.is_none() {
        return Err(bad());
    }
    Ok(Descriptor {
        project_id: document.id,
        version: document.version,
        title: document.settings.title,
        revision: document.revision,
        archive_sha256: hex_sha256(bytes),
        flow_sha256: hex_sha256(root),
        byte_size: bytes.len() as u64,
        parent,
        reader: READER.into(),
        authored_base: None,
    })
}

/// Every personal endpoint lives behind this exact origin check, including
/// status and redemption. No forwarded Host is trusted from the request.
async fn boundary(State(state): State<PersonalState>, request: Request, next: Next) -> Response {
    let Some(service) = state else {
        return unavailable().into_response();
    };
    let headers = request.headers();
    if single_header(headers, "host") != Some(service.authority.as_str())
        || (headers.contains_key("origin")
            && single_header(headers, "origin") != Some(service.origin.as_str()))
        || request.uri().query().is_some()
    {
        return forbidden().into_response();
    }
    let Ok(_permit) = service.admission.try_acquire() else {
        return ApiError(StatusCode::TOO_MANY_REQUESTS, "Personal service busy").into_response();
    };
    next.run(request).await
}

async fn job<T: Send + 'static>(
    state: PersonalState,
    work: impl FnOnce(&PersonalService) -> ApiResult<T> + Send + 'static,
) -> ApiResult<T> {
    let service = state.ok_or_else(unavailable)?;
    let permit = service
        .jobs
        .clone()
        .try_acquire_owned()
        .map_err(|_| ApiError(StatusCode::TOO_MANY_REQUESTS, "Personal service busy"))?;
    tokio::task::spawn_blocking(move || {
        let _permit = permit;
        work(&service)
    })
    .await
    .map_err(|_| storage())?
}

async fn status(State(state): State<PersonalState>) -> ApiResult<Json<Value>> {
    let service = state.ok_or_else(unavailable)?;
    Ok(Json(
        json!({"version":1,"origin":service.origin,"certificateSha256":service.certificate_sha256,
               "instanceId":service.instance_id, "publicKeySha256":service.public_key_sha256}),
    ))
}

async fn projects(
    State(state): State<PersonalState>,
    headers: HeaderMap,
) -> ApiResult<Json<Value>> {
    job(state, move |service| service.projects(&headers))
        .await
        .map(Json)
}

async fn project(
    State(state): State<PersonalState>,
    ApiPath(id): ApiPath<String>,
    headers: HeaderMap,
) -> ApiResult<Json<Value>> {
    job(state, move |service| service.project(&headers, &id))
        .await
        .map(Json)
}

async fn publish(
    State(state): State<PersonalState>,
    ApiPath(id): ApiPath<String>,
    headers: HeaderMap,
    bytes: Bytes,
) -> ApiResult<Json<Descriptor>> {
    job(state, move |service| service.publish(&headers, &id, &bytes))
        .await
        .map(Json)
}

async fn revision(
    State(state): State<PersonalState>,
    ApiPath((id, revision)): ApiPath<(String, String)>,
    headers: HeaderMap,
) -> ApiResult<Json<Descriptor>> {
    job(state, move |service| {
        service.revision(&headers, &id, &revision)
    })
    .await
    .map(Json)
}

async fn download(
    State(state): State<PersonalState>,
    ApiPath((id, revision)): ApiPath<(String, String)>,
    headers: HeaderMap,
) -> ApiResult<Response> {
    let bytes = job(state, move |service| {
        service.download(&headers, &id, &revision)
    })
    .await?;
    Ok(([(header::CONTENT_TYPE, "application/octet-stream")], bytes).into_response())
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct PairRequest {
    project_id: String,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct RedeemRequest {
    code: String,
    device_id: String,
}

async fn pair(
    State(state): State<PersonalState>,
    headers: HeaderMap,
    Json(body): Json<PairRequest>,
) -> ApiResult<Json<Value>> {
    job(state, move |service| {
        service.pair(&headers, &body.project_id, now_seconds()?)
    })
    .await
    .map(Json)
}

async fn redeem(
    State(state): State<PersonalState>,
    Json(body): Json<RedeemRequest>,
) -> ApiResult<Json<Value>> {
    job(state, move |service| {
        service.redeem(&body.code, &body.device_id, now_seconds()?)
    })
    .await
    .map(Json)
}

async fn grants(State(state): State<PersonalState>, headers: HeaderMap) -> ApiResult<Json<Value>> {
    job(state, move |service| service.grants(&headers))
        .await
        .map(Json)
}

async fn revoke(
    State(state): State<PersonalState>,
    ApiPath(id): ApiPath<String>,
    headers: HeaderMap,
) -> ApiResult<StatusCode> {
    job(state, move |service| service.revoke(&headers, &id)).await?;
    Ok(StatusCode::NO_CONTENT)
}

pub(crate) fn router<S: Clone + Send + Sync + 'static>(state: PersonalState) -> Router<S> {
    Router::new()
        .route("/status", get(status))
        .route("/projects", get(projects))
        .route("/projects/{id}", get(project).post(publish))
        .route("/projects/{id}/revisions/{revision}", get(revision))
        .route("/projects/{id}/revisions/{revision}/bundle", get(download))
        .route("/pairings", post(pair).layer(DefaultBodyLimit::max(4096)))
        .route(
            "/pairings/redeem",
            post(redeem).layer(DefaultBodyLimit::max(4096)),
        )
        .route("/grants", get(grants))
        .route("/grants/{id}", delete(revoke))
        .fallback(|| async { unavailable() })
        .layer(DefaultBodyLimit::max(editor::MAX_EDIT_BYTES))
        .layer(tower_http::limit::RequestBodyLimitLayer::new(
            editor::MAX_EDIT_BYTES,
        ))
        .layer(axum::middleware::from_fn_with_state(
            state.clone(),
            boundary,
        ))
        .layer(tower_http::set_header::SetResponseHeaderLayer::overriding(
            header::CACHE_CONTROL,
            HeaderValue::from_static("no-store"),
        ))
        .with_state(state)
}

#[cfg(test)]
mod tests {
    use super::*;

    const STARTER: &[u8] =
        include_bytes!("../../../../apps/android/app/src/main/assets/flows/text-summary.tar");
    const PROJECT: &str = "personal-0123456789abcdef0123456789abcdef";

    #[test]
    fn pairing_expiry_failure_window_and_unconsumed_code_survive_reopen() {
        let dir = tempfile::tempdir().unwrap();
        let config = Config {
            packages: dir.path().join("packages"),
            temp: dir.path().join("staging"),
            static_dir: dir.path().join("web"),
        };
        let data = dir.path().join("private");
        fs::DirBuilder::new().mode(0o700).create(&data).unwrap();
        let owner_file = dir.path().join("owner");
        let token = random_hex::<32>().unwrap();
        fs::write(&owner_file, &token).unwrap();
        fs::set_permissions(&owner_file, fs::Permissions::from_mode(0o600)).unwrap();
        let open = || {
            PersonalService::open(
                &config,
                &data,
                "https://owner.example".into(),
                &owner_file,
                None,
                Some("1".repeat(64)),
            )
            .unwrap()
        };
        let mut headers = HeaderMap::new();
        headers.insert(
            "authorization",
            HeaderValue::from_str(&format!("Bearer {token}")).unwrap(),
        );
        headers.insert(
            "content-type",
            HeaderValue::from_static("application/octet-stream"),
        );
        headers.insert("if-none-match", HeaderValue::from_static("*"));
        headers.insert(
            "idempotency-key",
            HeaderValue::from_static("00000000000000000000000000000000"),
        );
        let service = open();
        let doc = editor::open(STARTER).unwrap();
        let bytes = doc.export(PROJECT, &doc.settings).unwrap();
        service.publish(&headers, PROJECT, &bytes).unwrap();
        let paired = service.pair(&headers, PROJECT, 1000).unwrap();
        assert_eq!(paired["expiresAt"], 1300);
        let code = paired["code"].as_str().unwrap();
        let device = "a".repeat(32);
        assert_eq!(
            service.redeem(code, "invalid", 1001).unwrap_err().0,
            StatusCode::UNAUTHORIZED
        );
        drop(service);
        let service = open();
        // A malformed device did not consume the code, even across restart.
        assert!(service.redeem(code, &device, 1002).is_ok());
        let expiring = service.pair(&headers, PROJECT, 1003).unwrap();
        assert_eq!(
            service
                .redeem(expiring["code"].as_str().unwrap(), &device, 1303)
                .unwrap_err()
                .0,
            StatusCode::UNAUTHORIZED
        );
        let new = service.pair(&headers, PROJECT, 1304).unwrap();
        let code = new["code"].as_str().unwrap();
        for _ in 1..MAX_FAILED_REDEMPTIONS {
            assert_eq!(
                service.redeem("invalid", &device, 1304).unwrap_err().0,
                StatusCode::UNAUTHORIZED
            );
        }
        drop(service);
        let service = open();
        assert_eq!(
            service.redeem(code, &device, 1305).unwrap_err().0,
            StatusCode::TOO_MANY_REQUESTS
        );
        // The next window both releases the failure fence and leaves an
        // explicit expired challenge unable to issue a grant.
        assert_eq!(
            service.redeem(code, &device, 1604).unwrap_err().0,
            StatusCode::UNAUTHORIZED
        );
        let valid = service.pair(&headers, PROJECT, 1605).unwrap();
        assert!(service
            .redeem(valid["code"].as_str().unwrap(), &device, 1606)
            .is_ok());
    }
}
