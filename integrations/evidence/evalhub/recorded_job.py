"""Build and verify the EvalHub request and terminal record for one frozen candidate."""

import math
import re

import protocol
from recorded_contract import BENCHMARK_ID, PRIMARY_METRIC

EVALHUB_ID = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}', re.ASCII)
PVC_NAME = re.compile(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', re.ASCII)
VERSION = re.compile(r'[a-zA-Z0-9.\-+]{1,64}', re.ASCII)
MAX_JOB_BYTES = 1024 * 1024


def job_request(archive_sha256, comparison_sha256, candidate, model_sha256, provider_id, dataset_pvc, case_count):
    protocol.require(
        isinstance(provider_id, str)
        and EVALHUB_ID.fullmatch(provider_id)
        and isinstance(dataset_pvc, str)
        and PVC_NAME.fullmatch(dataset_pvc),
        'Invalid recorded EvalHub provider ID or dataset PVC.',
    )
    return {
        'name': f'trollm-recorded-{archive_sha256}',
        'tags': ['trollm-recorded', f'sha256-head-{archive_sha256[:32]}', f'sha256-tail-{archive_sha256[32:]}'],
        'model': {'name': candidate},
        'benchmarks': [
            {
                'id': BENCHMARK_ID,
                'provider_id': provider_id,
                'test_data_ref': {'type': 'pre_recorded_data', 'pvc': {'claim_name': dataset_pvc}},
                'parameters': {
                    'num_examples': case_count,
                    'candidate': candidate,
                    'model_sha256': model_sha256,
                    'archive_sha256': archive_sha256,
                    'comparison_sha256': comparison_sha256,
                },
                'primary_score': {'metric': PRIMARY_METRIC},
            }
        ],
    }


def verify_job_config(returned, expected, remote_id, tenant, *, owner=None, delivery_identity=True):
    required = ('name', 'model', 'benchmarks', 'resource')
    protocol.fields(
        returned,
        (*required, 'tags') if delivery_identity else required,
        ('status', 'results') if delivery_identity else ('status', 'results', 'tags'),
    )
    resource = returned['resource']
    protocol.fields(resource, ('id', 'tenant'), ('owner', 'created_at', 'updated_at'))
    protocol.require(
        isinstance(remote_id, str)
        and EVALHUB_ID.fullmatch(remote_id)
        and isinstance(tenant, str)
        and tenant
        and resource['id'] == remote_id
        and resource['tenant'] == tenant,
        'Recorded EvalHub job identity or tenant differs.',
    )
    if owner is not None:
        protocol.label(owner)
        protocol.require(resource.get('owner') == owner, 'Recorded EvalHub job owner differs.')
    if delivery_identity:
        protocol.require(
            returned['name'] == expected['name'] and returned['tags'] == expected['tags'],
            'Recorded EvalHub delivery name or tags differ.',
        )
    model = returned['model']
    protocol.fields(model, ('name',), ('url', 'auth', 'parameters', 'card_url'))
    protocol.require(
        model['name'] == expected['model']['name']
        and model.get('url') in (None, '')
        and model.get('auth') is None
        and model.get('parameters') in (None, {})
        and model.get('card_url') in (None, ''),
        'Recorded EvalHub model binding differs or includes serving configuration.',
    )
    actual = one_benchmark(returned)
    requested = expected['benchmarks'][0]
    protocol.fields(actual, requested.keys(), ('hardware_config',))
    protocol.require(
        actual.get('hardware_config') in (None, {})
        and all(
            protocol.canonical(actual[key]) == protocol.canonical(requested[key])
            for key in ('id', 'provider_id', 'test_data_ref', 'parameters')
        ),
        'Recorded EvalHub data or provider binding differs.',
    )
    score = actual['primary_score']
    protocol.fields(score, ('metric',), ('lower_is_better',))
    protocol.require(
        score['metric'] == PRIMARY_METRIC and score.get('lower_is_better', False) is False,
        'Recorded EvalHub scoring binding differs.',
    )


def one_benchmark(section, provider_id=None):
    benchmarks = section.get('benchmarks')
    protocol.require(
        isinstance(benchmarks, list) and len(benchmarks) == 1 and isinstance(benchmarks[0], dict),
        'Recorded EvalHub job must contain one benchmark.',
    )
    benchmark = benchmarks[0]
    if provider_id is not None:
        protocol.require(
            benchmark.get('id') == BENCHMARK_ID
            and benchmark.get('provider_id') == provider_id
            and protocol.uint(benchmark.get('benchmark_index'))
            and benchmark['benchmark_index'] == 0,
            'Recorded EvalHub benchmark result identity differs.',
        )
    return benchmark


def verify_terminal_result(returned, source, *, remote_id, provider_id, tenant, dataset_pvc, owner=None):
    local = source.summary()
    provenance = source.provenance
    expected = job_request(
        provenance['archiveSha256'],
        provenance['comparisonSha256'],
        provenance['candidate'],
        provenance['modelSha256'],
        provider_id,
        dataset_pvc,
        local['counts']['planned'],
    )
    verify_job_config(returned, expected, remote_id, tenant, owner=owner, delivery_identity=False)
    status = returned['status']
    protocol.fields(status, ('state', 'benchmarks'), ('message',))
    protocol.require(
        status['state'] == 'completed' and one_benchmark(status, provider_id).get('status') == 'completed',
        'Expected a completed job and recorded benchmark.',
    )
    results = returned['results']
    protocol.fields(results, ('benchmarks',))
    bench = one_benchmark(results, provider_id)
    protocol.fields(
        bench,
        ('id', 'provider_id', 'benchmark_index', 'metrics', 'additional_info'),
        ('artifacts', 'metrics_schema', 'test'),
    )
    expected_metrics = {
        **local['counts'],
        'confirmed_correct_of_planned': local['confirmedCorrectOfPlanned'],
        'coverage': local['coverage'],
    }
    if local['accuracy'] is not None:
        expected_metrics['accuracy'] = local['accuracy']
    metrics = bench['metrics']
    expected_metrics = {f'recorded_grade/{key}': value for key, value in expected_metrics.items()}
    protocol.require(
        isinstance(metrics, dict)
        and metrics.keys() == expected_metrics.keys()
        and all(
            type(metrics[key]) in (int, float) and metrics[key] == value for key, value in expected_metrics.items()
        ),
        'Recorded EvalHub metrics differ from the exact local grade and coverage.',
    )
    schema = bench.get('metrics_schema')
    if schema is not None:
        protocol.require(
            isinstance(schema, list)
            and len(schema) == len(metrics)
            and all(
                isinstance(item, dict)
                and item == {'name': item.get('name'), 'type': 'numeric'}
                and isinstance(item.get('name'), str)
                for item in schema
            )
            and {item['name'] for item in schema} == metrics.keys(),
            'Recorded EvalHub metric schema differs.',
        )
    result_test = bench.get('test')
    if result_test is not None:
        protocol.fields(result_test, ('primary_score_metric', 'primary_score', 'threshold', 'pass'))
        protocol.require(
            result_test['primary_score_metric'] == PRIMARY_METRIC
            and type(result_test['primary_score']) in (int, float)
            and math.isclose(result_test['primary_score'], local['confirmedCorrectOfPlanned'], abs_tol=1e-7),
            'Recorded EvalHub displayed primary score differs.',
        )

    info = bench['additional_info']
    protocol.require(isinstance(info, dict), 'Missing recorded EvalHub benchmark provenance.')
    version = info.get('frameworkVersion')
    expected_info = {
        **provenance,
        'framework': 'inspect-ai',
        'frameworkVersion': version,
        'modelGenerationCalls': 0,
        'numExamplesEvaluated': local['counts']['planned'],
    }
    protocol.require(
        isinstance(version, str)
        and VERSION.fullmatch(version)
        and protocol.canonical(info) == protocol.canonical(expected_info),
        'Recorded EvalHub result provenance or model use differs.',
    )
    verify_artifacts(bench.get('artifacts', {}), version)
    receipt = {
        'jobId': remote_id,
        'providerId': provider_id,
        'tenant': tenant,
        'frameworkVersion': version,
        'modelGenerationCalls': 0,
    }
    if owner is not None:
        receipt['jobOwner'] = owner
    return {**local, 'evalHub': receipt}


def verify_artifacts(artifacts, version):
    protocol.fields(artifacts, (), ('evalhub.env_card',))
    card = artifacts.get('evalhub.env_card')
    if 'evalhub.env_card' in artifacts:
        empty = {
            'key_packages': {},
            'k8s_pod_labels': {},
            'k8s_resource_limits': {},
            'scorer_ids': [],
            'aggregate_results': {},
            'per_task_results': {},
            'confidence_intervals': {},
            'autograder_bias': {},
            'custom': {},
        }
        protocol.fields(card, ('framework_name', 'framework_version'), empty.keys())
        protocol.require(
            card['framework_name'] == 'inspect-ai'
            and card['framework_version'] == version
            and all(card.get(key, default) == default for key, default in empty.items()),
            'Recorded EvalHub environment card contains unexpected data.',
        )
