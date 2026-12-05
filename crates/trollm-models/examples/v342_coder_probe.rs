//! Native measurement for one fingerprint-checked v342 input and its sole grant.
//! Run the companion replay.py driver to verify files and select the cases.

#[cfg(feature = "llama")]
mod native {
    use std::collections::BTreeMap;
    use std::fs::{self, File};
    use std::io::{self, Read};
    use std::path::Path;
    use std::time::{Duration, Instant};

    use trollm_models::fence::extract_tool_calls_with_closed_arguments;
    use trollm_models::llama::{LlamaCppOptions, LlamaCppSlot};
    use trollm_models::{FinishReason, GenerateRequest, ModelCallTiming, ModelSlot};

    fn text(path: &str) -> io::Result<String> {
        const MAX: u64 = 1024 * 1024;
        let meta = fs::symlink_metadata(path)?;
        if !meta.is_file() || meta.len() > MAX {
            return Err(io::ErrorKind::InvalidInput.into());
        }
        let mut bytes = Vec::new();
        File::open(path)?.take(MAX + 1).read_to_end(&mut bytes)?;
        if bytes.len() as u64 > MAX {
            return Err(io::ErrorKind::InvalidInput.into());
        }
        String::from_utf8(bytes).map_err(|_| io::ErrorKind::InvalidData.into())
    }

    pub(super) fn run() {
        // None of the error or parser values are displayed. They can contain
        // source content; only result classes and numeric timing leave the process.
        let args: Vec<_> = std::env::args().skip(1).collect();
        let [model, prompt_path, grammar_path, server, tool] = args.as_slice() else {
            std::process::exit(2);
        };
        let (Ok(prompt), Ok(grammar)) = (text(prompt_path), text(grammar_path)) else {
            println!("MEASURE\tinput_error");
            return;
        };
        let loaded = Instant::now();
        let Ok(mut slot) = LlamaCppSlot::with_options(
            Path::new(model),
            8192,
            LlamaCppOptions {
                temperature: 0.1,
                top_p: 0.9,
                seed: 42,
            },
        ) else {
            println!("MEASURE\tload_error");
            return;
        };
        let load_ms = loaded.elapsed().as_millis();
        let mut timing = ModelCallTiming::default();
        let started = Instant::now();
        let response = slot.generate_with_timing(
            GenerateRequest {
                prompt,
                grammar_gbnf: Some(grammar),
                max_tokens: 128,
                max_duration: Some(Duration::from_secs(60)),
                stop: Vec::new(),
            },
            Some(&mut timing),
        );
        let total_ms = started.elapsed().as_millis();
        let Ok(response) = response else {
            println!("MEASURE\tgeneration_error\t{load_ms}\t{total_ms}");
            return;
        };
        let closed = BTreeMap::from([((server.clone(), tool.clone()), Vec::new())]);
        let parsed = extract_tool_calls_with_closed_arguments(&response.text, &closed);
        let matches_grant = matches!(parsed.as_slice(), [Ok(call)]
            if call.server == *server && call.tool == *tool
                && call.args.as_object().is_some_and(|args| args.is_empty()));
        let finish = match response.finish {
            FinishReason::Stop => "stop",
            FinishReason::Length => "length",
            FinishReason::Timeout => "timeout",
            FinishReason::GrammarReject => "grammar_reject",
        };
        fn numeric(value: Option<u64>) -> String {
            value.map(|value| value.to_string()).unwrap_or_default()
        }
        let phases = response.diagnostics.unwrap_or_default();
        println!(
            "MEASURE\t{}\t{}\t{}\t{}\t{}\t{}\t{}\t{}\t{}\t{}",
            finish,
            u8::from(matches_grant),
            response.tokens_in,
            response.tokens_out,
            load_ms,
            total_ms,
            numeric(phases.prepare_ms),
            numeric(phases.prefill_ms),
            numeric(phases.generation_ms),
            numeric(timing.first_sampled_token_ms),
        );
    }
}

#[cfg(feature = "llama")]
fn main() {
    native::run();
}

#[cfg(not(feature = "llama"))]
fn main() -> std::process::ExitCode {
    eprintln!("Build the v342 coder probe with --features llama.");
    std::process::ExitCode::FAILURE
}
