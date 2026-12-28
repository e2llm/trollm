//! `LlamaCppSlot`: a [`ModelSlot`] backed by llama.cpp via the `llama-cpp-2`
//! crate. Only compiled with `--features llama`.
//!
//! Each `generate` call runs against a fresh context (the ModelSlot port is
//! stateless request/response; the ledger owns all conversation state). A
//! per-call GBNF grammar (`GenerateRequest::grammar_gbnf`) is passed straight
//! through to llama.cpp's grammar sampler, constraining the decode.
//!
//! Finish-reason mapping: EOS / stop-string → [`FinishReason::Stop`], hitting
//! `max_tokens` or the context capacity → [`FinishReason::Length`]. llama.cpp
//! has no grammar-rejection signal (constrained decode makes rejection
//! impossible by construction), so this slot NEVER emits
//! [`FinishReason::GrammarReject`].

use std::num::NonZeroU32;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};

use anyhow::{bail, Context, Result};
use llama_cpp_2::context::params::LlamaContextParams;
use llama_cpp_2::llama_backend::LlamaBackend;
use llama_cpp_2::llama_batch::LlamaBatch;
use llama_cpp_2::model::params::LlamaModelParams;
use llama_cpp_2::model::LlamaModel;
use llama_cpp_2::sampling::LlamaSampler;
use llama_cpp_2::token::LlamaToken;

use crate::{FinishReason, GenerateRequest, GenerateResponse, ModelSlot};

/// Sampling defaults for [`LlamaCppSlot`]. Low temperature by default: the
/// coder slot's structured output wants determinism.
#[derive(Debug, Clone, Copy)]
pub struct LlamaCppOptions {
    /// Sampling temperature. Default 0.2.
    pub temperature: f32,
    /// Nucleus sampling cutoff. Default 0.95.
    pub top_p: f32,
    /// RNG seed for sampling. Default 0xFFFF_FFFF (llama.cpp's "random").
    pub seed: u32,
}

impl Default for LlamaCppOptions {
    fn default() -> Self {
        Self {
            temperature: 0.2,
            top_p: 0.95,
            seed: 0xFFFF_FFFF,
        }
    }
}

/// A llama.cpp-backed model slot. Loads the GGUF once at construction; creates
/// a fresh inference context per `generate` call.
pub struct LlamaCppSlot {
    // Fields drop in declaration order: models must outlive their contexts,
    // and be freed before the slot releases its backend reference.
    model: LlamaModel,
    backend: Arc<LlamaBackend>,
    path: PathBuf,
    ctx_size: u32,
    options: LlamaCppOptions,
    engine: crate::ModelEngine,
    trace_consent: bool,
}

// `Send` is required by `ModelSlot`. `LlamaModel` is `Send` upstream; the
// backend handle is a reference to process-global llama.cpp state, and every
// mutating call here goes through `&mut self` with a per-call context, so
// moving the slot between threads is sound.
unsafe impl Send for LlamaCppSlot {}

fn shared_backend() -> Result<Arc<LlamaBackend>> {
    // Keep one process-wide reference so initialization/free cannot race when
    // the last slot closes while another run starts loading a model.
    static BACKEND: Mutex<Option<Arc<LlamaBackend>>> = Mutex::new(None);
    let mut backend = BACKEND
        .lock()
        .map_err(|_| anyhow::anyhow!("llama backend lock poisoned"))?;
    if let Some(backend) = backend.as_ref() {
        return Ok(Arc::clone(backend));
    }
    let initialized = Arc::new(LlamaBackend::init().context("failed to init llama backend")?);
    *backend = Some(Arc::clone(&initialized));
    Ok(initialized)
}

fn ensure_bos(tokens: &mut Vec<LlamaToken>, bos: LlamaToken, should_add: bool) {
    if should_add && tokens.first() != Some(&bos) {
        tokens.insert(0, bos);
    }
}

impl LlamaCppSlot {
    /// Load `path` (a GGUF file) with a context of `ctx` tokens and default
    /// sampling options.
    pub fn new(path: &Path, ctx: u32) -> Result<Self> {
        Self::with_options(path, ctx, LlamaCppOptions::default())
    }

    /// Like [`LlamaCppSlot::new`], with explicit sampling options.
    pub fn with_options(path: &Path, ctx: u32, options: LlamaCppOptions) -> Result<Self> {
        Self::with_load_control(path, ctx, options, None)
    }

    pub fn with_load_control(
        path: &Path,
        ctx: u32,
        options: LlamaCppOptions,
        control: Option<crate::ModelLoadControl>,
    ) -> Result<Self> {
        Self::load(path, ctx, options, crate::ModelEngine::LlamaCpp, control)
    }

    pub(crate) fn load(
        path: &Path,
        ctx: u32,
        options: LlamaCppOptions,
        engine: crate::ModelEngine,
        control: Option<crate::ModelLoadControl>,
    ) -> Result<Self> {
        if ctx == 0 || ctx > i32::MAX as u32 {
            bail!(
                "llama context size must be between 1 and {} tokens",
                i32::MAX
            );
        }
        let backend = shared_backend()?;
        let model_params = LlamaModelParams::default();
        // Both CPU adapters use the same synchronous loader. This callback
        // checks tensor boundaries. It cannot interrupt a blocked read or
        // any metadata work before llama.cpp reports its first progress.
        let model_params = match control {
            Some(control) => {
                if !control.can_continue(std::time::Instant::now()) {
                    bail!("model load interrupted before reading tensors");
                }
                model_params.with_progress_callback(move |_| {
                    control.can_continue(std::time::Instant::now())
                })
            }
            None => model_params,
        };
        #[cfg(feature = "bitnet")]
        let model_params = if engine == crate::ModelEngine::BitNet {
            let mut params = Box::pin(model_params.with_n_gpu_layers(0));
            params.as_mut().append_kv_override(
                c"trollm.bitnet.i2_s",
                llama_cpp_2::model::params::kv_overrides::ParamOverrideValue::Bool(true),
            );
            params
        } else {
            Box::pin(model_params)
        };
        let model = LlamaModel::load_from_file(&backend, path, &model_params)
            .with_context(|| format!("failed to load GGUF model from {}", path.display()))?;
        Ok(Self {
            model,
            backend,
            path: path.to_path_buf(),
            ctx_size: ctx,
            options,
            engine,
            trace_consent: false,
        })
    }

    /// Allow marker emission for a consenting diagnostic worker, subject to ATrace.
    pub fn with_trace_consent(mut self, consent: bool) -> Self {
        self.trace_consent = consent;
        self
    }

    /// Path of the loaded GGUF (for diagnostics / event-log lines).
    pub fn model_path(&self) -> &Path {
        &self.path
    }

    /// Context size in tokens this slot was constructed with.
    pub fn ctx_size(&self) -> u32 {
        self.ctx_size
    }
}

impl ModelSlot for LlamaCppSlot {
    fn local_chat_template(&self) -> Result<String> {
        if self.engine == crate::ModelEngine::BitNet {
            return Ok(crate::BITNET_CHAT_TEMPLATE.to_owned());
        }
        let embedded = self.model.chat_template(None)
            .context("GGUF model has no usable chat template; provide an instruction model with a supported template")?;
        Ok(embedded
            .as_c_str()
            .to_str()
            .context("GGUF chat template is not UTF-8")?
            .to_owned())
    }

    fn generate(&mut self, req: GenerateRequest) -> Result<GenerateResponse> {
        self.generate_with_timing(req, None)
    }

    fn generate_with_timing(
        &mut self,
        req: GenerateRequest,
        mut timing: Option<&mut crate::ModelCallTiming>,
    ) -> Result<GenerateResponse> {
        let observer = timing
            .as_deref()
            .map(|t| t.observer.clone())
            .unwrap_or_default();
        let mut timer = crate::GenerationTimer::observed(self.trace_consent, observer.clone());
        let result = (|| -> Result<GenerateResponse> {
            let deadline = crate::deadline::GenerationDeadline::new(req.max_duration)
                .with_cancel(timing.as_deref().and_then(|timing| timing.cancel.clone()));
            timer.checked(deadline.check())?;
            let vocab = self.model.vocab();
            // Raw ledger/MCP content is one user message. Reserved vocabulary
            // controls inside it could otherwise close that message after the
            // template's control tokens are recognized by the tokenizer.
            let has_control_token = {
                let _phase = observer.observe(crate::ModelEvent::Setup("Check reserved tokens"));
                vocab
                    .tokenize(req.prompt.as_bytes(), false, true)
                    .iter()
                    .any(|token| vocab.is_control(*token))
            };
            if has_control_token {
                timer.stop();
                bail!("rendered prompt contains a reserved model CONTROL token; message boundaries cannot be preserved");
            }
            let ctx_size = timer.checked(
                NonZeroU32::new(self.ctx_size).context("llama context size must be positive"),
            )?;
            let mut ctx_params = LlamaContextParams::default().with_n_ctx(Some(ctx_size));
            if let Some(options) = timing.as_deref().and_then(|timing| timing.local_context) {
                ctx_params = ctx_params
                    .with_n_threads(options.threads)
                    .with_n_threads_batch(options.batch_threads)
                    .with_n_batch(options.batch_tokens)
                    .with_n_ubatch(options.micro_batch_tokens);
            }
            timer.diagnostics.settings = crate::GenerationSettings {
                engine: Some(
                    match self.engine {
                        crate::ModelEngine::LlamaCpp => "llama.cpp",
                        crate::ModelEngine::BitNet => "bitnet-i2s",
                    }
                    .into(),
                ),
                backend: (self.engine == crate::ModelEngine::BitNet).then(|| "cpu".into()),
                configured_context_tokens: Some(self.ctx_size),
                configured_threads: Some(ctx_params.n_threads()),
                configured_batch_threads: Some(ctx_params.n_threads_batch()),
                ..Default::default()
            };
            timer.checked(deadline.check())?;
            let mut ctx = timer.checked({
                let _phase = observer.observe(crate::ModelEvent::Setup("Create context"));
                self.model
                    .new_context(&self.backend, ctx_params)
                    .context("failed to create llama context")
            })?;
            timer.diagnostics.settings.batch_tokens = Some(ctx.n_batch());
            timer.diagnostics.settings.micro_batch_tokens = Some(ctx.n_ubatch());

            timer.checked(deadline.check())?;
            let template = timer.checked(self.local_chat_template())?;
            let bos = timer.checked(
                String::from_utf8(if vocab.bos().0 >= 0 {
                    vocab.token_to_piece(vocab.bos(), true, None)
                } else {
                    Vec::new()
                })
                .context("GGUF BOS token is not UTF-8"),
            )?;
            let eos = timer.checked(
                String::from_utf8(if vocab.eos().0 >= 0 {
                    vocab.token_to_piece(vocab.eos(), true, None)
                } else {
                    Vec::new()
                })
                .context("GGUF EOS token is not UTF-8"),
            )?;
            let prompt = timer.checked({
                let _phase = observer.observe(crate::ModelEvent::Setup("Apply chat template"));
                crate::chat::render_chat(&template, &req.prompt, &bos, &eos)
            })?;
            // Templates can already include BOS (e.g. Gemma). Recognize their
            // control tokens, then add BOS only if the vocabulary requires it and
            // the template did not supply it. Never append EOS to the open reply.
            let mut prompt_tokens = {
                let _phase = observer.observe(crate::ModelEvent::Setup("Tokenize prompt"));
                vocab.tokenize(prompt.as_bytes(), false, true)
            };
            // The official BitNet tokenizer applies its chat template with add_special_tokens=false.
            if self.engine == crate::ModelEngine::LlamaCpp {
                ensure_bos(&mut prompt_tokens, vocab.bos(), vocab.should_add_bos());
            }
            if prompt_tokens.is_empty() {
                timer.stop();
                bail!("prompt tokenizes to zero tokens");
            }
            if prompt_tokens.len() as u32 >= self.ctx_size {
                timer.stop();
                bail!(
                    "prompt ({} tokens) does not fit context ({} tokens)",
                    prompt_tokens.len(),
                    self.ctx_size
                );
            }

            // Sampler chain: optional GBNF constraint first, then temperature
            // shaping, then the draw. Grammar-constrained decode is the whole point
            // of the coder slot, so the grammar sampler leads the chain.
            let mut samplers = Vec::new();
            if let Some(grammar) = &req.grammar_gbnf {
                samplers.push(timer.checked({
                    let _phase = observer.observe(crate::ModelEvent::Setup("Compile grammar"));
                    LlamaSampler::grammar(&self.model, grammar, "root")
                        .context("invalid GBNF grammar")
                })?);
            }
            samplers.push(LlamaSampler::top_p(self.options.top_p, 1));
            samplers.push(LlamaSampler::temp(self.options.temperature));
            samplers.push(LlamaSampler::dist(self.options.seed));
            let mut sampler = LlamaSampler::chain(samplers, true);

            let capacity = crate::GenerationCapacity {
                context_tokens: self.ctx_size,
                context_remaining: self.ctx_size - prompt_tokens.len() as u32,
                effective_max_tokens: req
                    .max_tokens
                    .min(self.ctx_size - prompt_tokens.len() as u32),
            };
            let batch_size = timer
                .checked(
                    NonZeroU32::new(ctx.n_batch()).context("llama context has zero batch capacity"),
                )?
                .get() as usize;
            let mut batch = LlamaBatch::new(batch_size, 1);
            timer.advance(crate::GenerationPhase::Prefill);
            for (chunk_index, chunk) in prompt_tokens.chunks(batch_size).enumerate() {
                if deadline.check().is_err() {
                    timer.stop();
                    return Ok(GenerateResponse {
                        text: String::new(),
                        tokens_in: prompt_tokens.len() as u32,
                        tokens_out: 0,
                        finish: FinishReason::Timeout,
                        capacity: Some(capacity),
                        diagnostics: None,
                    });
                }
                batch.clear();
                let start = chunk_index * batch_size;
                for (offset, token) in chunk.iter().enumerate() {
                    let position = start + offset;
                    let is_last = position == prompt_tokens.len() - 1;
                    timer.checked(batch.add(*token, position as i32, &[0], is_last))?;
                }
                timer.checked(
                    ctx.decode(&mut batch)
                        .context("llama prompt prefill failed"),
                )?;
                if deadline.check().is_err() {
                    timer.stop();
                    return Ok(GenerateResponse {
                        text: String::new(),
                        tokens_in: prompt_tokens.len() as u32,
                        tokens_out: 0,
                        finish: FinishReason::Timeout,
                        capacity: Some(capacity),
                        diagnostics: None,
                    });
                }
            }

            timer.advance(crate::GenerationPhase::Generation);
            let tokens_in = prompt_tokens.len() as u32;
            let max_out = req.max_tokens.min(self.ctx_size - tokens_in);
            let mut text_bytes: Vec<u8> = Vec::new();
            let mut tokens_out = 0u32;
            let mut n_cur = prompt_tokens.len() as i32;
            let finish;

            loop {
                if deadline.check().is_err() {
                    finish = FinishReason::Timeout;
                    break;
                }
                if tokens_out >= max_out {
                    finish = FinishReason::Length;
                    break;
                }
                // sample() also accepts the token, advancing grammar/sampler state.
                let token = sampler.sample(&ctx, batch.n_tokens() - 1);
                let timed_out = deadline.check().is_err();
                if vocab.is_eog(token) {
                    finish = if timed_out {
                        FinishReason::Timeout
                    } else {
                        FinishReason::Stop
                    };
                    break;
                }
                if tokens_out == 0 {
                    if let Some(measurement) = timing.as_deref_mut() {
                        timer.first_sampled_token(measurement, std::time::Instant::now());
                    }
                }
                text_bytes.extend_from_slice(&vocab.token_to_piece(token, false, None));
                tokens_out += 1;
                if timed_out {
                    finish = FinishReason::Timeout;
                    break;
                }

                // Stop-string check on the accumulated text (stop strings may span
                // token boundaries). Truncate at the earliest stop string.
                let text = String::from_utf8_lossy(&text_bytes);
                if let Some((cut, _)) = req
                    .stop
                    .iter()
                    .filter_map(|s| text.find(s).map(|i| (i, s.len())))
                    .min_by_key(|(i, _)| *i)
                {
                    text_bytes.truncate(cut);
                    finish = FinishReason::Stop;
                    break;
                }

                batch.clear();
                timer.checked(batch.add(token, n_cur, &[0], true))?;
                n_cur += 1;
                if deadline.check().is_err() {
                    finish = FinishReason::Timeout;
                    break;
                }
                timer.checked(ctx.decode(&mut batch).context("llama decode failed"))?;
            }

            timer.stop();
            Ok(GenerateResponse {
                text: String::from_utf8_lossy(&text_bytes).into_owned(),
                tokens_in,
                tokens_out,
                finish,
                capacity: Some(capacity),
                diagnostics: None,
            })
        })();
        // checked() and explicit returns stop at the boundary, before native
        // locals are dropped. Teardown stays outside both success/error phases.
        drop(timer.phase_scope.take());
        match result {
            Ok(mut response) => {
                response.diagnostics = Some(timer.diagnostics);
                Ok(response)
            }
            Err(error) => Err(crate::ModelDiagnosticError::attach(
                error,
                timer.diagnostics,
            )),
        }
    }
}

#[cfg(test)]
mod llama_vocab_fixture;

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn slots_share_a_backend_across_threads_and_reference_drops() {
        let first = shared_backend().unwrap();
        let other = std::thread::spawn(shared_backend).join().unwrap().unwrap();
        assert!(Arc::ptr_eq(&first, &other));
        let retained = Arc::downgrade(&first);
        drop(first);
        drop(other);
        let reopened = shared_backend().unwrap();
        assert!(Arc::ptr_eq(&retained.upgrade().unwrap(), &reopened));
    }

    #[test]
    fn bos_is_added_only_when_required_and_not_already_templated() {
        let bos = LlamaToken(1);
        let word = LlamaToken(2);
        let mut tokens = vec![word];
        ensure_bos(&mut tokens, bos, false);
        assert_eq!(tokens, vec![word]);
        ensure_bos(&mut tokens, bos, true);
        assert_eq!(tokens, vec![bos, word]);
        ensure_bos(&mut tokens, bos, true);
        assert_eq!(tokens, vec![bos, word]);
    }

    #[test]
    fn zero_context_is_rejected_before_model_loading() {
        let error = LlamaCppSlot::new(Path::new("does-not-exist.gguf"), 0)
            .err()
            .unwrap();
        assert!(error.to_string().contains("context size"));
    }

    fn required_fixture() -> PathBuf {
        let path = std::env::var_os("TROLLM_TEST_MODEL")
            .filter(|value| !value.is_empty())
            .expect(
                "native acceptance requires TROLLM_TEST_MODEL pointing to an existing GGUF fixture",
            );
        let path = PathBuf::from(path);
        assert!(
            path.is_file(),
            "TROLLM_TEST_MODEL is not a file: {}",
            path.display()
        );
        path
    }

    /// Real generation acceptance, separate from vocabulary-only grammar checks.
    #[test]
    #[ignore = "requires existing GGUF fixture via TROLLM_TEST_MODEL and real inference"]
    fn generate_smoke_with_real_weights() {
        let path = required_fixture();
        let mut slot = LlamaCppSlot::new(&path, 2048).unwrap();
        let mut timing = crate::ModelCallTiming::default();
        let resp = slot
            .generate_with_timing(
                GenerateRequest {
                    prompt: "The capital of France is".into(),
                    grammar_gbnf: None,
                    max_tokens: 16,
                    max_duration: None,
                    stop: vec![],
                },
                Some(&mut timing),
            )
            .unwrap();
        assert!(matches!(
            resp.finish,
            FinishReason::Stop | FinishReason::Length
        ));
        assert!(resp.tokens_out > 0);
        assert!(timing.first_sampled_token_ms.is_some());
    }

    /// Grammar smoke test: with weights, a fence-constrained generation must
    /// parse through `extract_tool_calls`.
    #[test]
    #[ignore = "requires existing instruction GGUF fixture via TROLLM_TEST_MODEL and real inference"]
    fn grammar_constrained_generation_parses() {
        let path = required_fixture();
        // Match the runtime's required-call completion and its projected argument schema.
        let tool = ("tracker".to_owned(), "get_issue".to_owned());
        let schema = serde_json::json!({
            "type":"object","properties":{"id":{"type":"integer"}},"required":["id"],"additionalProperties":false
        });
        let grammar = crate::fence::tool_call_grammar_with_argument_schemas(
            std::slice::from_ref(&tool),
            &[(tool.clone(), schema)].into_iter().collect(),
            crate::fence::ToolCallGrammarMode::SingleToolCall,
        );
        let mut slot = LlamaCppSlot::with_options(
            &path,
            2048,
            LlamaCppOptions {
                temperature: 0.0,
                ..Default::default()
            },
        )
        .unwrap();
        let resp = slot
            .generate(GenerateRequest {
                prompt: "Call tracker.get_issue for issue 7. Its args object has one integer field named id. Return one complete tool call.".into(),
                grammar_gbnf: Some(grammar),
                max_tokens: 128,
                max_duration: None,
                stop: vec![],
            })
            .unwrap();
        let calls = crate::fence::extract_tool_calls(&resp.text);
        assert!(
            !calls.is_empty(),
            "expected at least one fence: {:?}",
            resp.text
        );
        assert!(
            calls.iter().all(Result::is_ok),
            "incomplete or invalid constrained response: {:?}",
            resp.text
        );
        assert!(calls.iter().all(|call| {
            let call = call.as_ref().unwrap();
            call.server == "tracker" && call.tool == "get_issue"
        }));
    }

    /// Deterministic native grammar semantics using a generated vocabulary only:
    /// no model tensors, inference context, or generated response is involved.
    #[test]
    fn grammar_semantics_with_fixture_vocabulary() {
        use crate::fence::{
            tool_call_grammar_with_argument_schemas, tool_call_grammar_with_mode,
            ToolCallGrammarMode,
        };
        use llama_cpp_2::token::data::LlamaTokenData;
        use llama_cpp_2::token::data_array::LlamaTokenDataArray;

        let fixture = llama_vocab_fixture::VocabularyFixture::new().unwrap();
        let backend = shared_backend().unwrap();
        let model = LlamaModel::load_from_file(
            &backend,
            fixture.path(),
            &LlamaModelParams::default().with_vocab_only(true),
        )
        .expect("failed to load GGUF fixture vocabulary");
        let vocab = model.vocab();
        let eos = vocab.eos();
        assert!(
            eos.0 >= 0 && vocab.is_eog(eos),
            "fixture needs an EOS token"
        );
        let pairs = [
            ("tracker".to_string(), "get_issue".to_string()),
            ("files".to_string(), "read".to_string()),
            ("we\"ird\\שרת".to_string(), "t\t工具".to_string()),
            ("local".to_string(), "calculate".to_string()),
            ("local".to_string(), "assert_equal".to_string()),
            ("generic".to_string(), "operation".to_string()),
            ("generic".to_string(), "bound".to_string()),
            ("generic".to_string(), "optional".to_string()),
            ("generic".to_string(), "open".to_string()),
            ("flow".to_string(), "choose".to_string()),
        ];
        assert_eq!(
            crate::fence::tool_call_grammar(&pairs),
            tool_call_grammar_with_mode(&pairs, ToolCallGrammarMode::ProseOrToolCalls)
        );
        let fence = |server: &str, tool: &str, args: serde_json::Value| {
            // Preserve the grammar's field order, independently of map ordering.
            format!(
                "<tool_call>{{\"server\":{},\"tool\":{},\"args\":{args}}}</tool_call>",
                serde_json::to_string(server).unwrap(),
                serde_json::to_string(tool).unwrap()
            )
        };
        let first = fence("tracker", "get_issue", serde_json::json!({"id": 7}));
        let mut cases = vec![
            (first.clone(), true),
            (fence("files", "read", serde_json::json!({})), true),
            // Grammar checks the granted pair and JSON shape. Decimal bounds
            // and calculator argument semantics belong to gateway validation.
            (
                fence(
                    "local",
                    "calculate",
                    serde_json::json!({"operation": "add", "left": "39.99", "right": "40.10"}),
                ),
                true,
            ),
            (
                fence(
                    &pairs[2].0,
                    &pairs[2].1,
                    serde_json::json!({"text": "quote \" \\ <tool_call></tool_call>"}),
                ),
                true,
            ),
            (format!("{first}\n{first}"), true),
            ("Finished without tools. <other>".to_string(), true),
            (fence("tracker", "read", serde_json::json!({})), false),
            (fence("local", "unknown", serde_json::json!({})), false),
            (fence("local", "get_issue", serde_json::json!({})), false),
            (fence("tracker", "calculate", serde_json::json!({})), false),
            (fence("unknown", "get_issue", serde_json::json!({})), false),
            (fence("tracker", "get_issue", serde_json::json!([])), false),
            (format!("prose {first}"), false),
            (format!("{first} trailing prose"), false),
            ("prose <tool_call> invalid".to_string(), false),
            ("prose <<tool_call> invalid".to_string(), false),
            ("<tool_call>{bad}</tool_call>".to_string(), false),
            ("<tool_call>{\"server\":\"tracker\"".to_string(), false),
            (first.trim_end_matches("</tool_call>").to_string(), false),
        ];
        cases.push((first.replace("\"id\":7", "\"id\":7,"), false));
        let mut cases: Vec<_> = cases
            .into_iter()
            .map(|(text, expected)| (ToolCallGrammarMode::ProseOrToolCalls, text, expected))
            .collect();
        let second = fence("files", "read", serde_json::json!({}));
        for (mode, text, expected) in [
            (ToolCallGrammarMode::SingleToolCall, first.clone(), true),
            (
                ToolCallGrammarMode::SingleToolCall,
                format!("{first}\n{second}"),
                false,
            ),
            (
                ToolCallGrammarMode::SingleToolCall,
                "Finished without tools.".to_string(),
                false,
            ),
            (
                ToolCallGrammarMode::SingleToolCall,
                fence("unknown", "get_issue", serde_json::json!({})),
                false,
            ),
            (
                ToolCallGrammarMode::SingleToolCall,
                fence("tracker", "read", serde_json::json!({})),
                false,
            ),
            (
                ToolCallGrammarMode::SingleToolCall,
                "<tool_call>{bad}</tool_call>".to_string(),
                false,
            ),
            (ToolCallGrammarMode::SingleToolCall, String::new(), false),
            (ToolCallGrammarMode::ToolCallsOnly, first.clone(), true),
            (
                ToolCallGrammarMode::ToolCallsOnly,
                format!("{first}\n{second}"),
                true,
            ),
            (
                ToolCallGrammarMode::ToolCallsOnly,
                "Finished without tools.".to_string(),
                false,
            ),
            (
                ToolCallGrammarMode::ToolCallsOnly,
                fence("tracker", "read", serde_json::json!({})),
                false,
            ),
            (ToolCallGrammarMode::ToolCallsOnly, String::new(), false),
        ] {
            cases.push((mode, text, expected));
        }
        let argument_schemas = std::collections::BTreeMap::from([
            (
                ("local".into(), "assert_equal".into()),
                serde_json::json!({"type":"object", "properties":{}, "additionalProperties":false}),
            ),
            (
                ("flow".into(), "choose".into()),
                serde_json::json!({"type":"object", "properties":{"route":{"type":"string","enum":["finish", "quote\"slash\\", "line\nשלום"]}}, "required":["route"],"additionalProperties":false}),
            ),
            (
                ("generic".into(), "operation".into()),
                serde_json::json!({
                    "type":"object", "properties":{"left":{"type":"number"}, "nodeId":{"type":"string"}},
                    "required":["left","nodeId"], "additionalProperties":false
                }),
            ),
            (
                ("generic".into(), "bound".into()),
                serde_json::json!({
                    "type":"object", "properties":{}, "additionalProperties":false
                }),
            ),
            (
                ("generic".into(), "optional".into()),
                serde_json::json!({
                    "type":"object", "properties":{
                        "a":{"type":"string"},
                        "b":{"$ref":"#/$defs/count"},
                        "c":{"type":"boolean"}
                    },
                    "$defs":{"count":{"type":"integer"}},
                    "required":["b"], "additionalProperties":false
                }),
            ),
            (
                ("generic".into(), "open".into()),
                serde_json::json!({
                    "type":"object", "properties":{"a":{"type":"string"}},
                    "required":["a"]
                }),
            ),
        ]);
        for (args, expected) in [
            (serde_json::json!({"left":39.99,"nodeId":"node-1"}), true),
            (serde_json::json!({}), false),
            (serde_json::json!({"left":39.99}), false),
            (serde_json::json!({"left":"39.99","nodeId":"node-1"}), false),
            (serde_json::json!({"left":39.99,"node_id":"node-1"}), false),
            (serde_json::json!({"left":39.99,"nodeId":7}), false),
        ] {
            cases.push((
                ToolCallGrammarMode::SingleToolCall,
                fence("generic", "operation", args),
                expected,
            ));
        }
        for (args, expected) in [
            (serde_json::json!({"b":1}), true),
            (serde_json::json!({"a":"start","b":1}), true),
            (serde_json::json!({"b":1,"c":false}), true),
            (serde_json::json!({"a":"start","b":1,"c":true}), true),
            (serde_json::json!({}), false),
            (serde_json::json!({"a":"start","c":true}), false),
            (serde_json::json!({"b":1.5}), false),
            (serde_json::json!({"b":"1"}), false),
            (serde_json::json!({"b":1,"unknown":2}), false),
        ] {
            cases.push((
                ToolCallGrammarMode::SingleToolCall,
                fence("generic", "optional", args),
                expected,
            ));
        }
        for (args, expected) in [
            (serde_json::json!({"a":"start"}), true),
            (
                serde_json::json!({"a":"start","extra":[true,null,{}]}),
                true,
            ),
            (serde_json::json!({"extra":1}), false),
        ] {
            cases.push((
                ToolCallGrammarMode::SingleToolCall,
                fence("generic", "open", args),
                expected,
            ));
        }
        cases.push((
            ToolCallGrammarMode::SingleToolCall,
            fence("generic", "bound", serde_json::json!({})),
            true,
        ));
        for (route, expected) in [
            ("finish", true),
            ("quote\"slash\\", true),
            ("line\nשלום", true),
            ("invented", false),
            ("", false),
        ] {
            cases.push((
                ToolCallGrammarMode::SingleToolCall,
                fence("flow", "choose", serde_json::json!({"route":route})),
                expected,
            ));
        }
        let choice = fence("flow", "choose", serde_json::json!({"route":"finish"}));
        cases.push((
            ToolCallGrammarMode::SingleToolCall,
            format!("{choice}{choice}"),
            false,
        ));
        cases.push((
            ToolCallGrammarMode::SingleToolCall,
            choice.replace(
                "\"route\":\"finish\"",
                "\"route\":\"finish\",\"route\":\"finish\"",
            ),
            false,
        ));
        // The recorded failure emitted this correct prefix, then one newline
        // and 994 spaces inside empty args. Reject the whitespace during decode,
        // rather than merely detecting that its closing fence never arrived.
        let whitespace_replay = format!(
            "<tool_call>\n{{\n  \"server\": \"local\",\n  \"tool\": \"assert_equal\",\n  \"args\": {{\n{}",
            " ".repeat(994)
        );
        cases.push((
            ToolCallGrammarMode::SingleToolCall,
            whitespace_replay.clone(),
            false,
        ));
        let bound = fence("local", "assert_equal", serde_json::json!({}));
        let string_payload = format!("left{}\n\tright", " ".repeat(995));
        let nested = fence(
            "files",
            "read",
            serde_json::json!({"nested":[{"value":string_payload},true,null]}),
        );
        let dynamic = fence(
            "generic",
            "operation",
            serde_json::json!({"left":1,"nodeId":string_payload}),
        );
        let pretty = "<tool_call>\n{\n  \"server\": \"local\",\n  \"tool\": \"assert_equal\",\n  \"args\": { \t\r\n}\n}\n</tool_call>";
        for mode in [
            ToolCallGrammarMode::SingleToolCall,
            ToolCallGrammarMode::ToolCallsOnly,
            ToolCallGrammarMode::ProseOrToolCalls,
        ] {
            for text in [
                bound.clone(),
                pretty.to_string(),
                nested.clone(),
                dynamic.clone(),
            ] {
                cases.push((mode, text, true));
            }
            for count in [4, 5, 995] {
                cases.push((
                    mode,
                    bound.replace(
                        "\"args\":{}",
                        &format!("\"args\":{{{}}}", " ".repeat(count)),
                    ),
                    count == 4,
                ));
            }
            cases.push((mode, format!("{bound}{}", " ".repeat(5)), false));
            // Two adjacent ws sites allow eight characters before the closing
            // fence, but cannot make an unbounded whitespace run.
            cases.push((
                mode,
                bound.replace("</tool_call>", &format!("{}</tool_call>", " ".repeat(8))),
                true,
            ));
            cases.push((
                mode,
                bound.replace("</tool_call>", &format!("{}</tool_call>", " ".repeat(9))),
                false,
            ));
        }
        cases.push((
            ToolCallGrammarMode::SingleToolCall,
            format!("{}{bound}", " ".repeat(4)),
            true,
        ));
        cases.push((
            ToolCallGrammarMode::SingleToolCall,
            format!("{}{bound}", " ".repeat(5)),
            false,
        ));
        // Ordinary prose is data, not tool-call syntax whitespace.
        cases.push((
            ToolCallGrammarMode::ProseOrToolCalls,
            format!("Prose{}still prose", " ".repeat(995)),
            true,
        ));
        for (mode, text, expected) in cases {
            let grammar = tool_call_grammar_with_argument_schemas(&pairs, &argument_schemas, mode);
            let mut sampler = LlamaSampler::grammar(&model, &grammar, "root").unwrap();
            let tokens = vocab.tokenize(text.as_bytes(), false, false);
            let decoded: Vec<u8> = tokens
                .iter()
                .flat_map(|&token| vocab.token_to_piece(token, false, None))
                .collect();
            assert_eq!(
                decoded,
                text.as_bytes(),
                "fixture vocabulary must preserve candidate bytes for {text:?}"
            );
            let mut accepted = true;
            let mut accepted_bytes = 0;
            for token in tokens.into_iter().chain(std::iter::once(eos)) {
                let mut candidate =
                    LlamaTokenDataArray::new(vec![LlamaTokenData::new(token, 0.0, 0.0)], false);
                sampler.apply(&mut candidate);
                if !candidate.data[0].logit().is_finite() {
                    accepted = false;
                    break;
                }
                // Never accept rejected tokens: llama.cpp assumes admissibility.
                sampler.accept(token);
                accepted_bytes += vocab.token_to_piece(token, false, None).len();
            }
            if text == whitespace_replay {
                assert!(accepted_bytes <= 76, "recorded whitespace loop must be blocked before its long suffix: {accepted_bytes}");
            }
            assert_eq!(
                accepted, expected,
                "native grammar acceptance for {mode:?}: {text:?}"
            );
        }
    }
}
