"""Verify the built-in Android model-check projection against one worker's receipts."""

from collections import defaultdict
from functools import lru_cache
import hashlib
import io
import json
from pathlib import Path
import re
import tarfile

WORKLOAD = Path(__file__).resolve().parents[2] / "flows/diagnostics/hardware-model-check"
FORMAT = "trollm.android-model-check.v1"
LIMITS = {"maxOutputTokens": 32, "callTimeoutS": 35, "runTimeoutS": 300}
OUTCOMES = ("exact", "different", "length", "timeout", "error", "missing", "unverified")
ENGINE = {"llamaCpp": "llama.cpp", "bitnet": "bitnet-i2s"}
BITNET_DIGEST = "4221b252fdd5fd25e15847adfeb5ee88886506ba50b8a34548374492884c2162"
HOST_LIMIT = 2**53


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(blob):
    return hashlib.sha256(blob).hexdigest()


def is_digest(value):
    return type(value) is str and re.fullmatch("[a-f0-9]{64}", value) is not None


def number(value, minimum=0, maximum=HOST_LIMIT):
    return type(value) is int and minimum <= value <= maximum


def read_bounded(path, bound):
    with path.open("rb") as stream:
        data = stream.read(bound + 1)
    require(len(data) <= bound, "Built-in model-check workload exceeds its size limit.")
    return data


@lru_cache(maxsize=1)
def canonical():
    archive_bytes = read_bounded(WORKLOAD / "hardware-model-check.tar", 64 * 1024)
    reference_bytes = read_bounded(WORKLOAD / "references.json", 8 * 1024)
    references = json.loads(reference_bytes)
    cases = references["cases"]
    trials = references["trials"]
    refs_sha = digest(reference_bytes)
    require(references["format"] == "trollm.android-model-check-references.v1"
            and set(cases) == {"delivery", "fit"}
            and len(trials) == 7 and len({trial["taskRef"] for trial in trials}) == 7,
            "Invalid built-in model-check references.")

    plan = "hardware-model-check.flow.yaml"
    registry = "hardware-model-check.tasks.yaml"
    manifest_file = "manifest.json"
    prompts = {case: f"prompts/{case}.md" for case in cases}
    names = {plan, registry, manifest_file, "setup.json", *prompts.values()}
    with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:") as archive:
        members = archive.getmembers()
        require(len(members) == len(names) and {item.name for item in members} == names
                and all(item.isreg() and 0 < item.size <= 8 * 1024 for item in members),
                "Invalid built-in model-check archive members.")
        files = {name: archive.extractfile(name).read() for name in names}
    manifest_bytes = files.pop(manifest_file)
    manifest = json.loads(manifest_bytes)
    require(manifest["format"] == "trollm.flow-bundle.v1" and manifest["entryFlow"] == plan
            and manifest["taskRegistry"] == registry
            and len(manifest["files"]) == len(files)
            and {item["path"]: item["sha256"] for item in manifest["files"]}
            == {name: digest(content) for name, content in files.items()},
            "Built-in model-check manifest differs from its files.")
    setup = json.loads(files["setup.json"])
    evaluation = setup["diagnosticEvaluation"]
    require(setup["diagnosticCapture"] == "receipts" and evaluation["casePackSha256"] == refs_sha
            and evaluation["casesByTask"] == {trial["taskRef"]: trial["taskRef"] for trial in trials},
            "Built-in model-check setup differs from references.")
    identity = (digest(files[plan]), digest(manifest_bytes), refs_sha)
    specs = []
    for trial in trials:
        task, case = trial["taskRef"], trial["case"]
        answer = cases[case]["exactResponse"].encode("utf-8")
        prompt = files[prompts[case]]
        specs.append((task, case, digest(task.encode()), digest(prompt), len(prompt), digest(answer), len(answer)))
    return identity, digest(archive_bytes), specs, setup["models"]["reasoner"]


def same(actual, expected):
    """Compare closed projections, preserving the distinction between numbers and booleans."""
    if type(expected) is dict:
        return type(actual) is dict and actual.keys() == expected.keys() and all(
            same(actual[key], value) for key, value in expected.items()
        )
    if type(expected) is list:
        return type(actual) is list and len(actual) == len(expected) and all(
            same(item, wanted) for item, wanted in zip(actual, expected)
        )
    if type(expected) is float:
        return type(actual) in (int, float) and actual == expected
    return type(actual) is type(expected) and actual == expected


def receipt_for(call, spec, slot):
    task, _, task_sha, prompt_sha, prompt_bytes, _, _ = spec
    require(call.get("caseId") == task and call.get("slotSha256") == slot
            and call.get("taskRefSha256") == task_sha and call.get("nodeSha256") == task_sha,
            "Model-check receipt is outside the canonical workload.")
    timing, io_data = call.get("diagnostics"), call.get("modelIo")
    require(type(timing) is dict and type(io_data) is dict,
            "Invalid model-check receipt settings.")
    duration = io_data.get("maxDuration")
    bounded = (number(io_data.get("maxTokens"), 1, LIMITS["maxOutputTokens"]) and type(duration) is dict
            and number(duration.get("secs"), 0, LIMITS["callTimeoutS"])
            and number(duration.get("nanos"), 0, 999_999_999)
            and (duration["secs"] < LIMITS["callTimeoutS"] or duration["nanos"] == 0)
            and number(call.get("modelCallOrdinal"), 1, 1) and call.get("grammarSha256") is None
            and call.get("requestPromptSha256") == prompt_sha
            and number(call.get("requestPromptUtf8Bytes"), prompt_bytes, prompt_bytes)
            and io_data.get("stopSha256") == [])
    observed = timing.get("settings")
    require(type(observed) is dict and observed.get("engine") in (None, *ENGINE.values())
            and observed.get("backend") in (None, "cpu")
            and (observed.get("configuredContextTokens") is None
                 or number(observed["configuredContextTokens"], 1, 2**32 - 1)),
            "Invalid model-check native settings.")
    for source, keys in ((call, ("ms", "tokensIn", "tokensOut")),
                         (timing, ("loadMs", "weightVerifyMs", "preparationWaitMs", "prefillMs", "generationMs"))):
        require(all(source.get(key) is None or number(source[key]) for key in keys),
                "Invalid model-check measurement.")

    response = io_data.get("response")
    require(type(response) is dict
            and ((response.get("sha256") is None and response.get("utf8Bytes") is None)
                 or (is_digest(response.get("sha256")) and number(response.get("utf8Bytes"), 0, 1024**2))),
            "Invalid model-check response receipt.")
    failed, finish = call.get("failed"), call.get("finishReason")
    require((failed is True and finish is None and response.get("sha256") is None)
            or (failed is False and finish in ("stop", "length", "timeout", "grammar-reject")
                and is_digest(response.get("sha256"))), "Invalid model-check completion evidence.")
    trial_outcome = "response" if finish == "stop" else "timeout" if finish == "timeout" else "error"
    require(call.get("trialOutcome") == trial_outcome, "Conflicting model-check completion receipt.")
    return bounded


def valid_token_budget(call, context):
    finish = call.get("finishReason")
    capacity = call.get("capacity")
    if finish not in ("stop", "length") and capacity is None:
        return True
    tokens_in, tokens_out = call.get("tokensIn"), call.get("tokensOut")
    requested = call["modelIo"].get("maxTokens")
    size = call["modelIo"]["response"].get("utf8Bytes")
    if (not number(context, 1) or not number(tokens_in, 1, context - 1)
            or not number(requested, 1, LIMITS["maxOutputTokens"]) or not number(size)):
        return False
    remaining = context - tokens_in
    effective = min(requested, remaining)
    return (number(tokens_out, int(size > 0), effective)
            and (finish != "length" or tokens_out == effective)
            and (capacity is None or same(capacity, {"contextTokens": context,
                    "contextRemaining": remaining, "effectiveMaxTokens": effective})))


def spread(samples, key):
    values = sorted(row[key] for row in samples if row.get(key) is not None)
    if not values:
        return None
    count = len(values)
    return {"n": count, "min": values[0], "median": (values[(count - 1) // 2] + values[count // 2]) / 2,
            "max": values[-1]}


def checked(checkpoint):
    """Return a backed projection, None for legacy input, or ValueError for conflicting evidence."""
    require(type(checkpoint) is dict, "Invalid worker checkpoint.")
    if "modelCheck" not in checkpoint:
        return None
    claim = checkpoint["modelCheck"]
    identity, archive_sha, specs, pinned_model = canonical()
    require(type(claim) is dict and
            (checkpoint.get("flowSha256"), checkpoint.get("installationSha256"),
             claim.get("referencesSha256")) == identity
            and checkpoint.get("format") == "trollm.android-diagnostic.v1"
            and checkpoint.get("nativeRuntime") == "trollm-uniffi"
            and checkpoint.get("level") == "receipts" and type(checkpoint.get("resumedWorker")) is bool
            and "casePackSha256" not in checkpoint and "evaluationCaseIds" not in checkpoint
            and number(checkpoint.get("omittedReceipts"), 0, 0),
            "Invalid model-check worker scope or workload provenance.")

    calls, models = checkpoint.get("modelCalls"), checkpoint.get("models")
    require(type(calls) is list and len(calls) <= 128 and type(models) is list and len(models) <= 1
            and (models or not calls), "Invalid model-check receipts or model inventory.")
    slot = digest(b"reasoner")
    reported_size = claim.get("modelSizeBytes")
    require(reported_size is None or number(reported_size, 1), "Invalid model-check file size.")
    engine = context = verified_size = None
    if models:
        model = models[0]
        require(type(model) is dict and model.get("slotSha256") == slot
                and is_digest(model.get("modelSha256")) and model.get("engine") in tuple(ENGINE)
                and number(model.get("contextTokens"), 1, 2**32 - 1)
                and type(model.get("temperature")) in (int, float) and 0 <= model["temperature"] <= 2
                and type(model.get("topP")) in (int, float) and 0 < model["topP"] <= 1,
                "Invalid model-check configured model.")
        engine, context = ENGINE[model["engine"]], model["contextTokens"]
        model_sha = model["modelSha256"]
        require((engine == "bitnet-i2s") == (model_sha == BITNET_DIGEST)
                and (engine != "bitnet-i2s" or context <= 4096), "Invalid BitNet model-check asset pin.")
        pinned_size = (1_187_801_280 if model_sha == BITNET_DIGEST else
                       pinned_model["sizeBytes"] if model_sha == pinned_model["sha256"] else None)
        if reported_size is not None and pinned_size is not None:
            require(reported_size == pinned_size, "Model-check size differs from its asset pin.")
            verified_size = pinned_size
    else:
        require(reported_size is None, "Model-check size has no selected model.")

    indices = {spec[0]: idx for idx, spec in enumerate(specs)}
    receipts = defaultdict(list)
    event_hashes = set()
    previous_seq, previous_trial = 0, -1
    for call in calls:
        require(type(call) is dict and type(call.get("caseId")) is str, "Invalid model-check receipt.")
        idx = indices.get(call["caseId"], -1)
        seq, event = call.get("seq"), call.get("eventSha256")
        require(idx >= 0 and idx >= previous_trial and number(seq, previous_seq + 1)
                and is_digest(event) and event not in event_hashes, "Invalid or reordered model-check receipt.")
        receipts[idx].append((call, receipt_for(call, specs[idx], slot)))
        event_hashes.add(event)
        previous_seq, previous_trial = seq, idx

    load_seq = None
    seen_call = False
    counts = dict.fromkeys(OUTCOMES, 0)
    retained = defaultdict(list)
    trial_rows = []
    for idx, (task, case, _, _, _, answer_sha, answer_bytes) in enumerate(specs):
        rows = receipts[idx]
        phase, outcome = "unknown", "missing"
        receipt_seq = rows[0][0]["seq"] if rows else None
        if len(rows) > 1:
            seen_call = True
            outcome = "unverified"
        elif rows:
            call, bounds = rows[0]
            bounded = bounds and valid_token_budget(call, context)
            diag = call["diagnostics"]
            settings = diag["settings"]
            compatible = settings.get("engine") == engine and settings.get("configuredContextTokens") == context
            load, verify = diag.get("loadMs"), diag.get("weightVerifyMs")
            if not seen_call:
                phase = "first-worker-call"
            elif bounded and load_seq is not None and compatible and load is None and verify is None and diag.get("preparationWaitMs") is None:
                phase = "retained-model"
            seen_call = True
            if bounded and load_seq is None and compatible and load is not None and verify is not None:
                load_seq = receipt_seq

            finish = call.get("finishReason")
            if not bounded:
                outcome = "unverified"
            elif finish in ("length", "timeout"):
                outcome = finish
            elif finish is None or finish == "grammar-reject":
                outcome = "error"
            elif compatible:
                response = call["modelIo"]["response"]
                exact = response["sha256"] == answer_sha and response["utf8Bytes"] == answer_bytes
                outcome = "exact" if exact else "different"
            else:
                outcome = "unverified"
            if phase == "retained-model" and outcome in ("exact", "different"):
                retained[case].append(call)
        counts[outcome] += 1
        trial_rows.append({"taskRef": task, "case": case, "referenceSha256": answer_sha,
                           "referenceUtf8Bytes": answer_bytes, "receiptSeq": receipt_seq, "phase": phase,
                           "outcome": outcome})

    stats = {}
    for case in sorted({spec[1] for spec in specs}):
        calls_for_case = retained[case]
        timings = [row["diagnostics"] for row in calls_for_case]
        stats[case] = {"successfulCalls": len(calls_for_case), "callMs": spread(calls_for_case, "ms"),
                       "prefillMs": spread(timings, "prefillMs"), "decodeMs": spread(timings, "generationMs")}
    result = {"format": FORMAT, "archiveSha256": archive_sha, "referencesSha256": identity[2],
              "modelSizeBytes": reported_size,
              "loadReceiptSeq": load_seq, "limits": dict(LIMITS), "outcomes": counts, "trials": trial_rows,
              "retainedByCase": stats}
    require(same(claim, result), "Model-check projection differs from the original receipts.")
    result["modelSizeBytes"] = verified_size
    return result
