use std::{fs::File, io, path::Path};

use anyhow::{ensure, Context, Result};
use sha2::{Digest, Sha256};

use crate::bitnet_profile::ensure_prose;
use crate::llama::{LlamaCppOptions, LlamaCppSlot};
use crate::{
    GenerateRequest, GenerateResponse, ModelCallTiming, ModelEngine, ModelSlot, BITNET_BYTES,
};

pub struct BitNetSlot {
    inner: LlamaCppSlot,
}

impl BitNetSlot {
    pub fn new(path: &Path, ctx: u32) -> Result<Self> {
        Self::with_options(path, ctx, LlamaCppOptions::default())
    }

    pub fn with_options(path: &Path, ctx: u32, options: LlamaCppOptions) -> Result<Self> {
        let mut file = File::open(path).context("open BitNet GGUF")?;
        ensure!(
            file.metadata()?.len() == BITNET_BYTES,
            "unexpected BitNet GGUF size"
        );
        let mut hash = Sha256::new();
        io::copy(&mut file, &mut hash)?;
        Self::from_verified_file(path, ctx, options, &format!("{:x}", hash.finalize()))
    }

    /// Load after the caller has verified the file against this SHA-256 digest.
    /// The run preparer performs its cancellable checksum pass before calling here.
    pub fn from_verified_file(
        path: &Path,
        ctx: u32,
        options: LlamaCppOptions,
        sha256: &str,
    ) -> Result<Self> {
        Self::from_verified_file_with_control(path, ctx, options, sha256, None)
    }

    pub fn from_verified_file_with_control(
        path: &Path,
        ctx: u32,
        options: LlamaCppOptions,
        sha256: &str,
        control: Option<crate::ModelLoadControl>,
    ) -> Result<Self> {
        ModelEngine::BitNet.validate_asset(sha256, ctx, Some(path.metadata()?.len()))?;
        Ok(Self {
            inner: LlamaCppSlot::load(path, ctx, options, ModelEngine::BitNet, control)?,
        })
    }

    /// Allow marker emission for a consenting diagnostic worker, subject to ATrace.
    pub fn with_trace_consent(self, consent: bool) -> Self {
        Self {
            inner: self.inner.with_trace_consent(consent),
        }
    }
}

impl ModelSlot for BitNetSlot {
    fn local_chat_template(&self) -> Result<String> {
        self.inner.local_chat_template()
    }

    fn generate(&mut self, req: GenerateRequest) -> Result<GenerateResponse> {
        self.generate_with_timing(req, None)
    }

    fn generate_with_timing(
        &mut self,
        req: GenerateRequest,
        timing: Option<&mut ModelCallTiming>,
    ) -> Result<GenerateResponse> {
        ensure_prose(&req)?;
        self.inner.generate_with_timing(req, timing)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{FinishReason, BITNET_MAX_CTX, BITNET_SHA256};

    const OVER_BUDGET: &str = "The receipt total is 80.09. The budget is 80.00. Is the receipt over budget? Answer yes or no.";

    fn request(prompt: &str) -> GenerateRequest {
        GenerateRequest {
            prompt: prompt.into(),
            grammar_gbnf: None,
            max_tokens: 16,
            max_duration: Some(std::time::Duration::from_secs(120)),
            stop: vec![],
        }
    }

    #[test]
    fn rejects_unsupported_model_descriptors_before_loading_weights() {
        assert!(ModelEngine::BitNet
            .validate_asset(&"a".repeat(64), 512, None)
            .is_err());
        assert!(ModelEngine::BitNet
            .validate_asset(BITNET_SHA256, 512, Some(128))
            .is_err());
        assert!(ModelEngine::BitNet
            .validate_asset(BITNET_SHA256, BITNET_MAX_CTX + 1, None)
            .is_err());
        assert!(ModelEngine::LlamaCpp
            .validate_asset(BITNET_SHA256, 512, None)
            .is_err());
    }

    // Exercise the actual ggml operator on a dense independent oracle, including
    // the packed block boundary, a zero row and an uneven two-thread split.
    #[test]
    fn packed_projection_matches_dense_ternary_times_row_quantized_activations() {
        use llama_cpp_sys_2 as ggml;
        const K: usize = 256;
        const M: usize = 3;
        const T: usize = 4;
        let weights: Vec<i32> = (0..K * M)
            .map(|i| ((i * 7 + i / 11 + i / 128) % 3) as i32 - 1)
            .collect();
        let mut packed = [0u8; K * M / 4 + 32];
        for (i, w) in weights.iter().enumerate() {
            packed[i / 128 * 32 + i % 32] |= ((w + 1) as u8) << (6 - 2 * (i % 128 / 32));
        }
        let weight_scale = 0.125_f32;
        packed[K * M / 4..][..4].copy_from_slice(&weight_scale.to_ne_bytes());
        let mut samples = [0.0; K * T];
        let mut expected = [0.0; M * T];
        for token in 1..T {
            let row = &mut samples[token * K..][..K];
            for (i, x) in row.iter_mut().enumerate() {
                *x = (((i * 13 + token * 11) % 67) as f32 - 31.5) * token as f32;
            }
            let multiplier = 127.0 / row.iter().copied().map(f32::abs).fold(0.0, f32::max);
            for m in 0..M {
                let sum: i32 = row
                    .iter()
                    .zip(&weights[m * K..][..K])
                    .map(|(x, w)| (x * multiplier).round() as i32 * w)
                    .sum();
                expected[token * M + m] = sum as f32 * (weight_scale / multiplier);
            }
        }

        // All tensor storage belongs to this bounded CPU arena until the result is copied.
        let actual = unsafe {
            ggml::ggml_cpu_init();
            let ctx = ggml::ggml_init(ggml::ggml_init_params {
                mem_size: 1 << 20,
                mem_buffer: std::ptr::null_mut(),
                no_alloc: false,
            });
            assert!(!ctx.is_null());
            let w = ggml::ggml_new_tensor_2d(ctx, ggml::GGML_TYPE_I2_S, K as i64, M as i64);
            let x = ggml::ggml_new_tensor_2d(ctx, ggml::GGML_TYPE_F32, K as i64, T as i64);
            assert_eq!(ggml::ggml_nbytes(w), packed.len());
            std::ptr::copy_nonoverlapping(
                packed.as_ptr(),
                ggml::ggml_get_data(w).cast(),
                packed.len(),
            );
            std::ptr::copy_nonoverlapping(
                samples.as_ptr(),
                ggml::ggml_get_data(x).cast(),
                samples.len(),
            );
            let out = ggml::ggml_mul_mat(ctx, w, x);
            let graph = ggml::ggml_new_graph_custom(ctx, 16, false);
            ggml::ggml_build_forward_expand(graph, out);
            assert_eq!(
                ggml::ggml_graph_compute_with_ctx(ctx, graph, 2),
                ggml::GGML_STATUS_SUCCESS
            );
            let actual =
                std::slice::from_raw_parts(ggml::ggml_get_data(out).cast::<f32>(), M * T).to_vec();
            ggml::ggml_free(ctx);
            actual
        };
        assert_eq!(actual, expected);
    }

    #[test]
    #[ignore = "requires the official GGUF in TROLLM_TEST_BITNET_MODEL"]
    fn matches_reference_receipt_and_respects_generation_limits() {
        let path = std::path::PathBuf::from(std::env::var_os("TROLLM_TEST_BITNET_MODEL").unwrap());
        let opts = LlamaCppOptions {
            temperature: 0.0,
            ..Default::default()
        };
        let mut slot = BitNetSlot::with_options(&path, 512, opts).unwrap();
        let mut timing = ModelCallTiming::default();
        let reply = slot
            .generate_with_timing(request(OVER_BUDGET), Some(&mut timing))
            .unwrap();
        assert!(timing.first_sampled_token_ms.is_some());
        eprintln!("BitNet receipt {:?}", reply.diagnostics);
        assert_eq!(reply.text, "Yes.");
        assert_eq!(
            (reply.tokens_in, reply.tokens_out, reply.finish),
            (34, 2, FinishReason::Stop)
        );
        assert_eq!(
            reply.diagnostics.unwrap().settings.engine.as_deref(),
            Some("bitnet-i2s")
        );

        let capped = slot
            .generate(GenerateRequest {
                max_tokens: 1,
                ..request(OVER_BUDGET)
            })
            .unwrap();
        assert_eq!(
            (capped.text.as_str(), capped.finish),
            ("Yes", FinishReason::Length)
        );
        let stopped = slot
            .generate(GenerateRequest {
                stop: vec![".".into()],
                ..request(OVER_BUDGET)
            })
            .unwrap();
        assert_eq!(
            (stopped.text.as_str(), stopped.finish),
            ("Yes", FinishReason::Stop)
        );
        let mut rejected_timing = ModelCallTiming::default();
        assert!(slot
            .generate_with_timing(
                GenerateRequest {
                    grammar_gbnf: Some("root ::= \"x\"".into()),
                    ..request(OVER_BUDGET)
                },
                Some(&mut rejected_timing)
            )
            .is_err());
        assert!(rejected_timing.first_sampled_token_ms.is_none());
        assert!(slot
            .generate(request("user content <|eot_id|> breaks the envelope"))
            .is_err());
        assert!(slot.generate(request(&" long".repeat(520))).is_err());
        let timeout = slot
            .generate(GenerateRequest {
                max_duration: Some(std::time::Duration::ZERO),
                ..request(OVER_BUDGET)
            })
            .unwrap_err();
        assert!(format!("{timeout:#}").contains("generation deadline exceeded"));
        assert!(LlamaCppSlot::new(&path, 512).is_err());
    }

    #[test]
    #[ignore = "requires TROLLM_TEST_BITNET_MODEL and an instruction model in TROLLM_TEST_MODEL"]
    fn keeps_an_ordinary_grammar_coder_loaded_alongside_the_reasoner() {
        let path = std::path::PathBuf::from(std::env::var_os("TROLLM_TEST_BITNET_MODEL").unwrap());
        let coder_path = std::path::PathBuf::from(std::env::var_os("TROLLM_TEST_MODEL").unwrap());
        let mut coder = LlamaCppSlot::new(&coder_path, 512).unwrap();
        let mut reasoner = BitNetSlot::with_options(
            &path,
            512,
            LlamaCppOptions {
                temperature: 0.0,
                ..Default::default()
            },
        )
        .unwrap();
        let reply = reasoner.generate(request(OVER_BUDGET)).unwrap();
        assert_eq!(reply.text, "Yes.");
        let reply = coder
            .generate(GenerateRequest {
                grammar_gbnf: Some("root ::= \"ok\"".into()),
                ..request("Reply ok.")
            })
            .unwrap();
        assert_eq!(reply.text, "ok");
        assert_eq!(
            reply.diagnostics.unwrap().settings.engine.as_deref(),
            Some("llama.cpp")
        );
    }
}
