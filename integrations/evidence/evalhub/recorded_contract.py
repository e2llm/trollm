#!/usr/bin/env python3
"""Verify a recorded EvalHub provider's scope and exact executable configuration."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import stat

BENCHMARK_ID = 'trollm-recorded-grade'
PRIMARY_METRIC = 'recorded_grade/confirmed_correct_of_planned'
MAX_PROVIDER_BYTES = 128 * 1024


def provider_spec_sha256(document):
    """Hash the full configuration, excluding EvalHub's resource identity metadata."""
    if not isinstance(document, dict) or not isinstance(document.get('runtime'), dict):
        raise ValueError('Expected a recorded EvalHub provider configuration.')
    benchmarks = document.get('benchmarks')
    if not isinstance(benchmarks, list) or len(benchmarks) != 1 or not isinstance(benchmarks[0], dict):
        raise ValueError('Expected one recorded EvalHub benchmark.')
    benchmark = benchmarks[0]
    score = benchmark.get('primary_score')
    if benchmark.get('id') != BENCHMARK_ID or not isinstance(score, dict) or score.get('metric') != PRIMARY_METRIC:
        raise ValueError('Expected the recorded EvalHub primary metric.')

    # EvalHub 1.0.3 emits the two zero benchmark fields even when omitted on
    # input and usually omits the false score direction on readback.
    normalized = {
        'dataset_size': 0,
        'num_few_shot': 0,
        **benchmark,
        'primary_score': {'lower_is_better': False, **score},
    }
    spec = {key: value for key, value in document.items() if key != 'resource'}
    spec['benchmarks'] = [normalized]
    payload = json.dumps(spec, sort_keys=True, ensure_ascii=True, separators=(',', ':'), allow_nan=False)
    return hashlib.sha256(payload.encode('ascii')).hexdigest()


def verify_provider_spec(expected, fetched, *, provider_id, tenant, owner):
    """Return a pin only after matching the installed definition and tenant identity."""
    resource = fetched.get('resource') if isinstance(fetched, dict) else None
    if not isinstance(resource, dict) or any(
        resource.get(key) != value
        for key, value in (
            ('id', provider_id),
            ('tenant', tenant),
            ('owner', owner),
        )
    ):
        raise ValueError('Recorded EvalHub provider identity does not match the reviewed tenant and owner.')
    desired = provider_spec_sha256(expected)
    if provider_spec_sha256(fetched) != desired:
        raise ValueError('Recorded EvalHub provider definition differs from the reviewed registration.')
    return desired


def read_provider(path):
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError('Duplicate provider configuration field.')
        return result

    def nonfinite(_value):
        raise ValueError('Non-finite provider configuration number.')

    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK), 'rb') as source:
        if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
            raise ValueError('Expected a regular provider configuration file.')
        contents = source.read(MAX_PROVIDER_BYTES + 1)
    if len(contents) > MAX_PROVIDER_BYTES:
        raise ValueError('Provider document exceeds 128 KiB.')
    return json.loads(contents.decode('utf-8'), object_pairs_hook=unique, parse_constant=nonfinite)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('expected', type=Path, help='locally rendered provider.json')
    parser.add_argument('fetched', type=Path, help='authenticated EvalHub GET response for the provider ID')
    parser.add_argument('--provider-id', required=True)
    parser.add_argument('--tenant', required=True)
    parser.add_argument('--owner', required=True)
    args = parser.parse_args()
    try:
        print(
            verify_provider_spec(
                read_provider(args.expected),
                read_provider(args.fetched),
                provider_id=args.provider_id,
                tenant=args.tenant,
                owner=args.owner,
            )
        )
    except (OSError, ValueError) as error:
        parser.exit(1, f'{error}\n')


if __name__ == '__main__':
    main()
