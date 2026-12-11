//! Opt-in, content-free execution boundaries. These observations are never
//! consulted by the executor or appended to its recovery journal.

use serde::Serialize;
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
}

#[derive(Clone, Default, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct Identity {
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

/// Inputs to this record are explicitly allowlisted. Keep tool/provider names,
/// arguments, prompts, response text and error strings outside this module.
#[derive(Default, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct Details {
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
}

impl Span {
    pub fn begin(sink: Sink, kind: Kind, identity: Identity, details: Details) -> Option<Self> {
        let timestamp_ns = boottime_ns()?;
        let span = Self {
            sink,
            identity,
            kind,
        };
        span.record(timestamp_ns, "start", details);
        Some(span)
    }

    pub fn finish(self, timestamp_ns: Option<u64>, details: Details) {
        if let Some(timestamp_ns) = timestamp_ns {
            self.record(timestamp_ns, "end", details);
        }
    }

    fn record(&self, timestamp_ns: u64, edge: &'static str, details: Details) {
        // A disposable observer cannot unwind through a tool or model operation.
        let _ = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            (self.sink)(Boundary {
                timestamp_ns,
                kind: self.kind,
                edge,
                identity: self.identity.clone(),
                details,
            });
        }));
    }
}

pub fn end_timestamp(span: &Option<Span>) -> Option<u64> {
    span.as_ref().and_then(|_| boottime_ns())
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
