"""Check native frozen session and hardware facts common to offline consumers."""

import hashlib

if __package__:
    from . import hardware_profile, protocol
    from .model_check import BITNET_DIGEST as BITNET_SHA256
else:
    import hardware_profile
    import protocol
    from model_check import BITNET_DIGEST as BITNET_SHA256

require = protocol.require
MAX_MODEL_BYTES = 32 * 1024**3
BITNET_BYTES = 1187801280
TERMINAL = {'succeeded', 'failed', 'cancelled', 'interrupted'}


def check_session_state(report):
    protocol.fields(
        report,
        (
            'format',
            'runId',
            'state',
            'planned',
            'completed',
            'packSha256',
            'casePackSha256',
            'sourceSha256',
            'modelSha256',
            'modelBytes',
            'engine',
            'runtime',
            'settings',
            'executionPlatform',
            'elapsedMs',
            'device',
            'contentCaptured',
            'contentOmissions',
            'cancelRequested',
            'toolDispatches',
            'cases',
            'deviceSamples',
            'omittedDeviceSamples',
            'hardwareProfile',
            'preparation',
            'failure',
            'includeContent',
            'pendingCase',
        ),
        ('capturedSource',),
    )
    state, failure, cancelled = report['state'], report['failure'], report['cancelRequested']
    require(
        isinstance(cancelled, bool)
        and state in TERMINAL
        and protocol.uint(report['modelBytes'])
        and 4 <= report['modelBytes'] <= MAX_MODEL_BYTES,
        'Invalid frozen session state or model size.',
    )
    failures = {
        'weight_verification_failed',
        'load_error',
        'preparation_timeout',
        'model_file_changed',
        'worker_failed',
        'receipt_write_failed',
    }
    require(
        (state == 'succeeded' and not cancelled and failure is None)
        or (state == 'cancelled' and cancelled and failure is None)
        or (state == 'interrupted' and failure == 'worker_interrupted')
        or (
            state == 'failed'
            and failure in failures
            and (not cancelled or failure in ('receipt_write_failed', 'model_file_changed'))
        ),
        'Terminal state contradicts its recorded outcome.',
    )
    elapsed = report['elapsedMs']
    require(
        (elapsed is None if state == 'interrupted' else protocol.uint(elapsed)),
        'Invalid worker elapsed measurement.',
    )
    prep = report['preparation']
    protocol.fields(prep, ('weightVerifyMs', 'loadMs', 'tracePreparationId'))
    require(
        all(
            prep[k] is None or protocol.uint(prep[k]) and (elapsed is None or prep[k] <= elapsed)
            for k in ('weightVerifyMs', 'loadMs')
        ),
        'Invalid model preparation measurement.',
    )
    trace_id = prep['tracePreparationId']
    require(
        trace_id is None
        or (isinstance(trace_id, str) and len(trace_id) == 32 and all(c in '0123456789abcdef' for c in trace_id)),
        'Invalid preparation trace identity.',
    )
    rows = hardware_profile.checked_samples(report['deviceSamples'], elapsed)
    require(
        protocol.uint(report['omittedDeviceSamples'])
        and (report['omittedDeviceSamples'] == 0 or len(rows) == hardware_profile.MAX_SAMPLES),
        'Invalid hardware sample omission count.',
    )
    require(bool(rows) == (report['hardwareProfile'] is not None), 'Hardware coverage differs from its samples.')
    if rows:
        hardware_profile.profile_for_samples(report['hardwareProfile'], rows)

    engine, model_sha = report['engine'], report['modelSha256']
    require(
        isinstance(report['settings'], dict) and protocol.uint(report['settings'].get('contextTokens'), 32),
        'Missing native context size.',
    )
    require(
        engine in ('llamaCpp', 'bitnet')
        and protocol.is_digest(model_sha)
        and (engine == 'bitnet') == (model_sha == BITNET_SHA256)
        and (
            engine != 'bitnet'
            or report['modelBytes'] == BITNET_BYTES
            and 0 < report['settings']['contextTokens'] <= 4096
        ),
        'Invalid frozen model asset.',
    )
    require(report['runtime'] == {'llamaCpp': 'llama.cpp', 'bitnet': 'bitnet-i2s'}[engine], 'Wrong frozen runtime.')
    cases, pending = report['cases'], report['pendingCase']
    require(
        isinstance(cases, list)
        and protocol.uint(report['completed'])
        and len(cases) == report['completed']
        and protocol.uint(report['planned'])
        and 0 < report['planned'] <= 16
        and len(cases) <= report['planned']
        and (state != 'succeeded' or len(cases) == report['planned']),
        'Invalid frozen case coverage.',
    )
    if 'capturedSource' in report:
        source = report['capturedSource']
        pin_keys = ('checkpointSha256', 'runSha256', 'eventSha256',
                    'installationSha256', 'slotSha256', 'taskRefSha256')
        protocol.fields(source, (*pin_keys, 'originalReplyPresent'))
        require(
            all(protocol.is_digest(source[key]) for key in pin_keys)
            and type(source['originalReplyPresent']) is bool
            and source['checkpointSha256'] == report['sourceSha256']
            and report['executionPlatform'] == 'android'
            and report['casePackSha256'] is None and report['planned'] == 1
            and report['settings'].get('seed') == 0,
            'Invalid unscored captured-call source.',
        )
        source_link = hashlib.sha256(protocol.canonical(source)).hexdigest()
        require(
            not cases or isinstance(cases[0], dict)
            and cases[0].get('sourceLinkSha256') == source_link
            and cases[0].get('id') == f"captured-{cases[0].get('sourceEventSeq')}",
            'Captured-call result differs from its source link.',
        )
    else:
        require(protocol.is_digest(report['casePackSha256']), 'Missing reviewed case-pack pin.')
    require(
        prep['loadMs'] is None or prep['weightVerifyMs'] is not None, 'Model loading precedes weight verification.'
    )
    if cases or pending is not None:
        require(
            prep['weightVerifyMs'] is not None
            and failure not in ('load_error', 'weight_verification_failed', 'preparation_timeout'),
            'Recorded cases contradict the preparation stage.',
        )
    if pending is not None:
        require(
            prep['loadMs'] is not None
            and state in ('interrupted', 'failed', 'cancelled')
            and len(cases) < report['planned'],
            'Invalid pending submission stage.',
        )
    host = report['executionPlatform'] == 'linux'
    require(
        not host or (trace_id is None and not rows and report['omittedDeviceSamples'] == 0),
        'Linux replay has no Android tracing or hardware sampler.',
    )
    total_ms = sum(prep[k] or 0 for k in ('weightVerifyMs', 'loadMs'))
    used = False
    links = set()
    for row in cases:
        protocol.fields(
            row,
            (
                'id',
                'sourceEventSeq',
                'sourceLinkSha256',
                'requestSha256',
                'grammarSha256',
                'modelState',
                'finish',
                'rawReplySha256',
                'replyBytes',
                'contentOmitted',
                'metrics',
            ),
            ('responseText',),
        )
        metrics = row['metrics']
        require(
            protocol.is_digest(row['sourceLinkSha256'])
            and row['sourceLinkSha256'] not in links
            and protocol.is_digest(row['requestSha256'])
            and (row['grammarSha256'] is None or protocol.is_digest(row['grammarSha256'])),
            'Invalid or repeated frozen source link.',
        )
        links.add(row['sourceLinkSha256'])
        require(
            isinstance(metrics, dict) and (not host or metrics.get('traceCallId') is None),
            'Invalid frozen trace or measurement scope.',
        )
        unsupported = engine == 'bitnet' and row['grammarSha256'] is not None
        require(
            unsupported == (row['finish'] == 'unsupported-bitnet-grammar'), 'Unsupported grammar state differs.'
        )
        if unsupported:
            require(row['modelState'] is None and not metrics, 'An unsupported call has no model measurement.')
            continue
        require(
            prep['loadMs'] is not None
            and row['modelState'] == ('reused-model' if used else 'fresh-model')
            and protocol.uint(metrics.get('executorCallMs')),
            'Native call precedes model loading or has no duration.',
        )
        used = True
        total_ms += metrics['executorCallMs']
    require(elapsed is None or total_ms <= elapsed, 'Measured disjoint replay intervals exceed worker duration.')
