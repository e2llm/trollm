//! Export of a closed native recording through an explicit local owner action.

use std::path::PathBuf;
use std::sync::Arc;
use trollm_core::recorded_tools::{Recording, RecordingExport};

use crate::{history, RunPhaseApi, TrollmError, TrollmRuntime};

#[derive(uniffi::Record)]
pub struct ToolRecordingExportEntry {
    pub name: String,
    pub byte_count: u64,
    pub sha256: String,
}

#[derive(uniffi::Record)]
pub struct ToolRecordingCallInfo {
    pub sequence: u64,
    pub tool: String,
    pub request_available: bool,
    pub result_available: bool,
    pub omitted_reason: Option<String>,
}

#[derive(uniffi::Record)]
pub struct ToolRecordingPreviewText {
    pub text: Option<String>,
    pub byte_count: u64,
    pub truncated: bool,
    pub binary: bool,
}

impl From<trollm_core::recorded_tools::RecordingPreviewText> for ToolRecordingPreviewText {
    fn from(preview: trollm_core::recorded_tools::RecordingPreviewText) -> Self {
        Self {
            text: preview.text,
            byte_count: preview.byte_count,
            truncated: preview.truncated,
            binary: preview.binary,
        }
    }
}

#[derive(uniffi::Record)]
pub struct ToolRecordingArtifactInfo {
    pub name: String,
    pub byte_count: u64,
}

#[derive(uniffi::Record)]
pub struct ToolRecordingCallPreview {
    pub arguments: Option<ToolRecordingPreviewText>,
    pub result: Option<ToolRecordingPreviewText>,
    pub artifacts: Vec<ToolRecordingArtifactInfo>,
}

#[derive(uniffi::Object)]
pub struct ToolRecordingExport {
    recording: RecordingExport,
}

#[uniffi::export(callback_interface)]
pub trait ToolRecordingExportSink: Send + Sync {
    /// Stage these unverified bytes privately. The final length and SHA-256
    /// checks occur after the last callback. Discard staged output if any
    /// entry fails or is cancelled. Return false to stop the current copy.
    /// Chunks are at most 64 KiB.
    fn write_chunk(&self, chunk: Vec<u8>) -> bool;
}

#[uniffi::export]
impl ToolRecordingExport {
    pub fn entries(&self) -> Vec<ToolRecordingExportEntry> {
        self.recording
            .entries()
            .iter()
            .map(|entry| ToolRecordingExportEntry {
                name: entry.name.clone(),
                byte_count: entry.byte_count,
                sha256: entry.sha256.clone(),
            })
            .collect()
    }

    /// Metadata only. Reveal private content deliberately, one call at a time.
    pub fn calls(&self) -> Vec<ToolRecordingCallInfo> {
        self.recording
            .calls()
            .iter()
            .map(|call| ToolRecordingCallInfo {
                sequence: call.sequence,
                tool: call.tool.clone(),
                request_available: call.request_available,
                result_available: call.result_sequence.is_some(),
                omitted_reason: call.omitted_reason.clone(),
            })
            .collect()
    }

    pub fn omitted_rows(&self) -> u32 {
        self.recording.omitted_rows().try_into().unwrap_or(u32::MAX)
    }

    pub fn reveal_call(&self, sequence: u64) -> Result<ToolRecordingCallPreview, TrollmError> {
        let preview = self.recording.preview_call(sequence).map_err(|_| {
            TrollmError::Io("The tool recording could not be verified for preview.".into())
        })?;
        Ok(ToolRecordingCallPreview {
            arguments: preview.arguments.map(Into::into),
            result: preview.result.map(Into::into),
            artifacts: preview
                .artifacts
                .into_iter()
                .map(|artifact| ToolRecordingArtifactInfo {
                    name: artifact.name,
                    byte_count: artifact.byte_count,
                })
                .collect(),
        })
    }

    pub fn reveal_artifact(
        &self,
        sequence: u64,
        index: u32,
    ) -> Result<ToolRecordingPreviewText, TrollmError> {
        self.recording
            .preview_artifact(sequence, index as usize)
            .map(Into::into)
            .map_err(|_| {
                TrollmError::Io("The tool recording could not be verified for preview.".into())
            })
    }

    /// Recheck every reviewed entry after writing a private staged archive.
    /// The caller may publish only if this and all stream calls succeed.
    pub fn verify_entries(&self) -> Result<(), TrollmError> {
        self.recording.verify_entries().map_err(|_| {
            TrollmError::Io("The tool recording changed. Review it again before saving.".into())
        })
    }

    /// The sink must write only into private staging. It may receive the last
    /// chunk before verification fails. Delete staging on any failed check,
    /// cancellation or sink error; publish only after every stream_entry call
    /// and the final verify_entries check succeed.
    pub fn stream_entry(
        &self,
        index: u32,
        sink: Box<dyn ToolRecordingExportSink>,
    ) -> Result<(), TrollmError> {
        self.recording
            .stream_entry(index as usize, |chunk| {
                anyhow::ensure!(
                    sink.write_chunk(chunk.to_vec()),
                    "recording export was stopped"
                );
                Ok(())
            })
            .map_err(|_| {
                TrollmError::Io("The recording changed or could not be read while saving.".into())
            })
    }
}

impl TrollmRuntime {
    fn closed_recording_path(&self, run_id: &str) -> Result<Option<PathBuf>, TrollmError> {
        history::validate_run_id(run_id)?;
        let status = self.poll_status(run_id.to_owned())?;
        if status.worker_active
            || !matches!(
                status.phase,
                RunPhaseApi::Succeeded | RunPhaseApi::Failed { .. }
            )
        {
            return Ok(None);
        }
        let path = self.base.join("runs").join(run_id);
        Recording::is_closed(&path, run_id)
            .map(|closed| closed.then_some(path))
            .map_err(|_| TrollmError::Io("The tool recording journal could not be checked.".into()))
    }
}

#[uniffi::export]
impl TrollmRuntime {
    /// Eligibility only. Review validates the full recording before it is saved.
    pub fn tool_recording_available(&self, run_id: String) -> Result<bool, TrollmError> {
        Ok(self.closed_recording_path(&run_id)?.is_some())
    }

    pub fn prepare_tool_recording_export(
        &self,
        run_id: String,
        reviewed_journal_sha256: Option<String>,
    ) -> Result<Arc<ToolRecordingExport>, TrollmError> {
        let path = self.closed_recording_path(&run_id)?.ok_or_else(|| {
            TrollmError::Run("This run has no closed tool recording to save.".into())
        })?;
        let load = || {
            let pin = match reviewed_journal_sha256 {
                Some(pin) => pin,
                None => Recording::journal_sha256(&path)?,
            };
            let recording = Recording::load(&path, &pin)?.into_export();
            anyhow::ensure!(
                recording.run_id() == run_id,
                "run recording identity changed"
            );
            Ok::<_, anyhow::Error>(recording)
        };
        let recording = load().map_err(|_| {
            TrollmError::Io("The tool recording failed its integrity check.".into())
        })?;
        Ok(Arc::new(ToolRecordingExport { recording }))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{fs, path::Path, sync::Mutex};
    use trollm_core::{ExecutionPlan, Executor, RunDir, RunStatus, SlotMap, TaskRegistry};
    use trollm_mcp::{McpGateway, PolicySet};
    use trollm_models::MockModel;

    fn closed_run(runtime: &TrollmRuntime, record: bool) -> RunDir {
        let repository = Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
        let run = RunDir::under(&runtime.base);
        let plan = ExecutionPlan::from_yaml_file(
            &repository.join("flows/examples/direct-calculation.flow.yaml"),
        )
        .unwrap();
        let tasks = TaskRegistry::from_yaml_file(
            &repository.join("flows/tasks/direct-calculation.tasks.yaml"),
        )
        .unwrap();
        let policies =
            PolicySet::from_yaml_value(&serde_yaml::to_value(&plan.mcp.policies).unwrap()).unwrap();
        let gateway = McpGateway::new(
            vec![],
            policies,
            run.path().join("cache"),
            run.artifacts_dir(),
            None,
        )
        .unwrap();
        let mut executor = Executor::new(
            plan,
            tasks,
            r#"{"left":"39.99","right":"40.10","budget":"80"}"#.into(),
            SlotMap::<MockModel>::new(),
            gateway,
            run.clone(),
        )
        .unwrap();
        if record {
            executor.enable_tool_recording().unwrap();
        }
        assert_eq!(executor.run_until_blocked().unwrap(), RunStatus::Succeeded);
        run
    }

    struct Copy(Arc<Mutex<Vec<u8>>>);

    impl ToolRecordingExportSink for Copy {
        fn write_chunk(&self, chunk: Vec<u8>) -> bool {
            assert!(!chunk.is_empty() && chunk.len() <= 64 * 1024);
            self.0.lock().unwrap().extend(chunk);
            true
        }
    }

    #[test]
    fn export_reopens_as_the_same_recording_and_excludes_unlinked_files() {
        let temp = std::env::temp_dir().join(format!("recording-export-{}", uuid::Uuid::new_v4()));
        let runtime = TrollmRuntime::new(temp.to_str().unwrap().into(), None).unwrap();
        let original = closed_run(&runtime, true);
        fs::write(
            original.path().join("configuration.json"),
            "fixture private config",
        )
        .unwrap();
        fs::write(
            original.path().join("tool-recording/unlinked.json"),
            "fixture private sidecar",
        )
        .unwrap();
        let run_id = original.run_id().to_owned();
        assert!(runtime.tool_recording_available(run_id.clone()).unwrap());
        let export = runtime
            .prepare_tool_recording_export(run_id.clone(), None)
            .unwrap();
        let entries = export.entries();
        let pin = &entries[0].sha256;
        assert_eq!(entries[0].name, "events.jsonl");
        assert_eq!(pin, &Recording::journal_sha256(original.path()).unwrap());
        assert!(runtime
            .prepare_tool_recording_export(run_id.clone(), Some("0".repeat(64)))
            .is_err());
        let extracted = temp.join("extracted");
        fs::create_dir_all(extracted.join("tool-recording")).unwrap();
        for (index, entry) in entries.iter().enumerate() {
            assert!(!entry.name.contains("configuration") && !entry.name.contains("unlinked"));
            let bytes = Arc::new(Mutex::new(Vec::new()));
            export
                .stream_entry(index as u32, Box::new(Copy(bytes.clone())))
                .unwrap();
            let bytes = bytes.lock().unwrap();
            assert_eq!(bytes.len() as u64, entry.byte_count);
            assert_eq!(trollm_core::plan::hex_sha256(&bytes), entry.sha256);
            fs::write(extracted.join(&entry.name), &*bytes).unwrap();
        }
        let verified = Recording::load(&extracted, pin).unwrap().summary();
        assert_eq!(verified["sourceRunId"], run_id);
        assert_eq!(verified["completeResults"], 2);

        let changed = original.path().join(&entries[1].name);
        let mut contents = fs::read(&changed).unwrap();
        #[cfg(unix)]
        {
            let outside = temp.join("outside-recording");
            fs::write(&outside, &contents).unwrap();
            fs::remove_file(&changed).unwrap();
            std::os::unix::fs::symlink(outside, &changed).unwrap();
            let received = Arc::new(Mutex::new(Vec::new()));
            assert!(export
                .stream_entry(1, Box::new(Copy(received.clone())))
                .is_err());
            assert!(received.lock().unwrap().is_empty());
            assert!(runtime
                .prepare_tool_recording_export(run_id.clone(), Some(pin.clone()))
                .is_err());
            fs::remove_file(&changed).unwrap();
        }
        contents[0] ^= 1;
        fs::write(changed, contents).unwrap();
        assert!(export
            .stream_entry(1, Box::new(Copy(Arc::default())))
            .is_err());
        assert!(runtime
            .prepare_tool_recording_export(run_id, Some(pin.clone()))
            .is_err());
        fs::remove_dir_all(temp).unwrap();
    }

    #[test]
    fn reveal_verified_original_arguments_results_and_artifacts_then_refuse_tampering() {
        let temp = std::env::temp_dir().join(format!("recording-preview-{}", uuid::Uuid::new_v4()));
        let runtime = TrollmRuntime::new(temp.to_str().unwrap().into(), None).unwrap();
        let run = closed_run(&runtime, true);
        let export = runtime
            .prepare_tool_recording_export(run.run_id().into(), None)
            .unwrap();
        let calls = export.calls();
        assert_eq!(calls.len(), 2);
        assert_eq!(calls[0].tool, "local.calculate");
        assert!(calls[0].request_available && calls[0].result_available);
        let preview = export.reveal_call(calls[0].sequence).unwrap();
        let arguments: serde_json::Value =
            serde_json::from_str(&preview.arguments.unwrap().text.unwrap()).unwrap();
        assert_eq!(
            arguments,
            serde_json::json!({"operation":"add","left":"39.99","right":"40.10"})
        );
        let result: serde_json::Value =
            serde_json::from_str(&preview.result.unwrap().text.unwrap()).unwrap();
        assert_eq!(result["result"], "80.09");
        assert_eq!(preview.artifacts.len(), 1);
        let artifact = export.reveal_artifact(calls[0].sequence, 0).unwrap();
        assert!(!artifact.binary && !artifact.truncated);
        let artifact: serde_json::Value = serde_json::from_str(&artifact.text.unwrap()).unwrap();
        assert_eq!(artifact["result"], "80.09");
        export.verify_entries().unwrap();

        let entry = export
            .entries()
            .into_iter()
            .find(|entry| entry.name.ends_with(".request.json"))
            .unwrap();
        let path = run.path().join(entry.name);
        let mut changed = fs::read(&path).unwrap();
        let last = changed.len() - 1;
        changed[last] ^= 1;
        fs::write(path, changed).unwrap();
        assert!(export.reveal_call(calls[0].sequence).is_err());
        assert!(export.verify_entries().is_err());
        fs::remove_dir_all(temp).unwrap();
    }

    #[test]
    fn unrecorded_and_incomplete_runs_do_not_offer_an_export() {
        let temp = std::env::temp_dir().join(format!("recording-export-{}", uuid::Uuid::new_v4()));
        let runtime = TrollmRuntime::new(temp.to_str().unwrap().into(), None).unwrap();
        let ordinary = closed_run(&runtime, false);
        let ordinary_id = ordinary.run_id().to_owned();
        assert!(!runtime
            .tool_recording_available(ordinary_id.clone())
            .unwrap());
        assert!(runtime
            .prepare_tool_recording_export(ordinary_id, None)
            .is_err());

        let incomplete = closed_run(&runtime, true);
        let bytes = fs::read_to_string(incomplete.events_path()).unwrap();
        let last = bytes.trim_end_matches('\n').rfind('\n').unwrap();
        fs::write(incomplete.events_path(), &bytes[..=last]).unwrap();
        let incomplete_id = incomplete.run_id().to_owned();
        assert!(!runtime
            .tool_recording_available(incomplete_id.clone())
            .unwrap());
        assert!(runtime
            .prepare_tool_recording_export(incomplete_id, None)
            .is_err());
        fs::remove_dir_all(temp).unwrap();
    }
}
