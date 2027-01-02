//! Workstation entry point for recording and replaying ordinary authored flows.

use anyhow::{bail, ensure, Context, Result};
use serde_json::{json, Value};
use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::sync::Arc;
use trollm_core::recorded_tools::{
    RecordedGateway, Recording, ReplayOptions, COMPARISON_FORMAT, FORMAT,
};
use trollm_core::{EventLog, ExecutionPlan, Executor, RunDir, RunStatus, SlotMap, TaskRegistry};
use trollm_flow::tar::{MAX_BUNDLE_BYTES, MAX_BUNDLE_ENTRIES, MAX_MEMBER_BYTES};
use trollm_mcp::{canonical_mcp_endpoint, McpGateway, PolicySet, ServerConfig, ToolGateway};
use trollm_models::{GenerateRequest, GenerateResponse, MockModel, ModelCallTiming, ModelSlot};

const EXAMPLE: &str = "trollm-recorded-flow record --flow flows/examples/direct-calculation.flow.yaml --tasks flows/tasks/direct-calculation.tasks.yaml --input amounts.json --work ./private-work";
const USAGE: &str = "\
Usage:
  trollm-recorded-flow inspect --source DIR --journal-sha256 HEX
  trollm-recorded-flow compare --source DIR --journal-sha256 HEX --replay-dir DIR --replay-sha256 HEX
  trollm-recorded-flow record --flow FILE --tasks FILE --input FILE --work DIR [options]
  trollm-recorded-flow replay --source DIR --journal-sha256 HEX --flow FILE --tasks FILE --input FILE --work DIR [options]

Options:
  --gguf SLOT=SHA256@FILE         Local model file and SHA-256 (requires the llama feature)
  --scripted FILE                 Synthetic model replies (JSON object of slot to response array)
  --reuse-previous                Reuse a unique prior result for changed arguments
  --use-previous SERVER.TOOL=SEQ  Select an original result occurrence for changed arguments
  --live-tool SERVER.TOOL         Allow a live read on new, changed or exhausted calls
  --live-mutation SERVER.TOOL     Allow a live write even after a historical read
  --server ALIAS=HTTPS_URL        Approve the plan's exact remote endpoint for this execution
  --bearer ALIAS=ENV_NAME         Read authorization for the approved endpoint from this environment variable
  --anonymous ALIAS               Explicitly authorize access without a bearer

Read UTF-8 files. Supply a plain input or JSON object for bound fields.
Use only trusted local plans, registries and prompts. Maximum 32 MiB per text
file, 64 MiB of flow sources in total. No model downloads or implicit credentials.
Record runs ordinary tools and saves private evidence. Replay runs models again
in a fresh directory and uses exact recorded results unless explicitly changed.
Live options may contact external services or modify data. Inspect and compare
read pinned evidence only. Compare accepts exact replays, including failed runs.

One JSON result on stdout. Exit 0 for success, 1 for a run that did not
succeed, 2 for option, evidence, setup, execution or output errors.
Use --help or --version offline.
";

fn print_result(text: &str) -> Result<()> {
    let mut output = std::io::stdout().lock();
    writeln!(output, "{text}")
        .and_then(|_| output.flush())
        .context("stdout failed. Check saved runs before attempting another execution")
}

fn print_json(result: &Value) -> Result<()> {
    print_result(&serde_json::to_string_pretty(result)?)
}

fn read_file(path: &Path, maximum: u64) -> Result<Vec<u8>> {
    ensure!(fs::metadata(path)?.is_file(), "expected a regular file");
    let mut bytes = Vec::new();
    fs::File::open(path)?
        .take(maximum + 1)
        .read_to_end(&mut bytes)?;
    ensure!(
        bytes.len() as u64 <= maximum,
        "file exceeds the input or source limit"
    );
    Ok(bytes)
}

fn read_sources(flow: &Path, tasks: &Path) -> Result<(ExecutionPlan, TaskRegistry)> {
    let mut remaining = MAX_BUNDLE_BYTES;
    let mut files = 0usize;
    let mut read = |path: &Path, depth| -> Result<Vec<u8>> {
        files += 1;
        ensure!(
            depth <= 32 && files <= MAX_BUNDLE_ENTRIES,
            "too many nested sources"
        );
        let bytes = read_file(path, MAX_MEMBER_BYTES.min(remaining))?;
        remaining -= bytes.len() as u64;
        Ok(bytes)
    };
    let plan = ExecutionPlan::from_yaml_files_with(flow, &mut read)
        .context("check --flow and its referenced subflows, YAML and size limits")?;
    let base = tasks.parent().context("invalid registry path")?;
    let bytes = read(tasks, 0).context("check --tasks and its file size")?;
    let registry = TaskRegistry::from_yaml_str(
        std::str::from_utf8(&bytes).context("expected UTF-8 tasks")?,
        base,
    )
    .context("check the task registry YAML and completion rules")?;
    let prompts: BTreeSet<_> = registry
        .tasks
        .values()
        .filter_map(|task| task.prompt_path())
        .collect();
    for prompt in prompts {
        let data = read(&base.join(prompt), 0)
            .context("check referenced prompts relative to the task registry and their size")?;
        std::str::from_utf8(&data).context("expected UTF-8 prompts")?;
    }
    Ok((plan, registry))
}

#[derive(Default)]
struct Args {
    command: String,
    source: Option<PathBuf>,
    journal_sha256: Option<String>,
    replay_dir: Option<PathBuf>,
    replay_pin: Option<String>,
    flow: Option<PathBuf>,
    tasks: Option<PathBuf>,
    input: Option<PathBuf>,
    work: Option<PathBuf>,
    scripted: Option<PathBuf>,
    gguf: BTreeMap<String, String>,
    servers: BTreeMap<String, String>,
    bearer: BTreeMap<String, String>,
    anonymous: BTreeSet<String>,
    replay: ReplayOptions,
}

fn set<T>(target: &mut Option<T>, value: T, flag: &str) -> Result<()> {
    ensure!(target.replace(value).is_none(), "duplicate {flag}");
    Ok(())
}

fn assign<T>(
    target: &mut BTreeMap<String, T>,
    spec: &str,
    flag: &str,
    parse: impl FnOnce(&str) -> Result<T>,
) -> Result<()> {
    let (key, value) = spec.split_once('=').context("expected NAME=VALUE")?;
    ensure!(
        !key.is_empty() && !value.is_empty(),
        "expected nonempty NAME=VALUE"
    );
    ensure!(
        target.insert(key.to_owned(), parse(value)?).is_none(),
        "duplicate {flag} assignment"
    );
    Ok(())
}

impl Args {
    fn parse(command: String, mut values: impl Iterator<Item = String>) -> Result<Self> {
        ensure!(
            matches!(
                command.as_str(),
                "record" | "replay" | "inspect" | "compare"
            ),
            "unknown command"
        );
        let mut args = Self {
            command,
            ..Self::default()
        };
        while let Some(flag) = values.next() {
            if args.command == "compare" {
                ensure!(
                    matches!(
                        flag.as_str(),
                        "--source" | "--journal-sha256" | "--replay-dir" | "--replay-sha256"
                    ),
                    "comparison accepts only two directories and their pins"
                );
            }
            if args.command == "inspect" {
                ensure!(
                    matches!(flag.as_str(), "--source" | "--journal-sha256"),
                    "unknown inspect option"
                );
            }
            if args.command != "replay" {
                ensure!(
                    !matches!(
                        flag.as_str(),
                        "--reuse-previous" | "--use-previous" | "--live-tool" | "--live-mutation"
                    ),
                    "replay policy options require replay"
                );
            }
            if flag == "--reuse-previous" {
                ensure!(!args.replay.reuse_previous, "duplicate --reuse-previous");
                args.replay.reuse_previous = true;
                continue;
            }
            let value = values
                .next()
                .filter(|v| !v.is_empty() && !v.starts_with("--"))
                .context("expected an option followed by its value")?;
            match flag.as_str() {
                "--source" => set(&mut args.source, value.into(), &flag)?,
                "--journal-sha256" => set(&mut args.journal_sha256, value, &flag)?,
                "--replay-dir" if args.command == "compare" => {
                    set(&mut args.replay_dir, value.into(), &flag)?
                }
                "--replay-sha256" if args.command == "compare" => {
                    set(&mut args.replay_pin, value, &flag)?
                }
                "--flow" => set(&mut args.flow, value.into(), &flag)?,
                "--tasks" => set(&mut args.tasks, value.into(), &flag)?,
                "--input" => set(&mut args.input, value.into(), &flag)?,
                "--work" => set(&mut args.work, value.into(), &flag)?,
                "--scripted" => set(&mut args.scripted, value.into(), &flag)?,
                "--gguf" => assign(&mut args.gguf, &value, &flag, |v| Ok(v.to_owned()))?,
                "--server" => assign(&mut args.servers, &value, &flag, |v| Ok(v.to_owned()))?,
                "--bearer" => assign(&mut args.bearer, &value, &flag, |v| Ok(v.to_owned()))?,
                "--anonymous" => {
                    ensure!(args.anonymous.insert(value), "duplicate --anonymous");
                }
                "--live-tool" => {
                    ensure!(
                        args.replay.live_tools.insert(value),
                        "duplicate --live-tool"
                    );
                }
                "--live-mutation" => {
                    ensure!(
                        args.replay.live_mutations.insert(value),
                        "duplicate --live-mutation"
                    );
                }
                "--use-previous" => {
                    assign(&mut args.replay.previous_by_tool, &value, &flag, |v| {
                        let seq = v.parse().context("expected a positive result sequence")?;
                        ensure!(seq > 0, "expected a positive result sequence");
                        Ok(seq)
                    })?
                }
                _ => bail!("unknown option. Check --help"),
            }
        }
        ensure!(
            args.command != "record" || (args.source.is_none() && args.journal_sha256.is_none()),
            "record creates new evidence and takes no source options"
        );
        ensure!(
            args.replay
                .live_tools
                .is_disjoint(&args.replay.live_mutations),
            "choose a read or mutation for each live tool"
        );
        ensure!(
            args.replay
                .previous_by_tool
                .keys()
                .all(|name| !args.replay.live_mutations.contains(name)),
            "choose previous-result reuse or live mutation for each tool"
        );
        Ok(args)
    }
}

enum Slot {
    Scripted(MockModel),
    #[cfg(feature = "llama")]
    Local(trollm_models::llama::LlamaCppSlot),
}

impl ModelSlot for Slot {
    fn generate(&mut self, req: GenerateRequest) -> Result<GenerateResponse> {
        self.generate_with_timing(req, None)
    }

    fn generate_with_timing(
        &mut self,
        req: GenerateRequest,
        observer: Option<&mut ModelCallTiming>,
    ) -> Result<GenerateResponse> {
        match self {
            Self::Scripted(model) => model.generate_with_timing(req, observer),
            #[cfg(feature = "llama")]
            Self::Local(model) => model.generate_with_timing(req, observer),
        }
    }
}

fn models(plan: &ExecutionPlan, args: &Args) -> Result<SlotMap<Slot>> {
    fn required_slots(plan: &ExecutionPlan, slots: &mut BTreeMap<String, u32>) {
        for (name, declaration) in &plan.models {
            let context = slots.entry(name.clone()).or_insert(0);
            *context = (*context).max(declaration.ctx);
        }
        for child in plan.subflows.values() {
            required_slots(child, slots);
        }
    }
    let mut required = BTreeMap::new();
    required_slots(plan, &mut required);
    let mut slots = SlotMap::new();
    if let Some(path) = &args.scripted {
        ensure!(args.gguf.is_empty(), "choose scripted models or GGUF files");
        let mut script: BTreeMap<String, Vec<String>> = serde_json::from_slice(
            &read_file(path, MAX_MEMBER_BYTES).context("check --scripted and its file size")?,
        )
        .map_err(|_| anyhow::anyhow!("invalid scripted reply file"))?;
        for name in required.keys() {
            let replies = script
                .remove(name)
                .context("scripted replies must include every model slot")?;
            slots.insert(name.clone(), Slot::Scripted(MockModel::scripted(replies)));
        }
        ensure!(
            script.is_empty(),
            "scripted file contains an unused model slot"
        );
    } else {
        ensure!(
            args.gguf.len() == required.len(),
            "provide one pinned --gguf for each declared slot"
        );
        for (name, context) in required {
            slots.insert(
                name.clone(),
                native_model(
                    args.gguf
                        .get(&name)
                        .context("missing declared model slot")?,
                    context,
                )?,
            );
        }
    }
    Ok(slots)
}

#[cfg(not(feature = "llama"))]
fn native_model(_spec: &str, _context: u32) -> Result<Slot> {
    bail!("rebuild trollm-recorded-flow with the llama feature to use local GGUF models")
}

#[cfg(feature = "llama")]
fn native_model(spec: &str, context: u32) -> Result<Slot> {
    use sha2::{Digest, Sha256};
    let (pin, path) = spec
        .split_once('@')
        .context("expected SHA256@FILE for --gguf")?;
    let path = Path::new(path);
    ensure!(
        path.is_file() && pin.len() == 64 && pin.bytes().all(|b| b.is_ascii_hexdigit()),
        "expected a regular local file and a SHA-256 pin"
    );
    let mut model = fs::File::open(path).context("opening local model")?;
    let mut hash = Sha256::new();
    std::io::copy(&mut model, &mut hash)?;
    ensure!(
        format!("{:x}", hash.finalize()) == pin,
        "local model does not match its SHA-256"
    );
    Ok(Slot::Local(
        trollm_models::llama::LlamaCppSlot::new(path, context)
            .context("check the pinned model and its context size")?,
    ))
}

fn servers(plan: &ExecutionPlan, args: &Args) -> Result<Vec<ServerConfig>> {
    let names: BTreeSet<&str> = if args.command == "record" {
        plan.mcp
            .servers
            .iter()
            .map(|server| server.name.as_str())
            .collect()
    } else {
        args.replay
            .live_tools
            .union(&args.replay.live_mutations)
            .map(|tool| {
                let (server, name) = tool
                    .split_once('.')
                    .context("live tool must use server.tool")?;
                ensure!(
                    !server.is_empty() && !name.is_empty() && server != "flow",
                    "invalid live tool"
                );
                Ok(server)
            })
            .collect::<Result<_>>()?
    };
    let mut found = Vec::new();
    for alias in names.into_iter().filter(|alias| *alias != "local") {
        let declaration = plan
            .mcp
            .servers
            .iter()
            .find(|server| server.name == alias)
            .context("live tool's server is absent from the plan")?;
        let approved = args
            .servers
            .get(alias)
            .context("live remote requires explicit --server ALIAS=HTTPS_URL")?;
        let approved = canonical_mcp_endpoint(approved).context("invalid approved MCP endpoint")?;
        ensure!(
            canonical_mcp_endpoint(&declaration.url).context("invalid plan MCP endpoint")?
                == approved,
            "approved server does not match the plan endpoint"
        );
        let mut server = ServerConfig::new(alias, approved);
        match (args.bearer.get(alias), args.anonymous.contains(alias)) {
            (Some(variable), false) => {
                ensure!(
                    variable
                        .bytes()
                        .all(|b| b.is_ascii_alphanumeric() || b == b'_'),
                    "invalid bearer environment variable name"
                );
                let token = std::env::var(variable)
                    .context("approved bearer environment variable is unavailable")?;
                ensure!(
                    !token.trim().is_empty(),
                    "approved bearer environment variable is empty"
                );
                server = server.with_grant_token_getter(Arc::new(move || Some(token.clone())));
            }
            (None, true) => {}
            _ => bail!("live remote requires exactly one of --bearer or --anonymous"),
        }
        found.push(server);
    }
    ensure!(
        found.len() == args.servers.len()
            && args.bearer.len() + args.anonymous.len() == found.len(),
        "unused remote authorization or endpoint options"
    );
    Ok(found)
}

fn make_run(work: &Path) -> Result<RunDir> {
    fs::create_dir_all(work)?;
    let run = RunDir::under(&work.canonicalize()?);
    fs::create_dir_all(run.path().parent().context("missing runs directory")?)?;
    let mut builder = fs::DirBuilder::new();
    #[cfg(unix)]
    {
        use std::os::unix::fs::DirBuilderExt;
        builder.mode(0o700);
    }
    builder.create(run.path())?;
    Ok(run)
}

fn drive<G: ToolGateway>(
    plan: ExecutionPlan,
    registry: TaskRegistry,
    input: String,
    models: SlotMap<Slot>,
    gateway: G,
    run: RunDir,
    capturing: bool,
) -> Result<bool> {
    let mut executor = Executor::new(plan, registry, input, models, gateway, run.clone())
        .context("check the flow, registry, grants and output directory")?;
    if capturing {
        executor.enable_tool_recording()?;
    }
    let status = executor
        .run_until_blocked()
        .context("execution stopped. Check private run history before retrying")?;
    let events = EventLog::read_all(&run.events_path())
        .context("check the saved journal before retrying")?;
    let count =
        |predicate: fn(&Value) -> bool| events.iter().filter(|event| predicate(event)).count();
    let summary = json!({
        "runId": run.run_id(),
        "runDirectory": run.path(),
        "status": match status {
            RunStatus::Succeeded => "succeeded",
            RunStatus::Paused { .. } => "paused",
            RunStatus::Failed { .. } => "failed",
            RunStatus::Running => "running",
        },
        "journalSha256": Recording::journal_sha256(run.path())?,
        "sourceJournalSha256": events.first().and_then(|event| event.get("sourceJournalSha256")),
        "modelCalls": count(|event| event["type"] == "model_call"),
        "exactRecordedResults": count(|event| event["type"] == "tool_call_result" && event["replay"]["mode"] == "recorded" && event["replay"]["changedArguments"] == false),
        "changedArgumentResults": count(|event| event["type"] == "tool_call_result" && event["replay"]["mode"] == "recorded" && event["replay"]["changedArguments"] == true),
        "simulatedMutationResults": count(|event| event["type"] == "tool_call_result" && event["mutationOutcome"] == "simulated"),
        "fallbackResults": count(|event| event["type"] == "tool_call_result" && event["replay"]["mode"] == "live-fallback"),
        "fallbackErrors": count(|event| event["type"] == "error" && event["replay"]["mode"] == "live-fallback"),
        "fallbackPreflightErrors": count(|event| event["phase"] == "tool_preflight" && event["replay"]["mode"] == "live-fallback"),
        "replayStop": events.iter().find(|event| event["type"] == "error" && event["class"] == "recorded-tool-replay").map(|event| &event["detail"]),
    });
    print_json(&summary)?;
    Ok(matches!(status, RunStatus::Succeeded))
}

fn run() -> Result<bool> {
    let mut values = std::env::args_os()
        .skip(1)
        .map(|value| {
            value
                .into_string()
                .map_err(|_| anyhow::anyhow!("expected UTF-8 arguments"))
        })
        .collect::<Result<Vec<_>>>()?
        .into_iter();
    let command = values.next().unwrap_or_else(|| "--help".to_owned());
    if command == "--help" || command == "-h" {
        ensure!(values.len() == 0, "use --help by itself");
        print_result(&format!("{USAGE}\nExample from the repository root\n  printf '%s\\n' '{{\"left\":\"39.99\",\"right\":\"40.10\",\"budget\":\"80\"}}' > amounts.json\n  {EXAMPLE}"))?;
        return Ok(true);
    }
    if command == "--version" || command == "version" {
        ensure!(values.len() == 0, "use --version by itself");
        print_result(&format!(
            "trollm-recorded-flow {}\nrecording {FORMAT}\ncomparison {COMPARISON_FORMAT}",
            env!("CARGO_PKG_VERSION")
        ))?;
        return Ok(true);
    }
    let args = Args::parse(command, values)?;
    let recording = if args.command == "record" {
        None
    } else {
        Some(Recording::load(
            args.source.as_deref().context("missing --source")?,
            args.journal_sha256
                .as_deref()
                .context("missing --journal-sha256")?,
        ).context("recording integrity check failed. Verify the source directory, journal SHA-256 and captured files")?)
    };
    if args.command == "compare" {
        let comparison = recording
            .context("missing recording")?
            .compare_exact(
                args.replay_dir.as_deref().context("missing --replay-dir")?,
                args.replay_pin
                    .as_deref()
                    .context("missing --replay-sha256")?,
            )
            .context(
                "comparison failed. Verify both pins and use a closed exact replay of this source",
            )?;
        print_json(&comparison)?;
        return Ok(true);
    }
    if args.command == "inspect" {
        print_json(&recording.context("missing recording")?.summary())?;
        return Ok(true);
    }
    let flow = args.flow.as_deref().context("missing --flow")?;
    let tasks = args.tasks.as_deref().context("missing --tasks")?;
    let input = args.input.as_deref().context("missing --input")?;
    let work = args.work.as_deref().context("missing --work")?;
    let (plan, registry) = read_sources(flow, tasks)?;
    let input = String::from_utf8(
        read_file(input, MAX_MEMBER_BYTES).context("check --input and its file size")?,
    )
    .context("expected UTF-8 input")?;
    if let Some(source) = &recording {
        source.check_output(work)?;
        source.check_output(&work.join("runs"))?;
    }
    let configs = servers(&plan, &args)?;
    let models = models(&plan, &args)?;
    let run = make_run(work).context("check --work and its write permissions")?;
    let recording = match recording {
        Some(source)
            if args.replay.live_tools.is_empty()
                && args.replay.live_mutations.is_empty()
                && args.replay.previous_by_tool.is_empty()
                && !args.replay.reuse_previous =>
        {
            let replay = RecordedGateway::exact(
                source,
                plan.mcp.policies.clone(),
                BTreeMap::new(),
                run.clone(),
            )
            .context("check the revision's tool policies against the recording")?;
            return drive(plan, registry, input, models, replay, run, false);
        }
        other => other,
    };
    let policies = PolicySet::from_yaml_value(&serde_yaml::to_value(&plan.mcp.policies)?)
        .context("check tool policies")?;
    let gateway = McpGateway::new(
        configs,
        policies,
        run.path().join("cache"),
        run.artifacts_dir(),
        None,
    )
    .context("check declared servers and tool policies")?;
    if let Some(recording) = recording {
        let replay = RecordedGateway::new(
            recording,
            gateway,
            plan.mcp.policies.clone(),
            run.clone(),
            args.replay,
        )
        .context("check selected recorded occurrences and live permissions")?;
        drive(plan, registry, input, models, replay, run, false)
    } else {
        drive(plan, registry, input, models, gateway, run, true)
    }
}

fn main() {
    match run() {
        Ok(true) => {}
        Ok(false) => std::process::exit(1),
        Err(error) => {
            // The cause chain can contain private YAML, model outputs or URLs.
            let _ = writeln!(
                std::io::stderr(),
                "trollm-recorded-flow: {error}\nExample: {EXAMPLE}"
            );
            std::process::exit(2);
        }
    }
}
