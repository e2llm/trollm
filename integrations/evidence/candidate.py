#!/usr/bin/env python3
"""Build and verify a private candidate handoff for the hosted executor and diagnostic APK."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import tarfile
import tempfile
from urllib.parse import urlsplit

import protocol
from replay.compare import rename_no_replace, source_requests
from replay import worker_sources

HERE = Path(__file__).resolve().parent
GENERATOR = runpy.run_path(str(HERE / 'examples/disambiguation/make_bundle.py'))
BUILD = GENERATOR['build']
MAX_GGUF = 32 * 1024**3
FORMAT = 'trollm.candidate.v1'
BITNET = '4221b252fdd5fd25e15847adfeb5ee88886506ba50b8a34548374492884c2162'


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def read(path, limit):
    with protocol.local_file(path, limit) as stream:
        raw = stream.read(limit + 1)
    protocol.require(len(raw) <= limit, 'Input exceeds the handoff size limit.')
    return raw


def model_descriptor(path, weights):
    model = protocol.document(read(path, 16384))
    protocol.fields(model, ('label','url','sizeBytes','sha256','ctx','temperature','topP'), ('engine',))
    protocol.label(model['label'])
    url = urlsplit(model['url'])
    local_only = model['url'] == 'urn:sha256:' + str(model['sha256'])
    reachable = (url.scheme=='https' and url.hostname and url.username is None and url.password is None
                 and url.port!=0 and not url.fragment and not url.query
                 and not any(c.isspace() for c in model['url']))
    protocol.require(local_only or reachable, 'Use a credential-free HTTPS reference or the exact local GGUF digest URN.')
    size, pin, ctx = model['sizeBytes'], model['sha256'], model['ctx']
    protocol.require(protocol.uint(size) and 4<=size<=MAX_GGUF and protocol.is_digest(pin)
                     and protocol.uint(ctx,32) and 0<ctx<=32768, 'Invalid candidate size, digest or context.')
    engine = model.get('engine','llamaCpp')
    protocol.require(engine in ('llamaCpp','bitnet') and (engine=='bitnet')==(pin==BITNET)
                     and (engine!='bitnet' or (size==1187801280 and ctx<=4096)), 'Unsupported model engine or identity.')
    for key, low, high in [('temperature',0,2),('topP',0,1)]:
        n=model[key]
        protocol.require(type(n) in (int,float) and low<=n<=high and (key!='topP' or n>0),'Invalid sampling option.')
    if weights:
        with protocol.local_file(weights, MAX_GGUF) as f:
            protocol.require(os.fstat(f.fileno()).st_size==size and f.read(4)==b'GGUF','GGUF size or header differs.')
            f.seek(0)
            protocol.require(hashlib.file_digest(f,'sha256').hexdigest()==pin,'GGUF differs from selected model digest.')
    return model


def build_record(pack, pack_sha, model, bounds, origin, *, continue_on_case_error=False):
    # Use a safe name derived from the weight identity, independent of any operator text.
    raw = BUILD(pack,android_candidate='model-'+model['sha256'][:16],pack_sha=pack_sha,phone_model=model,bounds=bounds,
                continue_on_case_error=continue_on_case_error)
    with tarfile.open(fileobj=io.BytesIO(raw),mode='r:') as arc:
        manifest_raw=arc.extractfile('manifest.json').read()
        manifest=protocol.document(manifest_raw)
        pins={m['path']:m['sha256'] for m in manifest['files']}
    record = dict(format=FORMAT,casePackSha256=pack_sha,bundleSha256=sha(raw),
                  installationSha256=sha(manifest_raw),entryFlowSha256=pins[manifest['entryFlow']],
                  taskRegistrySha256=pins[manifest['taskRegistry']],phoneModel=model,
                  settingsSha256=sha(protocol.canonical({k:model.get(k,'llamaCpp') for k in ('engine','ctx','topP','temperature')})),
                  requestSource=origin,caseBounds=bounds or {})
    if continue_on_case_error:
        record['caseErrorPolicy'] = 'advance'
    return record,raw


def phone_request_bounds(request):
    duration = request['maxDuration']
    protocol.require(request['grammarGbnf'] is None and request['stop'] == [] and isinstance(duration, dict)
                     and duration['nanos'] == 0 and 0 < duration['secs'] <= 3600 and 0 < request['maxTokens'] <= 8192,
                     'This native request cannot be represented exactly by a phone evaluation task.')
    return [request['maxTokens'], duration['secs']]


def native_inputs(pack, args):
    single = [args.journal, args.capture, args.requests]
    bundle = [args.original_bundle, args.original_bundle_sha256]
    workers = getattr(args, 'worker_sources', None)
    queries = {case['id']: case['query'] for case in pack['cases']}
    if workers is not None:
        protocol.require(not any(single) and all(bundle),
                         'Worker selections require the original bundle and digest and contain their own case map.')
        selected, origin = worker_sources.selected_worker_requests(queries, sha(protocol.canonical(pack)), workers, *bundle)
        return {case: phone_request_bounds(req) for case, (_, req) in selected.items()}, origin
    if not any(single + bundle):
        return {}, {'kind': 'authored-case-prompts'}
    protocol.require(all(single + bundle), 'Supply all five native source inputs together.')
    selected, provenance = source_requests(queries, args.requests, args.journal, args.capture, *bundle)
    bounds, links = {}, []
    for case, (seq, req) in selected.items():
        bounds[case] = phone_request_bounds(req)
        links.append({'caseId': case, 'eventSeq': seq, 'requestSha256': sha(protocol.canonical(req))})
    source = {'kind': 'native-receipt-reference', 'journalSha256': provenance['journalSha256'],
              'captureSha256': provenance['captureSha256'], 'sourceBundleSha256': provenance['flowSha256'],
              'selectionSha256': provenance['selectionSha256'], 'cases': sorted(links, key=lambda x: x['caseId'])}
    return bounds, source


def create(args):
    pack,pin=protocol.load_pack(args.pack)
    model=model_descriptor(args.model,args.weights)
    bounds,source=native_inputs(pack,args)
    record,archive=build_record(pack,pin,model,bounds,source,continue_on_case_error=getattr(args,'continue_on_case_error',False))
    if args.conversion_report:
        original=read(args.conversion_report,1024*1024)
        conversion=protocol.document(original)
        protocol.require(conversion.get('format')=='trollm.gguf-conversion.v1'
                         and conversion.get('ggufSha256')==model['sha256']
                         and protocol.is_digest(conversion.get('trainingReportSha256')), 'Converted weights differ from their training receipt.')
        record['trainingReportSha256']=conversion['trainingReportSha256']
        record['conversionReportSha256']=sha(original)
    out=args.output
    with tempfile.TemporaryDirectory(dir=out.parent,prefix='.candidate-') as scratch:
        bundle=Path(scratch)/'handoff';bundle.mkdir(mode=0o700)
        (bundle/'cases.json').write_bytes(protocol.canonical(pack)+b'\n')
        (bundle/'flow.tar').write_bytes(archive)
        (bundle/'candidate.json').write_bytes(protocol.canonical(record)+b'\n')
        if args.conversion_report:
            (bundle/'conversion.json').write_bytes(original)
        rename_no_replace(bundle,out)
    return {k:record[k] for k in ('casePackSha256','bundleSha256','installationSha256')}


def case_requests(pack, handoff):
    """Expected application request and task ID for each case in a verified handoff."""
    bounds = handoff['caseBounds']
    for index, case in enumerate(pack['cases']):
        tokens, seconds = bounds.get(case['id'], GENERATOR['DEFAULT_REQUEST_BOUNDS'])
        yield case['id'], (GENERATOR['android_case_task'](index), {
            'prompt': case['query'], 'grammarGbnf': None, 'maxTokens': tokens,
            'maxDuration': {'secs': seconds, 'nanos': 0}, 'stop': [],
        })


def verified_handoff(directory, source_args=None):
    record=protocol.document(read(directory/'candidate.json',65536))
    protocol.fields(record,('format','casePackSha256','bundleSha256','installationSha256','entryFlowSha256',
                            'taskRegistrySha256','phoneModel','settingsSha256','requestSource','caseBounds'),
                    ('trainingReportSha256','conversionReportSha256','caseErrorPolicy'))
    pack,pin=protocol.load_pack(directory/'cases.json')
    protocol.require(record['format']==FORMAT and pin==record['casePackSha256'],'Case pack differs from handoff.')
    source=record['requestSource'];bounds=record['caseBounds']
    if source['kind'] in ('native-receipt-reference', worker_sources.SOURCE_KIND):
        case_ids = {c['id'] for c in pack['cases']}
        protocol.require(isinstance(bounds, dict) and bounds.keys() == case_ids
                         and all(isinstance(v, list) and len(v) == 2 and all(type(n) is int for n in v)
                                 and 0 < v[0] <= 8192 and 0 < v[1] <= 3600 for v in bounds.values()),
                         'Invalid native input lineage.')
        if source['kind'] == worker_sources.SOURCE_KIND:
            worker_sources.check_source(source, case_ids)
            links = source['cases']
        else:
            protocol.fields(source, ('kind','journalSha256','captureSha256','sourceBundleSha256','selectionSha256','cases'))
            protocol.require(all(protocol.is_digest(source[k]) for k in ('journalSha256','captureSha256','sourceBundleSha256','selectionSha256'))
                             and isinstance(source['cases'], list) and len(source['cases']) == len(case_ids),
                             'Incomplete source event references.')
            links, used = {}, set()
            for case_id, link in zip(sorted(case_ids), source['cases']):
                protocol.fields(link, ('caseId', 'eventSeq', 'requestSha256'))
                seq = link['eventSeq']
                protocol.require(link['caseId'] == case_id and protocol.uint(seq) and seq > 0 and seq not in used,
                                 'Invalid source event reference.')
                used.add(seq)
                links[case_id] = link
        for case_id, (_, request) in case_requests(pack, record):
            protocol.require(links[case_id]['requestSha256'] == sha(protocol.canonical(request)),
                             'Source request fingerprint differs.')
    else:
        protocol.require(source == {'kind':'authored-case-prompts'} and bounds == {}, 'Invalid authored input lineage.')
    with tempfile.TemporaryDirectory() as scratch:
        path=Path(scratch)/'model.json';path.write_bytes(protocol.canonical(record['phoneModel']))
        model=model_descriptor(path,None)
    protocol.require('caseErrorPolicy' not in record or record['caseErrorPolicy'] == 'advance', 'Invalid case error policy.')
    rebuilt,data=build_record(pack,pin,model,bounds,source,continue_on_case_error='caseErrorPolicy' in record)
    protocol.require(all(record[k]==v for k,v in rebuilt.items()) and read(directory/'flow.tar',16*1024*1024)==data,
                     'Candidate archive, settings or source pins differ.')
    if 'trainingReportSha256' in record or 'conversionReportSha256' in record:
        raw=read(directory/'conversion.json',1024*1024);conv=protocol.document(raw)
        protocol.require(conv.get('format')=='trollm.gguf-conversion.v1' and sha(raw)==record.get('conversionReportSha256')
                         and conv.get('ggufSha256')==model['sha256'] and protocol.is_digest(record.get('trainingReportSha256'))
                         and conv.get('trainingReportSha256')==record['trainingReportSha256'],'Conversion provenance differs.')
    summary={k:record[k] for k in ('casePackSha256','bundleSha256','installationSha256')}
    if source_args is not None and any([source_args.journal,source_args.capture,source_args.requests,
                                       source_args.original_bundle,source_args.original_bundle_sha256,
                                       getattr(source_args, 'worker_sources', None)]):
        actual_bounds,actual_source=native_inputs(pack,source_args)
        protocol.require(actual_bounds==bounds and actual_source==source,'Original native evidence differs from handoff.')
        summary['originalReceiptsRechecked']=True
    elif source['kind'] in ('native-receipt-reference', worker_sources.SOURCE_KIND):
        summary['originalReceiptsRechecked']=False
    return pack, pin, record, summary


def verify(directory, source_args=None):
    return verified_handoff(directory, source_args)[3]


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    commands=ap.add_subparsers(dest='command',required=True)
    build=commands.add_parser('create')
    for key in ('pack','model','weights','output'):
        build.add_argument('--'+key,required=True,type=Path)
    for key in ('journal','capture','requests','original-bundle','conversion-report','worker-sources'):
        build.add_argument('--'+key,type=Path)
    build.add_argument('--original-bundle-sha256')
    build.add_argument('--continue-on-case-error', action='store_true',
                       help='Attempt the next independent evaluation case after a task error, without a retry.')
    check=commands.add_parser('verify')
    check.add_argument('directory',type=Path)
    for key in ('journal','capture','requests','original-bundle','worker-sources'):
        check.add_argument('--'+key,type=Path)
    check.add_argument('--original-bundle-sha256')
    args=ap.parse_args()
    try:
        print(json.dumps(create(args) if args.command=='create' else verify(args.directory,args),sort_keys=True))
    except protocol.EvidenceError as e:
        ap.exit(1,f'Candidate refused: {e}\n')
    except (OSError,KeyError,ValueError,TypeError,OverflowError,RecursionError):
        ap.exit(1,'Candidate refused: invalid input or unavailable output directory.\n')


if __name__=='__main__':
    main()
