//! Shared wire and timings for the optional local evidence probes.
use std::io::{self, Read, Write};
use std::path::Path;
use std::time::{Duration, Instant};

use serde::Deserialize;
use serde_json::{json, Map, Value};
use trollm_models::llama::{LlamaCppOptions, LlamaCppSlot};
use trollm_models::{
    FinishReason, GenerateRequest, GenerationDiagnostics, ModelCallTiming, ModelDiagnosticError,
    ModelSlot,
};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Input {
    request: Request,
    settings: Settings,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Request {
    prompt: String,
    grammar_gbnf: Option<String>,
    max_tokens: u32,
    max_duration: Option<Duration>,
    stop: Vec<String>,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Settings {
    context_tokens: u32,
    temperature: f32,
    top_p: f32,
    seed: u32,
}

fn add_phase_metrics(metrics: &mut Map<String, Value>, diagnostics: &GenerationDiagnostics) {
    for (name, value) in [
        ("prepareMs", diagnostics.prepare_ms),
        ("prefillMs", diagnostics.prefill_ms),
        ("generationMs", diagnostics.generation_ms),
    ] {
        if let Some(value) = value {
            metrics.insert(name.into(), json!(value));
        }
    }
}

fn add_peak_rss(metrics: &mut Map<String, Value>) {
    // VmHWM is the kernel's per-process peak resident set. A probe serves
    // one case and owns no other models, so measurements stay per call.
    if let Ok(status) = std::fs::read_to_string("/proc/self/status") {
        if let Some(bytes) = status
            .lines()
            .find_map(|line| line.strip_prefix("VmHWM:"))
            .and_then(|value| value.trim().strip_suffix(" kB"))
            .and_then(|value| value.trim().parse::<u64>().ok())
            .and_then(|kib| kib.checked_mul(1024))
        {
            metrics.insert("peakRssBytes".into(), json!(bytes));
        }
    }
}

pub(super) type LoadResult = (&'static str, anyhow::Result<Box<dyn ModelSlot>>);

type Loader = fn(&Path, u64, u32, LlamaCppOptions, &mut Map<String, Value>) -> LoadResult;

pub(super) fn load_ordinary(
    path: &Path,
    _model_bytes: u64,
    context_tokens: u32,
    options: LlamaCppOptions,
    metrics: &mut Map<String, Value>,
) -> LoadResult {
    let started = Instant::now();
    let slot = LlamaCppSlot::with_options(path, context_tokens, options);
    metrics.insert("loadMs".into(), json!(started.elapsed().as_millis()));
    (
        "llama.cpp",
        slot.map(|slot| Box::new(slot) as Box<dyn ModelSlot>),
    )
}

fn measure(path: &Path, input: Input, load: Loader) -> Value {
    let mut metrics = Map::new();
    let settings = input.settings;
    let (runtime, slot) = match path.metadata() {
        Ok(metadata) if metadata.is_file() => load(
            path,
            metadata.len(),
            settings.context_tokens,
            LlamaCppOptions {
                temperature: settings.temperature,
                top_p: settings.top_p,
                seed: settings.seed,
            },
            &mut metrics,
        ),
        _ => (
            "llama.cpp",
            Err(anyhow::anyhow!("expected a readable model file")),
        ),
    };
    let Ok(mut slot) = slot else {
        add_peak_rss(&mut metrics);
        return json!({"finish": "load_error", "response": null, "runtime": runtime, "metrics": metrics});
    };
    let request = input.request;
    let started = Instant::now();
    let mut timing = ModelCallTiming::default();
    let generated = slot.generate_with_timing(
        GenerateRequest {
            prompt: request.prompt,
            grammar_gbnf: request.grammar_gbnf,
            max_tokens: request.max_tokens,
            max_duration: request.max_duration,
            stop: request.stop,
        },
        Some(&mut timing),
    );
    metrics.insert(
        "executorCallMs".into(),
        json!(started.elapsed().as_millis()),
    );
    if let Some(value) = timing.first_sampled_token_ms {
        metrics.insert("firstSampledTokenMs".into(), json!(value));
    }
    let (finish, response) = match generated {
        Ok(response) => {
            if let Some(diagnostics) = response.diagnostics {
                add_phase_metrics(&mut metrics, &diagnostics);
            }
            metrics.insert("inputTokens".into(), json!(response.tokens_in));
            metrics.insert("outputTokens".into(), json!(response.tokens_out));
            let finish = match response.finish {
                FinishReason::Stop => "stop",
                FinishReason::Length => "length",
                FinishReason::Timeout => "timeout",
                FinishReason::GrammarReject => "grammar_reject",
            };
            (finish, Some(response.text))
        }
        Err(error) => {
            if let Some(error) = error.downcast_ref::<ModelDiagnosticError>() {
                add_phase_metrics(&mut metrics, &error.diagnostics);
            }
            ("generate_error", None)
        }
    };
    add_peak_rss(&mut metrics);
    json!({"finish": finish, "response": response, "runtime": runtime, "metrics": metrics})
}

pub(super) fn run(load: Loader) -> Option<()> {
    const MAX_INPUT: u64 = 1024 * 1024;
    let [path] = std::env::args_os()
        .skip(1)
        .collect::<Vec<_>>()
        .try_into()
        .ok()?;
    let mut bytes = Vec::new();
    io::stdin()
        .lock()
        .take(MAX_INPUT + 1)
        .read_to_end(&mut bytes)
        .ok()?;
    if bytes.len() as u64 > MAX_INPUT {
        return None;
    }
    let input: Input = serde_json::from_slice(&bytes).ok()?;
    let result = measure(Path::new(&path), input, load);
    let mut stdout = io::stdout().lock();
    serde_json::to_writer(&mut stdout, &result).ok()?;
    stdout.write_all(b"\n").ok()
}
