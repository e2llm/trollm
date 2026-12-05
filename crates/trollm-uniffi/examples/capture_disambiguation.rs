//! Capture the eight synthetic disambiguation requests using the bundle reader and executor.
//! A fixed placeholder response lets each task finish. It is never used as an evaluation label.

use anyhow::{ensure, Context, Result};
use serde_json::{json, Value};
use std::collections::BTreeSet;
use std::fs::{self, DirBuilder, File, OpenOptions};
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use trollm_core::{plan::hex_sha256, EventLog, Executor, RunDir, RunStatus, SlotMap};
use trollm_mcp::{policy::PolicySet, McpGateway};
use trollm_models::MockModel;
use trollm_uniffi::bundle::{
    inspect_materialized_bundle, install_bundle, BundleManifest, MANIFEST_NAME,
};

fn write_json(path: &Path, data: &impl serde::Serialize) -> Result<()> {
    let mut options = OpenOptions::new();
    options.write(true).create_new(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }
    let mut file = options.open(path)?;
    serde_json::to_writer_pretty(&mut file, data)?;
    file.write_all(b"\n")?;
    Ok(())
}

fn capture(bundle_path: &Path, expected: &str, output: &Path) -> Result<()> {
    const MAX_ARCHIVE: u64 = 128 * 1024;
    let mut bytes = Vec::new();
    let file = File::open(bundle_path)?;
    ensure!(
        file.metadata()?.is_file(),
        "expected a regular fixture archive"
    );
    file.take(MAX_ARCHIVE + 1).read_to_end(&mut bytes)?;
    ensure!(
        bytes.len() <= MAX_ARCHIVE as usize && hex_sha256(&bytes) == expected,
        "fixture archive size or digest differs"
    );
    let mut directory = DirBuilder::new();
    #[cfg(unix)]
    {
        use std::os::unix::fs::DirBuilderExt;
        directory.mode(0o700);
    }
    directory
        .create(output)
        .context("choose a new capture directory")?;
    let installed = install_bundle(output, &bytes)?;
    let manifest: BundleManifest =
        serde_json::from_slice(&fs::read(installed.bundle_dir.join(MANIFEST_NAME))?)?;
    let (plan, registry, _) = inspect_materialized_bundle(&installed.bundle_dir, &manifest)?;
    ensure!(
        plan.id == "tool-free-disambiguation"
            && plan.subflows.is_empty()
            && plan.mcp.servers.is_empty()
            && plan.mcp.policies.is_empty()
            && registry.tasks.len() == 8
            && registry
                .tasks
                .values()
                .all(|t| t.model_slot() == Some("reasoner") && t.tools.is_empty()),
        "expected the eight tool-free reasoner tasks"
    );
    let task_ids: BTreeSet<_> = registry.tasks.keys().cloned().collect();
    let run = RunDir::new(output.join("run"));
    let model = MockModel::scripted(vec!["Fixture acknowledgement."; task_ids.len()]);
    let gateway = McpGateway::new(
        vec![],
        PolicySet::default(),
        output.join("cache"),
        run.artifacts_dir(),
        None,
    )?;
    let mut executor = Executor::new(
        plan,
        registry,
        String::new(),
        SlotMap::new().with("reasoner", model),
        gateway,
        run.clone(),
    )?;
    executor.start_model_call_capture(task_ids.len(), 128 * 1024)?;
    ensure!(
        executor.run_until_blocked()? == RunStatus::Succeeded,
        "fixture run did not finish"
    );
    let capture = executor
        .take_model_call_capture()
        .context("missing capture")?;
    ensure!(
        capture.retained_calls() == task_ids.len() && capture.omitted_calls() == 0,
        "incomplete fixture capture"
    );
    let mut seen = BTreeSet::new();
    let mut selection = Vec::new();
    for event in EventLog::read_all(&run.events_path())? {
        ensure!(
            !matches!(
                event["type"].as_str(),
                Some("tool_call_intent" | "tool_call_result" | "direct_tool_step")
            ),
            "unexpected tool activity"
        );
        if event["type"] != "model_call" {
            continue;
        }
        let case = event["taskRef"]
            .as_str()
            .context("missing task reference")?;
        ensure!(
            task_ids.contains(case)
                && seen.insert(case.to_owned())
                && event["node"] == case
                && event["slot"] == "reasoner"
                && event["grammarSha256"] == Value::Null,
            "unexpected model call"
        );
        selection.push(json!({"caseId": case, "eventSeq":event["seq"]}));
    }
    ensure!(seen == task_ids, "missing case");
    write_json(&output.join("capture.json"), &capture)?;
    write_json(
        &output.join("requests.json"),
        &json!({"format":"trollm.replay-requests.v1", "cases":selection}),
    )?;
    // The journal itself pins the plan. This local fixture also records the archive and
    // materialized task registry it actually executed so the two boundaries are explicit.
    write_json(
        &output.join("origin.json"),
        &json!({
            "format": "trollm.disambiguation-capture-origin.v1",
            "sourceKind": "scripted-fixture",
            "runId": run.run_id(),
            "archiveSha256": installed.archive_sha256,
            "installationSha256": installed.installation_sha256,
            "entryFlowSha256": installed.flow_sha256,
            "taskRegistrySha256": hex_sha256(&fs::read(installed.bundle_dir.join(manifest.task_registry))?),
            "journalSha256": hex_sha256(&fs::read(run.events_path())?),
            "captureSha256": hex_sha256(&fs::read(output.join("capture.json"))?),
            "requestsSha256": hex_sha256(&fs::read(output.join("requests.json"))?),
            "captured": task_ids.len()
        }),
    )?;
    println!(
        "Captured {} fixture requests from archive {}.",
        task_ids.len(),
        installed.archive_sha256
    );
    Ok(())
}

fn main() -> Result<()> {
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    ensure!(
        args.len() == 3,
        "usage: capture_disambiguation FLOW_TAR EXPECTED_SHA256 NEW_OUTPUT_DIR"
    );
    capture(
        &PathBuf::from(&args[0]),
        args[1].to_str().context("invalid digest")?,
        &PathBuf::from(&args[2]),
    )
}
