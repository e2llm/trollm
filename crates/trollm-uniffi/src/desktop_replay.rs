//! Local Desktop receipts. These Rust embedding APIs do not expose a path,
//! capture or network policy to the web client or change the Android bridge.
use crate::{configuration::RunConfiguration, history, run, TrollmError, TrollmRuntime};
use anyhow::{ensure, Context, Result};
use serde::{Deserialize, Serialize};
use std::{fs, path::Path};
use trollm_core::{artifacts::write_private_atomic, plan::hex_sha256, recorded_tools::Recording};

const DIRECTORY: &str = "desktop-replay-pins";

/// Trusted by the local host, outside any run directory or transferred evidence.
/// The input and configuration pins come from the values admitted for execution.
/// A pending receipt cannot authorize replay.
#[derive(Serialize, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields, rename_all = "camelCase")]
pub struct ReplayPins {
    version: u8,
    pub run_id: String,
    pub flow_sha256: String,
    pub installation_sha256: String,
    pub input_sha256: String,
    pub configuration_sha256: String,
    pub models_sha256: String,
    pub source_run_id: Option<String>,
    pub source_journal_sha256: Option<String>,
    pub journal_sha256: Option<String>,
    pub report_sha256: Option<String>,
}

impl ReplayPins {
    pub fn load(base: &Path, run_id: &str) -> Result<Option<Self>> {
        history::validate_run_id(run_id)?;
        let dir = base.join(DIRECTORY);
        match fs::symlink_metadata(dir.join(run_id)) {
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => return Ok(None),
            Err(error) => return Err(error.into()),
            Ok(meta) => ensure!(meta.is_file(), "expected a private replay receipt"),
        }
        let bytes = crate::setup::read_input_evidence(&dir, run_id, 2048)?;
        let pins: Self = serde_json::from_slice(&bytes)?;
        ensure!(
            pins.version == 1
                && pins.run_id == run_id
                && pins.source_run_id.is_some() == pins.source_journal_sha256.is_some(),
            "invalid desktop replay identity"
        );
        if let Some(source) = &pins.source_run_id {
            history::validate_run_id(source)?;
            ensure!(source != run_id, "replay cannot be its own source");
        }
        Ok(Some(pins))
    }

    pub(crate) fn new(
        run_id: &str,
        flow: &str,
        installation: &str,
        input: &str,
        configuration: &RunConfiguration,
        source: Option<&Recording>,
    ) -> Result<Self> {
        Ok(Self {
            version: 1,
            run_id: run_id.to_owned(),
            flow_sha256: flow.to_owned(),
            installation_sha256: installation.to_owned(),
            input_sha256: hex_sha256(input.as_bytes()),
            configuration_sha256: hex_sha256(&serde_json::to_vec_pretty(configuration)?),
            models_sha256: hex_sha256(&serde_json::to_vec(&configuration.models)?),
            source_run_id: source.map(|r| r.run_id().to_owned()),
            source_journal_sha256: source.map(|r| r.journal_pin().to_owned()),
            journal_sha256: None,
            report_sha256: None,
        })
    }

    pub(crate) fn save(&self, base: &Path) -> Result<()> {
        write_private_atomic(
            &base.join(DIRECTORY),
            &self.run_id,
            &serde_json::to_vec(self)?,
        )?;
        Ok(())
    }

    pub(crate) fn close(mut self, base: &Path, report: Option<&str>) -> Result<()> {
        let dir = base.join("runs").join(&self.run_id);
        self.journal_sha256 = Some(Recording::journal_sha256(&dir)?);
        self.report_sha256 = report.map(|text| hex_sha256(text.as_bytes()));
        self.save(base)
    }
}

impl TrollmRuntime {
    /// Rust-only Desktop entry point. A replay has a new worker, local models,
    /// no provider and no way to select a fallback or change the saved input.
    pub fn start_exact_replay(
        &self,
        flow_sha256: String,
        installation_sha256: String,
        input: String,
        configuration: RunConfiguration,
        source: Recording,
    ) -> Result<String, TrollmError> {
        let _start = self.resume_lock.lock().unwrap();
        self.check_model_check_overlap(false)?;
        let pins = ReplayPins::load(&self.base, source.run_id())
            .and_then(|pins| pins.context("missing source receipt"))
            .map_err(TrollmError::run)?;
        if pins.source_run_id.is_some()
            || pins.journal_sha256.as_deref() != Some(source.journal_pin())
            || pins.flow_sha256 != source.entry_sha256()
            || pins.input_sha256 != hex_sha256(input.as_bytes())
            || pins.models_sha256
                != hex_sha256(
                    &serde_json::to_vec(&configuration.models)
                        .map_err(|e| TrollmError::run(e.into()))?,
                )
            || self.run_worker_active(source.run_id())
        {
            return Err(TrollmError::Run(
                "recording differs from its receipt".into(),
            ));
        }
        #[cfg(feature = "hosted")]
        if !configuration.hosted_models.is_empty() {
            return Err(TrollmError::Run("replay requires local models".into()));
        }
        let spawned = run::spawn_exact_replay(
            self.base.clone(),
            flow_sha256,
            installation_sha256,
            input,
            configuration,
            source,
        )
        .map_err(TrollmError::run)?;
        self.runs.insert(spawned.run_id.clone(), spawned.handle);
        Ok(spawned.run_id)
    }
}
