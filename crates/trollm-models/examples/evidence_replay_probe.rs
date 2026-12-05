//! Tool-free subprocess for the optional local evidence comparison.
#[cfg(feature = "llama")]
#[path = "support/evidence_replay.rs"]
mod evidence_replay;

fn main() -> std::process::ExitCode {
    #[cfg(feature = "llama")]
    if evidence_replay::run(evidence_replay::load_ordinary).is_some() {
        return std::process::ExitCode::SUCCESS;
    }
    #[cfg(not(feature = "llama"))]
    eprintln!("Build the evidence replay probe with --features llama.");
    std::process::ExitCode::FAILURE
}
