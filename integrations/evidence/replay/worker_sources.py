"""Resolve labelled cases to original application requests in one installed flow across Android workers."""

from pathlib import Path
import tempfile

import protocol
from replay.compare import (
    FORMAT as EVENT_SELECTION, MAX_FLOW, MAX_INPUT, bounded, reasoner_contract, segmented_source_requests, sha,
)

FORMAT = "trollm.worker-request-selection.v1"
SOURCE_KIND = "verified-android-worker-set"
MAX_CASES = 32

SOURCE_PINS = ("workerSelectionSha256", "flowSha256", "installationSha256", "entryFlowSha256", "registrySha256")
LINK_PINS = ("segmentManifestSha256", "runSha256", "workerSha256", "recordedModelSha256", "eventSha256",
             "requestSha256", "planSha256", "attemptContextSha256")
LINK_FIELDS = (*LINK_PINS, "eventSeq", "modelCallOrdinal", "sourceCasePackSha256", "sourceCaseId",
               "sourceCallFailed", "sourceFinishReason", "sourceResponseSha256")


def lineage_sha256(source):
    """Identify the selected original events independently of private index paths or ordering."""
    return sha(protocol.canonical({key: value for key, value in source.items() if key != "workerSelectionSha256"}))


def check_source(source, case_ids):
    """Check a retained reference set without claiming that the original files were supplied."""
    protocol.fields(source, ("kind", *SOURCE_PINS, "cases"))
    links = source["cases"]
    protocol.require(source["kind"] == SOURCE_KIND and all(protocol.is_digest(source[k]) for k in SOURCE_PINS)
                     and isinstance(links, dict) and links.keys() == set(case_ids) and 0 < len(links) <= MAX_CASES,
                     "Invalid or incomplete worker request provenance.")
    events, workers, manifests, source_packs = set(), {}, {}, set()
    for key, link in links.items():
        protocol.identifier(key)
        protocol.fields(link, LINK_FIELDS)
        protocol.require(all(protocol.is_digest(link[k]) for k in LINK_PINS)
                         and protocol.uint(link["eventSeq"]) and link["eventSeq"] > 0
                         and protocol.uint(link["modelCallOrdinal"]) and link["modelCallOrdinal"] > 0
                         and type(link["sourceCallFailed"]) is bool
                         and link["sourceFinishReason"] in (None, "stop", "length", "timeout", "grammar-reject")
                         and (link["sourceFinishReason"] is None) == link["sourceCallFailed"],
                         "Invalid archived request identity or outcome.")
        source_pack = link["sourceCasePackSha256"]
        protocol.require(source_pack is None or protocol.is_digest(source_pack), "Invalid original case pack digest.")
        source_packs.add(source_pack)
        if link["sourceCaseId"] is not None:
            protocol.identifier(link["sourceCaseId"])
        protocol.require((source_pack is None) == (link["sourceCaseId"] is None) and len(source_packs) == 1,
                         "Original case identities disagree with one installed case mapping.")
        response = link["sourceResponseSha256"]
        protocol.require((response is None or protocol.is_digest(response))
                         and link["sourceCallFailed"] == (response is None), "Invalid original response evidence.")
        event = (link["runSha256"], link["eventSeq"])
        worker = link["workerSha256"]
        manifest = link["segmentManifestSha256"]
        protocol.require(event not in events, "One original model call was selected twice.")
        protocol.require(workers.setdefault(worker, (link["runSha256"], manifest)) == (link["runSha256"], manifest)
                         and manifests.setdefault(manifest, (link["runSha256"], worker, source_pack, link["recordedModelSha256"])) ==
                             (link["runSha256"], worker, source_pack, link["recordedModelSha256"]), "Conflicting original worker references.")
        events.add(event)


def selected_worker_requests(queries, pack_sha, index_path, original_bundle, bundle_sha,
                             check_task=reasoner_contract, *, slot="reasoner"):
    """Resolve original archive cases and apply the authored check under their reviewed IDs."""
    raw_index = bounded(index_path, MAX_INPUT)
    index = protocol.document(raw_index)
    protocol.fields(index, ("format", "casePackSha256", "workers"))
    workers = index["workers"]
    protocol.require(index["format"] == FORMAT and protocol.is_digest(pack_sha) and index["casePackSha256"] == pack_sha
                     and isinstance(workers, list) and 0 < len(workers) <= len(queries) <= MAX_CASES,
                     "Worker selection must identify the reviewed case pack.")
    raw_flow = bounded(original_bundle, MAX_FLOW)
    protocol.require(protocol.is_digest(bundle_sha) and sha(raw_flow) == bundle_sha, "Original bundle digest differs.")
    selected, links, manifest_pins = {}, {}, set()
    common = None
    with tempfile.TemporaryDirectory(prefix="trollm-selected-workers-") as tmp:
        root = Path(tmp)
        flow = root / "flow.tar"
        flow.write_bytes(raw_flow)
        for number, worker in enumerate(workers):
            protocol.fields(worker, ("manifest", "manifestSha256", "cases"), ("sourceCasePackSha256",))
            path, pin = worker["manifest"], worker["manifestSha256"]
            protocol.require(isinstance(path, str) and 0 < len(path.encode("utf-8")) <= 4096 and "\0" not in path
                             and protocol.is_digest(pin) and pin not in manifest_pins, "Invalid or repeated manifest reference.")
            manifest_pins.add(pin)
            expected_pack = worker.get("sourceCasePackSha256", pack_sha)
            protocol.require(expected_pack is None or protocol.is_digest(expected_pack), "Invalid selected source pack.")
            choices = worker["cases"]
            protocol.require(isinstance(choices, list) and 0 < len(choices) <= len(queries) - len(selected),
                             "Invalid worker case selection.")
            mapping, original_queries, chosen_ids = [], {}, {}
            for choice in choices:
                protocol.fields(choice, ("caseId", "eventSeq"), ("sourceCaseId",))
                key, seq = choice["caseId"], choice["eventSeq"]
                protocol.identifier(key)
                original_id = choice.get("sourceCaseId", key)
                protocol.identifier(original_id)
                protocol.require(key in queries and key not in selected and key not in chosen_ids.values()
                                 and original_id not in chosen_ids and protocol.uint(seq) and seq > 0,
                                 "Invalid or duplicate selected case.")
                chosen_ids[original_id] = key
                original_queries[original_id] = queries[key]
                mapping.append({"caseId": original_id, "eventSeq": seq})
            map_file = root / f"selection-{number}.json"
            map_file.write_bytes(protocol.canonical({"format": EVENT_SELECTION, "cases": mapping}))

            def check_selected(original_id, event, task, node, contract, request):
                check_task(chosen_ids[original_id], event, task, node, contract, request)

            calls, evidence = segmented_source_requests(original_queries, map_file, Path(index_path).parent / path,
                                                        pin, flow, bundle_sha, check_selected, slot=slot,
                                                        case_pack_sha=expected_pack, input_only=True)
            if "sourceCasePackSha256" in worker:
                protocol.require(evidence["sourceCasePackSha256"] == expected_pack, "Original worker case pack differs.")
            identity = {k: evidence[k] for k in ("installationSha256", "entryFlowSha256", "registrySha256")}
            protocol.require(common is None or common == identity, "Worker selection spans different source installations.")
            common = identity
            for choice in choices:
                key = choice["caseId"]
                original_id = choice.get("sourceCaseId", key)
                record = evidence["calls"][original_id]
                protocol.require("sourceCaseId" not in choice or record["sourceCaseId"] == original_id,
                                 "The selected original case ID is not present in its receipt.")
                selected[key] = calls[original_id]
                link = {k: record[k] for k in ("recordedModelSha256", "eventSeq", "eventSha256", "requestSha256",
                                                "planSha256", "attemptContextSha256", "modelCallOrdinal", "sourceCaseId",
                                                "sourceCallFailed", "sourceFinishReason", "sourceResponseSha256")}
                links[key] = dict(link, segmentManifestSha256=pin, runSha256=sha(evidence["runId"].encode()),
                                  workerSha256=sha(evidence["workerId"].encode()), sourceCasePackSha256=evidence["sourceCasePackSha256"])
    source = dict(kind=SOURCE_KIND, workerSelectionSha256=sha(raw_index), flowSha256=bundle_sha, cases=links, **common)
    check_source(source, queries)
    return selected, source
