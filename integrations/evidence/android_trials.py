#!/usr/bin/env python3
"""Join operator-selected Android checkpoints to reviewed cases and count missing evidence."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
from uuid import UUID

import protocol
from delivery import case_results
from run_evidence import check_bounds

LIMIT = case_results.MAX_BYTES


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def matches(text, size, fingerprint):
    raw = text.encode('utf-8')
    return protocol.uint(size) and len(raw) == size and sha(raw) == fingerprint


def load_checkpoint(path):
    with protocol.local_file(path, LIMIT) as f:
        raw = f.read(LIMIT + 1)
    protocol.require(len(raw) <= LIMIT, 'Oversized phone checkpoint.')
    return protocol.document(raw), sha(raw)


def captures(report):
    content = report.get('content')
    if content is None:
        return {}
    protocol.require(report['level'] == 'content' and content.get('runId') == report['runId']
                     and content.get('format') == 'trollm.model-call-capture.v1', 'Content has a different origin.')
    lookup = {}
    for call in content['calls']:
        seq = call['eventSeq']
        protocol.require(protocol.uint(seq) and seq > 0 and seq not in lookup, 'Invalid captured sequence.')
        lookup[seq] = call
    return lookup


def facts(receipt, data):
    metrics = {}
    for key, target in [('ms','executorCallMs'), ('tokensIn','inputTokens'), ('tokensOut','outputTokens')]:
        if receipt.get(key) is not None:
            metrics[target] = receipt[key]
    diagnostics = receipt['diagnostics']
    for key in ('weightVerifyMs','loadMs','prepareMs','preparationWaitMs','prefillMs','generationMs'):
        if diagnostics.get(key) is not None:
            metrics[key] = diagnostics[key]
    first = receipt['modelIo']['firstSampledTokenMs']
    if first is not None:
        metrics['firstSampledTokenMs'] = first
    fit = {**data, 'metrics': metrics, 'method':'native Android model-call receipt'}
    if diagnostics.get('preparationAsync') is not None:
        fit['preparationAsync'] = diagnostics['preparationAsync']
    return fit


def journal_links(doc):
    stream=(doc.get('journals') or {}).get('main') or {}
    result={}
    for item in stream.get('records',[]):
        event=item['event']
        if event.get('type')!='model_call':
            continue
        seq=event['seq']
        protocol.require(protocol.uint(seq) and seq>0 and seq not in result
                         and event.get('runId')==doc['runId'] and protocol.is_digest(item['originalSha256']),
                         'Invalid checkpoint event linkage.')
        result[seq]=(item['originalSha256'],event)
    return result


def checked_handoff_request(receipt, task, request, model):
    io = receipt['modelIo']
    check_bounds(io)
    protocol.require(receipt.get('taskRefSha256') == sha(task.encode())
                     and receipt.get('nodeSha256') == sha(task.encode()),
                     'Phone case belongs to a different candidate task or node.')
    protocol.require(io['maxTokens'] == request['maxTokens']
                     and io['maxDuration'] == request['maxDuration']
                     and io.get('stopSha256') == [],
                     'Phone request bounds differ from the selected candidate.')
    settings = receipt['diagnostics'].get('settings', {})
    effective_ctx = settings.get('configuredContextTokens')
    effective_engine = settings.get('engine')
    engine = {'llamaCpp': 'llama.cpp', 'bitnet': 'bitnet-i2s'}[model.get('engine', 'llamaCpp')]
    protocol.require((effective_ctx is None or effective_ctx == model['ctx'])
                     and (effective_engine is None or effective_engine == engine),
                     'Measured native model settings differ from the selected candidate.')
    protocol.require('finishReason' in receipt, 'Candidate comparison requires a native finish reason.')


def trial_outcome(finish, response_available):
    if finish == 'stop' and response_available:
        return 'response'
    return 'timeout' if finish == 'timeout' else 'error'


def slot_matches_candidate(slot, model):
    return (slot.get('slotSha256') == sha(b'reasoner') and slot.get('modelSha256') == model['sha256']
            and slot.get('engine') == model.get('engine', 'llamaCpp')
            and slot.get('contextTokens') == model['ctx'] and slot.get('temperature') == model['temperature']
            and slot.get('topP') == model['topP'])


def unconfigured_worker_error(doc):
    return (doc.get('workerState') == 'worker-error' and doc.get('models') == [] and doc.get('modelCalls') == []
            and doc.get('omittedReceipts') == 0 and doc.get('omittedContentCalls') == 0 and doc.get('contentCalls', 0) == 0)


def verified_observations(pack, pack_sha, checkpoints, candidate, repeat, kind, handoff=None, *, allow_unconfigured_failure=False):
    """Validate a worker even when it ended before producing its first measurement."""
    protocol.identifier(candidate)
    protocol.require(protocol.uint(repeat,32) and repeat > 0 and kind in ('device','fixture'), 'Invalid candidate or repeat.')
    cases = {c['id']: c for c in pack['cases']}
    candidate_requests = {}
    if handoff is not None:
        from candidate import case_requests
        candidate_requests = dict(case_requests(pack, handoff))
    rows, workers, observed_seq, case_counts = [], set(), set(), Counter()
    coverage = Counter()
    thermal = Counter()
    run_identity = None
    # Bound replay size before reading any private content. Checkpoints are supplied in worker order.
    protocol.require(0 < len(checkpoints) <= 32 and sum(p.lstat().st_size for p in checkpoints) <= LIMIT,
                     'Choose bounded checkpoints from the same run.')
    previous_seq = 0
    for path in checkpoints:
        doc, source_sha = load_checkpoint(path)
        protocol.require(doc['format']=='trollm.android-diagnostic.v1' and doc['casePackSha256']==pack_sha
                         and set(doc['evaluationCaseIds'])==cases.keys()
                         and len(doc['evaluationCaseIds'])==len(cases), 'Phone and reviewed cases differ.')
        run, worker = doc['runId'], doc['workerId']
        for identity in (run,worker):
            protocol.require(str(UUID(identity))==identity,'Invalid diagnostic identity.')
        protocol.require(worker not in workers, 'Choose only one checkpoint per worker.')
        workers.add(worker)
        dev = doc['device']
        installation = doc.get('installationSha256')
        protocol.require('installationSha256' not in doc or protocol.is_digest(installation),
                         'Invalid executing installation pin.')
        if installation is None:
            coverage['legacyEntryPlanOnlyCheckpoints'] += 1
        else:
            coverage['installationPinnedCheckpoints'] += 1
        application_id = dev.get('applicationId')
        protocol.require(application_id in protocol.DIAGNOSTIC_APPLICATIONS, 'Invalid diagnostic application identity.')
        identity = (run, doc['flowSha256'], installation, application_id, dev['apkSha256'], dev['revision'])
        protocol.require(run_identity is None or identity==run_identity,'Checkpoints identify different runs or builds.')
        run_identity = identity
        protocol.require(protocol.is_digest(doc['flowSha256']) and protocol.is_digest(dev['apkSha256']),
                         'Invalid phone build or flow pin.')
        short_device = f"{dev['manufacturer']} {dev['model']}".strip()[:128]
        source = {'kind':kind,'name':'Android diagnostic worker','sha256':source_sha,'revision':dev['revision']}
        content = captures(doc)
        if handoff is not None:
            protocol.require(installation is not None, 'This legacy checkpoint has only an entry-plan pin.')
            protocol.require(handoff['installationSha256'] == installation
                             and handoff['entryFlowSha256'] == doc['flowSha256']
                             and handoff['casePackSha256'] == pack_sha,
                             'Phone installation differs from the selected candidate.')
        journal = journal_links(doc)
        slots = {m['slotSha256']:m for m in doc['models']}
        protocol.require(len(slots)==len(doc['models']),'Duplicate recorded model slot.')
        if handoff is not None and not (allow_unconfigured_failure and unconfigured_worker_error(doc)):
            protocol.require(slot_matches_candidate(slots.get(sha(b'reasoner'), {}), handoff['phoneModel']),
                             'Actual model slot differs from selected candidate.')
        base = dict(device=short_device, model=None, runtime=None, precision=None, contextTokens=None,
                    requestedCompute=None, toolVersions={'Android API':str(dev['androidSdk'])})
        for r in doc['modelCalls']:
            if 'caseId' not in r:
                coverage['unlabelledModelCalls'] += 1
                continue
            key, seq = r['caseId'], r['seq']
            protocol.require(key in cases and protocol.uint(seq) and seq>previous_seq and seq not in observed_seq
                             and protocol.is_digest(r['eventSha256']), 'Invalid or overlapping phone case event.')
            previous_seq = seq
            observed_seq.add(seq)
            case = cases[key]
            protocol.require(matches(case['query'], r['requestPromptUtf8Bytes'],r['requestPromptSha256'])
                             and r['grammarSha256'] is None, 'Case input differs from the tool-free reviewed request.')
            io = r['modelIo']
            if 'finishReason' in r:
                finish = r['finishReason']
                protocol.require(finish in (None, 'stop', 'length', 'timeout', 'grammar-reject')
                                 and trial_outcome(finish, protocol.is_digest(io['response']['sha256'])) == r['trialOutcome'],
                                 'Native finish reason and checkpoint outcome disagree.')
            if seq in journal:
                receipt_sha, event = journal[seq]
                native_io = event.get('modelIo') or {}
                native_outcome = trial_outcome(event.get('finishReason'), isinstance(native_io.get('response'), dict))
                response = io['response']
                actual_response = native_io.get('response')
                protocol.require(receipt_sha == r['eventSha256'] and native_outcome == r['trialOutcome']
                                 and event.get('requestPromptSha256') == r['requestPromptSha256']
                                 and event.get('requestPromptUtf8Bytes') == r['requestPromptUtf8Bytes']
                                 and event.get('grammarSha256') == r['grammarSha256']
                                 and event.get('failed') == r.get('failed')
                                 and ('finishReason' not in r or event.get('finishReason') == r['finishReason'])
                                 and all(native_io.get(name) == io.get(name)
                                         for name in ('maxTokens', 'maxDuration', 'stopSha256'))
                                 and (actual_response == response or
                                      (actual_response is None and response == {'sha256': None, 'utf8Bytes': None})),
                                 'Journal event projection and checkpoint disagree.')
                if handoff is not None:
                    task, _ = candidate_requests[key]
                    protocol.require(event.get('taskRef') == task and event.get('node') == task
                                     and event.get('slot') == 'reasoner',
                                     'Journal event projection belongs to a different case task or model slot.')
                coverage['journalProjectionLinksChecked'] += 1
            else:
                coverage['checkpointWithoutJournalProjection'] += 1
            slot = slots.get(r['slotSha256'], {})
            if handoff is not None:
                task, request = candidate_requests[key]
                protocol.require(slot_matches_candidate(slot, handoff['phoneModel']),
                                 'Actual model slot differs from selected candidate.')
                checked_handoff_request(r, task, request, handoff['phoneModel'])
                coverage['candidateRequestBoundsChecked'] += 1
            settings = {k:slot.get(k) for k in ('engine','contextTokens','temperature','topP')}
            settings['apkSha256']=dev['apkSha256']
            trial = dict(id='android-'+sha(protocol.canonical([run,worker,seq,candidate,repeat])),
                         caseId=key, casePackSha256=pack_sha, candidate=candidate,
                         repeat=repeat+case_counts[key], flowSha256=doc['flowSha256'], runtimeRevision=dev['revision'])
            case_counts[key] += 1
            if installation is not None:
                trial['installationSha256'] = installation
            if slot:
                protocol.require(protocol.is_digest(slot['modelSha256']), 'Invalid diagnostic model pin.')
                trial.update(modelSha256=slot['modelSha256'],settingsSha256=sha(protocol.canonical(settings)))
            entry = dict(format=protocol.FORMAT, source=source, trial=trial, event={'stream':'main','seq':seq})
            measured = {**base, 'model':slot.get('modelSha256'),'runtime':slot.get('engine'),
                        'contextTokens':slot.get('contextTokens')}
            rows.append({**entry, 'axis':'deviceFitness', 'id':trial['id']+'-fitness','data':facts(r,measured)})
            if not slot:
                coverage['unknownModelSlot']+=1
                continue  # An observed attempt is still visible; it cannot score a specific model.
            outcome = r['trialOutcome']
            protocol.require(outcome in ('response','error','timeout'), 'Unknown phone trial outcome.')
            data = {'outcome':outcome}
            if outcome == 'response':
                response = r['modelIo']['response']
                protocol.require(r.get('failed') is False and protocol.is_digest(response['sha256'])
                                 and protocol.uint(response['utf8Bytes']), 'Incomplete stopped-response receipt.')
                coverage['normalStopsWithFingerprint'] += 1
                coverage['exactFingerprintMatches'] += matches(case['reference'],response['utf8Bytes'],response['sha256'])
                captured = content.get(seq)
                if captured is None:
                    coverage['responsesWithoutShareableText'] += 1
                    continue
                request = captured['request']; check_bounds(request)
                io = r['modelIo']
                response_text=captured.get('responseText')
                if not (request['prompt']==case['query'] and request['grammarGbnf'] is None
                        and request['maxTokens']==io['maxTokens'] and request['maxDuration']==io['maxDuration']
                        and [sha(t.encode('utf-8')) for t in request['stop']]==io['stopSha256']
                        and isinstance(response_text,str) and matches(response_text,response['utf8Bytes'],response['sha256'])):
                    coverage['responsesWithoutShareableText'] += 1
                    continue  # redaction or incomplete content; the original fingerprint remains counted.
                data['response'] = response_text
            rows.append({**entry, 'axis':'semanticQuality','id':trial['id']+'-semantic','data':data})
        samples = doc['deviceSamples']
        pss = []
        for sample in samples:
            if sample.get('processPssKiB') is not None:
                protocol.require(protocol.uint(sample['processPssKiB'],32),'Invalid PSS sample.')
                pss.append(sample['processPssKiB'] * 1024)
            if sample.get('thermalStatus') is not None:
                status=sample['thermalStatus']
                protocol.require(type(status) is int and 0 <= status <= 6, 'Invalid Android thermal-status ordinal.')
                thermal[status]+=1
        if pss:
            rows.append(dict(format=protocol.FORMAT,id='android-worker-'+sha(worker.encode())+'-pss',
                             axis='deviceFitness',source=source,data={**base,'method':'maximum sampled app-process PSS',
                             'metrics':{'peakPssBytes':max(pss)}}))
        for name in ('omittedReceipts','omittedContentCalls','omittedDeviceSamples'):
            protocol.require(protocol.uint(doc[name]),'Invalid omission count.')
            coverage[name]+=doc[name]
    if rows:
        case_results.checked({'format':case_results.FORMAT, 'casePackSha256':pack_sha,
                              'pack':pack, 'observations':rows})
    return rows, {'candidateHandoffChecked':handoff is not None, 'coverage':dict(coverage),'thermalStatusSamples':dict(thermal),
                  'unobservedCases':len(cases)-len(case_counts), 'observedTrials':sum(case_counts.values()),
                  'scores':protocol.report(pack,rows)['semanticQuality']}


def project(pack, pack_sha, checkpoints, candidate, repeat, kind, handoff=None):
    rows, summary = verified_observations(pack, pack_sha, checkpoints, candidate, repeat, kind, handoff)
    protocol.require(bool(rows), 'No candidate observations in the selected checkpoints.')
    return {'format':case_results.FORMAT, 'casePackSha256':pack_sha, 'pack':pack, 'observations':rows}, summary


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    args_pack=parser.add_mutually_exclusive_group(required=True)
    args_pack.add_argument('--pack',type=Path,help='reviewed case pack, without an independent model selection')
    args_pack.add_argument('--handoff',type=Path,help='verify the installed manifest, model and request bounds against a candidate directory')
    parser.add_argument('--diagnostic',required=True,type=Path,nargs='+')
    parser.add_argument('--candidate',required=True)
    parser.add_argument('--repeat',type=int,default=1)
    parser.add_argument('--source-kind',choices=('device','fixture'),default='device')
    parser.add_argument('--output',type=Path,help='new reviewed case-results file, includes queries, labels and verified shared replies')
    args=parser.parse_args()
    try:
        handoff = None
        if args.handoff:
            import candidate as handoffs
            pack, pin, handoff, _ = handoffs.verified_handoff(args.handoff)
        else:
            pack, pin = protocol.load_pack(args.pack)
        envelope,summary=project(pack,pin,args.diagnostic,args.candidate,args.repeat,args.source_kind,handoff)
        if args.output:
            raw=protocol.canonical(envelope)+b'\n'
            protocol.require(len(raw)<=LIMIT,'Case results exceed receiver limit.')
            protocol.write_new_private(args.output,raw)
            summary['sha256']=sha(raw)
        print(json.dumps(summary,sort_keys=True))
    except protocol.EvidenceError as exc:
        parser.exit(1,f'Phone comparison refused: {exc}\n')
    except (ValueError,KeyError,TypeError,OSError,OverflowError,RecursionError):
        parser.exit(1,'Phone comparison refused: invalid or unreadable evidence.\n')


if __name__=='__main__':
    main()
