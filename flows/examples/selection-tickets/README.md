# Try a ticket selection without a browser

These three synthetic help desk tickets are invented for this exercise.
You can build and inspect a read-only selection probe with Python. No phone,
model, browser, server or private capture is needed.

From the repository root, run the following command with a fresh output path.

```sh
d=flows/examples/selection-tickets
python3 scripts/android/make_selection_replay.py \
  --records "$d/records.json" --question "$d/library-question.txt" \
  --advice "$d/library-advice.txt" --output /tmp/library-probe.tar
```

The helper writes a deterministic `trollm.flow-bundle.v1` archive. Use
`tar -tf /tmp/library-probe.tar` to see the plan, registry, prompts and
manifest. Repeat with `scanner` or `printer` in place of `library` in both
text filenames and the destination. The helper can replace an existing file.

Each original record has a unique nonempty string `id`. The question and
ordinary prose advice live in separate files. With `--advice`, the coder
receives the records and that recommendation. Omit the flag to ask a
tool-free reasoner to read the question and records and advise the coder.
Keep this review table outside the probe.

| File pair | What should happen | Why |
| --- | --- | --- |
| `library` | Reach `selected` with `T-101` | Only one matching jam is still open. Declining misses a supported choice. |
| `scanner` | Take `no_selection` to `declined` | No record mentions a scanner. |
| `printer` | Take `no_selection` to `declined` | Two open reports fit. A room or symptom would distinguish them. |

If you later run a probe, check the transition out of `select`. Both end
nodes report success. For a selection, inspect the saved `replay-selection`
artifact. The original ticket is at `/selected/selected` because the filter
wraps each record with its original index. Compare the **whole ticket** with
`records.json` at `/selected/index` from that artifact. A unique ID only
establishes membership. For a decline, check the `flow.choose` route and
whether the evidence supports withholding a choice. A missing tool result
or a failed run does not demonstrate that the coder declined.

Run the packaging checks after installing [the test dependencies](../../../scripts/requirements.txt).

```sh
python3 -m unittest discover -s scripts/android -p test_selection_replay.py
```

These checks cover inputs and bundle contents. Assess model quality
separately using actual model files, recorded settings and reviewed
observations. See [Flow reliability](../../../docs/FLOW-RELIABILITY.md#replay-one-observation-before-repeating-the-mission).
