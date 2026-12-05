# Prepare a reviewed dataset

This integration prepares a private dataset for separate use. Review each
request and choose its target label independently. A diagnostic capture,
receipt upload, or successful flow run does not grant dataset reuse consent.
Confirm the permitted use and destination before handing files to another
system.

## Draft from Android evidence

Export reviewed content checkpoints to private local storage. Assign whole
runs to the training or held-out split before reviewing results. A worker's
`manifest.json` can also be used alongside its original segmented archives.

```sh
python3 integrations/training/build_dataset.py --draft-from-android \
  --train /private/run-a.json --test /private/run-b.json \
  --output /private/draft-approval.json
```

The draft has empty labels and ungranted consent. It selects original
tool-free reasoner requests backed by verified event and receipt evidence.
Complete requests can be eligible even when the original response failed or
hit a token limit. Missing or redacted requests are omitted from the draft.

## Approve and export

Use `trollm.dataset-approval.v1` with `consent.datasetPreparation: true`
and a `consent.reference` identifying approval for local preparation.
Existing `trollm.training-approval.v1` files with explicit
`consent.localTraining: true` remain readable for local preparation within
their original approval scope. Either format requires separate permission
for external sharing.

For each run, supply its `runId`, `split` (`train` or `test`), a source pinned
by SHA-256, and selections with a `caseId`, `scenario`, `label`, and
`reviewed: true`. Paths may be relative to the approval file.

For native captures, use paired `journal` and `capture` references and
select the decimal main-journal event sequence. For independently reviewed
candidate prompts, use `reviewedCandidates` with format
`trollm.reviewed-training-candidates.v1`, the matching `runId`, and cases
with `id` and `prompt`. Select candidates by ID. The selected label supplies
the target text. Original replies remain in the source evidence.

Keep each run and related scenario group wholly in one split. The builder
rejects cross-split run IDs, scenario IDs and exact or normalized duplicate
prompts, as well as duplicate prompts with conflicting labels. Review
semantic duplicates separately.

```sh
python3 integrations/training/build_dataset.py \
  --approval /private/review/approval.json --output /private/review/splits
```

The new owner-only directory contains `train.jsonl`, `test.jsonl` and
`manifest.json`. The manifest records approval, source and split digests.
Identical inputs produce identical files. Hand off these three files for
separately approved use. Keep source captures and approvals private.

## Record explicit exclusions

A run may include an `exclusions` list of original case IDs and reason
codes. Use `duplicate`, `insufficient-evidence`, `label-uncertain`,
`out-of-scope` or `privacy`. Remove an excluded case from `selections`.
A retained numerical receipt may support an Android exclusion when the
prompt is unavailable. Omission counts do not identify a case.

```sh
python3 integrations/training/build_dataset.py \
  --review-receipt /private/review/approval.json \
  --output /private/review/review-receipt.json
```

The private receipt identifies accepted and excluded evidence, counts by
reason, and the exact export digests. `unadjudicated: null` means the
approval cannot establish that count. Keep the receipt with the originals.

For held-out requests, see the [multi-run replay workflow](../evidence/replay/README.md#use-original-requests-from-several-android-runs).
