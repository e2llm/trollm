//! Bundle-declared Android share capabilities. The manifest supplies transport;
//! these declarations bind the payload and the result to one verified flow.

use anyhow::{bail, ensure, Context, Result};
use serde::{Deserialize, Serialize};
use std::collections::BTreeSet;
use std::path::Path;
use trollm_core::plan::{NodeKind, Transition};
use trollm_core::registry::{ArtifactFormat, OutputSpec, OutputType, TaskDef, TaskExecution};
use trollm_core::{ExecutionPlan, TaskRegistry};
use trollm_mcp::local::shared_files::{self, ORIGINAL_ARTIFACT};

use crate::setup::{InputKind, SetupInput};

pub(crate) const MAX_FILE_BYTES: u64 = shared_files::MAX_BYTES;
pub(crate) const MAX_FILE_ITEMS: u32 = shared_files::MAX_ITEMS as u32;
const MAX_TEXT_BYTES: u64 = 48 * 1024;

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct Sharing {
    version: u32,
    #[serde(default)]
    pub(crate) receive: Vec<Receive>,
    #[serde(default)]
    pub(crate) send: Vec<Send>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub(crate) struct Receive {
    pub(crate) mime_types: Vec<String>,
    #[serde(rename = "as")]
    pub(crate) interpretation: Interpretation,
    pub(crate) input: String,
    pub(crate) max_items: u32,
    pub(crate) max_bytes: u64,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub(crate) enum Interpretation {
    Text,
    Url,
    Attachment,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields, rename_all = "camelCase", tag = "source")]
pub(crate) enum Send {
    Report {
        #[serde(rename = "mimeType")]
        mime_type: String,
    },
    Artifact {
        artifact: String,
        #[serde(rename = "mimeType")]
        mime_type: String,
    },
}

fn attachment_mime(mime: &str) -> bool {
    matches!(mime, "*/*" | "image/*" | "audio/*" | "application/pdf")
        || (shared_files::concrete_mime(mime)
            && (mime.starts_with("image/") || mime.starts_with("audio/"))
            && shared_files::supported_mime(mime))
}

pub(crate) fn mime_matches(pattern: &str, mime: &str) -> bool {
    pattern == mime
        || pattern == "*/*"
        || pattern
            .strip_suffix("/*")
            .is_some_and(|p| mime.split_once('/').is_some_and(|(m, _)| m == p))
}

impl Sharing {
    pub(crate) fn validate_input(&self, input: Option<&SetupInput>) -> Result<()> {
        ensure!(
            self.version == 1
                && self.receive.len() <= 8
                && self.send.len() <= 8
                && !(self.receive.is_empty() && self.send.is_empty()),
            "invalid sharing capability version or number of declarations"
        );
        let mut patterns: Vec<(&str, bool)> = Vec::new();
        let fields = input.and_then(|input| input.fields.as_deref());
        for mapping in &self.receive {
            let field =
                fields.and_then(|fields| fields.iter().find(|field| field.key == mapping.input));
            ensure!(
                (1..=8).contains(&mapping.mime_types.len()),
                "share input must declare 1 to 8 MIME types"
            );
            match mapping.interpretation {
                Interpretation::Text => ensure!(
                    ((mapping.input == "$text" && fields.is_none())
                        || field.is_some_and(|field| field.kind == InputKind::Text))
                        && mapping.max_items == 1
                        && (1..=MAX_TEXT_BYTES).contains(&mapping.max_bytes)
                        && mapping.mime_types.iter().all(|mime| mime == "text/plain"),
                    "plain-text share has invalid MIME, destination or limits"
                ),
                Interpretation::Url => ensure!(
                    field.is_some_and(|field| field.kind == InputKind::Url)
                        && mapping.max_items == 1
                        && (1..=MAX_TEXT_BYTES).contains(&mapping.max_bytes)
                        && mapping
                            .mime_types
                            .iter()
                            .all(|mime| matches!(mime.as_str(), "text/plain" | "text/uri-list")),
                    "URL share has invalid MIME, destination or limits"
                ),
                Interpretation::Attachment => ensure!(
                    field.is_some_and(
                        |field| field.kind == InputKind::Attachment && field.max_length >= 64
                    ) && (1..=MAX_FILE_ITEMS).contains(&mapping.max_items)
                        && (1..=MAX_FILE_BYTES).contains(&mapping.max_bytes)
                        && mapping.mime_types.iter().all(|mime| attachment_mime(mime)),
                    "attachment share has invalid MIME, destination or limits"
                ),
            }
            let files = mapping.interpretation == Interpretation::Attachment;
            for mime in &mapping.mime_types {
                if patterns.iter().any(|(old, old_files)| {
                    *old_files == files && (mime_matches(old, mime) || mime_matches(mime, old))
                }) {
                    bail!("share input MIME declarations overlap");
                }
                patterns.push((mime, files));
            }
        }
        // A single Android share supplies one representation. Other required
        // attachment fields would make the form impossible to submit.
        if let Some(fields) = fields {
            let attachments = fields
                .iter()
                .filter(|field| field.kind == InputKind::Attachment)
                .collect::<Vec<_>>();
            ensure!(
                attachments.len() <= 1,
                "only one attachment input field is supported"
            );
            for field in attachments {
                ensure!(
                    self.receive.iter().any(|mapping| mapping.interpretation
                        == Interpretation::Attachment
                        && mapping.input == field.key),
                    "attachment input field requires a share mapping"
                );
            }
        }
        let mut outputs = BTreeSet::new();
        for entry in &self.send {
            match entry {
                Send::Report { mime_type } => ensure!(
                    mime_type == "text/plain" && outputs.insert(None),
                    "report sharing requires one text/plain declaration"
                ),
                Send::Artifact {
                    artifact,
                    mime_type,
                } => {
                    if artifact != ORIGINAL_ARTIFACT {
                        trollm_mcp::policy::validate_task_result_artifact_name(artifact)?;
                    }
                    ensure!(
                        shared_files::concrete_mime(mime_type) && outputs.insert(Some(artifact)),
                        "artifact sharing requires a distinct artifact and concrete MIME type"
                    );
                }
            }
        }
        Ok(())
    }

    pub(crate) fn validate_outputs(
        &self,
        plan: &ExecutionPlan,
        registry: &TaskRegistry,
    ) -> Result<()> {
        let tasks = plan
            .nodes
            .values()
            .filter_map(|node| {
                let task = registry.tasks.get(node.task_ref.as_ref()?)?;
                let success = matches!(&node.on_verified, Some(Transition::Node(next))
                if plan.nodes.get(next).is_some_and(|end|
                    end.kind == NodeKind::End && end.outcome.as_deref() == Some("succeeded")));
                Some((task, success))
            })
            .collect::<Vec<_>>();
        let inspector = |mapping: &Receive, original: bool| {
            tasks
                .iter()
                .any(|(task, _)| attachment_inspector(task, mapping, original))
        };
        for mapping in self
            .receive
            .iter()
            .filter(|mapping| mapping.interpretation == Interpretation::Attachment)
        {
            ensure!(
                inspector(mapping, false),
                "attachment input requires a directly bound local.inspect_attachments task"
            );
        }
        for entry in &self.send {
            match entry {
                Send::Report { .. } => ensure!(
                    tasks.iter().any(|(task, success)| *success &&
                        task.output_contract.outputs.values().any(|output| matches!(output,
                            OutputSpec::FromModel { type_: OutputType::Prose | OutputType::String, .. }
                            | OutputSpec::FromArtifact { type_: OutputType::String, .. }))),
                    "report sharing requires a report-capable task with a successful end"
                ),
                Send::Artifact { artifact, mime_type } if artifact == ORIGINAL_ARTIFACT => ensure!(
                    self.receive.iter().filter(|mapping| mapping.interpretation == Interpretation::Attachment)
                        .all(|mapping| mapping.max_items == 1 && inspector(mapping, true)) &&
                    self.receive.iter().any(|mapping| mapping.interpretation == Interpretation::Attachment) &&
                    (mime_type == "application/octet-stream" || self.receive.iter()
                        .filter(|mapping| mapping.interpretation == Interpretation::Attachment)
                        .all(|mapping| mapping.mime_types.iter().all(|mime| mime == mime_type))),
                    "sharing original bytes requires a single directly inspected attachment of the declared MIME"
                ),
                Send::Artifact { artifact, mime_type } => ensure!(
                    mime_type == "application/json"
                        && !self.artifact_producers(plan, registry, artifact).is_empty(),
                    "artifact sharing requires a declared complete JSON output"
                ),
            }
        }
        Ok(())
    }
    pub(crate) fn artifact_producers<'a>(
        &self,
        plan: &'a ExecutionPlan,
        registry: &TaskRegistry,
        artifact: &str,
    ) -> BTreeSet<&'a str> {
        plan.nodes.iter().filter_map(|(name, node)| {
            node.on_verified.as_ref()?;
            let task = registry.tasks.get(node.task_ref.as_ref()?)?;
            let produces = if artifact == ORIGINAL_ARTIFACT {
                self.receive.iter().any(|mapping| mapping.interpretation == Interpretation::Attachment
                    && attachment_inspector(task, mapping, true))
            } else {
                (task.result_artifact.as_deref() == Some(artifact) || task.tools.iter().any(|tool|
                    plan.mcp.policies.get(tool).and_then(|policy| policy["resultArtifact"].as_str()) == Some(artifact)))
                && task.output_contract.require_artifact_complete.iter().any(|name| name == artifact)
                && task.output_contract.outputs.values().any(|output| matches!(output,
                    OutputSpec::FromArtifact { from_artifact, format: ArtifactFormat::Json, .. } if from_artifact == artifact))
            };
            produces.then_some(name.as_str())
        }).collect()
    }
}

fn attachment_inspector(task: &TaskDef, mapping: &Receive, original: bool) -> bool {
    let tool = format!("local.{}", trollm_mcp::local::INSPECT_ATTACHMENTS_TOOL);
    task.execution == TaskExecution::Tool
        && task.tools == [tool.as_str()]
        && task
            .tool_arguments
            .as_ref()
            .and_then(|rules| rules.get(&tool))
            .is_some_and(|rule| {
                rule.from_vars.is_empty()
                    && rule.from_input.len() == 1
                    && rule.from_input.get("reference") == Some(&mapping.input)
                    && rule.fixed.len() == 2
                    && rule
                        .fixed
                        .get("inputKey")
                        .and_then(serde_json::Value::as_str)
                        == Some(mapping.input.as_str())
                    && rule
                        .fixed
                        .get("exportOriginal")
                        .and_then(serde_json::Value::as_bool)
                        .is_some_and(|declared| !original || declared)
            })
}

pub(crate) struct AndroidFlowAdmission {
    pub(crate) installation: String,
    pub(crate) draft: Option<String>,
    pub(crate) attempt: Option<String>,
    pub(crate) operator_remote_allowed: Option<bool>,
    pub(crate) record_tool_calls: bool,
}

const OPERATOR_RECEIPT: &str = "android-operator-permission.json";

pub(crate) struct AndroidRunIdentity {
    pub(crate) installation: String,
    pub(crate) operator_remote_allowed: Option<bool>,
}

pub(crate) fn android_run_identity(directory: &Path) -> Result<Option<AndroidRunIdentity>> {
    let Some(raw) = OperatorReceipt::read_optional(directory, "android-flow-identity")? else {
        return Ok(None);
    };
    let (operator_remote_allowed, installation) =
        if let Some(digest) = raw.strip_prefix("operator-denied:") {
            (Some(false), digest)
        } else if let Some(digest) = raw.strip_prefix("operator-allowed:") {
            (Some(true), digest)
        } else {
            (None, raw.as_str())
        };
    let installation = installation.to_owned();
    ensure!(
        trollm_mcp::local::shared_files::valid_digest(&installation),
        "invalid retained Android flow identity"
    );
    Ok(Some(AndroidRunIdentity {
        installation,
        operator_remote_allowed,
    }))
}

pub(crate) fn save_android_run_identity(
    directory: &Path,
    installation: &str,
    operator_remote_allowed: Option<bool>,
) -> Result<()> {
    let identity = match operator_remote_allowed {
        Some(false) => format!("operator-denied:{installation}"),
        Some(true) => format!("operator-allowed:{installation}"),
        None => installation.to_owned(),
    };
    trollm_core::artifacts::write_private_atomic(
        directory,
        "android-flow-identity",
        identity.as_bytes(),
    )?;
    Ok(())
}

/// Immutable run authorization. This receipt contains no credentials.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub(crate) struct OperatorReceipt {
    version: u32,
    run_id: String,
    flow_sha256: String,
    installation_sha256: String,
    attempt_id: String,
    pub(crate) remote_allowed: bool,
}

impl OperatorReceipt {
    pub(crate) fn new(
        run_id: &str,
        flow: &str,
        installation: &str,
        attempt: &str,
        remote_allowed: bool,
    ) -> Self {
        Self {
            version: 1,
            run_id: run_id.into(),
            flow_sha256: flow.into(),
            installation_sha256: installation.into(),
            attempt_id: attempt.into(),
            remote_allowed,
        }
    }

    pub(crate) fn save(&self, directory: &Path) -> Result<()> {
        trollm_core::artifacts::write_private_atomic(
            directory,
            OPERATOR_RECEIPT,
            &serde_json::to_vec(self)?,
        )?;
        Ok(())
    }

    fn read_optional(directory: &Path, filename: &str) -> Result<Option<String>> {
        match std::fs::read_to_string(directory.join(filename)) {
            Ok(value) => Ok(Some(value)),
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(None),
            Err(error) => Err(error.into()),
        }
    }

    /// Validate both independent existing identity markers and the policy receipt.
    /// Legacy operator runs without a receipt can only retain local access.
    pub(crate) fn load(
        directory: &Path,
        run_id: &str,
        flow: &str,
        installation: &str,
        legacy_local: bool,
    ) -> Result<Option<Self>> {
        let attempt = Self::read_optional(directory, "android-flow-attempt")?;
        let saved = Self::read_optional(directory, OPERATOR_RECEIPT)?;
        let identity = android_run_identity(directory)?;
        let pinned_permission = identity.as_ref().and_then(|id| id.operator_remote_allowed);
        if attempt.is_none() && saved.is_none() && pinned_permission.is_none() {
            return Ok(None);
        }
        let recovery = "Operator run permission could not be verified. Owner recovery is required.";
        let attempt = attempt.context(recovery)?;
        crate::history::validate_run_id(&attempt).context(recovery)?;
        ensure!(
            identity
                .as_ref()
                .is_some_and(|id| id.installation == installation),
            "{recovery}"
        );
        match saved {
            Some(raw) => {
                let receipt: Self = serde_json::from_str(&raw).context(recovery)?;
                ensure!(
                    pinned_permission
                        .map_or(legacy_local && !receipt.remote_allowed, |allowed| allowed
                            == receipt.remote_allowed)
                        && receipt
                            == Self::new(
                                run_id,
                                flow,
                                installation,
                                &attempt,
                                receipt.remote_allowed
                            ),
                    "{recovery}"
                );
                Ok(Some(receipt))
            }
            None if legacy_local && pinned_permission.is_none() => {
                Ok(Some(Self::new(run_id, flow, installation, &attempt, false)))
            }
            None => bail!("{recovery}"),
        }
    }

    /// Match an in-memory worker's initial grant against the retained receipt.
    pub(crate) fn recheck(&self, directory: &Path) -> Result<()> {
        ensure!(
            Self::load(
                directory,
                &self.run_id,
                &self.flow_sha256,
                &self.installation_sha256,
                false
            )?
            .as_ref()
                == Some(self),
            "Operator run permission changed. Owner recovery is required."
        );
        Ok(())
    }
}

pub(crate) struct ShareFiles {
    manifest: Vec<u8>,
    verified: Vec<Vec<u8>>,
}

impl ShareFiles {
    pub(crate) fn adopt(&self, run_dir: &Path) -> Result<()> {
        let directory = run_dir.join("share-inputs");
        std::fs::create_dir(&directory)?;
        for (index, bytes) in self.verified.iter().enumerate() {
            let filename = format!("{index}.bin");
            trollm_core::artifacts::write_private_atomic(&directory, &filename, bytes)?;
        }
        trollm_core::artifacts::write_private_atomic(&directory, "manifest.json", &self.manifest)?;
        Ok(())
    }
}

pub(crate) fn validate_run_files(
    base: &Path,
    run_id: Option<&str>,
    draft_id: Option<&str>,
    flow: &str,
    installation: &str,
    setup: Option<&crate::setup::FlowSetup>,
    input: &str,
) -> Result<Option<ShareFiles>> {
    let field = setup
        .and_then(|setup| setup.input.as_ref())
        .and_then(|input| input.fields.as_ref())
        .and_then(|fields| {
            fields
                .iter()
                .find(|field| field.kind == InputKind::Attachment)
        });
    let Some(field) = field else {
        ensure!(draft_id.is_none(), "this flow has no attachment input");
        return Ok(None);
    };
    let payload: serde_json::Value = serde_json::from_str(input)?;
    let reference = payload[&field.key]
        .as_str()
        .context("attachment field is unavailable")?;
    if reference.is_empty() {
        ensure!(
            draft_id.is_none(),
            "attachment draft requires a reviewed input reference"
        );
        return Ok(None);
    }
    let directory = if let Some(id) = run_id {
        base.join("runs").join(id).join("share-inputs")
    } else {
        let id =
            draft_id.context("attachment references require an approved Android share draft")?;
        crate::history::validate_run_id(id)?;
        let drafts = base.join("share-drafts");
        shared_files::require_directory(&drafts)?;
        drafts.join(id)
    };
    let (manifest, bytes) = shared_files::read_manifest(&directory)?;
    ensure!(
        shared_files::digest(&bytes) == reference
            && manifest.flow_sha256 == flow
            && manifest.installation_sha256 == installation
            && manifest.input == field.key,
        "attachment draft differs from the reviewed flow input"
    );
    let total: u64 = manifest.items.iter().map(|item| item.size_bytes).sum();
    ensure!(
        setup
            .and_then(|setup| setup.sharing.as_ref())
            .is_some_and(|sharing| sharing.receive.iter().any(|mapping| {
                mapping.interpretation == Interpretation::Attachment
                    && mapping.input == field.key
                    && manifest.items.len() <= mapping.max_items as usize
                    && total <= mapping.max_bytes
                    && manifest.items.iter().all(|item| {
                        mapping.mime_types.iter().any(|pattern| {
                            mime_matches(pattern, &item.mime_type)
                                && (pattern == "*/*"
                                    || shared_files::supported_mime(&item.mime_type))
                        })
                    })
            })),
        "attachment draft exceeds the flow's MIME or size limits"
    );
    let verified = manifest
        .items
        .iter()
        .enumerate()
        .map(|(index, item)| shared_files::read_item(&directory, index, item))
        .collect::<Result<Vec<_>>>()?;
    Ok(draft_id.map(|_| ShareFiles {
        manifest: bytes,
        verified,
    }))
}

pub(crate) fn read_artifact(
    run_dir: &Path,
    send: &Send,
    expected_flow: &str,
    expected_manifest: &str,
    root_plan: &str,
    producers: &BTreeSet<&str>,
) -> Result<Vec<u8>> {
    let Send::Artifact {
        artifact,
        mime_type,
    } = send
    else {
        bail!("invalid artifact share")
    };
    let directory = run_dir.join("artifacts");
    shared_files::require_directory(&directory)?;
    let suffix = if artifact == ORIGINAL_ARTIFACT {
        "bin"
    } else {
        "json"
    };
    let path = directory.join(format!("{artifact}.{suffix}"));
    let bytes = shared_files::read_regular(&path, MAX_FILE_BYTES)?;
    let metadata: trollm_core::artifacts::ArtifactMeta = serde_json::from_slice(
        &shared_files::read_regular(&trollm_core::artifacts::meta_path(&path), 4096)?,
    )?;
    ensure!(metadata.complete, "share artifact is incomplete");

    // The latest write supersedes every earlier receipt for this path, even
    // if its producer fails verification and an authored onError recovers.
    let digest = shared_files::digest(&bytes);
    let mut writing_attempt = None;
    let mut verified = false;
    let id = run_dir
        .file_name()
        .and_then(|name| name.to_str())
        .context("missing run ID")?;
    trollm_core::EventLog::visit(&run_dir.join("events.jsonl"), Some(id), |event, _| {
        let event_type = event["type"].as_str();
        let attempt = &event["attemptContext"];
        if event_type == Some("artifact_written")
            && event["path"].as_str().map(Path::new) == Some(path.as_path())
        {
            verified = false;
            writing_attempt = (event["sha256"] == digest
                && event["bytes"].as_u64() == Some(bytes.len() as u64)
                && attempt["frameDepth"] == 1
                && attempt["plan"] == root_plan
                && attempt["node"]
                    .as_str()
                    .is_some_and(|node| producers.contains(node)))
            .then(|| attempt.clone());
        } else if event_type == Some("transition")
            && event["key"] == "onVerified"
            && event["plan"] == root_plan
            && event["from"] == attempt["node"]
            && writing_attempt.as_ref() == Some(attempt)
        {
            verified = true;
        }
    })?;
    ensure!(
        verified,
        "the latest result artifact lacks a verified producer receipt"
    );
    if artifact == ORIGINAL_ARTIFACT {
        let (manifest, _) = shared_files::read_manifest(&run_dir.join("share-inputs"))?;
        ensure!(
            manifest.flow_sha256 == expected_flow
                && manifest.installation_sha256 == expected_manifest
                && manifest.items.len() == 1
                && manifest.items[0].sha256 == digest
                && (mime_type == "application/octet-stream"
                    || manifest.items[0].mime_type == *mime_type),
            "original artifact does not match the declared MIME or admitted bytes"
        );
    }
    Ok(bytes)
}
