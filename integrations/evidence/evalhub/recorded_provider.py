#!/usr/bin/env python3
"""Render the reviewed Inspect provider and its deterministic code bundle."""

import argparse
import hashlib
from io import BytesIO
import json
from pathlib import Path
import re
import sys
from zipfile import ZipFile, ZipInfo

if __package__:
    from .recorded_contract import BENCHMARK_ID, PRIMARY_METRIC
else:
    from recorded_contract import BENCHMARK_ID, PRIMARY_METRIC

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / 'integrations/evidence'))
from protocol import write_new_private_directory  # noqa: E402

HERE = Path(__file__).resolve().parent
BUNDLE_NAME = 'trusted-provider.zip'
MAX_BUNDLE_BYTES = 131072
TRUSTED_FILES = (
    (HERE / 'recorded_adapter.py', 'recorded_adapter.py'),
    (HERE / 'recorded_contract.py', 'recorded_contract.py'),
    (HERE / 'recorded_task.py', 'recorded_task.py'),
    (HERE / 'recorded.py', 'recorded.py'),
    (ROOT / 'integrations/evidence/delivery/case_results.py', 'integrations/evidence/delivery/case_results.py'),
    (ROOT / 'integrations/evidence/protocol.py', 'integrations/evidence/protocol.py'),
    (ROOT / 'scripts/run_evidence.py', 'scripts/run_evidence.py'),
    (ROOT / 'scripts/run_metrics.py', 'scripts/run_metrics.py'),
)

# The data volume can carry the operator's package, but only the bytes pinned
# in the registered provider may execute. The loader never imports from it.
LOADER = '''import hashlib, io, os, pathlib, runpy, stat, sys, tempfile, zipfile

fd = os.open('/test_data/trusted-provider.zip', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
with os.fdopen(fd, 'rb') as bundle:
    if not stat.S_ISREG(os.fstat(bundle.fileno()).st_mode):
        raise SystemExit('Expected a regular provider code bundle.')
    source = bundle.read(131073)
if len(source) > 131072 or hashlib.sha256(source).hexdigest() != BUNDLE_SHA256:
    raise SystemExit('Provider code bundle differs from the registered SHA-256.')
with tempfile.TemporaryDirectory(prefix='trollm-recorded-', dir='/tmp') as root:
    with zipfile.ZipFile(io.BytesIO(source)) as archive:
        archive.extractall(root)
    os.environ['XDG_DATA_HOME'] = os.path.join(root, 'data')
    os.environ['XDG_CACHE_HOME'] = os.path.join(root, 'cache')
    sys.path.insert(0, root)
    os.chdir(root)
    runpy.run_path(str(pathlib.Path(root) / 'recorded_adapter.py'), run_name='__main__')
'''


def bundle_bytes():
    output = BytesIO()
    with ZipFile(output, 'w') as archive:
        for source, name in TRUSTED_FILES:
            info = ZipInfo(name)
            info.create_system = 3
            info.external_attr = 0o100444 << 16
            archive.writestr(info, source.read_bytes())
    result = output.getvalue()
    if len(result) > MAX_BUNDLE_BYTES:
        raise ValueError('Provider code bundle exceeds its size limit.')
    return result


def descriptor(name, image, bundle_sha256):
    if re.fullmatch(r'trollm-recorded-[a-z0-9]+(?:-[a-z0-9]+)*', name) is None or len(name) > 63:
        raise ValueError('Use a fresh trollm-recorded-* provider name.')
    if re.fullmatch(r'[a-z0-9][a-z0-9./:_-]+@sha256:[0-9a-f]{64}', image) is None:
        raise ValueError('Use a digest-pinned Inspect adapter image.')
    if re.fullmatch(r'[0-9a-f]{64}', bundle_sha256) is None:
        raise ValueError('Expected the code bundle SHA-256.')
    return {
        'name': name,
        'title': 'trollm recorded-response grading',
        'description': 'Inspect grades a reviewed frozen candidate without running a model.',
        'tags': ['trollm', 'recorded-response'],
        'runtime': {
            'k8s': {
                # EvalHub 1.0.3's Go JSON API uses field names here. Snake-case
                # resource keys from its OpenAPI examples are ignored on POST.
                'Image': image,
                'image_pull_policy': 'if_not_present',
                'Entrypoint': ['python', '-I', '-B', '-c', f'BUNDLE_SHA256 = {bundle_sha256!r}\n{LOADER.rstrip()}'],
                'CPURequest': '250m',
                'CPULimit': '1',
                'MemoryRequest': '512Mi',
                'MemoryLimit': '1Gi',
                'Env': [
                    {'Name': 'HF_HUB_OFFLINE', 'Value': '1'},
                    {'Name': 'INSPECT_NO_TELEMETRY', 'Value': '1'},
                    {'Name': 'NO_PROXY', 'Value': 'localhost,127.0.0.1,::1'},
                ],
            }
        },
        'benchmarks': [
            {
                'id': BENCHMARK_ID,
                'name': 'Grade one recorded candidate',
                'description': 'Counts recorded responses that match independent labels across all planned cases.',
                'category': 'custom',
                'metrics': [PRIMARY_METRIC],
                'num_few_shot': 0,
                'dataset_size': 0,
                'primary_score': {'metric': PRIMARY_METRIC},
            }
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--name', required=True)
    parser.add_argument('--image', required=True)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    data = bundle_bytes()
    digest = hashlib.sha256(data).hexdigest()
    provider = descriptor(args.name, args.image, digest)
    write_new_private_directory(
        args.output,
        {
            BUNDLE_NAME: data,
            'provider.json': (json.dumps(provider, indent=2) + '\n').encode('utf-8'),
        },
    )


if __name__ == '__main__':
    main()
