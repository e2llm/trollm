//! Run replay requests through the ordinary and BitNet adapters in the pilot.
#[cfg(feature = "bitnet")]
#[path = "support/evidence_replay.rs"]
mod evidence_replay;

#[cfg(feature = "bitnet")]
mod bitnet {
    use std::{fs::File, io, path::Path, time::Instant};

    use serde_json::{json, Map, Value};
    use sha2::{Digest, Sha256};
    use trollm_models::{bitnet::BitNetSlot, llama::LlamaCppOptions, ModelSlot, BITNET_BYTES};

    pub(super) fn load_slot(
        path: &Path,
        model_bytes: u64,
        context_tokens: u32,
        options: LlamaCppOptions,
        metrics: &mut Map<String, Value>,
    ) -> super::evidence_replay::LoadResult {
        // The comparison runner passes an inherited descriptor. Use size to
        // identify a possible BitNet file, then verify its full pinned digest.
        if model_bytes != BITNET_BYTES {
            return super::evidence_replay::load_ordinary(
                path,
                model_bytes,
                context_tokens,
                options,
                metrics,
            );
        }
        let started = Instant::now();
        let digest = (|| -> anyhow::Result<String> {
            let mut hash = Sha256::new();
            io::copy(&mut File::open(path)?, &mut hash)?;
            Ok(format!("{:x}", hash.finalize()))
        })();
        metrics.insert(
            "weightVerifyMs".into(),
            json!(started.elapsed().as_millis()),
        );
        let slot = digest.and_then(|digest| {
            let started = Instant::now();
            let slot = BitNetSlot::from_verified_file(path, context_tokens, options, &digest);
            metrics.insert("loadMs".into(), json!(started.elapsed().as_millis()));
            slot.map(|slot| Box::new(slot) as Box<dyn ModelSlot>)
        });
        ("llama.cpp-bitnet", slot)
    }
}

fn main() -> std::process::ExitCode {
    #[cfg(feature = "bitnet")]
    if evidence_replay::run(bitnet::load_slot).is_some() {
        return std::process::ExitCode::SUCCESS;
    }
    #[cfg(not(feature = "bitnet"))]
    eprintln!("Build the BitNet evidence replay probe with --features bitnet.");
    std::process::ExitCode::FAILURE
}
