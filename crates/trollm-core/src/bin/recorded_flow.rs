//! Workstation entry point for recording and replaying ordinary authored flows.

use anyhow::{bail, ensure, Context, Result};
use serde_json::{json, Value};
use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::Arc;
use trollm_core::recorded_tools::{RecordedGateway, Recording, ReplayOptions};
use trollm_core::{EventLog, ExecutionPlan, Executor, RunDir, RunStatus, SlotMap, TaskRegistry};
use trollm_mcp::{canonical_mcp_endpoint, McpGateway, PolicySet, ServerConfig, ToolGateway};
use trollm_models::{GenerateRequest, GenerateResponse, MockModel, ModelCallTiming, ModelSlot};

const USAGE: &str = "\
Usage:
  trollm-recorded-flow inspect --source DIR --journal-sha256 HEX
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
";

#[derive(Default)]
struct Args {
    command: String,
    source: Option<PathBuf>,
    journal_sha256: Option<String>,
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
            matches!(command.as_str(), "record" | "replay" | "inspect"),
            "unknown command"
        );
        let mut args = Self {
            command,
            ..Self::default()
        };
        while let Some(flag) = values.next() {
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
                args.replay.reuse_previous = true;
                continue;
            }
            let value = values
                .next()
                .with_context(|| format!("missing value for {flag}"))?;
            match flag.as_str() {
                "--source" => set(&mut args.source, value.into(), &flag)?,
                "--journal-sha256" => set(&mut args.journal_sha256, value, &flag)?,
                "--flow" => set(&mut args.flow, value.into(), &flag)?,
                "--tasks" => set(&mut args.tasks, value.into(), &flag)?,
                "--input" => set(&mut args.input, value.into(), &flag)?,
                "--work" => set(&mut args.work, value.into(), &flag)?,
                "--scripted" => set(&mut args.scripted, value.into(), &flag)?,
                "--gguf" => assign(&mut args.gguf, &value, &flag, |v| Ok(v.to_owned()))?,
                "--server" => assign(&mut args.servers, &value, &flag, |v| Ok(v.to_owned()))?,
                "--bearer" => assign(&mut args.bearer, &value, &flag, |v| Ok(v.to_owned()))?,
                "--anonymous" => {
                    args.anonymous.insert(value);
                }
                "--live-tool" => {
                    args.replay.live_tools.insert(value);
                }
                "--live-mutation" => {
                    args.replay.live_mutations.insert(value);
                }
                "--use-previous" => {
                    assign(&mut args.replay.previous_by_tool, &value, &flag, |v| {
                        Ok(v.parse()?)
                    })?
                }
                _ => bail!("unknown option {flag}"),
            }
        }
        ensure!(
            args.command != "record" || (args.source.is_none() && args.journal_sha256.is_none()),
            "record creates new evidence and takes no source options"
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
        let mut script: BTreeMap<String, Vec<String>> = serde_json::from_slice(&fs::read(path)?)
            .map_err(|_| anyhow::anyhow!("invalid scripted reply file"))?;
        for name in required.keys() {
            let replies = script
                .remove(name)
                .with_context(|| format!("missing scripted model slot {name}"))?;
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
    let mut model = fs::File::open(path).context("opening local model")?;
    let mut hash = Sha256::new();
    std::io::copy(&mut model, &mut hash)?;
    ensure!(
        format!("{:x}", hash.finalize()) == pin,
        "local model does not match its SHA-256"
    );
    Ok(Slot::Local(trollm_models::llama::LlamaCppSlot::new(
        path, context,
    )?))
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
        let approved = canonical_mcp_endpoint(approved)?;
        ensure!(
            canonical_mcp_endpoint(&declaration.url)? == approved,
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
    let mut executor = Executor::new(plan, registry, input, models, gateway, run.clone())?;
    if capturing {
        executor.enable_tool_recording()?;
    }
    let status = executor.run_until_blocked()?;
    let events = EventLog::read_all(&run.events_path())?;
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
    println!("{}", serde_json::to_string_pretty(&summary)?);
    Ok(matches!(status, RunStatus::Succeeded))
}

fn run() -> Result<bool> {
    let mut values = std::env::args().skip(1);
    let Some(command) = values.next() else {
        print!("{USAGE}");
        return Ok(true);
    };
    if command == "--help" || command == "-h" {
        print!("{USAGE}");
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
        )?)
    };
    if args.command == "inspect" {
        println!(
            "{}",
            serde_json::to_string_pretty(&recording.expect("source required").summary())?
        );
        return Ok(true);
    }
    let plan = ExecutionPlan::from_yaml_file(args.flow.as_deref().context("missing --flow")?)?;
    let registry = TaskRegistry::from_yaml_file(args.tasks.as_deref().context("missing --tasks")?)?;
    let input = fs::read_to_string(args.input.as_deref().context("missing --input")?)?;
    let work = args.work.as_deref().context("missing --work")?;
    if let Some(source) = &recording {
        source.check_output(work)?;
        source.check_output(&work.join("runs"))?;
    }
    let configs = servers(&plan, &args)?;
    let models = models(&plan, &args)?;
    let run = make_run(work)?;
    let policies = PolicySet::from_yaml_value(&serde_yaml::to_value(&plan.mcp.policies)?)?;
    let gateway = McpGateway::new(
        configs,
        policies,
        run.path().join("cache"),
        run.artifacts_dir(),
        None,
    )?;
    if let Some(recording) = recording {
        let replay = RecordedGateway::new(
            recording,
            gateway,
            plan.mcp.policies.clone(),
            run.clone(),
            args.replay,
        )?;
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
            eprintln!("trollm-recorded-flow: {error:#}");
            std::process::exit(2);
        }
    }
}
