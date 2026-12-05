#!/usr/bin/env python3
"""Verify a frozen case-results archive and grade its recorded semantic observations."""

import argparse
from collections import Counter
from dataclasses import dataclass, field
import hashlib
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent
if ROOT.parts[-3:] == ('integrations', 'evidence', 'evalhub'):
    EVIDENCE_DIR = ROOT.parent
else:
    EVIDENCE_DIR = ROOT / 'integrations' / 'evidence'
sys.path[:0] = [str(ROOT), str(EVIDENCE_DIR), str(EVIDENCE_DIR / 'delivery')]
import case_results  # noqa: E402
import protocol  # noqa: E402

ARCHIVE_NAME = 'case-results.json'
COMPARISON_NAME = 'comparison.json'
COMPARISON_FORMAT = 'trollm.frozen-call-comparison.v1'
REPLIES = {'prose', 'route', 'tool'}
FAILURES = {'invalid-reply', 'length', 'timeout', 'grammar_reject', 'generate_error'}
INCAPABLE = 'unsupported'
UNCONFIRMED = 'submission-unconfirmed'
MISSING = 'missing'
WITHHELD = {'reply-withheld', 'exact-text-fingerprint'}
FINISHES = {
    'prose': 'stop',
    'route': 'stop',
    'tool': 'stop',
    'invalid-reply': 'stop',
    'length': 'length',
    'timeout': 'timeout',
    'grammar_reject': 'grammar_reject',
    'generate_error': 'generate_error',
    'unsupported': 'unsupported-bitnet-grammar',
    'reply-withheld': 'stop',
    'exact-text-fingerprint': 'stop',
}
STATUSES = (*sorted(FINISHES), UNCONFIRMED, MISSING)


@dataclass(frozen=True)
class RecordedCase:
    case_id: str
    status: str
    host_exact: bool | None
    reference: str = field(repr=False)
    response: str | None = field(repr=False)

    def grade(self):
        if self.status in FAILURES:
            return False
        if self.response is not None:
            return self.response == self.reference
        return None

    def counts(self):
        exact = self.grade()
        return {
            **{status.replace('-', '_'): int(self.status == status) for status in STATUSES},
            'correct': int(exact is True),
            'incorrect': int(exact is False and self.status in REPLIES),
            'answered': int(self.response is not None),
            'known': int(self.host_exact is not None),
            'host_known_correct': int(self.host_exact is True),
            'scoreable': int(exact is not None),
        }


@dataclass(frozen=True)
class RecordedSet:
    provenance: dict
    cases: tuple[RecordedCase, ...]

    def summary(self):
        counts = totals(case.counts() for case in self.cases)
        return {
            'format': 'trollm.recorded-evaluation.v1',
            **self.provenance,
            'counts': counts,
            'confirmedCorrectOfPlanned': counts['correct'] / counts['planned'],
            'coverage': counts['scoreable'] / counts['planned'],
            'accuracy': counts['correct'] / counts['scoreable'] if counts['scoreable'] else None,
        }


def totals(rows):
    counts = Counter()
    planned = 0
    for row in rows:
        counts.update(row)
        planned += 1
    counts['failed_calls'] = sum(counts[status.replace('-', '_')] for status in FAILURES)
    counts['confirmed_model_calls'] = (
        planned - counts['unsupported'] - counts['submission_unconfirmed'] - counts['missing']
    )
    counts['unscored'] = planned - counts['scoreable']
    return {'planned': planned, **counts}


def document(path, digest):
    protocol.require(protocol.is_digest(digest), 'Invalid recorded evidence pin.')
    with protocol.local_file(path, case_results.MAX_BYTES) as stream:
        raw = stream.read(case_results.MAX_BYTES + 1)
    protocol.require(
        len(raw) <= case_results.MAX_BYTES and hashlib.sha256(raw).hexdigest() == digest,
        'Recorded evidence bytes differ from the reviewed pin.',
    )
    return protocol.document(raw)


def expected_trial(session, detail, classifier_sha256):
    identity = {
        'run': session['runId'],
        'pack': session['packSha256'],
        'case': detail['caseId'],
        'candidate': session['candidate'],
        'reportedReply': detail['replySha256'],
        'classifier': classifier_sha256,
    }
    return 'frozen-' + hashlib.sha256(protocol.canonical(identity)).hexdigest()


def bind_case(case, detail, observations, session, classifier_sha256):
    status, exact = detail['status'], detail['exact']
    protocol.require(
        type(exact) in (bool, type(None)) and status in STATUSES, 'Unrecognized frozen case status or grade.'
    )
    protocol.require(
        classifier_sha256 is not None or status not in {'route', 'tool', 'invalid-reply', 'reply-withheld'},
        'Recorded status requires a host classifier.',
    )
    protocol.require(
        classifier_sha256 is None or status != 'exact-text-fingerprint',
        'Fingerprint-only grading requires a recorded prose response.',
    )
    known_status = REPLIES | FAILURES | {'exact-text-fingerprint'}
    protocol.require((exact is not None) == (status in known_status), 'Frozen outcome and reported grade disagree.')
    if status in FINISHES:
        protocol.require(detail['finish'] == FINISHES[status], 'Frozen case finish differs.')
    called = status in REPLIES | FAILURES | WITHHELD
    outcome = 'response' if status in REPLIES else 'timeout' if status == 'timeout' else 'error'
    if status == 'exact-text-fingerprint':
        reference_digest = hashlib.sha256(case['reference'].encode()).hexdigest()
        protocol.require(
            protocol.is_digest(detail['replySha256']) and exact == (reference_digest == detail['replySha256']),
            'Frozen fingerprint-only verdict differs from its recorded evidence.',
        )
    expected_axes = {'deviceFitness'} if called else set()
    if status in REPLIES | FAILURES:
        expected_axes.add('semanticQuality')
    protocol.require(set(observations) == expected_axes, 'Recorded observations and case status disagree.')

    identity = expected_trial(session, detail, classifier_sha256) if observations else None
    for row in observations.values():
        trial = row['trial']
        protocol.require(
            trial['id'] == identity
            and trial.get('repeat', 1) == 1
            and trial.get('modelSha256') == session['modelSha256']
            and row['source'].get('sha256') == session['reportSha256']
            and row['source']['kind'] == ('device' if session['executionPlatform'] == 'android' else 'host'),
            'Recorded trial provenance differs from the frozen comparison.',
        )
    if 'deviceFitness' in observations:
        methods = observations['deviceFitness']['data']['toolVersions']
        protocol.require(
            methods.get('replayBuildSha256') == session['buildSha256'],
            'Recorded execution build differs from the frozen comparison.',
        )

    row = observations.get('semanticQuality')
    response = None
    if row is not None:
        protocol.require(row['data']['outcome'] == outcome, 'Recorded semantic outcome differs.')
        response = row['data'].get('response')
        if response is not None:
            raw = response.encode()
            if classifier_sha256 is None:
                protocol.require(
                    hashlib.sha256(raw).hexdigest() == detail['replySha256'],
                    'Recorded text differs from its original reply fingerprint.',
                )
            else:
                decision = protocol.document(raw)
                protocol.require(
                    decision.get('kind') == status and raw == protocol.canonical(decision),
                    'Expected the recorded normalized host decision.',
                )
    return RecordedCase(case['id'], status, exact, case['reference'], response)


def build(archive_path, comparison_path, archive_sha256, comparison_sha256, candidate, model_sha256):
    """Bind the candidate and model to the original archive and its coverage companion."""
    protocol.identifier(candidate)
    protocol.require(protocol.is_digest(model_sha256), 'Invalid selected model pin.')
    archive = document(archive_path, archive_sha256)
    pack, observations = case_results.checked(archive)
    comp = document(comparison_path, comparison_sha256)
    protocol.fields(
        comp, ('format', 'casePackSha256', 'classifierSha256', 'sessions', 'caseResultsSha256'), ('paired',)
    )
    protocol.require(
        comp['format'] == COMPARISON_FORMAT and comp['caseResultsSha256'] == archive_sha256,
        'Expected a comparison for the reviewed case-results archive.',
    )
    classifier = comp['classifierSha256']
    labels = comp['casePackSha256']
    protocol.require(
        protocol.is_digest(labels)
        and (classifier is None or protocol.is_digest(classifier))
        and (archive['casePackSha256'] == labels if classifier is None else pack['id'] == 'frozen-coder-' + labels),
        'Held labels or classifier pin differs from the frozen comparison.',
    )
    sessions = [session for session in comp['sessions'] if session['candidate'] == candidate]
    protocol.require(
        len(sessions) == 1 and sessions[0]['modelSha256'] == model_sha256,
        'Selected candidate and model do not identify one frozen session.',
    )
    session = sessions[0]
    protocol.require(
        session['executionPlatform'] in ('android', 'linux')
        and all(
            protocol.is_digest(session[key])
            for key in ('sourceSha256', 'reportSha256', 'packSha256', 'buildSha256')
        ),
        'Invalid frozen source or execution identity.',
    )
    details = session['cases']
    protocol.require(
        protocol.uint(session['planned'])
        and session['planned'] == len(pack['cases'])
        and [row['caseId'] for row in details] == [case['id'] for case in pack['cases']],
        'Frozen comparison and case pack coverage differ.',
    )

    selected = [row for row in observations if row.get('trial', {}).get('candidate') == candidate]
    by_case = {}
    for row in selected:
        axes = by_case.setdefault(row['trial']['caseId'], {})
        protocol.require(row['axis'] not in axes, 'Unexpected repeated recorded case.')
        axes[row['axis']] = row
    cases = tuple(
        bind_case(case, detail, by_case.get(case['id'], {}), session, classifier)
        for case, detail in zip(pack['cases'], details)
    )
    summary = protocol.report(pack, selected)['semanticQuality']['candidates'].get(candidate, {})
    counts = totals(case.counts() for case in cases)
    protocol.require(
        (summary.get('correct', 0), summary.get('attempted', 0), summary.get('answered', 0))
        == (counts['correct'], counts['scoreable'], counts['answered'])
        and all(case.grade() is case.host_exact for case in cases if case.grade() is not None),
        'Independent grade differs from the archive or frozen comparison.',
    )
    expected = {
        'confirmedModelCalls': counts['confirmed_model_calls'],
        'knownCorrect': counts['host_known_correct'],
        'knownIncorrect': counts['known'] - counts['host_known_correct'] - counts['failed_calls'],
        'failedCalls': counts['failed_calls'],
        'unscored': counts['planned'] - counts['known'],
    }
    protocol.require(
        all(protocol.uint(session[key]) and session[key] == value for key, value in expected.items()),
        'Frozen comparison denominators differ from the recorded cases.',
    )
    return RecordedSet(
        {
            'candidate': candidate,
            'modelSha256': model_sha256,
            'archiveSha256': archive_sha256,
            'comparisonSha256': comparison_sha256,
            'labelPackSha256': labels,
            'casePackSha256': archive['casePackSha256'],
            'sourceSha256': session['sourceSha256'],
            'reportSha256': session['reportSha256'],
            'buildSha256': session['buildSha256'],
            'classifierSha256': classifier,
            'executionPlatform': session['executionPlatform'],
            'gradingInput': 'host-normalized-decision' if classifier is not None else 'recorded-response-text',
        },
        cases,
    )


def staged(root, archive_sha256, comparison_sha256, candidate, model_sha256):
    try:
        return build(
            root / ARCHIVE_NAME, root / COMPARISON_NAME, archive_sha256, comparison_sha256, candidate, model_sha256
        )
    except protocol.EvidenceError:
        raise
    except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError):
        raise protocol.EvidenceError('Invalid or unreadable recorded evaluation input.') from None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('staged_directory', type=Path)
    parser.add_argument('--archive-sha256', required=True)
    parser.add_argument('--comparison-sha256', required=True)
    parser.add_argument('--candidate', required=True)
    parser.add_argument('--model-sha256', required=True)
    parser.add_argument('--job-result', type=Path, help='saved terminal EvalHub job JSON')
    parser.add_argument('--job-id')
    parser.add_argument('--job-owner', help='expected EvalHub job owner when verifying --job-result')
    parser.add_argument('--provider-id')
    parser.add_argument('--tenant')
    parser.add_argument('--dataset-pvc')
    args = parser.parse_args()
    job_pins = (args.job_id, args.provider_id, args.tenant, args.dataset_pvc)
    if (args.job_result is not None and not all(job_pins)) or (
        args.job_result is None and (any(job_pins) or args.job_owner is not None)
    ):
        parser.error('Use --job-result together with --job-id, --provider-id, --tenant and --dataset-pvc.')
    try:
        source = staged(
            args.staged_directory, args.archive_sha256, args.comparison_sha256, args.candidate, args.model_sha256
        )
        summary = source.summary()
        if args.job_result is not None:
            # The packaged Inspect scorer uses staged(), independently of this CLI.
            from recorded_job import MAX_JOB_BYTES, verify_terminal_result

            with protocol.local_file(args.job_result, MAX_JOB_BYTES) as stream:
                raw = stream.read(MAX_JOB_BYTES + 1)
            protocol.require(len(raw) <= MAX_JOB_BYTES, 'EvalHub job exceeds its byte limit.')
            summary = verify_terminal_result(
                protocol.document(raw),
                source,
                remote_id=args.job_id,
                provider_id=args.provider_id,
                tenant=args.tenant,
                dataset_pvc=args.dataset_pvc,
                owner=args.job_owner,
            )
    except protocol.EvidenceError as error:
        parser.exit(1, f'Recorded evaluation refused. {error}\n')
    except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError):
        parser.exit(1, 'Recorded evaluation refused. Unreadable terminal job.\n')
    print(protocol.canonical(summary).decode())


if __name__ == '__main__':
    main()
