//! Opt-in, content-free execution boundaries. These observations are never
//! consulted by the executor or appended to its recovery journal.

use serde::Serialize;
use std::cell::RefCell;
use std::marker::PhantomData;
use std::rc::Rc;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;

pub type Sink = Arc<dyn Fn(Boundary) + Send + Sync>;

/// Linux CLOCK_BOOTTIME, the source of Android SystemClock.elapsedRealtimeNanos.
/// It includes suspended time and resets at reboot. It is unrelated to UTC.
pub fn boottime_ns() -> Option<u64> {
    clock(false)
}

pub fn clock_resolution_ns() -> Option<u64> {
    clock(true).filter(|resolution| *resolution > 0)
}

#[cfg(any(target_os = "android", target_os = "linux"))]
fn clock(resolution: bool) -> Option<u64> {
    let mut time = libc::timespec {
        tv_sec: 0,
        tv_nsec: 0,
    };
    let status = unsafe {
        if resolution {
            libc::clock_getres(libc::CLOCK_BOOTTIME, &mut time)
        } else {
            libc::clock_gettime(libc::CLOCK_BOOTTIME, &mut time)
        }
    };
    if status != 0 {
        return None;
    }
    let sec = u64::try_from(time.tv_sec).ok()?;
    let nano = u64::try_from(time.tv_nsec).ok()?;
    sec.checked_mul(1_000_000_000)?.checked_add(nano)
}

#[cfg(not(any(target_os = "android", target_os = "linux")))]
fn clock(_: bool) -> Option<u64> {
    None
}

#[derive(Clone, Copy, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Kind {
    Node,
    Tool,
    Model,
    Verify,
    Load,
    Phase,
    Instant,
}

#[derive(Clone, Default, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct Identity {
    #[serde(skip_serializing_if = "Option::is_none")]
    pub span_id: Option<u64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub parent_id: Option<u64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub track: Option<&'static str>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub label: Option<&'static str>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub item_index: Option<u64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub retry: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub origin: Option<&'static str>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub model_ordinal: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub epoch: Option<String>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub frames: Vec<u64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub attempt: Option<u64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub ordinal: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub plan: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub node: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub task: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub slot: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub tool: Option<String>,
}

/// Inputs to this record are explicitly allowlisted. Keep URLs,
/// arguments, prompts, response text and error strings outside this module.
#[derive(Default, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct Details {
    #[serde(skip_serializing_if = "Option::is_none")]
    pub outcome: Option<&'static str>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub route: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub target: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub bytes: Option<u64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub value: Option<u64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub journal_seq: Option<u64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub returned: Option<bool>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub finish: Option<&'static str>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub verified_weight_sha256: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub trace_call_id: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub trace_preparation_id: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub tokens_in: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub tokens_out: Option<u32>,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub struct Boundary {
    pub timestamp_ns: u64,
    pub edge: &'static str,
    pub kind: Kind,
    #[serde(flatten)]
    pub identity: Identity,
    #[serde(flatten)]
    pub details: Details,
}

pub struct Span {
    sink: Sink,
    identity: Identity,
    kind: Kind,
    id: u64,
    closed: bool,
    // Pair each push and pop on the originating thread.
    _local: PhantomData<Rc<()>>,
}

static NEXT_ID: AtomicU64 = AtomicU64::new(1);
thread_local! {
    static PARENTS: RefCell<Vec<u64>> = const { RefCell::new(Vec::new()) };
}

/// Only synchronous ancestry is implicit. Concurrent workers pass the
/// relevant id explicitly when there is a known causal link.
pub fn current_parent_id() -> Option<u64> {
    PARENTS
        .try_with(|parents| parents.borrow().last().copied())
        .ok()
        .flatten()
}

fn send(sink: &Sink, boundary: Boundary) {
    // A disposable observer cannot unwind through a tool or model operation.
    let _ = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| sink(boundary)));
}

pub fn instant(
    sink: &Sink,
    track: &'static str,
    label: &'static str,
    identity: Identity,
    details: Details,
) {
    if let Some(timestamp) = boottime_ns() {
        instant_at(sink, timestamp, track, label, identity, details);
    }
}

pub fn instant_at(
    sink: &Sink,
    timestamp_ns: u64,
    track: &'static str,
    label: &'static str,
    mut identity: Identity,
    details: Details,
) {
    identity.track = Some(track);
    identity.label = Some(label);
    identity.parent_id = identity.parent_id.or_else(current_parent_id);
    send(
        sink,
        Boundary {
            timestamp_ns,
            edge: "instant",
            kind: Kind::Instant,
            identity,
            details,
        },
    );
}

impl Span {
    pub fn begin(sink: Sink, kind: Kind, mut identity: Identity, details: Details) -> Option<Self> {
        let timestamp_ns = boottime_ns()?;
        let id = NEXT_ID.fetch_add(1, Ordering::Relaxed);
        identity.span_id = Some(id);
        identity.parent_id = identity.parent_id.or_else(current_parent_id);
        PARENTS
            .try_with(|parents| parents.borrow_mut().push(id))
            .ok()?;
        let span = Self {
            sink,
            identity,
            kind,
            id,
            closed: false,
            _local: PhantomData,
        };
        span.record(timestamp_ns, "start", details);
        Some(span)
    }

    pub fn phase(
        sink: &Sink,
        track: &'static str,
        label: &'static str,
        mut identity: Identity,
    ) -> Option<Self> {
        identity.label = Some(label);
        identity.track = Some(track);
        Self::begin(sink.clone(), Kind::Phase, identity, Details::default())
    }

    pub fn id(&self) -> u64 {
        self.id
    }

    /// A model receipt is written after generation has already ended. Keep the
    /// timestamp and attach the committed sequence later, while releasing
    /// ancestry before doing any of that unrelated I/O.
    pub(crate) fn detach(&self) {
        let _ = PARENTS.try_with(|parents| {
            let mut parents = parents.borrow_mut();
            if let Some(position) = parents.iter().rposition(|id| *id == self.id) {
                parents.remove(position);
            }
        });
    }

    pub fn finish(mut self, timestamp_ns: Option<u64>, details: Details) {
        self.closed = true;
        if let Some(timestamp_ns) = timestamp_ns {
            self.record(timestamp_ns, "end", details);
        }
    }

    fn record(&self, timestamp_ns: u64, edge: &'static str, details: Details) {
        send(
            &self.sink,
            Boundary {
                timestamp_ns,
                kind: self.kind,
                edge,
                identity: self.identity.clone(),
                details,
            },
        );
    }
}

impl Drop for Span {
    fn drop(&mut self) {
        self.detach();
        // Early returns still have observed ends. Pairing says nothing
        // about success. Process death leaves the span explicitly open.
        if !self.closed {
            if let Some(timestamp) = boottime_ns() {
                let details = Details {
                    outcome: std::thread::panicking().then_some("interrupted"),
                    ..Details::default()
                };
                self.record(timestamp, "end", details);
            }
        }
    }
}

pub fn end_timestamp(span: &Option<Span>) -> Option<u64> {
    span.as_ref().and_then(|_| boottime_ns())
}

/// Content-free measurements for a flow invocation or a saved prompt replay.
pub fn model_details(
    journal_seq: Option<u64>,
    diagnostics: Option<&trollm_models::GenerationDiagnostics>,
    verified_weight_sha256: Option<String>,
    response: Option<&trollm_models::GenerateResponse>,
) -> Details {
    use trollm_models::FinishReason;

    // Some adapters return zero placeholders when usage is unavailable.
    let measured = response.filter(|r| {
        !r.finish.eq(&FinishReason::Timeout)
            || diagnostics.is_some_and(|d| d.prepare_ms.is_some() || d.prefill_ms.is_some())
    });
    let measured = measured.filter(|_| {
        diagnostics
            .and_then(|d| d.hosted.as_ref())
            .is_none_or(|hosted| hosted.provider_reported_usage)
    });
    Details {
        journal_seq,
        returned: Some(response.is_some()),
        finish: Some(match response.map(|r| r.finish) {
            Some(FinishReason::Stop) => "stop",
            Some(FinishReason::Length) => "length",
            Some(FinishReason::GrammarReject) => "grammar_reject",
            Some(FinishReason::Timeout) => "timeout",
            None => "error",
        }),
        verified_weight_sha256,
        trace_call_id: hex_identity(diagnostics.and_then(|d| d.trace_call_id.as_deref()), 32),
        trace_preparation_id: hex_identity(
            diagnostics.and_then(|d| d.trace_preparation_id.as_deref()),
            32,
        ),
        tokens_in: measured.map(|r| r.tokens_in),
        tokens_out: measured.map(|r| r.tokens_out),
        ..Details::default()
    }
}

/// Attach native and hosted phase callbacks to one executor or replay invocation.
pub fn model_observer(sink: &Sink, identity: Identity) -> trollm_models::PhaseObserver {
    use trollm_models::ModelEvent;
    let sink = sink.clone();
    trollm_models::PhaseObserver::new(move |event| {
        let (track, label) = match event {
            ModelEvent::Phase(label) => ("model_phase", label),
            ModelEvent::Setup(label) => ("model_setup", label),
            ModelEvent::FirstSampledToken => {
                instant(
                    &sink,
                    "model_phase",
                    "First sampled token",
                    identity.clone(),
                    Details::default(),
                );
                return None;
            }
        };
        Some(Box::new(Span::phase(
            &sink,
            track,
            label,
            identity.clone(),
        )?))
    })
}

pub(crate) fn gateway_scope(sink: &Sink, identity: Identity) -> trollm_mcp::trace::Scope {
    use trollm_mcp::trace::{Observation, Scope};
    let sink = sink.clone();
    Scope::enter(move |observation| match observation {
        Observation::Phase { track, label } => Some(Box::new(Span::phase(
            &sink,
            track,
            label,
            identity.clone(),
        )?)),
        Observation::Proxy {
            label,
            bytes,
            value,
        } => {
            instant(
                &sink,
                "proxy",
                label,
                identity.clone(),
                Details {
                    bytes,
                    value,
                    ..Details::default()
                },
            );
            None
        }
    })
}

/// Copy only authored identifiers, closed dispositions and numeric observations.
/// Never forward a raw journal record into the trace.
pub(crate) fn journal_details(ty: crate::EventType, fields: &serde_json::Value) -> Details {
    use crate::EventType;
    let mut details = Details::default();
    match ty {
        EventType::RunEnded => {
            details.outcome = match fields["outcome"].as_str() {
                Some("succeeded") => Some("succeeded"),
                Some("partial") => Some("partial"),
                Some("failed") => Some("failed"),
                Some("cancelled") => Some("cancelled"),
                _ => None,
            };
        }
        EventType::NodeEntered => {
            details.target = fields["node"].as_str().map(authored_id);
        }
        EventType::NodeExited => {
            if fields["phase"] == "attempt" {
                details.outcome = Some("attempt");
            } else {
                details.route = fields["outcome"].as_str().map(authored_id);
            }
        }
        EventType::Transition => {
            details.route = fields["key"].as_str().map(authored_id);
            details.target = fields["to"].as_str().map(authored_id);
        }
        EventType::Paused => details.outcome = Some("paused"),
        EventType::ArtifactWritten => details.bytes = fields["bytes"].as_u64(),
        EventType::ToolCallResult => {
            details.bytes = fields["gatewayResultCompactJsonUtf8Bytes"].as_u64()
        }
        EventType::BudgetExhausted => {
            details.route = fields["budget"].as_str().map(authored_id);
            details.value = fields["value"].as_u64();
        }
        EventType::Error => {
            details.outcome = serde_json::from_value::<crate::ErrorClass>(fields["class"].clone())
                .ok()
                .map(|class| class.as_str());
        }
        _ => {}
    }
    details
}

/// Keep ordinary authored identifiers legible and avoid storing historical
/// arbitrary strings (for example, an identifier that embeds a URL).
pub fn authored_id(value: &str) -> String {
    if value.len() <= 128
        && value
            .as_bytes()
            .first()
            .is_some_and(u8::is_ascii_alphanumeric)
        && value
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"_.-".contains(&b))
    {
        value.to_owned()
    } else {
        format!("sha256-{}", crate::plan::hex_sha256(value.as_bytes()))
    }
}

pub fn hex_identity(value: Option<&str>, length: usize) -> Option<String> {
    value
        .filter(|value| value.len() == length && value.bytes().all(|b| b.is_ascii_hexdigit()))
        .map(str::to_ascii_lowercase)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn repeated_preparation_uses_distinct_ids_and_observations_keep_their_parent() {
        use std::sync::Mutex;
        if boottime_ns().is_none() {
            return;
        }
        let rows = Arc::new(Mutex::new(Vec::new()));
        let output = rows.clone();
        let sink: Sink = Arc::new(move |row| output.lock().unwrap().push(row));
        let id = Identity {
            slot: Some("coder".into()),
            ..Identity::default()
        };
        for _ in 0..2 {
            let _verification =
                Span::begin(sink.clone(), Kind::Verify, id.clone(), Details::default());
        }
        let outer = Span::begin(sink.clone(), Kind::Model, id.clone(), Details::default()).unwrap();
        let observer = model_observer(&sink, id);
        let decode = observer.begin("Decode");
        drop(observer.observe(trollm_models::ModelEvent::FirstSampledToken));
        drop(decode);
        let end = boottime_ns();
        outer.detach();
        assert_eq!(current_parent_id(), None);
        outer.finish(
            end,
            Details {
                journal_seq: Some(8),
                ..Details::default()
            },
        );
        let rows = rows.lock().unwrap();
        assert_ne!(rows[0].identity.span_id, rows[2].identity.span_id);
        assert_eq!(rows[2].identity.span_id, rows[3].identity.span_id);
        assert_eq!(rows[5].identity.parent_id, rows[4].identity.span_id);
        assert_eq!(rows[6].identity.label, Some("First sampled token"));
        assert_eq!(rows[6].identity.parent_id, rows[5].identity.span_id);
        assert_eq!(rows[7].identity.span_id, rows[5].identity.span_id);
        assert_eq!(rows[8].details.journal_seq, Some(8));
        assert_eq!(Some(rows[8].timestamp_ns), end);
    }
}
