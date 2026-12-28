//! trollm-models: the ModelSlot port + MockModel for tests.
//! LlamaCppSlot lives behind the `llama` feature (see docs/ARCHITECTURE-ANDROID.md §9).

pub mod android_trace;
#[cfg(feature = "bitnet")]
pub mod bitnet;
mod bitnet_profile;
pub use bitnet_profile::{BITNET_BYTES, BITNET_CHAT_TEMPLATE, BITNET_MAX_CTX, BITNET_SHA256};
#[cfg(feature = "chat-template")]
pub mod chat;
pub mod fence;
#[cfg(feature = "hosted")]
pub mod hosted;
#[cfg(feature = "llama")]
pub mod llama;

use anyhow::Result;
use serde::{Deserialize, Serialize};
use std::time::Duration;
#[cfg(any(feature = "llama", test))]
use std::time::Instant;

#[cfg(any(feature = "llama", test))]
mod deadline;
#[cfg(feature = "llama")]
pub use deadline::ModelLoadControl;

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Serialize, Deserialize)]
pub enum ModelEngine {
    #[default]
    #[serde(rename = "llamaCpp")]
    LlamaCpp,
    #[serde(rename = "bitnet")]
    BitNet,
}

impl ModelEngine {
    pub fn validate_asset(self, sha256: &str, ctx: u32, bytes: Option<u64>) -> anyhow::Result<()> {
        if self == Self::BitNet {
            anyhow::ensure!(
                sha256 == BITNET_SHA256 && bytes.is_none_or(|n| n == BITNET_BYTES),
                "the BitNet engine requires the official Microsoft 2B4T I2_S GGUF"
            );
            anyhow::ensure!(
                (1..=BITNET_MAX_CTX).contains(&ctx),
                "BitNet context must be 1..={BITNET_MAX_CTX}"
            );
        } else {
            anyhow::ensure!(
                sha256 != BITNET_SHA256,
                "the official 2B4T I2_S GGUF requires engine bitnet"
            );
        }
        Ok(())
    }

    pub const fn is_llama_cpp(&self) -> bool {
        matches!(self, Self::LlamaCpp)
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum FinishReason {
    Stop,
    Length,
    GrammarReject,
    Timeout,
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct GenerateRequest {
    pub prompt: String,
    pub grammar_gbnf: Option<String>,
    pub max_tokens: u32,
    /// Cooperative per-generation limit; native decode operations cannot be preempted.
    pub max_duration: Option<Duration>,
    pub stop: Vec<String>,
}

#[derive(Debug, Clone, Copy, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct GenerationCapacity {
    pub context_tokens: u32,
    pub context_remaining: u32,
    pub effective_max_tokens: u32,
}

#[derive(Debug, Clone)]
pub struct GenerateResponse {
    pub text: String,
    pub tokens_in: u32,
    pub tokens_out: u32,
    pub finish: FinishReason,
    /// Native tokenized context/output capacity; absent for models without this measurement.
    pub capacity: Option<GenerationCapacity>,
    /// Numeric measurements only; unavailable for models without instrumentation.
    pub diagnostics: Option<GenerationDiagnostics>,
}

/// Wall-clock phases, measured with a monotonic clock. Async preparation can
/// overlap other run work and need not fall inside this call's total. Null means the
/// phase was not entered/measured; zero is a measured sub-millisecond phase.
#[derive(Debug, Clone, Default, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct GenerationDiagnostics {
    /// Outer executor measurement, including wrappers and teardown when known.
    pub total_ms: Option<u64>,
    pub weight_verify_ms: Option<u64>,
    pub load_ms: Option<u64>,
    /// Verification/loading ran on a run-owned background worker. Reported on
    /// first consumption; those phase durations may overlap other run work.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub preparation_async: Option<bool>,
    /// Time this generation call spent awaiting background preparation. Also
    /// reported if its allowance expires before preparation completes.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub preparation_wait_ms: Option<u64>,
    /// Transient Android trace identifier, present only for instrumented preparation.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub trace_preparation_id: Option<String>,
    pub prepare_ms: Option<u64>,
    pub prefill_ms: Option<u64>,
    pub generation_ms: Option<u64>,
    /// Transient Android trace identifier, present only for instrumented generation.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub trace_call_id: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub hosted: Option<HostedGeneration>,
    pub settings: GenerationSettings,
}

/// Remote transport and operator-declared identity; native sampling phases are unavailable.
#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct HostedGeneration {
    pub profile_sha256: String,
    pub endpoint_sha256: String,
    pub configured_model: String,
    pub declared_revision: String,
    pub verified_returned_model: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub verified_system_fingerprint: Option<String>,
    pub provider_reported_usage: bool,
    pub request_elapsed_ms: Option<u64>,
    #[serde(default)]
    pub tool_grammar_sent: bool,
    #[serde(default)]
    pub authored_context_tokens: u32,
    #[serde(default)]
    pub context_limit_exceeded: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub requested_output_tokens: Option<u32>,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct GenerationSettings {
    pub engine: Option<String>,
    /// Actual device/backend selection is not inferred from build defaults.
    pub backend: Option<String>,
    pub configured_context_tokens: Option<u32>,
    pub configured_threads: Option<i32>,
    pub configured_batch_threads: Option<i32>,
    /// Read from an established native context, not inferred from defaults.
    pub batch_tokens: Option<u32>,
    pub micro_batch_tokens: Option<u32>,
}

impl GenerationDiagnostics {
    /// Preparation phases are separate from inner generation phases.
    pub fn include_loading(&mut self, loading: &Self) {
        self.weight_verify_ms = loading.weight_verify_ms;
        self.load_ms = loading.load_ms;
        self.preparation_async = loading.preparation_async;
        self.preparation_wait_ms = loading.preparation_wait_ms;
        self.trace_preparation_id
            .clone_from(&loading.trace_preparation_id);
    }
}

/// Preserve numeric partial measurements without converting a genuine error
/// into a successful/zero-token model response. Display/source stay unchanged.
#[derive(Debug)]
pub struct ModelDiagnosticError {
    source: anyhow::Error,
    pub diagnostics: GenerationDiagnostics,
}

impl ModelDiagnosticError {
    pub fn attach(source: anyhow::Error, diagnostics: GenerationDiagnostics) -> anyhow::Error {
        Self {
            source,
            diagnostics,
        }
        .into()
    }
}

impl std::fmt::Display for ModelDiagnosticError {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        std::fmt::Display::fmt(&self.source, formatter)
    }
}

impl std::error::Error for ModelDiagnosticError {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        Some(self.source.as_ref())
    }
}

#[cfg(any(feature = "llama", test))]
#[derive(Clone, Copy)]
pub(crate) enum GenerationPhase {
    Prepare,
    Prefill,
    Generation,
}

/// Small clock helper shared by native instrumentation and deterministic tests.
#[cfg(any(feature = "llama", test))]
pub(crate) struct GenerationTimer {
    pub diagnostics: GenerationDiagnostics,
    started: Instant,
    active: Option<(GenerationPhase, Instant)>,
    trace: android_trace::Operation,
    observer: PhaseObserver,
    phase_scope: Option<PhaseScope>,
}

#[cfg(any(feature = "llama", test))]
impl GenerationTimer {
    #[cfg(test)]
    pub(crate) fn new(trace_consent: bool) -> Self {
        Self::observed(trace_consent, PhaseObserver::default())
    }

    pub(crate) fn observed(trace_consent: bool, observer: PhaseObserver) -> Self {
        let started = Instant::now();
        let mut trace = android_trace::Operation::new(trace_consent);
        trace.begin(android_trace::Phase::Prepare);
        let phase_scope = observer.begin("Prepare");
        Self {
            diagnostics: GenerationDiagnostics::default(),
            started,
            active: Some((GenerationPhase::Prepare, started)),
            trace,
            observer,
            phase_scope,
        }
    }

    pub(crate) fn first_sampled_token(&self, timing: &mut ModelCallTiming, now: Instant) {
        timing.first_sampled_token_ms.get_or_insert_with(|| {
            drop(self.observer.observe(ModelEvent::FirstSampledToken));
            now.saturating_duration_since(self.started)
                .as_millis()
                .min(u64::MAX as u128) as u64
        });
    }

    pub(crate) fn advance(&mut self, phase: GenerationPhase) {
        self.advance_at(Some(phase), Instant::now());
    }

    pub(crate) fn stop(&mut self) {
        self.advance_at(None, Instant::now());
        self.diagnostics.trace_call_id = self.trace.id().map(str::to_owned);
    }

    /// Stop before `?` unwinds native locals; teardown is not phase work.
    pub(crate) fn checked<T, E>(
        &mut self,
        result: std::result::Result<T, E>,
    ) -> std::result::Result<T, E> {
        if result.is_err() {
            self.stop();
        }
        result
    }

    fn advance_at(&mut self, next: Option<GenerationPhase>, now: Instant) {
        drop(self.phase_scope.take());
        self.phase_scope = self.observer.begin(match next {
            Some(GenerationPhase::Prepare) => "Prepare",
            Some(GenerationPhase::Prefill) => "Prefill",
            Some(GenerationPhase::Generation) => "Decode",
            None => "Teardown",
        });
        if let Some((phase, started)) = self.active.take() {
            let elapsed = now.saturating_duration_since(started).as_millis() as u64;
            let field = match phase {
                GenerationPhase::Prepare => &mut self.diagnostics.prepare_ms,
                GenerationPhase::Prefill => &mut self.diagnostics.prefill_ms,
                GenerationPhase::Generation => &mut self.diagnostics.generation_ms,
            };
            *field = Some(elapsed);
        }
        self.active = next.map(|phase| (phase, now));
        match next {
            Some(phase) => self.trace.begin(match phase {
                GenerationPhase::Prepare => android_trace::Phase::Prepare,
                GenerationPhase::Prefill => android_trace::Phase::Prefill,
                GenerationPhase::Generation => android_trace::Phase::Decode,
            }),
            None => self.trace.end(),
        }
    }
}

/// A host owns the clock and the lifetime token for each section. Dropping
/// the token ends the phase, including when a native operation fails.
pub type PhaseScope = Box<dyn std::any::Any>;
pub enum ModelEvent {
    Phase(&'static str),
    Setup(&'static str),
    FirstSampledToken,
}

type PhaseCallback = dyn Fn(ModelEvent) -> Option<PhaseScope> + Send + Sync;

#[derive(Default, Clone)]
pub struct PhaseObserver(Option<std::sync::Arc<PhaseCallback>>);

impl std::fmt::Debug for PhaseObserver {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("PhaseObserver")
            .field("enabled", &self.0.is_some())
            .finish()
    }
}

impl PhaseObserver {
    pub fn new(
        observer: impl Fn(ModelEvent) -> Option<PhaseScope> + Send + Sync + 'static,
    ) -> Self {
        Self(Some(std::sync::Arc::new(observer)))
    }

    pub fn observe(&self, event: ModelEvent) -> Option<PhaseScope> {
        (self.0.as_ref()?)(event)
    }

    pub fn begin(&self, label: &'static str) -> Option<PhaseScope> {
        self.observe(ModelEvent::Phase(label))
    }
}

/// Optional local context parameters for explicitly pinned measurements.
#[derive(Debug, Clone, Copy)]
pub struct LocalContextOptions {
    pub threads: i32,
    pub batch_threads: i32,
    pub batch_tokens: u32,
    pub micro_batch_tokens: u32,
}

/// Optional numeric observations and host-owned controls for one invocation.
/// A fresh value must be used per call. Uninstrumented adapters leave measurements absent.
#[derive(Debug, Default)]
#[non_exhaustive]
pub struct ModelCallTiming {
    pub observer: PhaseObserver,
    /// Optional worker stop signal, checked cooperatively around native work.
    /// The caller determines whether the result is an interrupted attempt.
    pub cancel: Option<std::sync::Arc<std::sync::atomic::AtomicBool>>,
    pub local_context: Option<LocalContextOptions>,
    /// Native generate entry to the first sampled non-EOG token, excluding
    /// outer loading and holds. This overlaps the normal phase measurements.
    pub first_sampled_token_ms: Option<u64>,
}

pub trait ModelSlot: Send {
    /// Digest of the locally verified weights loaded by this slot, if known.
    fn verified_weight_sha256(&self) -> Option<&str> {
        None
    }

    /// The template used for a local call, for hosts that need to verify
    /// an exact tokenizer configuration before generation.
    fn local_chat_template(&self) -> Result<String> {
        anyhow::bail!("local chat template unavailable")
    }

    /// A hosted service receives a bounded output allowance. It reports actual
    /// input token usage after generation, since it owns the tokenizer.
    fn limit_output_to_remaining_tokens(&self) -> bool {
        false
    }

    fn generate(&mut self, req: GenerateRequest) -> Result<GenerateResponse>;

    /// Same generation and authorization semantics as `generate`. A supporting
    /// adapter can report additional timing when a host explicitly asks for it.
    fn generate_with_timing(
        &mut self,
        req: GenerateRequest,
        _timing: Option<&mut ModelCallTiming>,
    ) -> Result<GenerateResponse> {
        self.generate(req)
    }
}

/// Scripted model for tests: returns queued responses in order; errors when exhausted.
/// Records every request for assertions.
#[derive(Debug, Default)]
pub struct MockModel {
    pub script: std::collections::VecDeque<String>,
    pub requests: Vec<GenerateRequest>,
}

impl MockModel {
    pub fn scripted(lines: impl IntoIterator<Item = impl Into<String>>) -> Self {
        Self {
            script: lines.into_iter().map(Into::into).collect(),
            requests: Vec::new(),
        }
    }

    /// Convenience alias for [`MockModel::scripted`].
    pub fn from_responses(lines: impl IntoIterator<Item = impl Into<String>>) -> Self {
        Self::scripted(lines)
    }

    /// All requests recorded so far, in order.
    pub fn recorded_requests(&self) -> &[GenerateRequest] {
        &self.requests
    }

    /// How many scripted responses remain.
    pub fn remaining(&self) -> usize {
        self.script.len()
    }
}

impl ModelSlot for MockModel {
    fn generate(&mut self, req: GenerateRequest) -> Result<GenerateResponse> {
        let text = self
            .script
            .pop_front()
            .ok_or_else(|| anyhow::anyhow!("MockModel script exhausted"))?;
        let tokens_in = req.prompt.split_whitespace().count() as u32;
        let tokens_out = text.split_whitespace().count() as u32;
        self.requests.push(req);
        Ok(GenerateResponse {
            text,
            tokens_in,
            tokens_out,
            finish: FinishReason::Stop,
            capacity: None,
            diagnostics: None,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn req(prompt: &str) -> GenerateRequest {
        GenerateRequest {
            prompt: prompt.to_string(),
            grammar_gbnf: None,
            max_tokens: 16,
            max_duration: None,
            stop: vec![],
        }
    }

    #[test]
    fn model_engine_wire_names_and_legacy_default_are_stable() {
        assert_eq!(ModelEngine::default(), ModelEngine::LlamaCpp);
        assert_eq!(
            serde_json::to_string(&ModelEngine::LlamaCpp).unwrap(),
            "\"llamaCpp\""
        );
        assert_eq!(
            serde_json::to_string(&ModelEngine::BitNet).unwrap(),
            "\"bitnet\""
        );
    }

    #[test]
    fn phase_clock_partitions_intervals_and_retains_partial_phase() {
        let started = Instant::now();
        let mut timer = GenerationTimer {
            started,
            active: Some((GenerationPhase::Prepare, started)),
            ..GenerationTimer::new(false)
        };
        timer.advance_at(
            Some(GenerationPhase::Prefill),
            started + Duration::from_millis(2),
        );
        timer.advance_at(None, started + Duration::from_millis(5));
        assert_eq!(timer.diagnostics.prepare_ms, Some(2));
        assert_eq!(timer.diagnostics.prefill_ms, Some(3));
        assert_eq!(timer.diagnostics.generation_ms, None);
        let mut timing = ModelCallTiming::default();
        assert_eq!(timing.first_sampled_token_ms, None);
        timer.advance_at(None, started + Duration::from_millis(99));
        assert_eq!(timer.diagnostics.prefill_ms, Some(3));
        let mut partition = GenerationTimer {
            started,
            active: Some((GenerationPhase::Prepare, started)),
            ..GenerationTimer::new(false)
        };
        partition.advance_at(
            Some(GenerationPhase::Prefill),
            started + Duration::from_millis(2),
        );
        partition.advance_at(
            Some(GenerationPhase::Generation),
            started + Duration::from_millis(5),
        );
        partition.first_sampled_token(&mut timing, started + Duration::from_millis(6));
        partition.first_sampled_token(&mut timing, started + Duration::from_millis(8));
        partition.advance_at(None, started + Duration::from_millis(9));
        assert_eq!(timing.first_sampled_token_ms, Some(6));
        assert_eq!(partition.diagnostics.prepare_ms, Some(2));
        assert_eq!(partition.diagnostics.prefill_ms, Some(3));
        assert_eq!(partition.diagnostics.generation_ms, Some(4));
        assert_eq!(
            partition.diagnostics.prepare_ms.unwrap()
                + partition.diagnostics.prefill_ms.unwrap()
                + partition.diagnostics.generation_ms.unwrap(),
            9
        );
        let mut complete = GenerationTimer::new(false);
        complete.advance(GenerationPhase::Prefill);
        complete.advance(GenerationPhase::Generation);
        complete.stop();
        assert!(complete.diagnostics.prepare_ms.is_some());
        assert!(complete.diagnostics.prefill_ms.is_some());
        assert!(complete.diagnostics.generation_ms.is_some());
    }

    #[test]
    fn native_observer_sees_phases_first_token_once_and_early_error_teardown() {
        use std::sync::{Arc, Mutex};
        struct Token(Arc<Mutex<Vec<&'static str>>>);
        impl Drop for Token {
            fn drop(&mut self) {
                self.0.lock().unwrap().push("end");
            }
        }

        let events = Arc::new(Mutex::new(Vec::new()));
        let output = events.clone();
        let observer = PhaseObserver::new(move |event| match event {
            ModelEvent::Phase(label) => {
                output.lock().unwrap().push(label);
                Some(Box::new(Token(output.clone())))
            }
            ModelEvent::FirstSampledToken => {
                output.lock().unwrap().push("first");
                None
            }
            ModelEvent::Setup(_) => unreachable!("setup belongs to the adapter"),
        });
        let mut timer = GenerationTimer::observed(false, observer);
        timer.advance(GenerationPhase::Prefill);
        timer.advance(GenerationPhase::Generation);
        let mut timing = ModelCallTiming::default();
        timer.first_sampled_token(&mut timing, Instant::now());
        timer.first_sampled_token(&mut timing, Instant::now());
        assert!(timer.checked(Err::<(), _>("failed")).is_err());
        drop(timer);
        assert_eq!(
            *events.lock().unwrap(),
            ["Prepare", "end", "Prefill", "end", "Decode", "first", "end", "Teardown", "end"]
        );
    }

    #[test]
    fn typed_failure_retains_partial_measurements_and_original_error() {
        let error = ModelDiagnosticError::attach(
            anyhow::anyhow!("native prefill failed"),
            GenerationDiagnostics {
                prepare_ms: Some(2),
                prefill_ms: Some(3),
                ..Default::default()
            },
        );
        assert_eq!(error.to_string(), "native prefill failed");
        let diagnostic = &error
            .downcast_ref::<ModelDiagnosticError>()
            .unwrap()
            .diagnostics;
        assert_eq!(diagnostic.prefill_ms, Some(3));
        let value = serde_json::to_value(diagnostic).unwrap();
        assert!(value["generationMs"].is_null());
        assert!(value["settings"]["backend"].is_null());
        assert!(error
            .chain()
            .any(|source| source.to_string() == "native prefill failed"));
    }

    #[test]
    fn trace_ids_are_optional_and_loading_keeps_the_generation_id() {
        let absent = serde_json::to_value(GenerationDiagnostics::default()).unwrap();
        assert!(absent.get("traceCallId").is_none());
        assert!(absent.get("tracePreparationId").is_none());
        assert!(serde_json::from_value::<GenerationDiagnostics>(absent).is_ok());

        let mut generation = GenerationDiagnostics {
            trace_call_id: Some("a".repeat(32)),
            prefill_ms: Some(7),
            ..Default::default()
        };
        let preparation = GenerationDiagnostics {
            trace_preparation_id: Some("b".repeat(32)),
            preparation_async: Some(true),
            load_ms: Some(5),
            ..Default::default()
        };
        generation.include_loading(&preparation);
        let combined = serde_json::to_value(generation).unwrap();
        assert_eq!(combined["traceCallId"], "a".repeat(32));
        assert_eq!(combined["tracePreparationId"], "b".repeat(32));
        assert_eq!(combined["preparationAsync"], true);
        assert_eq!(combined["loadMs"], 5);
        assert_eq!(combined["prefillMs"], 7);
    }

    #[test]
    fn error_boundary_stops_active_clock_before_caller_teardown() {
        let mut timer = GenerationTimer::new(false);
        timer.advance(GenerationPhase::Prefill);
        assert_eq!(timer.checked(Ok::<_, &str>(7)), Ok(7));
        assert!(timer.active.is_some());
        assert_eq!(
            timer.checked(Err::<(), _>("decode failed")),
            Err("decode failed")
        );
        assert!(
            timer.active.is_none(),
            "clock must stop before native locals unwind"
        );
        let captured = timer.diagnostics.prefill_ms;
        assert!(captured.is_some());
        timer.advance_at(None, Instant::now() + Duration::from_secs(1));
        assert_eq!(timer.diagnostics.prefill_ms, captured);
        assert!(timer.diagnostics.generation_ms.is_none());
    }

    #[test]
    fn mock_serves_script_in_fifo_order() {
        let mut m = MockModel::scripted(["first", "second"]);
        assert_eq!(m.generate(req("a")).unwrap().text, "first");
        assert_eq!(m.generate(req("b")).unwrap().text, "second");
    }

    #[test]
    fn mock_errors_when_exhausted() {
        let mut m = MockModel::scripted(["only"]);
        assert!(m.generate(req("a")).is_ok());
        let err = m.generate(req("b")).unwrap_err();
        assert!(err.to_string().contains("exhausted"), "got: {err}");
    }

    #[test]
    fn mock_records_requests() {
        let mut m = MockModel::from_responses(["x", "y"]);
        let mut r = req("hello world");
        r.grammar_gbnf = Some("root ::= ...".into());
        r.stop = vec!["STOP".into()];
        r.max_duration = Some(Duration::from_secs(3));
        m.generate(r).unwrap();
        m.generate(req("again")).unwrap();
        assert_eq!(m.recorded_requests().len(), 2);
        assert_eq!(m.recorded_requests()[0].prompt, "hello world");
        assert_eq!(
            m.recorded_requests()[0].grammar_gbnf.as_deref(),
            Some("root ::= ...")
        );
        assert_eq!(
            m.recorded_requests()[0].max_duration,
            Some(Duration::from_secs(3))
        );
        assert_eq!(m.recorded_requests()[1].prompt, "again");
        assert_eq!(m.remaining(), 0);
    }

    #[test]
    fn mock_counts_tokens_by_whitespace() {
        let mut m = MockModel::scripted(["one two three"]);
        let resp = m.generate(req("four five")).unwrap();
        assert_eq!(resp.tokens_in, 2);
        assert_eq!(resp.tokens_out, 3);
        assert_eq!(resp.finish, FinishReason::Stop);
        assert!(resp.diagnostics.is_none());
    }
}
