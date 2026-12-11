#!/usr/bin/env python3
"""Offline model-call coverage for one native main journal and optional private cases."""
import argparse
from collections import Counter
from contextlib import contextmanager
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import sys

from run_metrics import context_key


MAX_JOURNAL = 32 * 1024 * 1024
MAX_LINE = 1024 * 1024
MAX_CAPTURE_FILE = 64 * 1024 * 1024
MAX_CAPTURE_TEXT = 8 * 1024 * 1024
MAX_CASES = 4096
SHA = re.compile(r'[0-9a-f]{64}')
# The native main journal has its own event vocabulary and sequence. A proxy
# record from a different stream must not silently fill an apparent main gap.
MAIN_EVENTS = frozenset('''run_started plan_loaded node_entered node_exited model_call direct_tool_step
    tool_call_prepared tool_call_outcome_acknowledged tool_call_intent tool_call_recorded_request tool_call_result cache_hit
    served_from_file artifact_written fetch_progress transition budget_exhausted paused resumed error run_ended'''.split())


class EvidenceError(ValueError):
    """Only messages written here are safe to show for private inputs."""


def require(condition, message):
    if not condition:
        raise EvidenceError(message)


def uint(value, bits=64):
    return type(value) is int and 0 <= value < (1 << bits)


def digest(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def is_digest(value):
    return isinstance(value, str) and SHA.fullmatch(value) is not None


def unique_keys(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), 'Duplicate JSON field.')
    return obj


def document(data):
    def invalid(_):
        raise EvidenceError('Non-finite JSON number.')
    obj = json.loads(data.decode('utf-8'), object_pairs_hook=unique_keys, parse_constant=invalid)
    require(isinstance(obj, dict), 'Expected a JSON object.')
    return obj


@contextmanager
def local_file(path, maximum):
    fd = os.open(path, os.O_RDONLY | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_NOFOLLOW', 0))
    with os.fdopen(fd, 'rb') as stream:
        st = os.fstat(stream.fileno())
        require(stat.S_ISREG(st.st_mode) and st.st_size <= maximum, 'Expected a bounded regular file.')
        yield stream


def check_bounds(data):
    require(uint(data.get('maxTokens'), 32), 'Invalid output token bound.')
    duration = data['maxDuration']
    require(duration is None or (isinstance(duration, dict) and set(duration) == {'secs', 'nanos'}
            and uint(duration['secs']) and uint(duration['nanos'], 32) and duration['nanos'] < 1_000_000_000),
            'Invalid generation timeout.')


def read_content(paths):
    """Fingerprint exact local UTF-8 bytes. Only digests and sizes survive the read."""
    require(0 < len(paths) <= MAX_CASES, 'Expected 1 to 4096 candidate content files.')
    remaining = MAX_CAPTURE_TEXT
    sizes = {}
    for path in paths:
        with local_file(path, remaining) as stream:
            raw = stream.read(remaining + 1)
        require(len(raw) <= remaining, 'Candidate content exceeds its byte limit.')
        raw.decode('utf-8')  # Reject binary input; preserve all whitespace and line endings.
        remaining -= len(raw)
        sizes[hashlib.sha256(raw).hexdigest()] = len(raw)
    return sizes


class ContentMatches:
    """Compare supplied bytes with individual journal fields independently of a full capture."""

    def __init__(self, sizes, list_matches):
        self.sizes = sizes
        self.prompts = self.grammars = self.responses = self.paired = 0
        self.complete = 0
        self.pairs = Counter()
        self.sequences = [] if list_matches else None
        self.complete_sequences = [] if list_matches else None

    def observe(self, event, io):
        prompt = event.get('requestPromptSha256')
        grammar = event.get('grammarSha256')
        has_prompt = prompt in self.sizes
        has_grammar = grammar in self.sizes
        if has_prompt and 'requestPromptUtf8Bytes' in event:
            size = event['requestPromptUtf8Bytes']
            require(uint(size) and self.sizes[prompt] == size, 'Prompt size mismatch.')
        self.prompts += has_prompt
        self.grammars += has_grammar
        # An explicitly unconstrained call needs no grammar file. An older
        # record with no grammar field leaves that part of the input unknown.
        if has_prompt and (has_grammar or ('grammarSha256' in event and grammar is None)):
            self.paired += 1
            self.pairs[prompt, grammar] += 1
            if self.sequences is not None:
                self.sequences.append(event['seq'])
            # A modern receipt supplies the token/time limits and ordered
            # stop digests. Legacy matched text alone cannot fill those gaps.
            if io is not None and all(stop in self.sizes for stop in io['stopSha256']):
                self.complete += 1
                if self.complete_sequences is not None:
                    self.complete_sequences.append(event['seq'])
        response = io['response'] if io is not None else None
        if response is not None and response['sha256'] in self.sizes:
            require(self.sizes[response['sha256']] == response['utf8Bytes'], 'Response size mismatch.')
            self.responses += 1

    def report(self):
        result = dict(distinctSuppliedTexts=len(self.sizes), promptTextMatches=self.prompts,
                      grammarTextMatches=self.grammars, responseTextMatches=self.responses,
                      promptAndGrammarMatches=self.paired, distinctPromptAndGrammarPairs=len(self.pairs),
                      reconstructableRequests=self.complete)
        if self.sequences is not None:
            result['promptAndGrammarEventSeqs'] = self.sequences
            result['reconstructableRequestEventSeqs'] = self.complete_sequences
        return result


def read_capture(path):
    with local_file(path, MAX_CAPTURE_FILE) as stream:
        raw = stream.read(MAX_CAPTURE_FILE + 1)
    return read_capture_bytes(raw)


def read_capture_bytes(raw):
    """Validate a bounded snapshot shared by the journal verifier and a local caller."""
    require(len(raw) <= MAX_CAPTURE_FILE, 'Capture file exceeds its limit.')
    capture = document(raw)
    require(set(capture) == {'format', 'runId', 'calls', 'omittedCalls'}
            and capture.get('format') == 'trollm.model-call-capture.v1'
            and isinstance(capture.get('runId'), str) and 0 < len(capture['runId']) <= 128
            and uint(capture.get('omittedCalls')) and isinstance(capture.get('calls'), list)
            and len(capture['calls']) <= MAX_CASES, 'Invalid model call capture.')
    # Keep only fingerprints and bounds while reading the journal. Never emit,
    # deserialize into a tool call, or execute the supplied response text.
    cases = {}
    total = 0
    for case in capture['calls']:
        require(isinstance(case, dict) and set(case) in ({'eventSeq', 'request'}, {'eventSeq', 'request', 'responseText'}),
                'Invalid capture case.')
        seq = case['eventSeq']
        require(uint(seq) and seq > 0 and seq not in cases, 'Invalid or duplicate capture sequence.')
        req, response = case['request'], case.get('responseText')
        require(isinstance(req, dict) and set(req) == {'prompt', 'grammarGbnf', 'maxTokens', 'maxDuration', 'stop'},
                'Invalid application request.')
        check_bounds(req)
        prompt, grammar, stops = req['prompt'], req['grammarGbnf'], req['stop']
        require(isinstance(prompt, str) and (grammar is None or isinstance(grammar, str))
                and (response is None or isinstance(response, str)) and isinstance(stops, list)
                and len(stops) <= 64 and all(isinstance(s, str) for s in stops), 'Invalid capture text fields.')
        total += sum(len(s.encode('utf-8')) for s in (prompt, grammar, response, *stops) if s is not None)
        require(total <= MAX_CAPTURE_TEXT, 'Captured text exceeds its limit.')
        supplied = {'format': 'trollm.model-io.v1', 'maxTokens': req['maxTokens'],
                    'maxDuration': req['maxDuration'], 'stopSha256': [digest(s) for s in stops]}
        if 'responseText' in case:
            supplied['response'] = None if response is None else {'utf8Bytes': len(response.encode('utf-8')), 'sha256': digest(response)}
        cases[seq] = (len(prompt.encode('utf-8')), digest(prompt), None if grammar is None else digest(grammar), supplied)
    return capture['runId'], cases, capture['omittedCalls']


def check_io(event):
    io = event['modelIo']
    require(isinstance(io, dict) and io.get('format') == 'trollm.model-io.v1', 'Unrecognized model I/O record.')
    require(isinstance(event.get('taskRef'), str), 'Missing model task reference.')
    check_bounds(io)
    require(is_digest(event.get('requestPromptSha256')) and uint(event.get('requestPromptUtf8Bytes'))
            and (event['grammarSha256'] is None or is_digest(event['grammarSha256']))
            and isinstance(io.get('stopSha256'), list) and all(is_digest(s) for s in io['stopSha256']),
            'Invalid request fingerprint.')
    response = io['response']
    require('firstSampledTokenMs' in io and (io['firstSampledTokenMs'] is None or uint(io['firstSampledTokenMs'])),
            'Invalid first-token timing.')
    require(type(event.get('failed')) is bool and (response is None) == event['failed']
            and (response is None or (isinstance(response, dict) and uint(response.get('utf8Bytes'))
                 and is_digest(response.get('sha256')))), 'Invalid response fingerprint.')
    return io


def coverage(stream, capture=None, *, content=None, list_matches=False):
    require(not list_matches or content is not None, 'Listing content matches requires candidate files.')
    matches = ContentMatches(content, list_matches) if content is not None else None
    return _journal_report(stream, capture, matches)


def matched_pair_counts(stream, content):
    """Return joint fingerprint counts to a local caller after validating the entire journal."""
    matches = ContentMatches(content, False)
    _journal_report(stream, None, matches)
    return matches.pairs


def _journal_report(stream, capture, matches):
    run_id, cases, omitted = capture if capture is not None else (None, {}, None)
    unmatched = set(cases)
    report = dict(format='trollm.model-call-coverage.v1', runStartRecords=0, modelCallRecords=0, recordedDirectToolSteps=0, sequenceDiscontinuities=0,
                  unknownModelIdentityRecords=0, duplicateModelIdentityRecords=0,
                  withPromptHash=0, withRequestContract=0, withResponseHash=0, suppliedCases=len(cases),
                  verifiedRequests=0, verifiedResponses=0, legacyPromptMatches=0, captureReportedOmissions=omitted)
    size = previous_seq = 0
    identities = set()
    while line := stream.readline(MAX_LINE + 2):
        size += len(line)
        require(len(line.removesuffix(b'\n')) <= MAX_LINE and size <= MAX_JOURNAL, 'Journal exceeds its byte limits.')
        if not line.strip():
            continue
        event = document(line)
        seq, event_type = event.get('seq'), event.get('type')
        ts = event.get('ts')
        require(type(ts) in {int, float} and math.isfinite(ts), 'Invalid event timestamp.')
        require(uint(seq) and seq > previous_seq, 'Invalid main journal sequence.')
        require(isinstance(event_type, str) and event_type in MAIN_EVENTS, 'Unrecognized main journal event type.')
        report['sequenceDiscontinuities'] += seq != previous_seq + 1
        if previous_seq == 0:
            require(event_type == 'run_started' and isinstance(event.get('runId'), str)
                    and 0 < len(event['runId']) <= 128, 'Expected a main journal starting with run_started.')
            if run_id is None:
                run_id = event['runId']
        previous_seq = seq
        require(event.get('runId') == run_id, 'Run identity mismatch.')
        if event_type == 'run_started':
            report['runStartRecords'] += 1
        if event_type == 'direct_tool_step':
            report['recordedDirectToolSteps'] += 1
        if event_type != 'model_call':
            require(seq not in cases, 'Capture references a non-model event.')
            continue
        report['modelCallRecords'] += 1
        attempt, ordinal = context_key(event.get('attemptContext')), event.get('modelCallOrdinal')
        if attempt is None or not uint(ordinal) or ordinal == 0:
            report['unknownModelIdentityRecords'] += 1
        else:
            key = (*attempt, ordinal)
            if key in identities:
                report['duplicateModelIdentityRecords'] += 1
            identities.add(key)
        if 'requestPromptSha256' in event:
            require(is_digest(event['requestPromptSha256']), 'Invalid journal prompt digest.')
            report['withPromptHash'] += 1
        if 'grammarSha256' in event:
            require(event['grammarSha256'] is None or is_digest(event['grammarSha256']), 'Invalid journal grammar digest.')
        io = check_io(event) if 'modelIo' in event else None
        if io is not None:
            report['withRequestContract'] += 1
            report['withResponseHash'] += io['response'] is not None
        if matches is not None:
            matches.observe(event, io)
        if seq not in cases:
            continue
        unmatched.remove(seq)
        length, prompt, grammar, supplied = cases[seq]
        if 'requestPromptUtf8Bytes' in event:
            require(uint(event['requestPromptUtf8Bytes']) and length == event['requestPromptUtf8Bytes'], 'Prompt size mismatch.')
        if 'requestPromptSha256' in event:
            require(prompt == event['requestPromptSha256'], 'Prompt digest mismatch.')
        if 'grammarSha256' in event:
            require(grammar == event['grammarSha256'], 'Grammar mismatch.')
        if io is not None:
            require(all(io[key] == value for key, value in supplied.items()), 'Request bounds, stop list or response mismatch.')
            report['verifiedRequests'] += 1
            report['verifiedResponses'] += supplied.get('response') is not None
        else:
            if 'response' in supplied and type(event.get('failed')) is bool:
                require((supplied['response'] is None) == event['failed'], 'Legacy response status mismatch.')
            if 'requestPromptSha256' in event:
                report['legacyPromptMatches'] += 1
    require(previous_seq > 0 and not unmatched, 'Empty journal or unresolved capture references.')
    if matches is not None:
        report['matchedContent'] = matches.report()
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('journal', help='main events.jsonl, or - for a binary-safe stdin stream')
    parser.add_argument('--capture', type=Path, help='explicitly supplied local model-call capture JSON')
    parser.add_argument('--content', type=Path, nargs='+', action='extend', metavar='FILE',
                        help='match exact UTF-8 prompt, grammar or response bytes from local files')
    parser.add_argument('--list-matches', action='store_true',
                        help='list sequence numbers for matched prompt/grammar pairs and reconstructable requests')
    args = parser.parse_args()
    if args.list_matches and not args.content:
        parser.error('--list-matches requires --content')
    try:
        capture = read_capture(args.capture) if args.capture is not None else None
        content = read_content(args.content) if args.content is not None else None
        if args.journal == '-':
            report = coverage(sys.stdin.buffer, capture, content=content, list_matches=args.list_matches)
        else:
            with local_file(args.journal, MAX_JOURNAL) as stream:
                report = coverage(stream, capture, content=content, list_matches=args.list_matches)
        print(json.dumps(report, sort_keys=True))
    except EvidenceError as error:
        print(f'Evidence check failed: {error}', file=sys.stderr)
        return 1
    except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError):
        print('Evidence check failed: unreadable or invalid input.', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
