//! Read-only, pinned comparison. Never construct a gateway or open model weights.
use super::{
    hex_sha256, policy_key, read_bounded, regular_beneath, same_tool, sequence, EventLog,
    PreviousResult, Recording, ReplayDispatch, ToolClass, MAX_EVENT_LOG_BYTES,
};
use anyhow::{ensure, Context, Result};
use serde_json::{json, Value};
use std::{
    collections::{BTreeMap, VecDeque},
    path::Path,
};

fn journal(path: &Path, pin: &str) -> Result<Vec<Value>> {
    let path = regular_beneath(path, Path::new("events.jsonl"))?;
    let raw = read_bounded(&path, MAX_EVENT_LOG_BYTES)?;
    ensure!(
        hex_sha256(&raw) == pin && raw.ends_with(b"\n"),
        "journal differs from the reviewed pin or is truncated"
    );
    let rows = EventLog::read_verified_bytes(&raw, &path)?;
    ensure!(
        rows.len() >= 2
            && rows[0]["type"] == "run_started"
            && rows.last().unwrap()["type"] == "run_ended",
        "expected a closed run"
    );
    ensure!(
        !rows[1..rows.len() - 1]
            .iter()
            .any(|e| matches!(e["type"].as_str(), Some("run_ended" | "run_started"))),
        "ambiguous run boundaries"
    );
    Ok(rows)
}

fn summary(rows: &[Value], pin: &str) -> Result<Value> {
    let first = &rows[0];
    let outcome = &rows.last().unwrap()["outcome"];
    let entry = first["sha256"].as_str().context("missing entry digest")?;
    ensure!(
        entry.len() == 64 && entry.bytes().all(|c| c.is_ascii_hexdigit()),
        "invalid entry digest"
    );
    ensure!(
        matches!(
            outcome.as_str(),
            Some("succeeded" | "failed" | "partial" | "cancelled")
        ),
        "unsupported outcome"
    );
    let calls: Vec<_> = rows.iter().filter(|e| e["type"] == "model_call").collect();
    let total = |field: &str| {
        calls
            .iter()
            .try_fold(0u64, |n, row| n.checked_add(row[field].as_u64()?))
    };
    let mut finishes = BTreeMap::new();
    let mut requests = Vec::with_capacity(calls.len());
    for call in &calls {
        let reason = match call["finishReason"].as_str() {
            Some(reason @ ("stop" | "length" | "grammar-reject" | "timeout")) => reason,
            _ if call["failed"] == true => "failed",
            _ => "unknown",
        };
        *finishes.entry(reason).or_insert(0u64) += 1;
        requests.push(json!({
            "seq": sequence(call), "node": call["node"], "slot": call["slot"],
            "modelCallOrdinal": call["modelCallOrdinal"].as_u64(), "finishReason": reason,
            "tokensIn": call["tokensIn"].as_u64(), "tokensOut": call["tokensOut"].as_u64(),
            "ms": call["ms"].as_u64(),
        }));
    }
    let route = rows
        .iter()
        .filter(|event| event["type"] == "transition")
        .map(transition)
        .collect::<Vec<_>>();
    Ok(json!({
        "runId": first["runId"],
        "journalSha256": pin,
        "entryFlowSha256": entry,
        "outcome": outcome,
        "modelCalls": calls.len(),
        "finishReasons": finishes,
        "tokensIn": total("tokensIn"),
        "tokensOut": total("tokensOut"),
        "modelMs": total("ms"),
        "transitions": route.len(),
        "route": route,
        "requests": requests,
    }))
}

fn transition(row: &Value) -> Value {
    json!({
        "seq": sequence(row), "plan": row["plan"], "from": row["from"],
        "to": row["to"], "key": row["key"], "resumeAt": row["resumeAt"]
    })
}

fn first_difference(a: &[Value], b: &[Value], kind: &str, fields: &[&str]) -> Option<Value> {
    let mut left = a.iter().filter(|e| e["type"] == kind);
    let mut right = b.iter().filter(|e| e["type"] == kind);
    let mut index = 0;
    loop {
        index += 1;
        let pair = (left.next(), right.next());
        match pair {
            (None, None) => return None,
            (Some(x), Some(y)) if fields.iter().all(|&f| x[f] == y[f]) => continue,
            (x, y) => {
                let at = |row: &Value| {
                    if kind == "transition" {
                        transition(row)
                    } else {
                        let digest = |key: &str| {
                            row[key].as_str().filter(|s| {
                                s.len() == 64 && s.bytes().all(|c| c.is_ascii_hexdigit())
                            })
                        };
                        json!({
                            "seq":sequence(row), "node":row["node"], "slot":row["slot"],
                            "requestPromptSha256":digest("requestPromptSha256"),
                            "grammarSha256":digest("grammarSha256")
                        })
                    }
                };
                return Some(json!({"position":index,"source":x.map(at),"replay":y.map(at)}));
            }
        }
    }
}

impl Recording {
    fn exact_marker(&self, result: &PreviousResult, args: &str, mutation: bool) -> Result<Value> {
        Ok(serde_json::to_value(ReplayDispatch::Recorded {
            source_run_id: self.run_id.clone(),
            source_event_seq: result.seq,
            source_args_sha256: args.into(),
            actual_args_sha256: args.into(),
            source_provenance: result.provenance,
            changed_arguments: false,
            simulated_mutation: mutation,
        })?)
    }

    /// Require both trusted pins and a terminal replay referencing this recording.
    /// An exact replay may stop or choose another route. Never treat a comparison
    /// as proof of semantic correctness, actual writes or matching model settings.
    pub fn compare_exact(&self, candidate: &Path, candidate_pin: &str) -> Result<Value> {
        let source = journal(
            self.directory
                .parent()
                .context("missing source directory")?,
            &self.journal_sha256,
        )?;
        let replay = journal(candidate, candidate_pin)?;
        let start = &replay[0];
        ensure!(
            start["recordedReplay"] == self.run_id
                && start["sourceJournalSha256"] == self.journal_sha256
                && start["runId"] != self.run_id,
            "replay does not identify this source run and pin"
        );

        // Match occurrences for each effective call independently. Changing the
        // order of two different tools is allowed. Reusing the same result twice is not.
        let mut available = BTreeMap::<_, VecDeque<_>>::new();
        for call in &self.calls {
            let tool = &call.request.call;
            available
                .entry((
                    tool.server.as_str(),
                    tool.tool.as_str(),
                    hex_sha256(call.arguments.as_bytes()),
                ))
                .or_default()
                .push_back(call);
        }
        let mut pairs = Vec::new();
        let mut mutations = 0;
        let mut first_stop = None;
        let calls = self
            .calls
            .iter()
            .map(|entry| {
                let call = &entry.request.call;
                json!({
                    "server": call.server, "tool": call.tool, "requestSeq": entry.seq,
                    "resultSeq": entry.result.as_ref().map(|result| result.seq),
                    "argsSha256": hex_sha256(entry.arguments.as_bytes()),
                })
            })
            .collect::<Vec<_>>();
        for event in &replay {
            let ty = event["type"].as_str().context("missing event type")?;
            ensure!(
                !matches!(
                    ty,
                    "tool_call_intent"
                        | "tool_call_prepared"
                        | "tool_call_outcome_acknowledged"
                        | "tool_call_recorded_request"
                ),
                "unexpected live tool event in exact replay"
            );
            if ty != "tool_call_result" {
                let stopped = ty == "error" && event["class"] == "recorded-tool-replay";
                if let Some(marker) = event.get("replay") {
                    // A selected result can fail before publication, e.g. if the
                    // revised task changes resultArtifact. It remains unconsumed.
                    ensure!(
                        stopped
                            && first_stop.is_none()
                            && event["phase"] == "tool_call"
                            && event["failed"] == true
                            && event.get("intentSeq").is_none()
                            && event.get("mutationOutcome").is_none()
                            && event.get("provenance").is_none(),
                        "unexpected replay dispatch on a non-result event"
                    );
                    let seq = marker["sourceEventSeq"]
                        .as_u64()
                        .context("missing source result")?;
                    let (call, result) = available
                        .values()
                        .filter_map(|queue| {
                            let call = *queue.front()?;
                            Some((call, call.result.as_ref()?))
                        })
                        .find(|(_, result)| result.seq == seq)
                        .context("no matching next source occurrence for replay stop")?;
                    let tool = &call.request.call;
                    let args = hex_sha256(call.arguments.as_bytes());
                    // Older failures only identify the call through the marker.
                    let legacy = ["server", "tool", "actualArgsSha256"]
                        .iter()
                        .all(|field| event.get(*field).is_none());
                    ensure!(
                        !self
                            .unsupported
                            .contains_key(&policy_key(&tool.server, &tool.tool))
                            && (legacy
                                || (same_tool(event, tool) && event["actualArgsSha256"] == args))
                            && marker
                                == &self.exact_marker(
                                    result,
                                    &args,
                                    call.request.class == ToolClass::Mutation
                                )?,
                        "failed dispatch does not match source evidence"
                    );
                    first_stop = Some(json!({
                        "seq": sequence(event), "node": event["node"], "plan": event["plan"],
                        "server": tool.server, "tool": tool.tool, "actualArgsSha256": args,
                        "reason": "unavailable",
                    }));
                } else if stopped && first_stop.is_none() {
                    // Legacy journals can lack structured failure fields. Never
                    // interpret or expose free-form error text to fill gaps.
                    let server = event["server"].as_str();
                    let tool = event["tool"].as_str();
                    let args = event["actualArgsSha256"]
                        .as_str()
                        .filter(|v| v.len() == 64 && v.bytes().all(|b| b.is_ascii_hexdigit()));
                    let reason = match (server, tool, args) {
                        (Some(s), Some(t), Some(hash)) => {
                            match available.get(&(s, t, hash.to_string())) {
                                Some(queue) if queue.is_empty() => "exhausted",
                                Some(_) => "unavailable",
                                None if available
                                    .keys()
                                    .any(|(ss, tt, _)| *ss == s && *tt == t) =>
                                {
                                    "changed-arguments"
                                }
                                None => "absent",
                            }
                        }
                        _ => "unavailable",
                    };
                    first_stop = Some(json!({
                        "seq": sequence(event), "node": event["node"], "plan": event["plan"],
                        "server": server, "tool": tool, "actualArgsSha256": args, "reason": reason,
                    }));
                }
                continue;
            }
            let server = event["server"].as_str().context("missing server")?;
            let tool = event["tool"].as_str().context("missing tool")?;
            // The executor routes flow.choose locally. Its authored outcome
            // appears in the transition, without consuming a recorded result.
            if event["source"] == "runtime_control" {
                ensure!(
                    server == "flow"
                        && tool == "choose"
                        && event.get("replay").is_none()
                        && event.get("mutationOutcome").is_none()
                        && event.get("provenance").is_none()
                        && event.get("intentSeq").is_none()
                        && first_stop.is_none(),
                    "invalid replay control event"
                );
                continue;
            }
            let args = event["replay"]["actualArgsSha256"]
                .as_str()
                .context("missing arguments pin")?;
            ensure!(
                first_stop.is_none()
                    && !self.unsupported.contains_key(&policy_key(server, tool))
                    && event["provenance"] == "Recorded"
                    && event["intentSeq"].is_null(),
                "expected an exact recorded result without fallback"
            );
            let call = available
                .get_mut(&(server, tool, args.to_owned()))
                .and_then(VecDeque::pop_front)
                .context("no matching unconsumed source occurrence")?;
            let result = call
                .result
                .as_ref()
                .context("source observation unavailable")?;
            let mutation = call.request.class == ToolClass::Mutation;
            ensure!(
                same_tool(event, &call.request.call)
                    && event["resultArtifact"]
                        == serde_json::to_value(&call.request.result_artifact)?
                    && event["argsHash"]
                        == trollm_mcp::CacheStore::hash_args(&call.request.call.args, None, None)
                    && event["replay"] == self.exact_marker(result, args, mutation)?
                    && event["mutationOutcome"]
                        == if mutation {
                            json!("simulated")
                        } else {
                            Value::Null
                        },
                "recorded result does not match source evidence"
            );
            pairs.push(json!({
                "sourceRequestSeq": call.seq,
                "sourceResultSeq": result.seq,
                "replayResultSeq": sequence(event),
                "node": event["node"], "server": server, "tool": tool,
                "actualArgsSha256": args,
                "simulatedMutation": mutation
            }));
            mutations += usize::from(mutation);
        }
        ensure!(
            first_stop.is_none() || replay.last().unwrap()["outcome"] == "failed",
            "a replay stop cannot be a successful outcome"
        );
        let complete = self.calls.iter().filter(|c| c.result.is_some()).count();
        let request_pins = source
            .iter()
            .chain(&replay)
            .filter(|e| e["type"] == "model_call")
            .all(|e| {
                e["requestPromptSha256"]
                    .as_str()
                    .is_some_and(|v| v.len() == 64 && v.bytes().all(|c| c.is_ascii_hexdigit()))
            });
        let request_fields = ["node", "slot", "requestPromptSha256", "grammarSha256"];
        let request_difference = request_pins
            .then(|| first_difference(&source, &replay, "model_call", &request_fields))
            .flatten();
        let transitions = first_difference(
            &source,
            &replay,
            "transition",
            &["plan", "from", "key", "to", "resumeAt"],
        );
        // A reordered call may still consume the right original occurrence.
        // Keep that distinction visible independently of route differences.
        let call_difference = (0..calls.len().max(pairs.len() + usize::from(first_stop.is_some())))
            .find(|&i| !matches!((calls.get(i), pairs.get(i)), (Some(a), Some(b)) if a["requestSeq"] == b["sourceRequestSeq"]))
            .map(|i| json!({
                "position": i + 1, "source": calls.get(i),
                "replay": pairs.get(i).or(first_stop.as_ref())
            }));
        Ok(json!({
            "format": super::COMPARISON_FORMAT,
            "source": summary(&source,&self.journal_sha256)?,
            "replay": summary(&replay,candidate_pin)?,
            "capturedRequests": self.calls.len(),
            "completeSourceResults": complete,
            "sourceUncertainMutation": self.uncertain_mutation,
            "matchedResults": pairs.len(),
            "unusedSourceResults": complete - pairs.len(),
            "matches": pairs,
            "sourceCalls": calls,
            "firstToolDifference": call_difference,
            "simulatedMutations": mutations,
            "firstReplayStop": first_stop,
            "firstTransitionDifference": transitions,
            "promptPinsAvailable": request_pins,
            "firstRequestDifference": request_difference
        }))
    }
}
