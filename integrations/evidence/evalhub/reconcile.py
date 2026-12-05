#!/usr/bin/env python3
"""Reconcile a completed Inspect job's case receipts against the local scorer."""

import argparse
import hashlib
import json
from pathlib import Path
import sys
from uuid import UUID

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from protocol import (EvidenceError, FORMAT, canonical, document, fields, load_pack,
                      identifier, is_digest, local_file, report, require, uint, validate_record)

METRIC = 'exact_text/accuracy'
MAX_RECEIPT_BYTES = 64 * 1024
MAX_CASE_BYTES = 4 * 1024 * 1024


def read_bounded(path, limit):
    with local_file(path, limit) as stream:
        content = stream.read(limit + 1)
    require(len(content) <= limit, 'Receipt exceeds its byte limit.')
    return content


def reconcile(pack_path, case_path, receipt_path, candidate=None, repeat=1):
    pack, pack_digest = load_pack(pack_path)
    cases = {case['id']: case for case in pack['cases']}
    position = {case_id: i for i, case_id in enumerate(cases, start=1)}
    receipt = document(read_bounded(receipt_path, MAX_RECEIPT_BYTES))
    require(receipt['state'] == 'completed' and receipt['casePackSha256'] == pack_digest,
            'Expected a completed job for this case pack.')
    require(is_digest(receipt['modelSha256']), 'Invalid model digest.')
    candidate = candidate if candidate is not None else 'evalhub-' + receipt['modelSha256'][:16]
    identifier(candidate)
    require(uint(repeat, 32) and repeat > 0, 'Invalid trial repeat.')
    job_id = receipt['jobId']
    require(isinstance(job_id, str) and str(UUID(job_id)) == job_id,
            'Expected a canonical EvalHub job ID.')
    case_bytes = read_bounded(case_path, MAX_CASE_BYTES)
    case_digest = hashlib.sha256(case_bytes).hexdigest()
    require(receipt['caseResultsSha256'] == case_digest, 'Case receipts have a different digest.')
    require(receipt['settingsSha256'] == hashlib.sha256(canonical(receipt['settings'])).hexdigest(),
            'Settings have a different digest.')

    observations, seen = [], set()
    for line in case_bytes.splitlines():
        row = document(line)
        fields(row, ('caseId', 'outcome', 'correct'),
               ('response', 'model', 'finishReason', 'inputTokens', 'outputTokens', 'httpStatus'))
        case_id = row['caseId']
        require(case_id in cases and case_id not in seen, 'Unknown or duplicate case identity.')
        seen.add(case_id)
        case = cases[case_id]
        outcome = row['outcome']
        require(outcome in ('response', 'timeout', 'error') and ('response' in row) == (outcome == 'response'),
                'Case receipt outcome and response disagree.')
        data = {'outcome': outcome}
        if outcome == 'response':
            require(row.get('finishReason') == 'stop', 'Expected a normally completed response.')
            data['response'] = row['response']
            require(row['model'] == receipt['modelAlias'], 'Unexpected serving model.')
        correct = outcome == 'response' and data['response'] == case['reference']
        require(row['correct'] is correct, 'Inspect and local literal equality disagree.')
        trial_id = f'{job_id}.{position[case_id]}'
        record = {
            'format': FORMAT, 'id': trial_id, 'axis': 'semanticQuality',
            'source': {'kind': 'hosted', 'name': 'EvalHub Inspect', 'sha256': case_digest,
                       'revision': receipt['evalhubVersion']},
            'trial': {'id': trial_id, 'candidate': candidate, 'repeat': repeat, 'caseId': case_id,
                      'casePackSha256': pack_digest, 'modelSha256': receipt['modelSha256'],
                      'settingsSha256': receipt['settingsSha256'],
                      'runtimeRevision': receipt['servingRuntimeRevision']},
            'data': data,
        }
        validate_record(record, cases, pack_digest)
        observations.append(record)

    require(seen == cases.keys(), 'Missing case receipt.')
    quality = report(pack, observations)['semanticQuality']['candidates'][candidate]
    require(type(receipt['numExamplesEvaluated']) is int and quality['attempted'] == receipt['numExamplesEvaluated'],
            'EvalHub sample count differs.')
    require(receipt['metric']['name'] == METRIC and type(receipt['metric']['value']) in (int, float)
            and quality['correct'] / quality['attempted'] == receipt['metric']['value'],
            'EvalHub and protocol accuracy differ.')
    return quality, observations


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('pack', type=Path)
    parser.add_argument('case_results', type=Path)
    parser.add_argument('receipt', type=Path)
    parser.add_argument('--observations', action='store_true', help='write protocol JSONL instead of the summary')
    parser.add_argument('--candidate', help='stable report label; the verified model digest supplies the default')
    parser.add_argument('--repeat', type=int, default=1, help='trial number for the selected configuration')
    args = parser.parse_args()
    try:
        quality, records = reconcile(args.pack, args.case_results, args.receipt, args.candidate, args.repeat)
        if args.observations:
            for record in records:
                print(canonical(record).decode('utf-8'))
        else:
            print(json.dumps(quality, sort_keys=True))
    except EvidenceError as exc:
        print(f'Inspect evaluation check failed: {exc}', file=sys.stderr)
        return 1
    except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError):
        print('Inspect evaluation check failed: invalid or unreadable input.', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
