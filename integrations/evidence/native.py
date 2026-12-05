#!/usr/bin/env python3
"""Read one local main journal and emit measured values and integrity observations."""
import argparse
import hashlib
import io
import json
from pathlib import Path
import sys

if __package__:
    from . import protocol
else:
    import protocol

from run_evidence import MAX_JOURNAL, EvidenceError, coverage, document, is_digest, local_file, require, uint
from run_metrics import context_key

# These are native u64 measurements. Unknown/null values stay absent.
PHASES = ('weightVerifyMs', 'loadMs', 'prepareMs', 'preparationWaitMs', 'prefillMs', 'generationMs')


def measurements(event, device):
    diagnostics = event.get('diagnostics') or {}
    require(isinstance(diagnostics, dict), 'Invalid model diagnostics.')
    settings = diagnostics.get('settings') or {}
    require(isinstance(settings, dict), 'Invalid model settings.')
    values = {'executorCallMs': event.get('ms'), 'inputTokens': event.get('tokensIn'),
              'outputTokens': event.get('tokensOut'),
              'firstSampledTokenMs': (event.get('modelIo') or {}).get('firstSampledTokenMs')}
    values.update({key: diagnostics.get(key) for key in PHASES})
    metrics = {key: value for key, value in values.items() if value is not None}
    require(all(uint(v) for v in metrics.values()), 'Invalid native model measurement.')
    # Engine/backend strings can be authored or redacted. Only copy known runtime constants.
    engine = settings.get('engine')
    runtime = engine if engine in ('llama.cpp', 'llama', 'stub', 'scripted') else None
    context = settings.get('configuredContextTokens')
    require(context is None or uint(context, 32) and context > 0, 'Invalid configured context size.')
    data = dict(device=device, model=None, runtime=runtime, precision=None, contextTokens=context,
                requestedCompute=None, toolVersions={}, metrics=metrics)
    if diagnostics.get('preparationAsync') is not None:
        data['preparationAsync'] = diagnostics['preparationAsync']
    if event.get('slot') in ('coder', 'reasoner'):
        data['slot'] = event['slot']
    return data


def association(event):
    # Keep private strings only for equality. An ordinal or a tool name by itself can recur.
    ctx = event.get('callContext')
    if context_key(ctx, call=True) is None:
        return None
    names = tuple(event.get(key) for key in ('node', 'taskRef', 'server', 'tool'))
    if not all(isinstance(name, str) and name for name in names):
        return None
    return names, protocol.canonical(ctx)


def observations(raw, kind, device=None, revision=None):
    require(kind in ('host', 'device', 'fixture'), 'Choose the journal source kind.')
    require(len(raw) <= MAX_JOURNAL, 'Journal exceeds its byte limit.')
    if device is not None:
        protocol.label(device)
    if revision is not None:
        protocol.label(revision)
    stream = io.BytesIO(raw)
    counts = coverage(stream)
    sha = hashlib.sha256(raw).hexdigest()
    source = dict(kind=kind, name='trollm main journal', sha256=sha)
    if revision is not None:
        source['revision'] = revision
    rows = []

    def append(seq, suffix, axis, data):
        require(len(rows) < protocol.MAX_RECORDS, 'Too many native observations.')
        row = dict(format=protocol.FORMAT, id=f'native-{sha}-{seq}-{suffix}', axis=axis,
                   source=source, data=data, event=dict(stream='main', seq=seq))
        protocol.validate_record(row, set(), None)
        rows.append(row)

    stream.seek(0)
    intents = {}
    first_seq = None
    for line in stream:
        if not line.strip():
            continue
        event = document(line)
        seq, event_type = event['seq'], event['type']
        if first_seq is None:
            first_seq = seq
            gaps = counts['sequenceDiscontinuities']
            append(seq, 'sequence', 'executionIntegrity', dict(check='journalSequence', basis='journal',
                   outcome='unknown' if gaps else 'pass', sequenceGaps=gaps))
        if event_type == 'model_call':
            data = measurements(event, device)
            append(seq, 'model', 'deviceFitness', data)
        elif event_type == 'tool_call_intent':
            data = dict(check='mutationEffect', basis='intent', outcome='unknown')
            append(seq, 'mutation', 'executionIntegrity', data)
            intents[seq] = (association(event), event.get('argsSha256'), data)
        elif event_type == 'tool_call_result':
            ref = event.get('intentSeq')
            if ref is None:
                continue  # Ordinary read-only tool result.
            require(uint(ref) and ref > 0, 'Invalid tool result reference.')
            if ref in intents:
                original, args_sha, data = intents[ref]
                returned_sha = event.get('argsHash')
                hashes_agree = is_digest(args_sha) and args_sha == returned_sha
                if original is not None and original == association(event) and hashes_agree:
                    require('resultSeq' not in data, 'Ambiguous mutation result reference.')
                    data.update(basis='toolResult', resultSeq=seq)
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('journal', help='main events.jsonl or - for standard input')
    parser.add_argument('--kind', required=True, choices=('device', 'host', 'fixture'))
    parser.add_argument('--device-class', help='optional reviewed label, e.g. Galaxy S21')
    parser.add_argument('--runtime-revision', help='optional verified runtime build label')
    args = parser.parse_args()
    try:
        if args.journal == '-':
            raw = sys.stdin.buffer.read(MAX_JOURNAL + 1)
        else:
            with local_file(Path(args.journal), MAX_JOURNAL) as stream:
                raw = stream.read(MAX_JOURNAL + 1)
        rows = observations(raw, args.kind, args.device_class, args.runtime_revision)
        for row in rows:
            print(json.dumps(row, ensure_ascii=True, separators=(',', ':'), allow_nan=False))
    except EvidenceError as error:
        print(f'Native evidence check failed: {error}', file=sys.stderr)
        return 1
    except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError):
        print('Native evidence check failed: invalid or unreadable input.', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
