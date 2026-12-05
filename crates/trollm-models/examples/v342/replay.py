#!/usr/bin/env python3
"""Run the optional native host control once per distinct v342 one-grant input."""
import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import selectors
import subprocess
import sys
import tempfile
import time
import zipfile


ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / 'scripts'))
from run_evidence import MAX_JOURNAL, EvidenceError, is_digest, local_file, matched_pair_counts, require, uint, unique_keys

FIELDS = ('tokensIn', 'tokensOut', 'loadMs', 'durationMs', 'prepareMs', 'prefillMs',
          'generationMs', 'firstSampledTokenMs')
SECONDS = 60
MAX_PROBE_OUTPUT = 4096


def fixture_json(path):
    maximum = 1024 * 1024
    with local_file(path, maximum) as stream:
        raw = stream.read(maximum + 1)
    require(len(raw) <= maximum, 'Fixture exceeds its byte limit.')
    return json.loads(raw.decode('utf-8'), object_pairs_hook=unique_keys)


def stage_content(source, target, fingerprint):
    name, size = fingerprint['sha256'], fingerprint['utf8Bytes']
    require(is_digest(name) and uint(size) and size <= 1024 * 1024, 'Invalid case fingerprint.')
    dest = target / name
    if not dest.exists():
        with local_file(source / name, size) as stream:
            raw = stream.read(size + 1)
        require(len(raw) == size and hashlib.sha256(raw).hexdigest() == name, 'Case content mismatch.')
        raw.decode('utf-8')
        # The parent is a fresh, private TemporaryDirectory.
        with dest.open('xb') as stream:
            stream.write(raw)
    else:
        require(dest.stat().st_size == size, 'Conflicting case fingerprint length.')
    return dest


def select_cases(content, target):
    path = ROOT / 'crates/trollm-core/tests/fixtures/v342_static_inputs.json'
    fixtures = fixture_json(path)
    cases = {}
    expected = {phone: {} for phone in ('a04e', 's21')}
    for item in fixtures:
        if item['tool'] is None:
            continue
        prompt = stage_content(content, target, item['prompt'])
        grammar = stage_content(content, target, item['grammar'])
        server, dot, tool = item['tool'].partition('.')
        require(server and dot and tool and (prompt, grammar) not in cases, 'Invalid one-grant case.')
        grant_lines = [line for line in prompt.read_text(encoding='utf-8').splitlines()
                       if line.startswith('[Allowed model arguments for ')]
        require(grant_lines == [f"[Allowed model arguments for {item['tool']}] []"],
                'Case grant differs from recorded prompt guidance.')
        cases[prompt, grammar] = (server, tool)
        require(set(item['occurrences']) == set(expected), 'Invalid case occurrence table.')
        for phone, count in item['occurrences'].items():
            require(uint(count) and count > 0, 'Invalid case occurrence count.')
            expected[phone][prompt.name, grammar.name] = count
    require(len(cases) == 17, 'Unexpected v342 one-grant cohort.')
    sizes = {p.name: p.stat().st_size for p in target.iterdir()}
    for phone, counts in expected.items():
        root = ROOT / 'examples/run-342' / phone
        journal = fixture_json(root / 'result.json')['runId'] + '/events.jsonl'
        with local_file(root / 'run-evidence.zip', 2 * MAX_JOURNAL) as source:
            with zipfile.ZipFile(source) as archive, archive.open(journal) as stream:
                verify_cohort(stream, sizes, counts)
    return cases, sum(sum(counts.values()) for counts in expected.values())


def verify_cohort(stream, sizes, expected):
    require(matched_pair_counts(stream, sizes) == expected, 'Archive and case set differ.')


def number(raw):
    require(raw.isascii() and raw.isdigit() and len(raw) <= 20 and uint(int(raw)), 'Invalid probe metric.')
    return int(raw)


def measured_fields(output):
    rows = [line for line in output.splitlines() if line.startswith(b'MEASURE\t')]
    if len(rows) != 1:
        return {'finish': 'invalid_probe_output'}
    try:
        _, finish, *values = rows[0].decode('ascii').split('\t')
        if finish in ('input_error', 'load_error') and not values:
            return {'finish': finish}
        if finish == 'generation_error' and len(values) == 2:
            return {'finish': finish, 'loadMs': number(values[0]), 'durationMs': number(values[1])}
        require(finish in ('stop', 'length', 'timeout', 'grammar_reject') and len(values) == 9
                and values[0] in ('0', '1'), 'Invalid probe result.')
        metrics = {name: number(value) if value else None for name, value in zip(FIELDS, values[1:])}
        require(all(metrics[name] is not None for name in FIELDS[:4]), 'Missing probe measurement.')
        return dict(finish=finish, matchesGrant=values[0] == '1', **metrics)
    except (UnicodeError, ValueError):
        return {'finish': 'invalid_probe_output'}


def probe_output(arguments, deadline, pass_fds):
    try:
        child = subprocess.Popen(arguments, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL, bufsize=0, pass_fds=pass_fds)
    except OSError:
        return {'finish': 'launch_error'}
    with child:
        try:
            output = bytearray()
            with selectors.DefaultSelector() as selector:
                selector.register(child.stdout, selectors.EVENT_READ)
                while len(output) <= MAX_PROBE_OUTPUT:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not selector.select(remaining):
                        return {'finish': 'watchdog_timeout'}
                    chunk = os.read(child.stdout.fileno(), MAX_PROBE_OUTPUT + 1 - len(output))
                    if not chunk:
                        break
                    output.extend(chunk)
            if len(output) > MAX_PROBE_OUTPUT:
                return {'finish': 'invalid_probe_output'}
            code = child.wait(timeout=max(0, deadline - time.monotonic()))
            return measured_fields(output) if code == 0 else {'finish': 'process_error'}
        except subprocess.TimeoutExpired:
            return {'finish': 'watchdog_timeout'}
        except OSError:
            return {'finish': 'process_error'}
        finally:
            if child.poll() is None:
                child.kill()


def run_case(probe, model, prompt, grammar, grant, pass_fds=()):
    started = time.monotonic_ns()
    deadline = time.monotonic() + SECONDS
    outcome = probe_output([probe, model, prompt, grammar, *grant], deadline, pass_fds)
    return dict(promptSha256=prompt.name, grammarSha256=grammar.name,
                wallMs=(time.monotonic_ns() - started) // 1_000_000, **outcome)


def file_identity(stat):
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def verify_model_identity(weights, path, identity):
    require(file_identity(os.fstat(weights.fileno())) == identity
            and file_identity(path.lstat()) == identity, 'The pinned model changed during the experiment.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--probe', required=True, type=Path, help='locally built v342_coder_probe executable')
    parser.add_argument('--model', required=True, type=Path, help='local GGUF matching the published coder pin')
    parser.add_argument('--content', required=True, type=Path, help='output directory of v342_static_inputs')
    args = parser.parse_args()
    try:
        require(os.name == 'posix', 'The native host control requires POSIX pipe polling.')
        probe, model = args.probe.absolute(), args.model.absolute()
        require(probe.is_file() and os.access(probe, os.X_OK), 'Expected a locally built executable probe.')
        pin = fixture_json(ROOT / 'examples/run-342/models.json')['models']['coder']
        results = []
        with local_file(model, pin['sizeBytes']) as weights, tempfile.TemporaryDirectory(prefix='trollm-v342-probe-') as staging:
            identity = file_identity(os.fstat(weights.fileno()))
            require(identity[2] == pin['sizeBytes'] and hashlib.file_digest(weights, 'sha256').hexdigest() == pin['sha256'],
                    'Model pin mismatch.')
            verify_model_identity(weights, model, identity)
            cases, occurrences = select_cases(args.content, Path(staging))
            # On Linux the loader can reopen the exact inode that was hashed.
            fd_path = Path('/proc/self/fd') / str(weights.fileno())
            pass_fds = (weights.fileno(),) if sys.platform.startswith('linux') and fd_path.exists() else ()
            for prompt, grammar in sorted(cases):
                verify_model_identity(weights, model, identity)
                results.append(run_case(probe, fd_path if pass_fds else model, prompt, grammar,
                                        cases[prompt, grammar], pass_fds))
                verify_model_identity(weights, model, identity)
            weights.seek(0)
            require(hashlib.file_digest(weights, 'sha256').hexdigest() == pin['sha256'], 'Model pin mismatch.')
            verify_model_identity(weights, model, identity)
        print(json.dumps(dict(modelSha256=pin['sha256'], context=8192, temperature=0.1, topP=0.9,
                              seed=42, maxTokens=128, stop=[], cooperativeSeconds=SECONDS,
                              processWatchdogSeconds=SECONDS, historicalOccurrences=occurrences,
                              distinctTrials=len(results), finishCounts=Counter(r['finish'] for r in results),
                              parsedGrantMatches=sum(r.get('matchesGrant') is True for r in results),
                              stoppedWithParsedGrant=sum(r['finish'] == 'stop' and r.get('matchesGrant') is True
                                                         for r in results), cases=results), sort_keys=True))
    except EvidenceError as exc:
        print(f'Host probe failed: {exc}', file=sys.stderr)
        return 1
    except (OSError, ValueError, TypeError, KeyError, zipfile.BadZipFile):
        print('Host probe failed to read its inputs or launch the local executable.', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
