#!/usr/bin/env python3
"""Local case packs, independent observations and paired exact-text comparisons."""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
import os
import tempfile
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts'))
from run_evidence import EvidenceError, document, is_digest, local_file, require, uint

PACK = 'trollm.case-pack.v1'
FORMAT = 'trollm.evidence.v1'
EVALHUB_PROFILE = 'trollm.evalhub-request-profile.v1'
RC_DIAGNOSTIC_APPLICATION = 'com.trollm.app.diagnostic.rc'
DIAGNOSTIC_APPLICATIONS = (
    'com.trollm.app',
    'com.trollm.app.preview',
    'com.trollm.app.diagnostic',
    'com.trollm.app.diagnostic.trial',
    RC_DIAGNOSTIC_APPLICATION,
)
MAX_PACK = 8 * 1024 * 1024
MAX_LINE = 1024 * 1024
MAX_BYTES = 32 * 1024 * 1024
MAX_RECORDS = 16384
ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}', re.ASCII)
KINDS = ('fixture', 'host', 'device', 'hosted', 'vendorReference')
BASES = {
    'journalSequence': {'journal'}, 'transition': {'graphCheck'}, 'artifactDigest': {'digestCheck'},
    'recovery': {'recoveryCheck'}, 'mutationEffect': {'intent', 'toolResult', 'observedEffect'},
}
COUNTS = {'modelBytes', 'peakRssBytes', 'peakPssBytes', 'inputTokens', 'outputTokens', 'interruptions'}
METRICS = COUNTS | {'executorCallMs', 'weightVerifyMs', 'loadMs', 'prepareMs', 'prefillMs',
                    'generationMs', 'preparationWaitMs', 'firstSampledTokenMs', 'firstVisibleTextMs',
                    'prefillTokensPerSecond', 'generationTokensPerSecond', 'temperatureCelsius', 'energyJoules'}


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False).encode('utf-8')


def write_new_private(path, raw):
    """Publish a complete private file without overwriting an existing destination."""
    path=Path(path)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.trollm-publish-') as staged:
        staged.write(raw)
        staged.flush()
        os.fsync(staged.fileno())
        os.link(staged.name, path)
        directory=os.open(path.parent, os.O_RDONLY | getattr(os,'O_DIRECTORY',0))
        try:
            os.fsync(directory)
        finally:
            os.close(directory)


def write_new_private_directory(destination, files):
    """Publish a group of private files at a new path on the scorer's filesystem."""
    destination = Path(destination)
    require(files and all(isinstance(name, str) and name not in ('', '.', '..') and Path(name).name == name
                          for name in files), 'Expected plain filenames in the private output directory.')
    with tempfile.TemporaryDirectory(dir=destination.parent, prefix=".trollm-publish-") as temporary:
        staged = Path(temporary) / "ready"
        staged.mkdir(mode=0o700)
        for name, raw in files.items():
            write_new_private(staged / name, raw)
        # Reserve the name without replacing an existing directory. The final
        # rename replaces this empty reservation with the complete group.
        rename_no_replace(staged, destination)
        directory = os.open(destination.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(directory)
        finally:
            os.close(directory)


def rename_no_replace(source, destination):
    """Publish a staged directory without replacing another writer's output, including on NFS."""
    destination.mkdir(mode=0o700)
    reserved = destination.lstat()
    try:
        os.rename(source, destination)
    except BaseException:
        try:
            if os.path.samestat(reserved, destination.lstat()):
                destination.rmdir()
        except OSError:
            pass
        raise


def fields(obj, required, optional=()):
    require(isinstance(obj, dict) and set(required) <= obj.keys() <= set(required) | set(optional),
            'Missing or unrecognized fields.')


def evalhub_request_profile(profile, expected_sha256):
    """Validate the exact operator-selected Inspect request profile."""
    fields(profile, ('format', 'maxTokens', 'temperature', 'topP', 'seed', 'requestTimeoutSeconds'))
    require(profile['format'] == EVALHUB_PROFILE
            and type(profile['maxTokens']) is int and 1 <= profile['maxTokens'] <= 1024
            and type(profile['temperature']) in (int, float) and 0 <= profile['temperature'] <= 2
            and type(profile['topP']) in (int, float) and 0 < profile['topP'] <= 1
            and (profile['seed'] is None or (type(profile['seed']) is int and 0 <= profile['seed'] < 2**31))
            and type(profile['requestTimeoutSeconds']) is int and 1 <= profile['requestTimeoutSeconds'] <= 180,
            'Invalid EvalHub request profile.')
    raw = canonical(profile)
    require(is_digest(expected_sha256) and hashlib.sha256(raw).hexdigest() == expected_sha256,
            'EvalHub request profile fingerprint differs.')
    return raw


def evalhub_task_profile(raw, expected_sha256):
    """Parse the pinned task argument after optional Inspect CLI JSON decoding."""
    if isinstance(raw, dict):
        evalhub_request_profile(raw, expected_sha256)
        return raw
    require(isinstance(raw, str) and 0 < len(raw) <= 1024, 'Missing or oversized EvalHub request profile.')
    encoded = raw.encode('utf-8')
    profile = document(encoded)
    require(encoded == evalhub_request_profile(profile, expected_sha256),
            'Expected canonical EvalHub request profile JSON.')
    return profile


def identifier(value):
    require(isinstance(value, str) and ID.fullmatch(value), 'Invalid evidence identifier.')


def label(value):
    require(isinstance(value, str) and 0 < len(value) <= 128 and value.isprintable() and value.strip(),
            'Invalid measurement label.')


def case_text(value, *, empty=False):
    require(isinstance(value, str) and (empty or value.strip()) and len(value.encode('utf-8')) <= 65536,
            'Invalid case text.')


def load_pack(path):
    with local_file(path, MAX_PACK) as stream:
        raw = stream.read(MAX_PACK + 1)
    require(len(raw) <= MAX_PACK, 'Case pack exceeds its limit.')
    pack = document(raw)
    fields(pack, ('format', 'id', 'cases'))
    identifier(pack['id'])
    require(pack['format'] == PACK and isinstance(pack['cases'], list) and 0 < len(pack['cases']) <= 4096,
            'Invalid case pack.')
    ids = set()
    for case in pack['cases']:
        fields(case, ('id', 'scenario', 'query', 'reference', 'rubric'))
        identifier(case['id'])
        identifier(case['scenario'])
        require(case['id'] not in ids and case['rubric'] == 'exact-text', 'Duplicate case or unknown rubric.')
        ids.add(case['id'])
        case_text(case['query'])
        case_text(case['reference'])
    return pack, hashlib.sha256(canonical(pack)).hexdigest()


def check_fitness(data, *, journal_call=False):
    fields(data, ('device', 'model', 'runtime', 'precision', 'contextTokens', 'requestedCompute', 'toolVersions', 'metrics'),
           ('actualCompute', 'state', 'method', 'slot', 'preparationAsync'))
    for name in ('device', 'model', 'runtime', 'precision', 'requestedCompute', 'actualCompute', 'method', 'slot'):
        if data.get(name) is not None:
            label(data[name])
    if 'preparationAsync' in data:
        require(type(data['preparationAsync']) is bool, 'Invalid preparation mode.')
    context = data['contextTokens']
    require(context is None or (uint(context, 32) and context > 0), 'Invalid context size.')
    require(data.get('state', 'unknown') in ('cold', 'warm', 'unknown'), 'Unknown measurement state.')
    versions = data['toolVersions']
    require(isinstance(versions, dict) and len(versions) <= 16, 'Invalid tool versions.')
    for key, value in versions.items():
        label(key)
        label(value)
    metrics = data['metrics']
    require(isinstance(metrics, dict) and (metrics or journal_call) and metrics.keys() <= METRICS, 'Invalid or empty metric set.')
    for name, value in metrics.items():
        if name in COUNTS:
            require(uint(value), 'Invalid count or byte measurement.')
        else:
            require(type(value) in (float, int) and -sys.float_info.max <= value <= sys.float_info.max
                    and value >= (-273.15 if name == 'temperatureCelsius' else 0), 'Invalid numeric measurement.')


def validate_record(record, case_ids, pack_hash):
    fields(record, ('format', 'id', 'axis', 'source', 'data'), ('trial', 'event'))
    identifier(record['id'])
    require(record['format'] == FORMAT, 'Unrecognized evidence format.')
    source = record['source']
    fields(source, ('kind', 'name'), ('sha256', 'revision'))
    require(source['kind'] in KINDS, 'Invalid evidence source.')
    label(source['name'])
    if 'sha256' in source:
        require(is_digest(source['sha256']), 'Invalid source digest.')
    if 'revision' in source:
        label(source['revision'])
    axis, data = record['axis'], record['data']
    if source['kind'] == 'vendorReference':
        require(axis == 'deviceFitness' and 'trial' not in record and 'event' not in record
                and 'revision' in source and 'sha256' in source, 'Invalid vendor reference provenance.')
    if 'event' in record:
        event = record['event']
        fields(event, ('stream', 'seq'))
        require('sha256' in source and event['stream'] in ('main', 'proxy') and uint(event['seq'])
                and event['seq'] > 0, 'Invalid original event reference.')
    if 'trial' in record:
        trial = record['trial']
        fields(trial, ('id', 'caseId', 'casePackSha256', 'candidate'),
               ('repeat', 'flowSha256', 'installationSha256', 'modelSha256', 'settingsSha256', 'runtimeRevision'))
        for key in ('id', 'caseId', 'candidate'):
            identifier(trial[key])
        require(is_digest(trial['casePackSha256']) and pack_hash == trial['casePackSha256']
                and trial['caseId'] in case_ids, 'Trial does not match the supplied case pack.')
        require(uint(trial.get('repeat', 1), 32) and trial.get('repeat', 1) > 0, 'Invalid trial repeat.')
        for key in ('flowSha256', 'installationSha256', 'modelSha256', 'settingsSha256'):
            if key in trial:
                require(is_digest(trial[key]), 'Invalid trial digest.')
        if 'runtimeRevision' in trial:
            label(trial['runtimeRevision'])
    if axis == 'semanticQuality':
        require('trial' in record, 'A semantic result needs a labelled trial.')
        fields(data, ('outcome',), ('response',))
        require(data['outcome'] in ('response', 'timeout', 'error')
                and ('response' in data) == (data['outcome'] == 'response'), 'Invalid semantic outcome.')
        if 'response' in data:
            case_text(data['response'], empty=True)
    elif axis == 'executionIntegrity':
        fields(data, ('check', 'basis', 'outcome'), ('resultSeq', 'sequenceGaps'))
        require(isinstance(data['check'], str) and data['check'] in BASES
                and isinstance(data['basis'], str) and data['basis'] in BASES[data['check']]
                and data['outcome'] in ('pass', 'fail', 'unknown'), 'Invalid integrity check or basis.')
        if data['basis'] in ('intent', 'toolResult'):
            require(data['outcome'] == 'unknown', 'A tool journal record cannot verify a business effect.')
        if 'resultSeq' in data:
            require(data['basis'] == 'toolResult' and record.get('event', {}).get('stream') == 'main'
                    and uint(data['resultSeq']) and data['resultSeq'] > record['event']['seq'], 'Invalid result sequence.')
        if 'sequenceGaps' in data:
            gaps = data['sequenceGaps']
            require(data['check'] == 'journalSequence' and uint(gaps)
                    and data['outcome'] == ('unknown' if gaps else 'pass'), 'Invalid journal continuity evidence.')
    elif axis == 'deviceFitness':
        check_fitness(data, journal_call=record.get('event', {}).get('stream') == 'main')
    else:
        raise EvidenceError('Unrecognized evidence axis.')


def load_records(path, pack=None, digest=None):
    """Coalesce repeated identical observations and reject conflicting case or trial identities."""
    paths = [path] if isinstance(path, (str, Path)) else path
    case_ids = {c['id'] for c in pack['cases']} if pack is not None else set()
    if pack is not None:
        require(digest == hashlib.sha256(canonical(pack)).hexdigest(), 'Case pack digest mismatch.')
    records, trials, slots, semantic, candidates = {}, {}, {}, {}, {}
    size = 0
    for source in paths:
        with local_file(source, MAX_BYTES) as stream:
            while line := stream.readline(MAX_LINE + 1):
                size += len(line)
                require(len(line) <= MAX_LINE and size <= MAX_BYTES, 'Evidence input exceeds its byte limit.')
                if not line.strip():
                    continue
                row = document(line)
                validate_record(row, case_ids, digest)
                key = row['id']
                if key in records:
                    require(canonical(records[key]) == canonical(row), 'Conflicting observation ID.')
                    continue
                require(len(records) < MAX_RECORDS, 'Too many observations.')
                records[key] = row
                if 'trial' not in row:
                    continue
                t = row['trial']
                binding = {**t, 'repeat': t.get('repeat', 1)}
                require(trials.setdefault(t['id'], binding) == binding, 'Conflicting trial identity.')
                slot = (t['caseId'], t['candidate'], binding['repeat'])
                require(slots.setdefault(slot, t['id']) == t['id'], 'Ambiguous case, candidate and repeat.')
                if row['axis'] == 'semanticQuality':
                    require(t['id'] not in semantic, 'More than one semantic outcome for a trial.')
                    semantic[t['id']] = key
                    identity = (row['source']['kind'], *(t.get(k) for k in (
                        'flowSha256', 'installationSha256', 'modelSha256', 'settingsSha256', 'runtimeRevision')))
                    require(candidates.setdefault(t['candidate'], identity) == identity, 'Candidate provenance changed.')
    return list(records.values())


def trial_coverage(records, case_ids):
    """Count distinct observed trials independently of whether their semantic outcome was captured."""
    groups, outcomes = defaultdict(dict), set()
    total_cases = len(case_ids)
    for record in records:
        if 'trial' not in record:
            continue
        trial = record['trial']
        groups[trial['candidate']][trial['id']] = trial['caseId']
        if record['axis'] == 'semanticQuality':
            outcomes.add(trial['id'])
    return {candidate: {
        'observedTrials': len(trials),
        'withoutSemanticOutcome': len(trials.keys() - outcomes),
        'unobservedCases': total_cases - len(set(trials.values())),
    } for candidate, trials in sorted(groups.items())}


def report(pack, records, compare=None):
    cases = {case['id']: case for case in pack['cases']} if pack else {}
    by_candidate, integrity, fitness = defaultdict(dict), defaultdict(Counter), []
    origins = defaultdict(lambda: defaultdict(lambda: defaultdict(Counter)))
    samples = {}
    for r in records:
        data = r['data']
        if r['axis'] == 'semanticQuality':
            t = r['trial']
            samples[t['candidate']] = r
            score = data['outcome'] == 'response' and data['response'] == cases[t['caseId']]['reference']
            by_candidate[t['candidate']][t['caseId'], t.get('repeat', 1)] = (data['outcome'], score)
        elif r['axis'] == 'executionIntegrity':
            integrity[data['check']][data['outcome']] += 1
            origins[r['source']['kind']][data['check']][data['basis']][data['outcome']] += 1
        else:
            fitness.append(r)
    quality = {}
    for candidate, trials in sorted(by_candidate.items()):
        answered = Counter(status for status, _ in trials.values())
        correct = sum(score for _, score in trials.values())
        seen = {case_id for case_id, _ in trials}
        sample = samples[candidate]
        trial = sample['trial']
        quality[candidate] = dict(sourceKind=sample['source']['kind'],
                                  modelPinned='modelSha256' in trial, settingsPinned='settingsSha256' in trial,
                                  runtimeIdentified='runtimeRevision' in trial, attempted=len(trials), answered=answered['response'], timeout=answered['timeout'],
                                  error=answered['error'], correct=correct, distinctCases=len(seen),
                                  casesWithoutSemanticOutcome=len(cases) - len(seen), correctPercent=100 * correct / len(trials))
    fitness_groups = defaultdict(list)
    for row in fitness:
        fitness_groups[row['source']['kind']].append(row)

    def metric_coverage(rows):
        return {name: sum(name in row['data']['metrics'] for row in rows) for name in sorted(METRICS)}

    summary = {
        'semanticQuality': {'labelledCases': len(cases), 'candidates': quality,
                            'trialCoverage': trial_coverage(records, cases)},
        'executionIntegrity': {'checks': {check: dict(counts) for check, counts in sorted(integrity.items())},
                               'bySourceAndBasis': origins},
        'deviceFitness': {'observations': len(fitness), 'bySource': {
            kind: {'observations': len(rows), 'coverage': metric_coverage(rows)}
            for kind, rows in sorted(fitness_groups.items())}},
    }
    if compare:
        base, candidate = compare
        require(base != candidate and base in by_candidate and candidate in by_candidate, 'Comparison needs two observed candidates.')
        a, b = by_candidate[base], by_candidate[candidate]
        shared = a.keys() & b.keys()
        wins = sum(b[k][1] and not a[k][1] for k in shared)
        losses = sum(a[k][1] and not b[k][1] for k in shared)
        summary['semanticQuality']['paired'] = dict(baseline=base, candidate=candidate, trials=len(shared),
            baselineCorrect=sum(a[k][1] for k in shared), candidateCorrect=sum(b[k][1] for k in shared),
            wins=wins, losses=losses, ties=len(shared)-wins-losses, baselineOnly=len(a)-len(shared),
            candidateOnly=len(b)-len(shared), distinctScenarios=len({cases[k[0]]['scenario'] for k in shared}),
            differencePercentagePoints=100*(wins-losses)/len(shared) if shared else None)
    return summary


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('evidence', nargs='+', type=Path, help='local evidence JSONL files')
    ap.add_argument('--pack', type=Path, help='labelled case pack for trial-linked evidence')
    ap.add_argument('--compare', nargs=2, metavar=('BASELINE', 'CANDIDATE'))
    args = ap.parse_args()
    try:
        pack, digest = load_pack(args.pack) if args.pack else (None, None)
        print(json.dumps(report(pack, load_records(args.evidence, pack, digest), args.compare), sort_keys=True,
                         allow_nan=False))
    except EvidenceError as exc:
        print(f'Evidence check failed: {exc}', file=sys.stderr)
        return 1
    except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError):
        print('Evidence check failed: invalid or unreadable input.', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
