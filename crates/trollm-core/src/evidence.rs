//! Optional application-level observations. The journal remains authoritative.

use crate::plan::hex_sha256;
use anyhow::{ensure, Result};
use serde::Serialize;
use serde_json::{json, Value};
use trollm_models::GenerateRequest;

/// The request presented at the executor's model boundary, after successful
/// main-journal append. The observer cannot alter dispatch or run outcomes.
pub type CommittedModelCallSink =
    std::sync::Arc<dyn Fn(u64, &GenerateRequest, Option<&str>) + Send + Sync>;

pub(crate) fn record_io(
    fields: &mut Value,
    request: &GenerateRequest,
    response: Option<&str>,
    first_sampled_token_ms: Option<u64>,
) {
    fields["modelIo"] = json!({
        "format": "trollm.model-io.v1",
        "maxTokens": request.max_tokens,
        "maxDuration": request.max_duration,
        "stopSha256": request.stop.iter().map(|s| hex_sha256(s.as_bytes())).collect::<Vec<_>>(),
        "response": response.map(|text| json!({"utf8Bytes": text.len(), "sha256": hex_sha256(text.as_bytes())})),
        "firstSampledTokenMs": first_sampled_token_ms,
    });
}

/// Sensitive, opt-in samples from one executor. Contains request/response text.
/// Nothing is persisted, and the source flow cannot enable capture.
#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub struct ModelCallCapture {
    format: &'static str,
    run_id: String,
    calls: Vec<CapturedModelCall>,
    omitted_calls: u64,
    #[serde(skip)]
    max_calls: usize,
    #[serde(skip)]
    remaining_text_bytes: usize,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct CapturedModelCall {
    /// Sequence of the successfully appended main-journal model_call record.
    event_seq: u64,
    request: GenerateRequest,
    response_text: Option<String>,
}

impl ModelCallCapture {
    /// Number of complete calls retained in this capture session.
    pub fn retained_calls(&self) -> usize {
        self.calls.len()
    }

    /// Calls that did not fit. No partial request or response was retained.
    pub fn omitted_calls(&self) -> u64 {
        self.omitted_calls
    }

    pub(crate) fn new(run_id: &str, max_calls: usize, max_text_bytes: usize) -> Result<Self> {
        ensure!(
            (1..=4096).contains(&max_calls),
            "capture permits 1 to 4096 calls"
        );
        ensure!(
            (1..=8 * 1024 * 1024).contains(&max_text_bytes),
            "capture permits 1 byte to 8 MiB of text"
        );
        Ok(Self {
            format: "trollm.model-call-capture.v1",
            run_id: run_id.to_owned(),
            calls: Vec::new(),
            omitted_calls: 0,
            max_calls,
            remaining_text_bytes: max_text_bytes,
        })
    }

    pub(crate) fn observe(&mut self, seq: u64, request: &GenerateRequest, response: Option<&str>) {
        // Bound empty stop entries as well as payload bytes. Omit whole calls
        // so a partial prompt or grammar can never masquerade as an exact case.
        if self.calls.len() < self.max_calls && request.stop.len() <= 64 {
            let bytes = request
                .prompt
                .len()
                .saturating_add(request.grammar_gbnf.as_deref().map_or(0, str::len))
                .saturating_add(response.map_or(0, str::len));
            let bytes = request
                .stop
                .iter()
                .fold(bytes, |n, stop| n.saturating_add(stop.len()));
            if bytes <= self.remaining_text_bytes {
                self.calls.push(CapturedModelCall {
                    event_seq: seq,
                    request: request.clone(),
                    response_text: response.map(str::to_owned),
                });
                self.remaining_text_bytes -= bytes;
                return;
            }
        }
        self.omitted_calls = self.omitted_calls.saturating_add(1);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn capture_charges_all_text_and_limits_empty_stops_and_call_count() {
        let mut capture = ModelCallCapture::new("sample", 1, 7).unwrap();
        let mut request = GenerateRequest {
            prompt: "é".into(),
            grammar_gbnf: Some("ab".into()),
            max_tokens: 3,
            max_duration: None,
            stop: vec!["end".into()],
        };
        capture.observe(1, &request, Some("x")); // 2 + 2 + 3 + 1 bytes
        request.stop = vec![String::new(); 65];
        capture.observe(2, &request, None);
        request.stop = vec!["end".into()];
        capture.observe(3, &request, None); // An adapter error still has a complete request.
        capture.observe(4, &request, None);
        assert_eq!(capture.retained_calls(), 1);
        assert_eq!(capture.omitted_calls(), 3);
        let result = serde_json::to_value(capture).unwrap();
        assert_eq!(result["calls"][0]["eventSeq"], 3);
        assert!(result["calls"][0]["responseText"].is_null());
    }
}
