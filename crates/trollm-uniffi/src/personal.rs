//! Presentation choices for locally imported Flow Editor copies. Only the first
//! revision becomes active on install. Changing a selection never changes a pin,
//! the source connector, setup overrides, single-flow mode or a saved run.
use crate::{bundle::InstallOutcome, TrollmError, TrollmRuntime};
use anyhow::{ensure, Result};
use serde::{Deserialize, Serialize};
use std::{
    collections::{BTreeMap, BTreeSet},
    fs,
    io::ErrorKind,
};
use trollm_flow::editor;

const DIRECTORY: &str = "personal-revisions";

#[derive(Debug, Clone, Serialize, uniffi::Record)]
#[serde(rename_all = "camelCase")]
pub struct PersonalRevision {
    pub flow_id: String,
    pub flow_sha256: String,
    pub installation_sha256: String,
    pub version: u32,
    pub active: bool,
}

#[derive(Default, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Choices {
    active: String,
    // Root digest -> manifest digest. Flow names and version numbers are
    // display data, never an authorization or a unique revision identity.
    pins: BTreeMap<String, String>,
}

impl TrollmRuntime {
    fn read_choices(&self, id: &str) -> Result<Choices> {
        ensure!(editor::personal_id(id), "invalid personal flow id");
        let bytes = match fs::read(self.base.join(DIRECTORY).join(id)) {
            Ok(bytes) => bytes,
            Err(e) if e.kind() == ErrorKind::NotFound => return Ok(Choices::default()),
            Err(e) => return Err(e.into()),
        };
        let choices: Choices = serde_json::from_slice(&bytes)?;
        ensure!(
            choices.pins.contains_key(&choices.active),
            "invalid active revision"
        );
        Ok(choices)
    }

    fn save_choices(&self, id: &str, choices: &Choices) -> Result<()> {
        trollm_core::artifacts::write_private_atomic(
            &self.base.join(DIRECTORY),
            id,
            &serde_json::to_vec(choices)?,
        )?;
        Ok(())
    }

    pub(crate) fn register_personal(&self, installed: &InstallOutcome, bytes: &[u8]) -> Result<()> {
        let id = &installed.flow_id;
        if !editor::personal_id(id)
            || !editor::open(bytes)
                .is_ok_and(|doc| doc.personal && doc.revision == installed.installation_sha256)
        {
            return Ok(());
        }
        let mut choices = self.read_choices(id)?;
        if choices.pins.is_empty() {
            choices.active.clone_from(&installed.flow_sha256);
        }
        choices.pins.insert(
            installed.flow_sha256.clone(),
            installed.installation_sha256.clone(),
        );
        self.save_choices(id, &choices)
    }
}

#[uniffi::export]
impl TrollmRuntime {
    /// The complete installed list stays available for run history. Group only
    /// editor-validated revisions, never arbitrary flows with a matching ID.
    pub fn personal_revisions(&self) -> Result<Vec<PersonalRevision>, TrollmError> {
        let mut choices = BTreeMap::new();
        let mut out = Vec::new();
        for flow in self.list_flows()? {
            if !editor::personal_id(&flow.id) {
                continue;
            }
            if !choices.contains_key(&flow.id) {
                choices.insert(
                    flow.id.clone(),
                    self.read_choices(&flow.id).map_err(TrollmError::bundle)?,
                );
            }
            let group = &choices[&flow.id];
            if let Some(digest) = group.pins.get(&flow.sha256) {
                out.push(PersonalRevision {
                    flow_id: flow.id,
                    version: flow.version,
                    active: group.active == flow.sha256,
                    flow_sha256: flow.sha256,
                    installation_sha256: digest.clone(),
                });
            }
        }
        Ok(out)
    }

    /// For the library and Android incoming shares. Explicit pins bypass this
    /// presentation filter when opening a previous run or a selected flow.
    pub fn active_flows(&self) -> Result<Vec<crate::FlowInfo>, TrollmError> {
        let inactive: BTreeSet<_> = self
            .personal_revisions()?
            .into_iter()
            .filter(|r| !r.active)
            .map(|r| r.flow_sha256)
            .collect();
        Ok(self
            .list_flows()?
            .into_iter()
            .filter(|f| !inactive.contains(&f.sha256))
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
        let (plan, _) = crate::bundle::inspect_installed_flow(&self.base, &flow_sha256, None)
            .map_err(TrollmError::bundle)?;
        let mut choices = self.read_choices(&plan.id).map_err(TrollmError::bundle)?;
        if choices.pins.get(&flow_sha256) != Some(&installation_sha256)
            || self.flow_installation_sha256(flow_sha256.clone())? != installation_sha256
        {
            return Err(TrollmError::Bundle(
                "This revision is no longer installed.".into(),
            ));
        }
        choices.active = flow_sha256;
        self.save_choices(&plan.id, &choices)
            .map_err(TrollmError::bundle)
    }
}
