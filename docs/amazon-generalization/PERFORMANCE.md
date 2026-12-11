# Performance observations and measurement contracts

Use the same flow, inputs, model settings and device when comparing two runs.
The examples below distinguish time inside model calls, total elapsed time
and the cost of observing a run. For two downloadable phone examples with
their original measurements, see the [v342 runs](../../examples/run-342/README.md).
The [offline summary](../../scripts/run_metrics.py) reads saved journals and
reports numeric measurements with their coverage.

## Existing numerical evidence

Two earlier development trials replayed the same observations with either a
reasoner and coder or the coder alone. Times are seconds inside model calls.
Cold and warm order and split execution affect the comparison.

| Browser observation | Models | Model time | Prefill time | Recorded outcome |
| --- | --- | ---: | ---: | --- |
| Capture A | Reasoner and coder | 240.654 | 210.490 | Unsuitable selection |
| Capture A | Coder alone | 66.213 | 53.729 | Unsuitable selection |
| Capture B | Reasoner and coder | 200.215 | 170.989 | Unsuitable selection |
| Capture B | Coder alone | 55.224 | 43.534 | Unsuitable selection |

A separate live run took 931.460 seconds across 39 model calls. Its heading
reasoner spent 179.899 of 220.376 seconds in prefill, and the coder spent
74.590 of 83.113 seconds there when choosing the original prospect. The run
stopped after a navigation error without attempting an Add. These observations
identify prefill as a large cost in those calls. They give no timing for the
journal reader and no successful end-to-end shopping outcome.

## Native grammar experiment, 2026-11-03

A local CPU experiment used the pinned `llama-cpp-sys-2` 0.1.159 source and
Qwen3.5-0.8B Q4_K_M GGUF (SHA-256
`bd258782e35f7f458f8aced1adc053e6e92e89bc735ba3be89d38a06121dc517`).
Weights stayed loaded; each request had a fresh 8192-token context, four inference
threads, thinking disabled, temperature 0.1, top-p 0.9 and seed 42. Requests ran
serially in a four-CPU, 4 GiB Podman container on an x86 host.

Following [upstream repetition guidance](https://github.com/ggml-org/llama.cpp/blob/master/grammars/README.md#efficient-optional-repetitions),
compared four independent optional whitespace terms with the equivalent
`[ \t\n\r]{0,4}` and nested optionals. The actual projected grammars covered a
fully bound `local.assert_equal` and a three-route `flow.choose`. Compact copy
controls used natural generation; spaced controls replayed fixed valid tokens
after evaluating the real model and sampler, to hold output work equal.

| Control | Original mean request | Range-expression mean request |
| --- | ---: | ---: |
| `local.assert_equal`, compact, natural | 2,416 ms | 2,139 ms |
| `local.assert_equal`, spaced, replay | 4,565 ms | 3,824 ms |
| `flow.choose`, compact, natural | 2,564 ms | 2,263 ms |
| `flow.choose`, spaced, replay | 5,084 ms | 4,551 ms |

There were 60 calls: one warmup and four measured repetitions per control and
variant, with varied order. Output bytes and token sequences matched within each
control. The range expression reduced measured sampling time by 19–29% and
request time by 10–16%; nested optionals performed similarly. The range form is
now used by the shared grammar generator. Native checks passed 24,876 acceptance
and rejection cases across the three response modes and all three expressions,
including exhaustive zero-to-five-character whitespace combinations at one
syntax site. All variants also produced identical full-vocabulary masks at
107 tested prefixes, with 248,320 vocabulary entries per mask.

In a separate 40-call paired comparison, checking one proposed token before
falling back to full grammar masking reduced request time by 38–48% for the
selected copy controls. Output tokens matched within that batch. Filtering
before grammar checking can change choice probabilities and which random
draw the sampler consumes. The shipped Rust model adapter applies the grammar
first. [Model adapter](../../crates/trollm-models/src/llama.rs)

### Candidate-first follow-up, 2026-11-04

Eight saved scenarios compared both samplers at seeds 42, 20261101 and
20261104. The 48 measured generations used the same native code, model and
settings as above, after two warmups. Six prompts used captured executor
requests and two used saved browser inspections with instructions adapted to
the native fence format. All calls finished within their original output
limits of 256, 384 or 1,024 tokens and a 120-second test deadline.

| Task scenario | Grammar-first mean | Candidate-first mean | Task result, each sampler |
| --- | ---: | ---: | --- |
| Original current-title prompt | 8.77 s | 6.99 s | 3/3 correct |
| Focused current-title prompt | 8.15 s | 5.91 s | 3/3 correct |
| Cart with one existing pack | 19.59 s | 18.90 s | 0/3 correct; used requested quantity as existing quantity |
| Cart with two existing packs | 19.94 s | 18.59 s | 3/3 correct |
| Suitability routing | 11.67 s | 10.88 s | 3/3 expected route |
| Literal price extraction rules | 15.93 s | 11.51 s | 0/3; native extraction rejected the rules |
| Reader, no enclosing DOM anchor | 5.45 s | 4.36 s | 0/3; copied an instruction placeholder |
| Reader, enclosing DOM anchor present | 5.63 s | 4.53 s | 0/3; copied the same placeholder |

Total measured request time fell from 285.37 to 245.00 seconds (**14.1%**), and
sampling from 55.32 to 14.33 seconds (**74.1%**). Prefill stayed near 193 seconds
and neural decode near 35 seconds. Mean per-scenario request reductions ranged
from 3.5% to 27.7%; the long cart prompts were dominated by prefill. Candidate-first
avoided the full mask on 686 of 886 samples, including EOG; 200 used fallback.
This broader workload gives a more modest total gain than the earlier copy
controls. Errors are included in those timing totals, not counted as successes.

Every generation passed an independent grammar instance and the current Rust
fence parser. Calls were assessed against the original fixture identities and
bindings, using native local-tool/schema checks where applicable. Both samplers
completed 12 of 24 task trials correctly under these checks. All 24 pairs had
the same outcome; 22 had identical calls and output token sequences. Two price
trials produced different arguments, both rejected by the native extractor.
This confirms that changing sampling order can change answers, even with the
same seed; it found no outcome regression in this small bank, not general
semantic equivalence or improved task accuracy.

The experiment measured isolated native calls. A browser flow on a phone
also pays for model loading, observation, tool dispatch and recovery. Keep
the sampler, model, prompt, hardware and task outcome alongside any timing
derived from these results.

## Reading live status and stored history

Android uses `observe_run` for the screen and foreground service. After the
initial strict scan, the live projection consumes committed events. Looking
up an idle worker avoids an additional scan of the journal. The independent
`tail_events` and `poll_status` APIs validate the stored history and support
full-prefix checks. [Bridge reader](../../crates/trollm-uniffi/src/run.rs)

A cached collection page has a different cost. Each requested page reads
and validates the entire cached collection, retaining only the selected page.
For a collection of B bytes and P page requests, that is O(P × B) reading.
No phone latency or energy measurement follows from the byte count alone.
[Cache reader](../../crates/trollm-mcp/src/cache.rs)

## Existing metrics and their exact meanings

Sizes below are distinct representations of related data. They are not
additive. Compact JSON bytes count JSON encoding, escaping and UTF-8, not
characters, HTTP wire bytes, memory use or tokens.

| Existing observation | Definition and limitation |
| --- | --- |
| Proxy `raw_payload`, `raw_page` | Compact JSON byte count of the canonical parsed payload before shaping. Structured MCP content is selected once when also echoed as text. This is not the original response-body byte length. |
| Proxy `raw_error_payload` | Canonical parsed received-error payload bytes and MCP method origin, with remote diagnostic text redacted. Missing/malformed/partial responses do not acquire invented sizes. |
| Proxy `complete_collection` | Compact JSON bytes of the complete collected item array, including brackets and commas. An empty array has two bytes. This differs from upstream page envelopes. |
| Proxy `selected_page` | Compact JSON bytes of the selected page payload and continuation field. Distinct from the whole collection. |
| Proxy `gateway_result` | Compact JSON bytes of the model-facing value after gateway shaping. Measured for live, cached, file-served and local results. |
| Proxy `failed_result` | Null size when no parsed result returns. A failure does not mean zero response bytes. |
| Core `gatewayResultCompactJsonUtf8Bytes` | Compact JSON bytes of the returned gateway value, independently measured in core. It overlaps the proxy gateway-result measurement. Runtime control has null payload size. |
| Core `toolResultContextCandidateUtf8Bytes` | UTF-8 bytes of the encoded continuation wrapper candidate. Cancellation or a limit can prevent its use. Tool-result completion and runtime control have zero candidate bytes. |
| `artifact_written.bytes` | Actual file bytes for a returned artifact, with its SHA-256, when core successfully reads it. Includes file formatting; not necessarily compact JSON. |
| `outputBindingSizes.artifactFileBytes` | Source artifact file bytes when verifying an artifact output binding. |
| `outputBindingSizes.boundCompactJsonUtf8Bytes` | Compact JSON bytes of the bound value after an optional artifact view. It does not establish that a later prompt used that value. `viewApplied` records view presence. |
| `model_call.tokensIn` | Native tokenized, chat-templated prompt length, including model control tokens/BOS as applicable. On partial-prefill timeout it can still describe the full prompt, not tokens processed before timeout. |
| `model_call.tokensOut` | Generated token counter from the model response. This is not a character or byte count. |
| `model_call.ms`, diagnostics `totalMs` | Outer monotonic duration of the model-slot call, including lazy wrappers and teardown. The diagnostics total is populated from this same measurement. |
| `weightVerifyMs`, `loadMs` | Model checksum-verification and loading intervals, reported once when consumed. With `preparationAsync: true`, they can overlap other work and need not fall within this call's total. Warm calls leave them null; unavailable does not mean a measured zero. |
| `preparationAsync`, `preparationWaitMs` | Async preparation marker and foreground wait within `model_call.ms`. A waiting timeout can report the wait before loading diagnostics are available. Unused prepared slots have no model-call observation. Never subtract async load intervals from the call's total to infer generation time. |
| `prepareMs` | Native setup before prefill: context creation, prompt safety checks, template rendering/tokenization, sampler/grammar setup and associated work. |
| `prefillMs` | Native prompt batch preparation/decode interval, including entered partial-prefill work. |
| `generationMs` | Native sampling/output-generation interval after prefill. Timers stop before native teardown. |
| `tool_call_result.ms` | Successful outer gateway-call duration, including gateway audit/cache/shaping work. Excludes subsequent core result counting, event append and artifact verification. |
| Event `ts` | Wall-clock event timestamp. Useful for a timeline; not a monotonic duration or a reliable additive phase timer. |

Contracts and implementation:
[size semantics](../ARCHITECTURE-ANDROID.md),
[proxy event fields](../../crates/trollm-mcp/src/events.rs),
[gateway boundary counting](../../crates/trollm-mcp/src/gateway.rs),
[core result accounting](../../crates/trollm-core/src/exec.rs),
[binding accounting](../../crates/trollm-core/src/exec.rs),
[model diagnostic fields](../../crates/trollm-models/src/lib.rs),
[lazy loading](../../crates/trollm-uniffi/src/run.rs), and
[native phases](../../crates/trollm-models/src/llama.rs).

Null or absent means unknown, unentered or unmeasured according to the field's
contract. Zero means an actual zero-sized representation or a measured
sub-millisecond interval. Preserve partial failure measurements. Genuine model
errors retain unknown token counts in private failure evidence rather than
being converted into successful zero-token responses.

Prepare, prefill and generation intervals are disjoint. Outer total contains
these phases plus loading/wrappers/teardown as applicable. Do not add total to
its components. Do not label the residual as prefill: it can include cooperative
holds, wrapper activity and teardown, and rounded millisecond fields need not
partition the total exactly.

## Implemented observation and measurement contracts

`observe_run(run_id, from_seq)` returns one coherent status plus at most 128
recent events and 256 KiB of raw JSON event text, a `next_seq` cursor,
`older_events_omitted` and `has_more`. Each live worker owns a disposable
projection seeded by one strict scan before worker startup; committed main-log
appends update it only after flush. The existing independent core writer and
recovery validation remain in place. The ring retains at most 256 records and
512 KiB of raw JSON; a record exceeding the batch byte limit is omitted and
advances the cursor even when the returned batch is empty. Sequence gaps alone
are not omissions. A future cursor is preserved, as in the strict tail API.

Status, activity and projection are captured under the worker's publication
locks. Final prose uses the existing last `onVerified` source-node heuristic
and root snapshot outputs, passed through verbatim. The compact source node
survives technical-ring eviction; the complete report is not truncated to the
event budget. Reports are read once at success before terminal publication.
Observer failures do not change execution, dispatch authorization or recovery.
Callback panics are contained after committed append; poisoned views produce an
observation error. Worker teardown releases its event/report projection,
including for retained volatile-failure handles.

An inactive view is reconstructed with one strict complete journal scan and
snapshot/failure metadata reads, then cached immutably. There are at most eight
inactive views, evicted by insertion age. Explicit
`invalidate_observation(run_id)` removes an inactive view; its next observation
revalidates the complete journal. Invalidation rejects live workers; explicit
resume/reconstruction invalidates any prior inactive cache entry. Lost workers
remain inactive and require explicit Resume. Cached views deliberately do not
detect external changes to older disk bytes. `tail_events` and `poll_status`
retain their full-prefix validation, limits, errors and report reconstruction.
Screen/service observation uses the new path. Android retains at most 256
technical lines and 256 KiB of UTF-8 text, with a visible omission notice. Idle
polls do not read journals, and bounded batches drain even after terminal status.

Each executor construction creates a fresh private UUID `epoch`. A dispatch
visit increments `attempt`, including retries, repeated nodes, nested frames and
foreach boundaries. Existing events carry optional `attemptContext` with the
original plan/node, frame depth and foreach positions; these are private
correlation, not inputs to prompts or recovery. Each permitted tool call gets
`callContext: {epoch, attempt, call}` before gateway validation. `ControlledGateway`
forwards that exact context and proxy `response_size.call_context` carries it
through all size boundaries. Epochs prevent resume-construction collisions;
identical arguments, timestamps and dispatch IDs are not used to join calls.
Model calls have an ordinal within their attempt. Genuine model failures emit
numeric observations with null token counts and retain original failure behavior.
A failed gateway call emits `error{phase: tool_call}` with elapsed time and exact
context, never a synthetic `tool_call_result` that could resolve mutation intent.

After each nonterminal authoritative dispatch boundary, an optional existing-type
`node_exited{phase: attempt}` observation records monotonic inclusive attempt
nanoseconds, known user-hold and retry-wait time, and their active-wall residual.
Terminal/paused attempts attach the available measurement to their existing
`run_ended`/`paused` event, preserving that event as the last lifecycle record.
These measurements end before that event's append and terminal snapshot:
`boundarySnapshotIncluded` is false, full `attemptInclusiveNs`/`activeNs` are
null, and `attemptObservedNs`/`activeObservedNs` report only the measured prefix.
The terminal snapshot's duration is unmeasured in that attempt summary.
The interval starts before the dispatch control checkpoint; a cancellation or
deadline before entry may leave no completed attempt measurement. Interrupted
attempts have no invented duration, and no duration spans process epochs.
`boundaryReturned` means the dispatch function returned successfully, including
an authored failure/partial/pause outcome; it does not mean the flow succeeded.
`userHoldNs`, `retryWaitNs` and `activeNs` are null for controls that cannot
measure holds; no-control executions measure zero hold. Known retry waits exclude
known holds to keep those categories disjoint. Active wall time still includes
model, gateway, I/O and other synchronous waits; it is not CPU time.

Attempt observations contain successful event append count/record bytes and
serialization, write+flush and observer nanoseconds, plus snapshot attempt/write
count, successful snapshot bytes, serialization and write+rename nanoseconds.
Event record bytes exclude LF delimiters. Snapshot failure intervals are retained
when entered; successful snapshot counts/bytes exclude failed writes. Trailing
attempt telemetry excludes its own append cost and never advances the persisted
recovery watermark; terminal observations retain the original event/watermark
ordering and omit their own append and terminal-snapshot cost. A failed optional
publication does not replace the original step result; genuine journal write failure remains sticky, so later
required safety writes still fail. No event type or recovery rule was added.

Model events include actual `GenerateRequest.prompt` UTF-8 bytes.
`promptRenderNs` covers template/supplement rendering and their immediate context
assembly; `promptAssemblyNs` additionally includes prompt loading and locally
available tool-schema guidance assembly. They are reported once, on the first
model call of an attempt, and overlap each other. Later continuation prompts
have their own byte count without fabricating another initial-render duration.
Existing native diagnostic phases keep their prior meanings and unknown/zero
semantics.

Gateway `response_size.timings` reports cumulative milliseconds at each size
boundary: `elapsedMs` is inclusive dispatch time; `transportMs` covers entered
transport calls, `cacheReadMs` covers entered cache reads, `resultAdmissionMs`
cumulates entered result verification/admission calls, and `resultFinishMs`
cumulates final result processing. A validated cache miss admits the payload
before cache fill and admits it again inside final processing; the first
admission lies outside finish, while the second overlaps it. Admission and
finish therefore partially overlap and neither is a disjoint component of the
other. Do not add or subtract these cumulative scopes to derive another phase.
A pre-cache admission failure can have known admission time and null finish
time. Failure observations preserve entered phases; an absent phase is
unknown/unentered, not measured zero.

Run `python3 scripts/run_metrics.py PRIVATE_MAIN_JSONL PRIVATE_PROXY_JSONL` for
an offline numeric summary. Each supplied journal is streamed once. The helper
joins/deduplicates exact attempt/model/call identities internally, counts missing
identities, duplicate/partial measurements and incomplete attempts, and emits only fixed
numeric aggregate fields with known/unknown/zero coverage. It never exports raw
IDs, text, paths, hashes or endpoints. Different phase/size boundaries remain
separate. Gateway timing aggregates use only final `gateway_result` or
`failed_result` boundaries, excluding cumulative intermediate-page timing.
It is a disposable observer, not a strict recovery validator. No upload, cache
trust change, native-model benchmark or phone action is part of these checks.

## Accounting costs that are not journal scans

[EventLog](../../crates/trollm-core/src/events.rs) retains sequence and byte
counts in memory, serializes one new event and flushes before returning. It
validates history on opening. The
[proxy writer](../../crates/trollm-uniffi/src/run.rs) likewise validates its
history on opening and subsequently maintains sequence in its writer closure.
These append paths do not reread the journal for each size number.

Compact JSON counters serialize to a counting writer without allocating a
second serialized string. Counting still traverses the value. Proxy and core
both count the shaped gateway result; related boundaries can traverse related
data more than once. Optimize reuse only where ownership and exact encoding
semantics permit it.

Core reads returned artifacts to hash, account and journal them, then output
verification reads artifact bindings. Registry outputs and node overrides can
read the same file again; multiple bindings can also reference one artifact.
See [artifact accounting](../../crates/trollm-core/src/exec.rs) and
[binding verification](../../crates/trollm-core/src/exec.rs). These reads
perform evidence/verification work as well as size accounting. Reuse must be
scoped to an unchanged artifact generation and preserve original evidence.

Test-only `EventLog::read_all` uses are not production telemetry paths.
[check_native_probe.py](../../scripts/android/check_native_probe.py) reads
selected run files for an explicitly invoked diagnostic;
[flow_smoke.py](../../scripts/android/flow_smoke.py) rereads a fixture log
during smoke checks. Neither establishes app polling behavior or device cost.

## Measurement coverage and remaining limits

Join main and proxy events using the recorded run, process epoch, attempt and
call context where available. In older journals, names, argument hashes and
wall-clock timestamps cannot distinguish repeated identical calls. Leave
those observations unpaired. A partial prefill can report the full input
token count even when fewer tokens were actually processed. Verify the
scope of the timing and token counters before reporting a rate. [Offline summary](../../scripts/run_metrics.py)

The live projection and numeric counters have scripted host tests. To
measure phone latency, memory or energy, collect those readings on the
device being compared and retain the number of matched cases, their
answers and the run settings. A tool result alone cannot establish an
external state change. [Device measurements](../../integrations/evidence/ANDROID-HARDWARE-PROFILING.md)

Local journals can contain raw prompts, tool results, paths, service addresses
and device identifiers. Review an export before sharing it. The offline
numeric summary omits raw content and identifiers.
[Run evidence](../RUN-EVIDENCE.md) · [Security and auditability](../SECURITY-ENTERPRISE.md)
