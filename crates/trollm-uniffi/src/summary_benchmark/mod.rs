//! The fixed Summary-30 workload runs the ordinary local model adapters. Android
//! owns the ordered campaign journal, foreground worker and safety observations.

mod cleanup;

use crate::{TrollmError, TrollmRuntime};
use anyhow::{ensure, Context, Result};
use serde::Deserialize;
use std::collections::{BTreeMap, BTreeSet};
#[cfg(feature = "llama")]
use std::path::Path;
use std::sync::{
    atomic::{AtomicBool, Ordering},
    Arc, LazyLock, Mutex,
};
use std::time::{Duration, Instant};
use trollm_models::ModelEngine;

const PROFILE_JSON: &str = include_str!("profile.json");
const TASKS_JSON: &str = include_str!("tasks.json");
const PROMPT: &str =
    include_str!("../../../../flows/starters/text-summary/prompts/minimal-summary.md");
const CONTEXT: u32 = 4096;
#[cfg(feature = "llama")]
const OUTPUT_LIMIT: u32 = 2048;
#[cfg(feature = "llama")]
const CHECK_OUTPUT_LIMIT: u32 = 32;
#[cfg(feature = "llama")]
const REPLY_LIMIT: usize = 24 * 1024;

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct Profile {
    protocol_id: String,
    profile_id: String,
    prompt_sha256: String,
    deadline_ms: Vec<u64>,
    settings: Settings,
    models: Vec<Model>,
    schedule: Vec<Cell>,
}

#[derive(Deserialize, PartialEq)]
#[serde(rename_all = "camelCase")]
struct Settings {
    context_tokens: u32,
    max_output_tokens: u32,
    max_total_tokens: u32,
    temperature: f32,
    top_p: f32,
    threads: i32,
    batch_threads: i32,
    batch_tokens: u32,
    micro_batch_tokens: u32,
}

const SETTINGS: Settings = Settings {
    context_tokens: CONTEXT,
    max_output_tokens: 2048,
    max_total_tokens: CONTEXT,
    temperature: 0.2,
    top_p: 0.95,
    threads: 4,
    batch_threads: 4,
    batch_tokens: 2048,
    micro_batch_tokens: 512,
};

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct Model {
    config_id: String,
    engine: ModelEngine,
    sha256: String,
    size_bytes: u64,
    gguf_template_sha256: String,
    effective_template_sha256: String,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct Cell {
    number: u32,
    config_id: String,
    task_id: String,
    prompt_sha256: String,
    prompt_bytes: usize,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Task {
    id: String,
    input: String,
}

struct Workload {
    profile: Profile,
    prompts: BTreeMap<String, String>,
}

impl Workload {
    fn parse(profile_json: &str, tasks_json: &str) -> Result<Self> {
        use trollm_core::{plan::hex_sha256, template};
        let profile: Profile = serde_json::from_str(profile_json)?;
        ensure!(
            profile.protocol_id == "summary-30-v1"
                && profile.profile_id == "android-phone-v1"
                && profile.deadline_ms == [60_000, 300_000]
                && profile.settings == SETTINGS
                && profile.models.len() == 6
                && profile.schedule.len() == 180
                && profile.prompt_sha256 == hex_sha256(PROMPT.as_bytes()),
            "invalid Summary-30 profile"
        );
        let mut prompts = BTreeMap::new();
        let tasks: Vec<Task> = serde_json::from_str(tasks_json)?;
        ensure!(tasks.len() == 30, "invalid Summary-30 task count");
        for task in tasks {
            ensure!(
                prompts
                    .insert(
                        task.id,
                        template::render(PROMPT, &serde_json::json!({}), &task.input)?
                    )
                    .is_none(),
                "duplicate Summary-30 task"
            );
        }
        let model_ids: BTreeSet<_> = profile
            .models
            .iter()
            .map(|model| &model.config_id)
            .collect();
        ensure!(model_ids.len() == 6, "duplicate model configurations");
        let bitnet_template = hex_sha256(trollm_models::BITNET_CHAT_TEMPLATE.as_bytes());
        for model in &profile.models {
            let effective = if model.engine == ModelEngine::BitNet {
                &bitnet_template
            } else {
                &model.gguf_template_sha256
            };
            ensure!(
                model.gguf_template_sha256.len() == 64
                    && model
                        .gguf_template_sha256
                        .bytes()
                        .all(|c| matches!(c, b'0'..=b'9'|b'a'..=b'f'))
                    && &model.effective_template_sha256 == effective,
                "invalid Summary-30 chat template"
            );
            model
                .engine
                .validate_asset(&model.sha256, CONTEXT, Some(model.size_bytes))?;
        }
        let mut pairs = BTreeSet::new();
        for (index, cell) in profile.schedule.iter().enumerate() {
            let prompt = prompts
                .get(&cell.task_id)
                .context("unknown Summary-30 task")?;
            ensure!(
                cell.number as usize == index + 1
                    && model_ids.contains(&cell.config_id)
                    && pairs.insert((&cell.config_id, &cell.task_id))
                    && cell.prompt_bytes == prompt.len()
                    && cell.prompt_sha256 == hex_sha256(prompt.as_bytes()),
                "invalid Summary-30 schedule or input"
            );
        }
        Ok(Self { profile, prompts })
    }

    fn call(&self, number: u32) -> Result<(&Model, &str)> {
        let cell = self
            .profile
            .schedule
            .get(number.checked_sub(1).context("invalid call number")? as usize)
            .context("invalid call number")?;
        let model = self
            .profile
            .models
            .iter()
            .find(|model| model.config_id == cell.config_id)
            .context("invalid configuration")?;
        Ok((model, self.prompts[&cell.task_id].as_str()))
    }
}

static WORKLOAD: LazyLock<Result<Workload>> =
    LazyLock::new(|| Workload::parse(PROFILE_JSON, TASKS_JSON));

fn workload() -> Result<&'static Workload, TrollmError> {
    WORKLOAD
        .as_ref()
        .map_err(|_| TrollmError::Run("invalid embedded Summary-30 workload".into()))
}

#[derive(uniffi::Enum, Debug, PartialEq, Eq)]
pub enum SummaryBenchmarkOutcome {
    Completed,
    Timeout,
    Failed,
    Blocked,
    Interrupted,
}

#[derive(uniffi::Record)]
pub struct SummaryBenchmarkCall {
    pub outcome: SummaryBenchmarkOutcome,
    pub finish: Option<String>,
    pub elapsed_ms: u64,
    pub weight_verify_ms: Option<u64>,
    pub load_ms: Option<u64>,
    pub prepare_ms: Option<u64>,
    pub prefill_ms: Option<u64>,
    pub generation_ms: Option<u64>,
    pub first_sampled_token_ms: Option<u64>,
    pub input_tokens: Option<u32>,
    pub output_tokens: Option<u32>,
    /// Private local answer. The Android export explicitly projects numeric fields.
    pub response_text: Option<String>,
}

impl SummaryBenchmarkCall {
    fn new() -> Self {
        Self {
            outcome: SummaryBenchmarkOutcome::Failed,
            finish: None,
            elapsed_ms: 0,
            weight_verify_ms: None,
            load_ms: None,
            prepare_ms: None,
            prefill_ms: None,
            generation_ms: None,
            first_sampled_token_ms: None,
            input_tokens: None,
            output_tokens: None,
            response_text: None,
        }
    }
}

/// Session lifetime excludes other in-process model workers. Android keeps the
/// handle until the current native operation has returned, even after a stop.
#[derive(uniffi::Object)]
pub struct SummaryBenchmarkSession {
    #[cfg(feature = "llama")]
    base: std::path::PathBuf,
    #[cfg(feature = "llama")]
    android_storage: Option<crate::diagnostic::AndroidStorage>,
    deadline: Duration,
    preflight: bool,
    stopped: Arc<AtomicBool>,
    call_lock: Mutex<()>,
}

#[uniffi::export]
impl SummaryBenchmarkSession {
    /// Native decode and loading have cooperative boundaries. The caller must
    /// keep this session alive until the call returns.
    pub fn request_stop(&self) {
        self.stopped.store(true, Ordering::Release);
    }

    pub fn run_call(
        &self,
        number: u32,
        model_path: String,
    ) -> Result<SummaryBenchmarkCall, TrollmError> {
        let _guard = self
            .call_lock
            .try_lock()
            .map_err(|_| TrollmError::Run("a Summary-30 call is already active".into()))?;
        if self.preflight && !(1..=6).contains(&number) {
            return Err(TrollmError::Run("invalid Summary-30 preflight call".into()));
        }
        let (model, prompt) = workload()?.call(number).map_err(TrollmError::run)?;
        let mut measured = SummaryBenchmarkCall::new();
        let started = Instant::now();
        #[cfg(feature = "llama")]
        self.generate(
            model,
            prompt,
            Path::new(&model_path),
            started,
            &mut measured,
        );
        #[cfg(not(feature = "llama"))]
        let _ = (model, prompt, model_path);
        measured.elapsed_ms = elapsed_ms(started);
        if self.stopped.load(Ordering::Acquire) {
            measured.outcome = SummaryBenchmarkOutcome::Interrupted;
        } else if started.elapsed() >= self.deadline {
            measured.outcome = SummaryBenchmarkOutcome::Timeout;
        }
        if measured.outcome != SummaryBenchmarkOutcome::Completed {
            measured.finish = None;
        }
        Ok(measured)
    }
}

fn elapsed_ms(started: Instant) -> u64 {
    started.elapsed().as_millis().min(u128::from(u64::MAX)) as u64
}

#[cfg(feature = "llama")]
impl SummaryBenchmarkSession {
    fn generate(
        &self,
        model: &Model,
        prompt: &str,
        model_path: &Path,
        started: Instant,
        measured: &mut SummaryBenchmarkCall,
    ) {
        use trollm_models::llama::LlamaCppOptions;
        use trollm_models::{
            FinishReason, GenerateRequest, LocalContextOptions, ModelCallTiming,
            ModelDiagnosticError,
        };
        let checkpoint = || -> Result<()> {
            ensure!(
                !self.stopped.load(Ordering::Acquire),
                "benchmark interrupted"
            );
            ensure!(
                started.elapsed() < self.deadline,
                "benchmark deadline exceeded"
            );
            Ok(())
        };
        if checkpoint().is_err() {
            return;
        }
        let path = match crate::frozen_replay::selected_model_path(
            &self.base,
            self.android_storage.as_ref(),
            model_path,
            model.size_bytes,
        ) {
            Ok(path) => path,
            Err(_) => {
                measured.outcome = SummaryBenchmarkOutcome::Blocked;
                return;
            }
        };
        let verify_started = Instant::now();
        let weights = crate::run::verify_weights_with_checkpoint(
            &path,
            &model.sha256,
            "summary-benchmark",
            &checkpoint,
        );
        measured.weight_verify_ms = Some(elapsed_ms(verify_started));
        let weights = match weights {
            Ok(weights) => weights,
            Err(_) => {
                measured.outcome = SummaryBenchmarkOutcome::Blocked;
                return;
            }
        };
        if weights
            .check_path_after("summary-benchmark", checkpoint)
            .is_err()
        {
            measured.outcome = SummaryBenchmarkOutcome::Blocked;
            return;
        }
        let load_started = Instant::now();
        let slot = crate::run::load_native_model(
            &path,
            CONTEXT,
            LlamaCppOptions {
                temperature: SETTINGS.temperature,
                top_p: SETTINGS.top_p,
                ..Default::default()
            },
            model.engine,
            Some(&model.sha256),
            false,
            Some(trollm_models::ModelLoadControl::new(
                self.stopped.clone(),
                started + self.deadline,
            )),
        );
        measured.load_ms = Some(elapsed_ms(load_started));
        let Ok(mut slot) = slot else {
            return;
        };
        if weights
            .check_path_after("summary-benchmark", checkpoint)
            .is_err()
        {
            measured.outcome = SummaryBenchmarkOutcome::Blocked;
            return;
        }
        // Whole-file SHA-256 pins the embedded metadata. The active template
        // can differ intentionally, as it does for the BitNet adapter.
        if !slot.local_chat_template().is_ok_and(|template| {
            trollm_core::plan::hex_sha256(template.as_bytes()) == model.effective_template_sha256
        }) {
            measured.outcome = SummaryBenchmarkOutcome::Blocked;
            return;
        }
        let Some(remaining) = self.deadline.checked_sub(started.elapsed()) else {
            return;
        };
        let mut timing = ModelCallTiming::default();
        timing.cancel = Some(self.stopped.clone());
        timing.local_context = Some(LocalContextOptions {
            threads: SETTINGS.threads,
            batch_threads: SETTINGS.batch_threads,
            batch_tokens: SETTINGS.batch_tokens,
            micro_batch_tokens: SETTINGS.micro_batch_tokens,
        });
        let reply = slot.generate_with_timing(
            GenerateRequest {
                prompt: prompt.to_owned(),
                grammar_gbnf: None,
                max_tokens: if self.preflight {
                    CHECK_OUTPUT_LIMIT
                } else {
                    OUTPUT_LIMIT
                },
                max_duration: Some(remaining),
                stop: vec![],
            },
            Some(&mut timing),
        );
        measured.first_sampled_token_ms = timing.first_sampled_token_ms;
        let diagnostics = match &reply {
            Ok(response) => response.diagnostics.as_ref(),
            Err(error) => error
                .downcast_ref::<ModelDiagnosticError>()
                .map(|error| &error.diagnostics),
        };
        if let Some(diagnostics) = diagnostics {
            measured.prepare_ms = diagnostics.prepare_ms;
            measured.prefill_ms = diagnostics.prefill_ms;
            measured.generation_ms = diagnostics.generation_ms;
        }
        // The verified model must still be the file loaded for this call. A
        // changed file must never produce an eligible result.
        if weights
            .check_path_after("summary-benchmark", || Ok(()))
            .is_err()
        {
            measured.outcome = SummaryBenchmarkOutcome::Blocked;
            return;
        }
        let Ok(response) = reply else {
            return;
        };
        measured.input_tokens = Some(response.tokens_in);
        measured.output_tokens = Some(response.tokens_out);
        if !self.preflight && response.text.len() <= REPLY_LIMIT {
            measured.response_text = Some(response.text);
        }
        let expected_settings = response.diagnostics.as_ref().is_some_and(|d| {
            d.settings.configured_context_tokens == Some(CONTEXT)
                && d.settings.configured_threads == Some(SETTINGS.threads)
                && d.settings.configured_batch_threads == Some(SETTINGS.batch_threads)
                && d.settings.batch_tokens == Some(SETTINGS.batch_tokens)
                && d.settings.micro_batch_tokens == Some(SETTINGS.micro_batch_tokens)
        });
        if !expected_settings {
            return;
        }
        match response.finish {
            FinishReason::Stop => {
                measured.outcome = SummaryBenchmarkOutcome::Completed;
                measured.finish = Some("stop".into());
            }
            FinishReason::Length => {
                measured.outcome = SummaryBenchmarkOutcome::Completed;
                measured.finish = Some("length".into());
            }
            FinishReason::Timeout => measured.outcome = SummaryBenchmarkOutcome::Timeout,
            FinishReason::GrammarReject => (),
        }
    }
}

#[uniffi::export]
impl TrollmRuntime {
    /// Pin metadata is visible before the user downloads model weights.
    pub fn summary_benchmark_profile_json(&self) -> String {
        PROFILE_JSON.to_owned()
    }

    pub fn summary_benchmark_available(&self) -> bool {
        cfg!(all(feature = "llama", feature = "bitnet")) && self.android_storage.is_some()
    }

    pub fn start_summary_benchmark(
        &self,
        deadline_ms: u64,
        preflight: bool,
    ) -> Result<Arc<SummaryBenchmarkSession>, TrollmError> {
        if !self.summary_benchmark_available() {
            return Err(TrollmError::Run(
                "Summary-30 requires ordinary and BitNet local engines on Android".into(),
            ));
        }
        if !workload()?.profile.deadline_ms.contains(&deadline_ms)
            || (preflight && deadline_ms != 300_000)
        {
            return Err(TrollmError::Run("unsupported Summary-30 deadline".into()));
        }
        self.admit_summary_benchmark(deadline_ms, preflight)
    }
}

impl TrollmRuntime {
    // Both the short configuration checks and full campaigns use this
    // admission path. A stop request does not retire a still-live session.
    fn admit_summary_benchmark(
        &self,
        deadline_ms: u64,
        preflight: bool,
    ) -> Result<Arc<SummaryBenchmarkSession>, TrollmError> {
        let _admission = self.resume_lock.lock().unwrap();
        self.check_frozen_replay_overlap()?;
        if self.runs.has_active() {
            return Err(TrollmError::Run(
                "finish the active workload before starting Summary-30".into(),
            ));
        }
        let session = Arc::new(SummaryBenchmarkSession {
            #[cfg(feature = "llama")]
            base: self.base.clone(),
            #[cfg(feature = "llama")]
            android_storage: self.android_storage.clone(),
            deadline: Duration::from_millis(deadline_ms),
            preflight,
            stopped: Arc::new(AtomicBool::new(false)),
            call_lock: Mutex::new(()),
        });
        *self.summary_benchmark.lock().unwrap() = Arc::downgrade(&session);
        Ok(session)
    }

    pub(crate) fn has_active_summary_benchmark(&self) -> bool {
        self.summary_benchmark.lock().unwrap().upgrade().is_some()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn exact_180_call_profile_and_prompt_bytes() {
        let w = workload().unwrap();
        assert_eq!(
            w.profile.models.iter().map(|m| m.size_bytes).sum::<u64>(),
            7_353_512_288
        );
        assert_eq!(w.profile.schedule[0].config_id, "granite33-2b-iq3_m");
        assert_eq!(w.profile.schedule[179].config_id, "bitnet-i2s");
        assert_eq!(w.profile.schedule[179].task_id, "T30");
        assert_eq!(
            w.profile.schedule[..6]
                .iter()
                .map(|cell| &cell.config_id)
                .collect::<BTreeSet<_>>()
                .len(),
            6
        );
        assert!(w
            .profile
            .schedule
            .windows(2)
            .all(|pair| pair[0].config_id != pair[1].config_id));
        for number in 1..=180 {
            let (model, prompt) = w.call(number).unwrap();
            assert!(prompt.starts_with("Write a short prose summary"));
            assert!(!prompt.contains("must_preserve"));
            assert_eq!(
                model.config_id,
                w.profile.schedule[number as usize - 1].config_id
            );
        }
        assert!(w.call(0).is_err());
        assert!(w.call(181).is_err());
    }

    #[test]
    fn only_bitnet_uses_a_separately_pinned_tokenizer_template() {
        let parsed = workload().unwrap();
        let model = parsed
            .profile
            .models
            .iter()
            .find(|m| m.engine == ModelEngine::BitNet)
            .unwrap();
        assert_ne!(model.gguf_template_sha256, model.effective_template_sha256);
        let drift = PROFILE_JSON.replacen(
            &model.effective_template_sha256,
            &model.gguf_template_sha256,
            1,
        );
        assert!(Workload::parse(&drift, TASKS_JSON).is_err());
        for m in parsed
            .profile
            .models
            .iter()
            .filter(|m| m.engine != ModelEngine::BitNet)
        {
            assert_eq!(m.gguf_template_sha256, m.effective_template_sha256);
        }
    }

    #[cfg(feature = "llama")]
    #[test]
    #[ignore = "requires reviewed local GGUF template metadata, no weights"]
    fn render_all_profile_messages_with_original_templates() {
        use trollm_core::plan::hex_sha256;
        let home =
            std::env::var_os("TROLLM_TEST_SUMMARY_TEMPLATES").expect("template metadata directory");
        let w = workload().unwrap();
        for number in 1..=180 {
            let (model, prompt) = w.call(number).unwrap();
            let file = Path::new(&home).join(format!("{}.gguf-template.txt", model.config_id));
            let embedded = std::fs::read_to_string(file).unwrap();
            assert_eq!(hex_sha256(embedded.as_bytes()), model.gguf_template_sha256);
            let template = if model.engine == ModelEngine::BitNet {
                trollm_models::BITNET_CHAT_TEMPLATE
            } else {
                &embedded
            };
            assert_eq!(
                hex_sha256(template.as_bytes()),
                model.effective_template_sha256
            );
            let rendered =
                trollm_models::chat::render_chat(template, prompt, "<bos>", "<eos>").unwrap();
            assert_eq!(
                rendered.matches(prompt.trim()).count(),
                1,
                "call {number} must include the authored task once"
            );
            if model.engine == ModelEngine::BitNet {
                assert_eq!(
                    rendered,
                    format!("User: {}<|eot_id|>Assistant: ", prompt.trim())
                );
            }
        }
    }

    #[test]
    fn active_summary_session_excludes_ordinary_start_and_resume_until_released() {
        let root =
            std::env::temp_dir().join(format!("trollm-summary-lease-{}", uuid::Uuid::new_v4()));
        let runtime = TrollmRuntime::new(root.to_str().unwrap().into(), None).unwrap();
        let session = runtime.admit_summary_benchmark(60_000, false).unwrap();
        assert!(runtime.has_active_run());
        assert!(
            matches!(runtime.start_run("a".repeat(64), String::new()), Err(TrollmError::Run(message)) if message.contains("Summary-30"))
        );
        assert!(
            matches!(runtime.resume(uuid::Uuid::new_v4().to_string()), Err(TrollmError::Run(message)) if message.contains("Summary-30"))
        );
        session.request_stop();
        assert!(
            runtime.has_active_run(),
            "a stop request must retain the worker's lease"
        );
        drop(session);
        assert!(!runtime.has_active_run());
        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn competing_summary_starts_cannot_replace_a_live_or_stopping_session() {
        let root = std::env::temp_dir().join(format!(
            "trollm-summary-contention-{}",
            uuid::Uuid::new_v4()
        ));
        let runtime = TrollmRuntime::new(root.to_str().unwrap().into(), None).unwrap();
        let barrier = std::sync::Barrier::new(2);
        let outcomes = std::thread::scope(|scope| {
            let start = |preflight| {
                barrier.wait();
                runtime.admit_summary_benchmark(300_000, preflight)
            };
            let check = scope.spawn(move || start(true));
            let campaign = start(false);
            [check.join().unwrap(), campaign]
        });
        let mut active = outcomes.into_iter().filter_map(Result::ok);
        let session = active.next().expect("one worker must win admission");
        assert!(active.next().is_none());
        session.request_stop();
        let worker = session.clone();
        drop(session);
        for preflight in [false, true] {
            assert!(matches!(runtime.admit_summary_benchmark(300_000,preflight),
                Err(TrollmError::Run(message)) if message.contains("Summary-30")));
        }
        let cleanup = || {
            runtime
                .summary_benchmark_cleanup(Default::default(), vec![], false, true)
                .unwrap()
                .reason
        };
        assert_eq!(cleanup(), cleanup::SummaryBenchmarkCleanupReason::Busy);
        drop(worker);
        assert_eq!(
            cleanup(),
            cleanup::SummaryBenchmarkCleanupReason::NoOwnedFiles
        );
        let next = runtime.admit_summary_benchmark(60_000, false).unwrap();
        assert!(runtime.has_active_run());
        drop(next);
        assert!(!runtime.has_active_run());
        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn refuses_changed_workload_text_and_hidden_references() {
        let changed = TASKS_JSON.replacen("library", "market", 1);
        assert!(Workload::parse(PROFILE_JSON, &changed).is_err());
        let changed = TASKS_JSON.replacen("\"input\":", "\"must_preserve\": [], \"input\":", 1);
        assert!(Workload::parse(PROFILE_JSON, &changed).is_err());
        let changed_profile = PROFILE_JSON.replacen("\"threads\": 4", "\"threads\": 8", 1);
        assert!(Workload::parse(&changed_profile, TASKS_JSON).is_err());
    }
}
