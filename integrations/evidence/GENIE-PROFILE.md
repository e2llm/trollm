# Snapdragon profile handoff

Use a compatible physical arm64 Android device and an authorized
Genie/QAIRT distribution. Prepare the matching compiled model, HTP runtime
and tokenizer with the vendor's instructions. Treat that as an independent
configuration. trollm's BitNet APK uses CPU I2_S GGUF; the HTP profile concerns
the model and configuration supplied to Genie.
[Qualcomm device tutorial](https://github.com/qualcomm/ai-hub-apps/blob/release/tutorials/llm_on_genie/README.md)

On the device, run one text query per profile with `genie-t2t-run` and the
SDK's `--profile FILENAME` option. Capture the exact request bytes, the
checked-in Genie dialog config and the exact compiled-model bytes. When the
bundle has several context files, package the complete, versioned compiled
bundle as one reproducible archive before computing its digest. Retain the
matching runner, `libGenie.so`, and HTP library hashes and the original
profile JSON. Record the firmware identity, SoC, Android API, QAIRT build,
model precision/revision and independently observed cold or warm state at
the time of the run. This import reads the summary profile fields; trace
event content stays in the original file.
[Genie profiling output](https://docs.qualcomm.com/bundle/publicresource/topics/80-63442-10/profile_profile.html)

Prepare a small local JSON manifest in the following shape. Replace each
placeholder with measured metadata or a lowercase SHA-256 of the exact file.

```json
{
  "format": "trollm.genie-profile-provenance.v1",
  "runtime": {"qairtVersion": "<installed version>", "backend": "QnnHtp"},
  "device": {"manufacturer": "<manufacturer>", "model": "<model>", "soc": "<SoC>", "firmware": "<Android build>", "androidSdk": 35, "abi": "arm64-v8a"},
  "model": {"name": "<name>", "revision": "<exact model revision>", "precision": "<compiled precision>"},
  "run": {"loadState": "unknown", "captureTimestampUtc": "<UTC YYYY-MM-DDTHH:MM:SSZ>"},
  "sha256": {"profile": "<sha256>", "config": "<sha256>", "prompt": "<sha256>", "compiledModel": "<sha256>", "runner": "<sha256>", "genieLibrary": "<sha256>", "htpLibrary": "<sha256>"}
}
```

The optional `run.casePackSha256`, `run.caseId` and `run.repeat` travel
together when the text query corresponds to a reviewed case. Pass files
from a trusted local staging directory and write the normalized record
to a fresh path.

```sh
python3 integrations/evidence/genie_profile.py provenance.json \
  --profile genie-profile.json --config genie-config.json --prompt prompt.txt \
  --compiled-model compiled-model.tar --runner genie-t2t-run \
  --genie-library libGenie.so --htp-library libQnnHtp.so > observed-genie.json
```

The importer checks exact file identities, the HTP config, profile schema
and one query's measured token counts, latencies, rates and reported units.
The output retains the original profiler boundary and source identities.
Device residency remains an operator observation unless independently
confirmed by a backend trace. Record DSP heap data separately if captured
and preserve its scope and unit. The importer emits a distinct vendor record with the original units.


For an owner-approved device with a single staged context binary, the helper
checks the exact staged artifacts against local files, gathers Android
properties and runs one profile with the vendor runner. It uses the selected
ADB serial and writes one temporary JSON file in the dedicated staged
directory. It removes that file after retrieval. Provision the authorized
runtime, context model, tokenizer, and reviewed prompt separately.

```sh
python3 integrations/evidence/genie_run.py --serial YOUR_DEVICE_SERIAL   --staged-directory /data/local/tmp/approved-genie   --local-directory /path/to/verified-local-copy --config genie_config.json   --prompt prompt.txt --compiled-model context.bin --qairt-version YOUR_QAIRT_VERSION   --model-name YOUR_MODEL --model-revision YOUR_REVISION --precision YOUR_PRECISION   --output /tmp/observed-snapdragon-profile
```

In the diagnostic app, open **Manage flows → Genie device profile**. Select
`verified-profile.json` with **Choose verified envelope**, then select
`original-profile.json` with **Verify original profile**. The app matches
the recorded device configuration and verifies the original file's SHA-256
and measurements before saving the envelope. Review the saved profile and
use **Save file** or **Share profile** to export it. After **Send profile…**
succeeds with a configured receiver, **Queue MLflow metrics…** requests
delivery of the vendor metrics in their original units.
