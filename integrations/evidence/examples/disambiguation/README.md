# Compare two models on a tool-free decision

A user gives a short request and two records. The reasoner can recommend option A, recommend option B or ask for clarification. The eight synthetic cases cover a required connector, two equally suitable pickups, a material exclusion, an opening-hours boundary, a revised preference, two unsuitable products, collection versus delivery, and a draft versus a final document. Six cases have a unique choice. Two call for clarification. [Labelled cases](cases.json)

The cases and reference answers were written independently of model output. Each prompt offers the same three ordinary sentences. Only the query enters the model request. The local `exact-text` rubric compares the raw answer to the reference, including wording, punctuation and whitespace. Review individual disagreements to see whether the recommendation or its wording changed. A timeout or an error still counts as an attempt. One trial per case can reveal a failure to investigate. Estimating a model's success rate would require a larger, independently labelled held-out set.

## Capture the original requests

From the repository root, build the fixture and run it once with the ordinary bundle reader and executor. The script writes a new archive. The Rust example requires its digest and a new output directory. Eight tool-free reasoner nodes have fixed transitions and each receives a different prompt. The capture uses a scripted acknowledgement so every task finishes. Each replay candidate subsequently generates its own answer.

```sh
umask 077
work=$(mktemp -d)
python3 integrations/evidence/examples/disambiguation/make_bundle.py "$work/flow.tar"
flow_sha=$(sha256sum "$work/flow.tar" | cut -d' ' -f1)
cargo run --locked -p trollm-uniffi --example capture_disambiguation -- \
  "$work/flow.tar" "$flow_sha" "$work/source"
python3 scripts/run_evidence.py "$work/source/run/events.jsonl" --capture "$work/source/capture.json"
```

The final command should report eight verified requests. The model responses in that capture are placeholders. The file `requests.json` maps each case to its original main-journal event. The fixture also emits `origin.json` with the digests of the archive, registry, journal, capture and map it used. A copy of that local receipt can accompany the artifacts. The [host runner](../../replay/README.md) takes the pack, map, capture, journal, bundle and digest. It keeps the original generation bounds with each request. The optional [EvalHub task](../../evalhub/README.md) presents the same authored queries to a served model. Record the serving runtime, template and settings with those results.
