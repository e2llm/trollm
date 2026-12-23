//! Presentation choices and recoverable publication for personal editor copies.
//! The ordinary root pin, complete manifest identity and transferred archive
//! digest are separate contracts. Only the first revision becomes active on
//! install. History resolves explicit pins independently of this index.
use crate::{bundle, FlowInfo, InstallResult, TrollmError, TrollmRuntime};
use anyhow::{ensure, Context, Result};
use serde::{de, Deserialize, Deserializer, Serialize};
use std::{
    collections::{BTreeMap, BTreeSet},
    fs,
    io::ErrorKind,
    path::{Component, Path, PathBuf},
    time::{Duration, Instant},
};
use trollm_core::plan::hex_sha256;
use trollm_flow::{archive, editor};
use trollm_mcp::local::shared_files::{read_regular, valid_digest};

const DIRECTORY: &str = "personal-revisions";
const INSTALLS: &str = "personal-installs";
const REVIEW: &str = "personal-review";
const CANDIDATE: &str = "candidate.tar";
const MAX_CHOICES_BYTES: u64 = 256 * 1024;
const MAX_REVISIONS: usize = 1024;
const MAX_INTENT_BYTES: u64 = 4096;
const REVIEW_LIFETIME: Duration = Duration::from_secs(10 * 60);

#[derive(Debug, Clone, Serialize, uniffi::Record)]
#[serde(rename_all = "camelCase")]
pub struct PersonalRevision {
    pub flow_id: String,
    pub flow_sha256: String,
    pub installation_sha256: String,
    pub version: u32,
    pub active: bool,
}

#[derive(Debug, Clone, uniffi::Record)]
pub struct PersonalLibraryIssue {
    pub flow_id: String,
    pub message: String,
    pub recoverable_revisions: Vec<PersonalRevision>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize, uniffi::Record)]
#[serde(deny_unknown_fields)]
pub struct PersonalBundlePins {
    pub archive_sha256: String,
    pub installation_sha256: String,
    pub flow_sha256: String,
}

#[derive(Debug, Clone, uniffi::Record)]
pub struct PersonalBundleReview {
    pub approval_handle: String,
    pub pins: PersonalBundlePins,
    pub flow_id: String,
    pub flow_version: u32,
    pub candidate_json: String,
    pub prior_json: Option<String>,
    pub model_size_bytes: u64,
    pub model_label: String,
    pub already_installed: bool,
    pub becomes_active: bool,
}

/// One short-lived review per runtime. Process death invalidates approval,
/// even if the disposable archive survived in the app-private staging area.
pub(crate) struct Approval {
    handle: String,
    pins: PersonalBundlePins,
    context: Option<String>,
    prior_choices: Option<String>,
    expires: Instant,
}

#[derive(Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Choices {
    active: String,
    // Root digest -> manifest digest. Version numbers are display data.
    #[serde(deserialize_with = "unique_pins")]
    pins: BTreeMap<String, String>,
}

fn unique_pins<'de, D: Deserializer<'de>>(
    deserializer: D,
) -> std::result::Result<BTreeMap<String, String>, D::Error> {
    struct Visitor;

    impl<'de> de::Visitor<'de> for Visitor {
        type Value = BTreeMap<String, String>;

        fn expecting(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
            write!(f, "a map of unique root and installation digests")
        }

        fn visit_map<A: de::MapAccess<'de>>(
            self,
            mut access: A,
        ) -> std::result::Result<Self::Value, A::Error> {
            let mut pins = BTreeMap::new();
            while let Some((root, installation)) = access.next_entry::<String, String>()? {
                if pins.insert(root, installation).is_some() {
                    return Err(de::Error::custom("duplicate root digest"));
                }
                if pins.len() > MAX_REVISIONS {
                    return Err(de::Error::custom("personal revision count exceeds limit"));
                }
            }
            Ok(pins)
        }
    }
    deserializer.deserialize_map(Visitor)
}

impl Choices {
    fn validate(&self) -> Result<()> {
        ensure!(
            self.pins.len() <= MAX_REVISIONS,
            "personal revision count exceeds limit"
        );
        ensure!(
            self.pins.contains_key(&self.active),
            "invalid active revision"
        );
        let mut installations = BTreeSet::new();
        for (root, installation) in &self.pins {
            ensure!(
                valid_digest(root)
                    && valid_digest(installation)
                    && installations.insert(installation),
                "invalid or duplicate personal revision identity"
            );
        }
        Ok(())
    }

    fn bytes(&self) -> Result<Vec<u8>> {
        self.validate()?;
        let bytes = serde_json::to_vec(self)?;
        ensure!(
            bytes.len() as u64 <= MAX_CHOICES_BYTES,
            "personal revision index exceeds byte limit"
        );
        Ok(bytes)
    }
}

#[derive(Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Intent {
    flow_id: String,
    pins: PersonalBundlePins,
    prior_choices: Option<String>,
    prior_active: Option<String>,
    desired_choices: String,
}

struct Candidate {
    document: editor::Document,
    pins: PersonalBundlePins,
}

impl Candidate {
    fn open(bytes: &[u8]) -> Result<Self> {
        let document = editor::open(bytes)?;
        ensure!(
            document.personal,
            "expected a verified personal editor copy"
        );
        let entries = crate::tar::extract(bytes)?;
        let (manifest, files) = archive::verify(&entries)?;
        let plan = trollm_core::ExecutionPlan::from_yaml_str(std::str::from_utf8(
            files[&manifest.entry_flow],
        )?)?;
        ensure!(
            plan.setup.is_some(),
            "personal copies need an installed model pin"
        );
        let pins = PersonalBundlePins {
            archive_sha256: hex_sha256(bytes),
            installation_sha256: hex_sha256(files[archive::MANIFEST_NAME]),
            flow_sha256: hex_sha256(files[&manifest.entry_flow]),
        };
        ensure!(
            document.revision == pins.installation_sha256,
            "editor and installation identities differ"
        );
        Ok(Self { document, pins })
    }
}

/// Keep arbitrary source-authored manual bundles on the ordinary path.
/// A personal-ID root claiming an editor dependency marker must pass the
/// editor reader, even when a caller bypasses the native review API.
fn is_personal_archive(bytes: &[u8]) -> Result<bool> {
    let entries = crate::tar::extract(bytes)?;
    let (manifest, files) = archive::verify(&entries)?;
    let plan_name = Path::new(&manifest.entry_flow)
        .file_name()
        .and_then(|name| name.to_str())
        .and_then(|name| name.strip_suffix(".flow.yaml"));
    Ok(plan_name.is_some_and(editor::personal_id)
        && editor::has_personal_marker(files[&manifest.entry_flow]))
}

/// Approval handles live in memory only. No earlier candidate can be confirmed
/// across process startup. Confirmed installation intents have their own store.
pub(crate) fn discard_abandoned_review(base: &Path) -> Result<()> {
    let dir = base.join(REVIEW);
    match fs::symlink_metadata(&dir) {
        Ok(meta) => ensure!(meta.is_dir(), "invalid review directory"),
        Err(error) if error.kind() == ErrorKind::NotFound => return Ok(()),
        Err(error) => return Err(error.into()),
    }
    for name in [CANDIDATE, ".candidate.tar.tmp"] {
        match fs::remove_file(dir.join(name)) {
            Ok(()) => {}
            Err(error) if error.kind() == ErrorKind::NotFound => {}
            Err(error) => return Err(error.into()),
        }
    }
    bundle::sync_directory(&dir)?;
    Ok(())
}

fn read_optional(path: &Path, bound: u64) -> Result<Option<Vec<u8>>> {
    match fs::symlink_metadata(path) {
        Ok(_) => Ok(Some(read_regular(path, bound)?)),
        Err(error) if error.kind() == ErrorKind::NotFound => Ok(None),
        Err(error) => Err(error.into()),
    }
}

/// The install lock owns these names. A killed writer may have left the
/// uncommitted atomic temporary file; retain its committed predecessor.
fn write_private(base: &Path, directory: &str, name: &str, bytes: &[u8]) -> Result<()> {
    let dir = base.join(directory);
    fs::create_dir_all(&dir)?;
    bundle::sync_directory(base)?;
    let temp = dir.join(format!(".{name}.tmp"));
    match fs::remove_file(temp) {
        Ok(()) => {}
        Err(error) if error.kind() == ErrorKind::NotFound => {}
        Err(error) => return Err(error.into()),
    }
    trollm_core::artifacts::write_private_atomic(&dir, name, bytes)?;
    Ok(())
}

fn choices_digest(choices: Option<&Choices>) -> Result<Option<String>> {
    choices
        .map(|choices| Ok(hex_sha256(&choices.bytes()?)))
        .transpose()
}

/// Rebuild a bounded editor-compatible archive from the exact installed
/// manifest and members, preserving the manifest bytes even for archives
/// originally delivered with different tar metadata.
fn read_pinned(base: &Path, flow: &str, installation: &str) -> Result<Vec<u8>> {
    ensure!(
        valid_digest(flow) && valid_digest(installation),
        "invalid installation pin"
    );
    let dir = base.join("bundles").join(flow).canonicalize()?;
    ensure!(
        dir == base.join("bundles").canonicalize()?.join(flow),
        "installed bundle directory changed"
    );
    let manifest_bytes = read_regular(
        &dir.join(archive::MANIFEST_NAME),
        editor::MAX_EDIT_BYTES as u64,
    )?;
    ensure!(
        hex_sha256(&manifest_bytes) == installation,
        "installed manifest differs from requested identity"
    );
    let manifest: archive::BundleManifest = serde_json::from_slice(&manifest_bytes)?;
    ensure!(
        manifest.files.len() <= 4,
        "package is outside the editor subset"
    );
    let mut size = manifest_bytes.len();
    let mut files = BTreeMap::from([(archive::MANIFEST_NAME.to_owned(), manifest_bytes)]);
    for file in &manifest.files {
        let relative = Path::new(&file.path);
        ensure!(
            !file.path.is_empty()
                && relative
                    .components()
                    .all(|part| matches!(part, Component::Normal(_))),
            "invalid installed member path"
        );
        let path = dir.join(relative);
        ensure!(
            path.canonicalize()?.starts_with(&dir),
            "installed member escapes bundle"
        );
        let data = read_regular(&path, (editor::MAX_EDIT_BYTES - size) as u64)?;
        size += data.len();
        ensure!(
            hex_sha256(&data).eq_ignore_ascii_case(&file.sha256)
                && files.insert(file.path.clone(), data).is_none(),
            "installed member differs from manifest"
        );
    }
    ensure!(
        files
            .get(&manifest.entry_flow)
            .is_some_and(|root| hex_sha256(root) == flow),
        "installed root differs from requested identity"
    );
    let bytes = archive::repack(&files)?;
    let document = editor::open(&bytes)?;
    ensure!(
        document.revision == installation,
        "editor identity differs from installed manifest"
    );
    bundle::validate_materialized_bundle(&dir, &manifest)?;
    Ok(bytes)
}

impl TrollmRuntime {
    fn read_choices(&self, id: &str) -> Result<Option<Choices>> {
        ensure!(editor::personal_id(id), "invalid personal flow id");
        read_optional(&self.base.join(DIRECTORY).join(id), MAX_CHOICES_BYTES)
            .context("reading bounded personal revision index")?
            .map(|bytes| {
                let choices: Choices = serde_json::from_slice(&bytes)?;
                choices.validate()?;
                Ok(choices)
            })
            .transpose()
    }

    /// Model-cache cleanup already holds the install lock. Verify the
    /// retained personal revision indexes without attempting reconciliation.
    pub(crate) fn verify_saved_personal_references(&self) -> Result<()> {
        let directory = self.base.join(DIRECTORY);
        match fs::symlink_metadata(&directory) {
            Ok(metadata) => ensure!(metadata.is_dir(), "invalid personal revision store"),
            Err(error) if error.kind() == ErrorKind::NotFound => return Ok(()),
            Err(error) => return Err(error.into()),
        }
        for (index, entry) in fs::read_dir(directory)?.enumerate() {
            ensure!(
                index < MAX_REVISIONS,
                "personal revision store exceeds bound"
            );
            let entry = entry?;
            let id = entry
                .file_name()
                .into_string()
                .map_err(|_| anyhow::anyhow!("invalid personal revision reference"))?;
            ensure!(
                entry.file_type()?.is_file() && editor::personal_id(&id),
                "unresolved personal revision reference"
            );
            let choices = self
                .read_choices(&id)?
                .context("missing personal revision index")?;
            self.verify_choice_members(&id, &choices)?;
        }
        Ok(())
    }

    fn save_choices(&self, id: &str, choices: &Choices) -> Result<()> {
        write_private(&self.base, DIRECTORY, id, &choices.bytes()?)
    }

    fn intent_path(&self, id: &str) -> PathBuf {
        self.base.join(INSTALLS).join(format!("{id}.json"))
    }

    fn intent_archive(&self, id: &str) -> PathBuf {
        self.base.join(INSTALLS).join(format!("{id}.tar"))
    }

    fn read_intent(&self, id: &str) -> Result<Option<Intent>> {
        ensure!(editor::personal_id(id), "invalid personal flow id");
        read_optional(&self.intent_path(id), MAX_INTENT_BYTES)?
            .map(|bytes| {
                let intent: Intent = serde_json::from_slice(&bytes)?;
                ensure!(
                    intent.flow_id == id
                        && valid_digest(&intent.pins.archive_sha256)
                        && valid_digest(&intent.pins.installation_sha256)
                        && valid_digest(&intent.pins.flow_sha256)
                        && intent.prior_choices.as_deref().is_none_or(valid_digest)
                        && intent.prior_active.as_deref().is_none_or(valid_digest)
                        && intent.prior_choices.is_some() == intent.prior_active.is_some()
                        && valid_digest(&intent.desired_choices),
                    "invalid personal install intent"
                );
                Ok(intent)
            })
            .transpose()
    }

    fn verify_choice_members(&self, id: &str, choices: &Choices) -> Result<()> {
        for (root, installation) in &choices.pins {
            let pin = read_regular(
                &self.base.join("flows").join(format!("{root}.flow.yaml")),
                editor::MAX_EDIT_BYTES as u64,
            )?;
            ensure!(
                hex_sha256(&pin) == *root
                    && editor::has_personal_marker(&pin)
                    && trollm_core::ExecutionPlan::from_yaml_str(std::str::from_utf8(&pin)?)?.id
                        == id,
                "personal revision root pin is missing or invalid"
            );
            let manifest = read_regular(
                &self
                    .base
                    .join("bundles")
                    .join(root)
                    .join(archive::MANIFEST_NAME),
                editor::MAX_EDIT_BYTES as u64,
            )?;
            ensure!(
                hex_sha256(&manifest) == *installation,
                "personal revision manifest pin differs from the index"
            );
        }
        Ok(())
    }

    fn prepare_choices(&self, candidate: &Candidate) -> Result<(Option<Choices>, Choices)> {
        let id = &candidate.document.id;
        ensure!(
            self.read_intent(id)?.is_none(),
            "a previous personal installation needs recovery"
        );
        let prior = self.read_choices(id)?;
        if let Some(choices) = &prior {
            self.verify_choice_members(id, choices)?;
        } else {
            ensure!(
                !self
                    .list_flows_raw()?
                    .iter()
                    .any(|(f, marked)| f.id == *id && *marked),
                "personal revision index is missing; recover or export existing copies first"
            );
        }
        let desired = add_revision(prior.as_ref(), &candidate.pins)?;
        Ok((prior, desired))
    }

    /// Durably record the exact approved bytes, then the intent. A crash
    /// before the intent leaves only a disposable archive, with no pins.
    fn begin_install(
        &self,
        bytes: &[u8],
        candidate: &Candidate,
        prior: Option<&Choices>,
        desired: &Choices,
    ) -> Result<Intent> {
        let id = &candidate.document.id;
        let intent = Intent {
            flow_id: id.clone(),
            pins: candidate.pins.clone(),
            prior_choices: choices_digest(prior)?,
            prior_active: prior.map(|choices| choices.active.clone()),
            desired_choices: hex_sha256(&desired.bytes()?),
        };
        let encoded = serde_json::to_vec(&intent)?;
        ensure!(
            encoded.len() as u64 <= MAX_INTENT_BYTES,
            "install intent exceeds limit"
        );
        write_private(&self.base, INSTALLS, &format!("{id}.tar"), bytes)?;
        write_private(&self.base, INSTALLS, &format!("{id}.json"), &encoded)?;
        Ok(intent)
    }

    /// Reopen confirmed bytes and reconcile any interrupted publication.
    /// A valid prior or desired index is required. Unknown state is retained
    /// for owner recovery, without inventing or changing an active choice.
    fn finish_install(&self, intent: &Intent) -> Result<bundle::InstallOutcome> {
        let id = &intent.flow_id;
        let bytes = read_regular(&self.intent_archive(id), editor::MAX_EDIT_BYTES as u64)?;
        let candidate = Candidate::open(&bytes)?;
        ensure!(
            candidate.document.id == *id && candidate.pins == intent.pins,
            "personal install archive differs from the durable intent"
        );
        let current = self.read_choices(id)?;
        let digest = choices_digest(current.as_ref())?;
        let desired = if digest == intent.prior_choices {
            ensure!(
                current.as_ref().map(|choices| &choices.active) == intent.prior_active.as_ref(),
                "personal prior selection differs from the durable intent"
            );
            if let Some(choices) = &current {
                self.verify_choice_members(id, choices)?;
            }
            add_revision(current.as_ref(), &intent.pins)?
        } else if digest.as_ref() == Some(&intent.desired_choices) {
            current.context("missing committed revision index")?
        } else {
            anyhow::bail!("personal revision index changed during interrupted installation");
        };
        ensure!(
            hex_sha256(&desired.bytes()?) == intent.desired_choices,
            "personal desired revision index differs from durable intent"
        );
        let outcome = bundle::install_bundle(&self.base, &bytes)?;
        ensure!(
            outcome.flow_sha256 == intent.pins.flow_sha256
                && outcome.installation_sha256 == intent.pins.installation_sha256
                && outcome.archive_sha256 == intent.pins.archive_sha256,
            "installed identities differ from durable intent"
        );
        self.save_choices(id, &desired)?;
        // Removing and syncing the intent is the completion marker. Remove
        // the staged archive only after that marker is durable.
        fs::remove_file(self.intent_path(id))?;
        bundle::sync_directory(&self.base.join(INSTALLS))?;
        // A leftover archive is harmless and overwritten on a later install.
        let _ = fs::remove_file(self.intent_archive(id));
        Ok(outcome)
    }

    fn reconcile_project(&self, id: &str) -> Result<()> {
        if let Some(intent) = self.read_intent(id)? {
            self.finish_install(&intent)?;
        }
        Ok(())
    }

    pub(crate) fn install_manual_bundle(&self, bytes: &[u8]) -> Result<bundle::InstallOutcome> {
        if !is_personal_archive(bytes)? {
            return bundle::install_bundle(&self.base, bytes);
        }
        let candidate = Candidate::open(bytes)?;
        self.reconcile_project(&candidate.document.id)?;
        let (prior, desired) = self.prepare_choices(&candidate)?;
        bundle::preflight_personal_bundle(&self.base, bytes)?;
        let intent = self.begin_install(bytes, &candidate, prior.as_ref(), &desired)?;
        self.finish_install(&intent)
    }

    fn library_snapshot(&self) -> Result<LibrarySnapshot> {
        let mut errors = BTreeMap::new();
        let mut ids: BTreeSet<_> = self
            .list_flows_raw()?
            .into_iter()
            .filter(|(flow, _)| editor::personal_id(&flow.id))
            .map(|(flow, _)| flow.id)
            .collect();
        // Both indexed and pending projects matter even if discovery pins
        // have not yet been published. Isolate each unreadable group.
        for (directory, suffix) in [(DIRECTORY, ""), (INSTALLS, ".json")] {
            if let Ok(entries) = fs::read_dir(self.base.join(directory)) {
                for entry in entries.flatten() {
                    if let Some(id) = entry
                        .file_name()
                        .to_str()
                        .and_then(|name| name.strip_suffix(suffix))
                    {
                        if editor::personal_id(id) {
                            ids.insert(id.to_owned());
                        }
                    }
                }
            }
        }
        for id in &ids {
            if let Err(error) = self.reconcile_project(id) {
                errors.insert(id.clone(), format!("{error:#}"));
            }
        }

        let mut result = LibrarySnapshot::default();
        let mut groups: BTreeMap<String, Vec<(FlowInfo, bool)>> = BTreeMap::new();
        for (flow, marked) in self.list_flows_raw()? {
            if editor::personal_id(&flow.id) {
                groups
                    .entry(flow.id.clone())
                    .or_default()
                    .push((flow, marked));
            } else {
                result.flows.push(flow);
            }
        }
        ids.extend(groups.keys().cloned());
        for id in ids {
            let flows = groups.remove(&id).unwrap_or_default();
            let choices = match self.read_choices(&id).and_then(|choices| {
                if let Some(choices) = &choices {
                    self.verify_choice_members(&id, choices)?;
                    if errors.contains_key(&id) {
                        // A failed replay may leave a perfectly valid prior
                        // index. Never trust an unrelated but parseable one.
                        if let Some(intent) = self.read_intent(&id)? {
                            let digest = choices_digest(Some(choices))?;
                            ensure!(
                                digest == intent.prior_choices
                                    || digest.as_ref() == Some(&intent.desired_choices),
                                "revision index matches neither the prior nor committed installation"
                            );
                        }
                    }
                }
                Ok(choices)
            }) {
                Ok(choices) => choices,
                Err(error) => {
                    errors.insert(id.clone(), format!("{error:#}"));
                    None
                }
            };
            let mut hidden = Vec::new();
            for (flow, marked) in flows {
                if let Some((choices, installation)) = choices
                    .as_ref()
                    .and_then(|choices| choices.pins.get(&flow.sha256).map(|pin| (choices, pin)))
                {
                    result.revisions.push(PersonalRevision {
                        flow_id: id.clone(),
                        flow_sha256: flow.sha256.clone(),
                        installation_sha256: installation.clone(),
                        version: flow.version,
                        active: choices.active == flow.sha256,
                    });
                    result.flows.push(flow);
                } else if marked {
                    hidden.push(flow);
                } else {
                    result.flows.push(flow);
                }
            }
            if !hidden.is_empty() {
                errors.entry(id.clone()).or_insert_with(|| {
                    "Personal copies are missing from the revision index. Export or recover the unregistered revisions.".into()
                });
            }
            if let Some(message) = errors.remove(&id) {
                let recoverable_revisions = hidden
                    .iter()
                    .filter_map(|flow| {
                        let path = self
                            .base
                            .join("bundles")
                            .join(&flow.sha256)
                            .join(archive::MANIFEST_NAME);
                        let installation =
                            hex_sha256(&read_regular(&path, editor::MAX_EDIT_BYTES as u64).ok()?);
                        let bytes = read_pinned(&self.base, &flow.sha256, &installation).ok()?;
                        let document = editor::open(&bytes).ok()?;
                        (document.personal && document.id == id).then(|| PersonalRevision {
                            flow_id: id.clone(),
                            flow_sha256: flow.sha256.clone(),
                            installation_sha256: installation,
                            version: flow.version,
                            active: false,
                        })
                    })
                    .collect();
                result.issues.push(PersonalLibraryIssue {
                    flow_id: id,
                    message,
                    recoverable_revisions,
                });
            }
        }
        result
            .flows
            .sort_by(|a, b| a.id.cmp(&b.id).then(a.sha256.cmp(&b.sha256)));
        Ok(result)
    }

    pub(crate) fn library_flows(&self) -> Result<Vec<FlowInfo>, TrollmError> {
        let _guard = self
            .install_lock
            .lock()
            .map_err(|_| TrollmError::Io("library unavailable".into()))?;
        Ok(self.library_snapshot().map_err(TrollmError::bundle)?.flows)
    }
}

fn add_revision(prior: Option<&Choices>, pins: &PersonalBundlePins) -> Result<Choices> {
    let mut desired = prior
        .map(|choices| Choices {
            active: choices.active.clone(),
            pins: choices.pins.clone(),
        })
        .unwrap_or_default();
    if desired.pins.is_empty() {
        desired.active.clone_from(&pins.flow_sha256);
    }
    if let Some(installation) = desired.pins.get(&pins.flow_sha256) {
        ensure!(
            installation == &pins.installation_sha256,
            "personal root already has a different manifest pin"
        );
    } else {
        ensure!(
            desired.pins.len() < MAX_REVISIONS,
            "personal revision limit reached; existing copies have been retained"
        );
        desired
            .pins
            .insert(pins.flow_sha256.clone(), pins.installation_sha256.clone());
    }
    desired.bytes()?;
    Ok(desired)
}

#[derive(Default)]
struct LibrarySnapshot {
    flows: Vec<FlowInfo>,
    revisions: Vec<PersonalRevision>,
    issues: Vec<PersonalLibraryIssue>,
}

#[uniffi::export]
impl TrollmRuntime {
    /// Stage and independently validate the same bounded personal archive
    /// for embedded editing and personal pull. No installation pins are written.
    /// The optional context is the caller's digest of the approved service,
    /// device grant generation and immutable publication descriptor.
    pub fn review_personal_bundle(
        &self,
        bytes: Vec<u8>,
        expected: Option<PersonalBundlePins>,
        base_installation_sha256: Option<String>,
        approval_context: Option<String>,
    ) -> Result<PersonalBundleReview, TrollmError> {
        let _guard = self
            .install_lock
            .lock()
            .map_err(|_| TrollmError::Io("library unavailable".into()))?;
        let mut approval = self
            .personal_approval
            .lock()
            .map_err(|_| TrollmError::Io("review unavailable".into()))?;
        *approval = None;
        discard_abandoned_review(&self.base).map_err(TrollmError::bundle)?;
        let result = (|| -> Result<_> {
            ensure!(
                approval_context.as_deref().is_none_or(valid_digest),
                "invalid approval context digest"
            );
            let candidate = Candidate::open(&bytes)?;
            ensure!(
                expected.as_ref().is_none_or(|pins| *pins == candidate.pins),
                "candidate differs from the expected publication pins"
            );
            let (prior, desired) = self.prepare_choices(&candidate)?;
            bundle::preflight_personal_bundle(&self.base, &bytes)?;
            let previous = if let Some(base) = &base_installation_sha256 {
                let choices = prior
                    .as_ref()
                    .context("base revision is not installed in this project")?;
                let (root, installation) = choices
                    .pins
                    .iter()
                    .find(|(_, installation)| *installation == base)
                    .context("base revision is not installed in this project")?;
                Some((root, installation))
            } else {
                prior
                    .as_ref()
                    .map(|choices| (&choices.active, &choices.pins[&choices.active]))
            };
            let prior_json = previous
                .map(|(root, installation)| {
                    let bytes = read_pinned(&self.base, root, installation)?;
                    Ok::<_, anyhow::Error>(serde_json::to_string(&editor::open(&bytes)?)?)
                })
                .transpose()?;
            let model = editor::catalogue()
                .into_iter()
                .find(|model| model.sha256 == candidate.document.settings.model)
                .context("candidate model pin is unavailable")?;
            let handle = uuid::Uuid::new_v4().to_string();
            let review = PersonalBundleReview {
                approval_handle: handle.clone(),
                pins: candidate.pins.clone(),
                flow_id: candidate.document.id.clone(),
                flow_version: candidate.document.version,
                candidate_json: serde_json::to_string(&candidate.document)?,
                prior_json,
                model_size_bytes: model.size_bytes,
                model_label: model.label,
                already_installed: prior
                    .as_ref()
                    .is_some_and(|choices| choices.pins.contains_key(&candidate.pins.flow_sha256)),
                becomes_active: desired.active == candidate.pins.flow_sha256,
            };
            write_private(&self.base, REVIEW, CANDIDATE, &bytes)?;
            *approval = Some(Approval {
                handle,
                pins: candidate.pins,
                context: approval_context,
                prior_choices: choices_digest(prior.as_ref())?,
                expires: Instant::now() + REVIEW_LIFETIME,
            });
            Ok(review)
        })();
        result.map_err(TrollmError::bundle)
    }

    pub fn confirm_personal_bundle(
        &self,
        approval_handle: String,
        pins: PersonalBundlePins,
        approval_context: Option<String>,
    ) -> Result<InstallResult, TrollmError> {
        let _guard = self
            .install_lock
            .lock()
            .map_err(|_| TrollmError::Io("library unavailable".into()))?;
        let mut pending = self
            .personal_approval
            .lock()
            .map_err(|_| TrollmError::Io("review unavailable".into()))?;
        let result = (|| -> Result<_> {
            let approval = pending
                .as_ref()
                .context("personal bundle review is no longer available")?;
            ensure!(
                approval.handle == approval_handle
                    && approval.pins == pins
                    && approval.context == approval_context
                    && Instant::now() < approval.expires,
                "personal bundle approval is stale or differs from the reviewed candidate"
            );
            let approval = pending
                .take()
                .context("personal bundle review is no longer available")?;
            let bytes = read_regular(
                &self.base.join(REVIEW).join(CANDIDATE),
                editor::MAX_EDIT_BYTES as u64,
            )?;
            let candidate = Candidate::open(&bytes)?;
            ensure!(
                candidate.pins == approval.pins,
                "staged bytes changed after review"
            );
            let (prior, desired) = self.prepare_choices(&candidate)?;
            ensure!(
                choices_digest(prior.as_ref())? == approval.prior_choices,
                "personal revision selection changed after review; review again"
            );
            bundle::preflight_personal_bundle(&self.base, &bytes)?;
            let intent = self.begin_install(&bytes, &candidate, prior.as_ref(), &desired)?;
            self.finish_install(&intent).map(InstallResult::from)
        })();
        if pending.is_none() {
            let _ = fs::remove_file(self.base.join(REVIEW).join(CANDIDATE));
        }
        result.map_err(TrollmError::bundle)
    }

    pub fn cancel_personal_bundle(&self, approval_handle: String) -> Result<(), TrollmError> {
        let _guard = self
            .install_lock
            .lock()
            .map_err(|_| TrollmError::Io("library unavailable".into()))?;
        let mut pending = self
            .personal_approval
            .lock()
            .map_err(|_| TrollmError::Io("review unavailable".into()))?;
        if pending
            .as_ref()
            .is_none_or(|approval| approval.handle != approval_handle)
        {
            return Err(TrollmError::Bundle(
                "personal bundle review is no longer available".into(),
            ));
        }
        *pending = None;
        let _ = fs::remove_file(self.base.join(REVIEW).join(CANDIDATE));
        Ok(())
    }

    /// Export by an explicit pinned root and manifest, including an editable
    /// starter or an earlier personal revision with damaged library membership.
    pub fn read_personal_bundle(
        &self,
        flow_sha256: String,
        installation_sha256: String,
    ) -> Result<Vec<u8>, TrollmError> {
        let _guard = self
            .install_lock
            .lock()
            .map_err(|_| TrollmError::Io("library unavailable".into()))?;
        read_pinned(&self.base, &flow_sha256, &installation_sha256).map_err(TrollmError::bundle)
    }

    /// All verified personal revision choices, including inactive siblings.
    pub fn personal_revisions(&self) -> Result<Vec<PersonalRevision>, TrollmError> {
        let _guard = self
            .install_lock
            .lock()
            .map_err(|_| TrollmError::Io("library unavailable".into()))?;
        Ok(self
            .library_snapshot()
            .map_err(TrollmError::bundle)?
            .revisions)
    }

    /// Damaged groups remain recoverable by explicit verified pin. Their
    /// unregistered revisions are not offered as ordinary library defaults.
    pub fn personal_library_issues(&self) -> Result<Vec<PersonalLibraryIssue>, TrollmError> {
        let _guard = self
            .install_lock
            .lock()
            .map_err(|_| TrollmError::Io("library unavailable".into()))?;
        Ok(self.library_snapshot().map_err(TrollmError::bundle)?.issues)
    }

    /// For the library and Android incoming shares.
    pub fn active_flows(&self) -> Result<Vec<FlowInfo>, TrollmError> {
        let _guard = self
            .install_lock
            .lock()
            .map_err(|_| TrollmError::Io("library unavailable".into()))?;
        let snapshot = self.library_snapshot().map_err(TrollmError::bundle)?;
        let inactive: BTreeSet<_> = snapshot
            .revisions
            .into_iter()
            .filter(|r| !r.active)
            .map(|r| r.flow_sha256)
            .collect();
        Ok(snapshot
            .flows
            .into_iter()
            .filter(|flow| !inactive.contains(&flow.sha256))
            .collect())
    }

    pub fn activate_personal_revision(
        &self,
        flow_sha256: String,
        installation_sha256: String,
    ) -> Result<(), TrollmError> {
        let _guard = self
            .install_lock
            .lock()
            .map_err(|_| TrollmError::Io("library unavailable".into()))?;
        let result = (|| -> Result<()> {
            // A newly confirmed revision may be between intent and pin
            // publication. Reconcile its project before resolving the root.
            if let Ok(entries) = fs::read_dir(self.base.join(INSTALLS)) {
                for entry in entries.flatten() {
                    let name = entry.file_name();
                    let Some(id) = name.to_str().and_then(|name| name.strip_suffix(".json")) else {
                        continue;
                    };
                    if self
                        .read_intent(id)
                        .ok()
                        .flatten()
                        .is_some_and(|intent| intent.pins.flow_sha256 == flow_sha256)
                    {
                        self.reconcile_project(id)?;
                        break;
                    }
                }
            }
            let (plan, _) = bundle::inspect_installed_flow(&self.base, &flow_sha256, None)?;
            self.reconcile_project(&plan.id)?;
            let mut choices = self
                .read_choices(&plan.id)?
                .context("This revision is no longer installed.")?;
            self.verify_choice_members(&plan.id, &choices)?;
            ensure!(
                choices.pins.get(&flow_sha256) == Some(&installation_sha256)
                    && crate::run::verified_installation(&self.base, &flow_sha256)?.0
                        == installation_sha256,
                "This revision is no longer installed."
            );
            choices.active = flow_sha256;
            self.save_choices(&plan.id, &choices)
        })();
        result.map_err(TrollmError::bundle)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::{Arc, Barrier};

    const STARTER: &[u8] =
        include_bytes!("../../../apps/android/app/src/main/assets/flows/text-summary.tar");
    const PROJECT: &str = "personal-0123456789abcdef0123456789abcdef";
    const OTHER_PROJECT: &str = "personal-1123456789abcdef0123456789abcdef";

    struct Library {
        root: PathBuf,
        runtime: Arc<TrollmRuntime>,
    }

    impl Library {
        fn new() -> Self {
            let root =
                std::env::temp_dir().join(format!("trollm-personal-{}", uuid::Uuid::new_v4()));
            let runtime = TrollmRuntime::new(root.to_string_lossy().into_owned(), None).unwrap();
            Self { root, runtime }
        }

        fn reopen(&self) -> Arc<TrollmRuntime> {
            TrollmRuntime::new(self.root.to_string_lossy().into_owned(), None).unwrap()
        }

        fn choices_path(&self) -> PathBuf {
            self.runtime.base.join(DIRECTORY).join(PROJECT)
        }
    }

    impl Drop for Library {
        fn drop(&mut self) {
            fs::remove_dir_all(&self.root).unwrap();
        }
    }

    fn copy(project: &str) -> Vec<u8> {
        let starter = editor::open(STARTER).unwrap();
        starter.export(project, &starter.settings).unwrap()
    }

    fn revision(first: &[u8], before: &str) -> Vec<u8> {
        let doc = editor::open(first).unwrap();
        let mut settings = doc.settings.clone();
        settings.before = before.into();
        doc.export(&doc.id, &settings).unwrap()
    }

    fn review(runtime: &TrollmRuntime, bytes: &[u8]) -> PersonalBundleReview {
        runtime
            .review_personal_bundle(bytes.to_vec(), None, None, None)
            .unwrap()
    }

    fn confirm(
        runtime: &TrollmRuntime,
        review: &PersonalBundleReview,
    ) -> Result<InstallResult, TrollmError> {
        runtime.confirm_personal_bundle(review.approval_handle.clone(), review.pins.clone(), None)
    }

    fn active(runtime: &TrollmRuntime) -> Vec<String> {
        runtime
            .active_flows()
            .unwrap()
            .into_iter()
            .map(|flow| flow.sha256)
            .collect()
    }

    #[test]
    fn dry_run_pins_exact_bytes_cancel_stale_approval_and_retry() {
        let lib = Library::new();
        let rt = &lib.runtime;
        let first = copy(PROJECT);
        let pins = Candidate::open(&first).unwrap().pins;
        let mut repacked = first.clone();
        // Tar metadata can change without changing member or manifest bytes.
        repacked[136] = b'1';
        let repacked_pins = Candidate::open(&repacked).unwrap().pins;
        assert_eq!(pins.flow_sha256, repacked_pins.flow_sha256);
        assert_eq!(pins.installation_sha256, repacked_pins.installation_sha256);
        assert_ne!(pins.archive_sha256, repacked_pins.archive_sha256);
        assert!(rt
            .review_personal_bundle(repacked, Some(pins.clone()), None, None)
            .is_err());

        let first_review = review(rt, &first);
        assert_eq!(first_review.pins, pins);
        assert!(first_review.becomes_active);
        assert!(!first_review.already_installed);
        assert!(first_review.prior_json.is_none());
        assert!(first_review.model_size_bytes > 0);
        for directory in ["flows", "tasks", "bundles", "runs"] {
            assert_eq!(fs::read_dir(rt.base.join(directory)).unwrap().count(), 0);
        }
        assert!(!lib.choices_path().exists());
        rt.cancel_personal_bundle(first_review.approval_handle.clone())
            .unwrap();
        assert!(confirm(rt, &first_review).is_err());

        let review_before_restart = review(rt, &first);
        assert!(confirm(&lib.reopen(), &review_before_restart).is_err());
        let review_before_mutation = review(rt, &first);
        fs::write(
            rt.base.join(REVIEW).join(CANDIDATE),
            revision(&first, "Different"),
        )
        .unwrap();
        assert!(confirm(rt, &review_before_mutation).is_err());
        assert!(rt.list_flows().unwrap().is_empty());

        let expired = review(rt, &first);
        rt.personal_approval
            .lock()
            .unwrap()
            .as_mut()
            .unwrap()
            .expires = Instant::now();
        assert!(confirm(rt, &expired).is_err());

        let approved = review(rt, &first);
        let installed = confirm(rt, &approved).unwrap();
        assert_eq!(installed.installation_sha256, pins.installation_sha256);
        assert_eq!(installed.flow_sha256, pins.flow_sha256);
        assert_eq!(installed.archive_sha256, pins.archive_sha256);
        assert!(confirm(rt, &approved).is_err());
        let duplicate = review(rt, &first);
        assert!(duplicate.already_installed);
        assert_eq!(
            confirm(rt, &duplicate).unwrap().installation_sha256,
            installed.installation_sha256
        );
        assert_eq!(active(rt), vec![installed.flow_sha256.clone()]);
        assert_eq!(rt.list_flows().unwrap().len(), 1);
        assert_eq!(
            rt.read_personal_bundle(installed.flow_sha256, installed.installation_sha256)
                .unwrap(),
            first
        );
    }

    #[test]
    fn pull_context_baseline_selection_and_sibling_revisions_are_independent() {
        let lib = Library::new();
        let rt = &lib.runtime;
        let first = copy(PROJECT);
        let a = rt.install_flow_bundle(first.clone()).unwrap();
        let left = revision(&first, "Only owners");
        let right = revision(&first, "Only deadlines");
        let b = rt.install_flow_bundle(left.clone()).unwrap();
        let pins = Candidate::open(&right).unwrap().pins;
        let context = "a".repeat(64);
        let approved = rt
            .review_personal_bundle(
                right.clone(),
                Some(pins.clone()),
                Some(a.installation_sha256.clone()),
                Some(context.clone()),
            )
            .unwrap();
        assert!(!approved.becomes_active);
        assert_eq!(approved.flow_version, b.flow_version);
        let previous: serde_json::Value =
            serde_json::from_str(approved.prior_json.as_ref().unwrap()).unwrap();
        assert_eq!(previous["revision"], a.installation_sha256);
        assert!(rt
            .confirm_personal_bundle(
                approved.approval_handle.clone(),
                pins.clone(),
                Some("b".repeat(64))
            )
            .is_err());
        rt.activate_personal_revision(b.flow_sha256.clone(), b.installation_sha256.clone())
            .unwrap();
        assert!(rt
            .confirm_personal_bundle(
                approved.approval_handle,
                pins.clone(),
                Some(context.clone())
            )
            .is_err());
        assert_eq!(active(rt), vec![b.flow_sha256.clone()]);

        let approved = rt
            .review_personal_bundle(
                right,
                Some(pins.clone()),
                Some(a.installation_sha256.clone()),
                Some(context.clone()),
            )
            .unwrap();
        let sibling = rt
            .confirm_personal_bundle(approved.approval_handle, pins, Some(context))
            .unwrap();
        assert_ne!(b.flow_sha256, sibling.flow_sha256);
        assert_eq!(active(rt), vec![b.flow_sha256]);
        assert_eq!(rt.list_flows().unwrap().len(), 3);
        assert_eq!(
            rt.flow_installation_sha256(a.flow_sha256).unwrap(),
            a.installation_sha256
        );
    }

    #[test]
    fn damaged_or_missing_index_isolated_and_never_publishes_new_pins() {
        let lib = Library::new();
        let rt = &lib.runtime;
        let first = copy(PROJECT);
        let original = rt.install_flow_bundle(first.clone()).unwrap();
        let unrelated = rt.install_flow_bundle(copy(OTHER_PROJECT)).unwrap();
        let legacy = rt.install_flow_bundle(STARTER.to_vec()).unwrap();
        let choices = fs::read(lib.choices_path()).unwrap();
        let next = revision(&first, "Retain deadlines");
        let next_pins = Candidate::open(&next).unwrap().pins;
        for damaged in [b"{".to_vec(), vec![b' '; MAX_CHOICES_BYTES as usize + 1]] {
            fs::write(lib.choices_path(), &damaged).unwrap();
            assert!(rt.install_flow_bundle(next.clone()).is_err());
            assert!(rt
                .review_personal_bundle(next.clone(), None, None, None)
                .is_err());
            assert!(!rt
                .base
                .join("bundles")
                .join(&next_pins.flow_sha256)
                .exists());
            assert!(!rt
                .base
                .join("flows")
                .join(format!("{}.flow.yaml", next_pins.flow_sha256))
                .exists());
            let listed = active(rt);
            assert_eq!(listed.len(), 2);
            assert!(listed.contains(&unrelated.flow_sha256));
            assert!(listed.contains(&legacy.flow_sha256));
            let issue = rt.personal_library_issues().unwrap().pop().unwrap();
            assert_eq!(issue.flow_id, PROJECT);
            assert_eq!(issue.recoverable_revisions.len(), 1);
            assert_eq!(
                issue.recoverable_revisions[0].installation_sha256,
                original.installation_sha256
            );
            assert_eq!(
                rt.flow_installation_sha256(original.flow_sha256.clone())
                    .unwrap(),
                original.installation_sha256
            );
            assert_eq!(fs::read(lib.choices_path()).unwrap(), damaged);
        }
        fs::remove_file(lib.choices_path()).unwrap();
        assert!(rt.install_flow_bundle(next.clone()).is_err());
        assert_eq!(active(rt).len(), 2);
        fs::write(lib.choices_path(), &choices).unwrap();
        // A corrupt pin which still parses as YAML must not become an
        // ordinary flow merely because its editor marker disappeared.
        let pin = rt
            .base
            .join("flows")
            .join(format!("{}.flow.yaml", original.flow_sha256));
        let original_pin = fs::read(&pin).unwrap();
        let line_end = original_pin.iter().position(|&byte| byte == b'\n').unwrap();
        fs::write(&pin, &original_pin[line_end + 1..]).unwrap();
        assert_eq!(active(rt).len(), 2);
        fs::write(&pin, original_pin).unwrap();
        rt.install_flow_bundle(next).unwrap();
        assert_eq!(
            rt.personal_revisions()
                .unwrap()
                .iter()
                .filter(|r| r.flow_id == PROJECT)
                .count(),
            2
        );
        assert!(rt.personal_library_issues().unwrap().is_empty());
    }

    #[cfg(unix)]
    #[test]
    fn no_follow_root_never_resurrects_an_inactive_copy() {
        let lib = Library::new();
        let rt = &lib.runtime;
        let first = copy(PROJECT);
        let initial = rt.install_flow_bundle(first.clone()).unwrap();
        let second = rt
            .install_flow_bundle(revision(&first, "Next edition.\n"))
            .unwrap();
        assert_eq!(active(rt), vec![initial.flow_sha256]);
        let path = rt
            .base
            .join("flows")
            .join(format!("{}.flow.yaml", second.flow_sha256));
        let saved = path.with_extension("old");
        fs::rename(&path, &saved).unwrap();
        std::os::unix::fs::symlink(&saved, &path).unwrap();
        assert!(!rt
            .list_flows()
            .unwrap()
            .iter()
            .any(|f| f.sha256 == second.flow_sha256));
        assert!(!active(rt).contains(&second.flow_sha256));
        assert_eq!(rt.personal_library_issues().unwrap().len(), 1);
    }

    #[test]
    fn restart_clears_abandoned_review_and_its_partial_write() {
        let lib = Library::new();
        let approval = review(&lib.runtime, &copy(PROJECT));
        let dir = lib.runtime.base.join(REVIEW);
        assert!(dir.join(CANDIDATE).exists());
        fs::write(dir.join(".candidate.tar.tmp"), b"partial").unwrap();
        let rt = lib.reopen();
        assert!(!dir.join(CANDIDATE).exists());
        assert!(!dir.join(".candidate.tar.tmp").exists());
        assert!(rt
            .confirm_personal_bundle(approval.approval_handle, approval.pins, None)
            .is_err());
        assert!(active(&rt).is_empty());
    }

    #[test]
    fn damaged_review_store_does_not_hide_ordinary_library() {
        let lib = Library::new();
        let original = lib.runtime.install_flow_bundle(STARTER.to_vec()).unwrap();
        fs::create_dir_all(lib.runtime.base.join(REVIEW).join(CANDIDATE)).unwrap();
        let rt = lib.reopen();
        assert_eq!(active(&rt), vec![original.flow_sha256]);
        assert!(rt
            .review_personal_bundle(copy(PROJECT), None, None, None)
            .is_err());
        assert_eq!(rt.list_flows().unwrap().len(), 1);
    }

    #[test]
    fn bounds_and_exact_retry_at_capacity() {
        let lib = Library::new();
        let rt = &lib.runtime;
        let pins: BTreeMap<_, _> = (0..MAX_REVISIONS)
            .map(|n| (format!("{n:064x}"), format!("{:064x}", n + MAX_REVISIONS)))
            .collect();
        let choices = Choices {
            active: format!("{:064x}", 0),
            pins,
        };
        let mut maximum_bytes = choices.bytes().unwrap();
        maximum_bytes.resize(MAX_CHOICES_BYTES as usize, b' ');
        fs::create_dir_all(rt.base.join(DIRECTORY)).unwrap();
        fs::write(lib.choices_path(), &maximum_bytes).unwrap();
        assert_eq!(rt.read_choices(PROJECT).unwrap().unwrap(), choices);
        maximum_bytes.push(b' ');
        fs::write(lib.choices_path(), maximum_bytes).unwrap();
        assert!(rt.read_choices(PROJECT).is_err());

        let retry = PersonalBundlePins {
            archive_sha256: "a".repeat(64),
            installation_sha256: choices.pins[&choices.active].clone(),
            flow_sha256: choices.active.clone(),
        };
        assert_eq!(add_revision(Some(&choices), &retry).unwrap(), choices);
        assert!(add_revision(
            Some(&choices),
            &PersonalBundlePins {
                flow_sha256: "f".repeat(64),
                installation_sha256: "e".repeat(64),
                ..retry
            }
        )
        .is_err());
        let mut too_many = choices;
        too_many.pins.insert("f".repeat(64), "e".repeat(64));
        fs::write(lib.choices_path(), serde_json::to_vec(&too_many).unwrap()).unwrap();
        assert!(rt.read_choices(PROJECT).is_err());
        let root = "1".repeat(64);
        let manifest = "2".repeat(64);
        let duplicate = format!(
            r#"{{"active":"{root}","pins":{{"{root}":"{manifest}","{root}":"{manifest}"}}}}"#
        );
        fs::write(lib.choices_path(), duplicate).unwrap();
        assert!(rt.read_choices(PROJECT).is_err());
    }

    #[test]
    fn interruption_at_archive_intent_pins_membership_and_completion() {
        let lib = Library::new();
        let rt = &lib.runtime;
        let first = copy(PROJECT);
        let next = revision(&first, "First sibling");
        let third = revision(&first, "Second sibling");
        // The durable archive alone carries no authority.
        write_private(&rt.base, INSTALLS, &format!("{PROJECT}.tar"), &first).unwrap();
        assert!(lib.reopen().list_flows().unwrap().is_empty());

        let first_candidate = Candidate::open(&first).unwrap();
        let (prior, desired) = rt.prepare_choices(&first_candidate).unwrap();
        rt.begin_install(&first, &first_candidate, prior.as_ref(), &desired)
            .unwrap();
        // Process dies after intent before any install write.
        assert_eq!(
            active(&lib.reopen()),
            vec![first_candidate.pins.flow_sha256.clone()]
        );

        let second_candidate = Candidate::open(&next).unwrap();
        let (prior, desired) = rt.prepare_choices(&second_candidate).unwrap();
        rt.begin_install(&next, &second_candidate, prior.as_ref(), &desired)
            .unwrap();
        // A full/unwritable choices destination after bundle/pin publication.
        // A directory at the temporary file path gives a repeatable write error
        // without consuming the host filesystem.
        let obstruction = rt.base.join(DIRECTORY).join(format!(".{PROJECT}.tmp"));
        fs::create_dir(&obstruction).unwrap();
        let reopened = lib.reopen();
        assert_eq!(
            active(&reopened),
            vec![first_candidate.pins.flow_sha256.clone()]
        );
        assert_eq!(reopened.list_flows().unwrap().len(), 1);
        assert_eq!(reopened.list_flows_raw().unwrap().len(), 2);
        assert!(reopened.intent_path(PROJECT).exists());
        assert_eq!(reopened.personal_library_issues().unwrap().len(), 1);
        fs::remove_dir(&obstruction).unwrap();
        let reopened = lib.reopen();
        assert_eq!(reopened.list_flows().unwrap().len(), 2);
        assert_eq!(
            active(&reopened),
            vec![first_candidate.pins.flow_sha256.clone()]
        );
        assert!(!reopened.intent_path(PROJECT).exists());

        // Process dies after choices are written, before intent completion.
        let third_candidate = Candidate::open(&third).unwrap();
        let (prior, desired) = rt.prepare_choices(&third_candidate).unwrap();
        rt.begin_install(&third, &third_candidate, prior.as_ref(), &desired)
            .unwrap();
        bundle::install_bundle(&rt.base, &third).unwrap();
        rt.save_choices(PROJECT, &desired).unwrap();
        let reopened = lib.reopen();
        assert_eq!(reopened.list_flows().unwrap().len(), 3);
        assert_eq!(
            active(&reopened),
            vec![first_candidate.pins.flow_sha256.clone()]
        );
        assert!(!reopened.intent_path(PROJECT).exists());
        // Completion marker is durable even if archive deletion was interrupted.
        write_private(&rt.base, INSTALLS, &format!("{PROJECT}.tar"), &third).unwrap();
        assert_eq!(lib.reopen().list_flows().unwrap().len(), 3);
    }

    #[test]
    fn changed_prior_index_during_recovery_does_not_choose_a_default() {
        let lib = Library::new();
        let rt = &lib.runtime;
        let first = copy(PROJECT);
        let a = rt.install_flow_bundle(first.clone()).unwrap();
        let left = revision(&first, "Left");
        let b = rt.install_flow_bundle(left).unwrap();
        let right = revision(&first, "Right");
        let candidate = Candidate::open(&right).unwrap();
        let (prior, desired) = rt.prepare_choices(&candidate).unwrap();
        rt.begin_install(&right, &candidate, prior.as_ref(), &desired)
            .unwrap();
        let mut unknown = prior.unwrap();
        unknown.active = b.flow_sha256.clone();
        rt.save_choices(PROJECT, &unknown).unwrap();
        let reopened = lib.reopen();
        assert!(active(&reopened).is_empty());
        assert_eq!(
            reopened.personal_library_issues().unwrap()[0]
                .recoverable_revisions
                .len(),
            2
        );
        assert_eq!(reopened.read_choices(PROJECT).unwrap().unwrap(), unknown);
        assert!(reopened
            .activate_personal_revision(a.flow_sha256.clone(), a.installation_sha256.clone())
            .is_err());
        assert_eq!(
            reopened.flow_installation_sha256(a.flow_sha256).unwrap(),
            a.installation_sha256
        );
    }

    #[test]
    fn concurrent_install_and_explicit_selection_preserve_the_selected_pin() {
        let lib = Library::new();
        let rt = &lib.runtime;
        let first = copy(PROJECT);
        let a = rt.install_flow_bundle(first.clone()).unwrap();
        let b = rt.install_flow_bundle(revision(&first, "Left")).unwrap();
        let right = revision(&first, "Right");
        let barrier = Arc::new(Barrier::new(3));
        let selection_barrier = barrier.clone();
        let import_barrier = barrier.clone();
        let import_runtime = rt.clone();
        let selection_runtime = rt.clone();
        let selection_root = b.flow_sha256.clone();
        let selector = std::thread::spawn(move || {
            selection_barrier.wait();
            selection_runtime
                .activate_personal_revision(selection_root, b.installation_sha256)
                .unwrap();
        });
        let installer = std::thread::spawn(move || {
            import_barrier.wait();
            import_runtime.install_flow_bundle(right).unwrap();
        });
        barrier.wait();
        selector.join().unwrap();
        installer.join().unwrap();
        assert_eq!(active(rt), vec![b.flow_sha256]);
        assert_eq!(rt.list_flows().unwrap().len(), 3);
        assert_eq!(
            rt.flow_installation_sha256(a.flow_sha256).unwrap(),
            a.installation_sha256
        );
    }
}
