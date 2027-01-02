"""Bounded, local-only readers. Keep scoring data out of execution requests."""

from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from hashlib import sha256
import re

from jsonschema import Draft202012Validator

from protocol import (ROOT, PACK, canonical, case_text, document, fields, identifier,
                      is_digest, load_pack, local_file, require)

MAX_FILE = 8 << 20
MAX_REPORT = 4 << 20
MAX_LINE = 256 << 10
CODER = 'trollm.coder-replay-cases.v1'
MISSING = object()


def digest(raw):
    return sha256(raw).hexdigest()


def read(path, limit=MAX_FILE):
    with local_file(path, limit) as stream:
        raw = stream.read(limit + 1)
    require(0 < len(raw) <= limit, 'Expected a nonempty, bounded regular file.')
    return raw


def parse(raw):
    row = document(raw)

    def visit(value, depth):
        require(depth <= 24, 'JSON nesting exceeds 24 levels.')
        if isinstance(value, dict):
            for child in value.values():
                visit(child, depth + 1)
        if isinstance(value, list):
            for child in value:
                visit(child, depth + 1)

    visit(row, 0)
    canonical(row)  # UTF-8 and finite numeric values only.
    return row


def lines(raw):
    records = raw.removesuffix(b'\n').split(b'\n')
    require(1 <= len(records) <= 4096, 'Expected 1 to 4096 JSON Lines records.')
    for line in records:
        require(0 < len(line) <= MAX_LINE, 'Empty or oversized JSON Lines record.')
        yield parse(line)


@lru_cache(maxsize=4)
def schema(name):
    filename = 'local-calculate.v1.input' if name == 'local-calculate' else name + '.v1'
    data = document((ROOT / 'schemas' / (filename + '.schema.json')).read_bytes())
    Draft202012Validator.check_schema(data)
    return Draft202012Validator(data)


def validate(name, value):
    require(schema(name).is_valid(value), f'Check the {name} v1 fields, types and limits.')


@dataclass(frozen=True)
class Case:
    id: str
    text: str
    target: str | dict
    metadata: dict
    response: str | None = None

    @property
    def projection(self):
        # This is the sole dataset value the executor receives.
        return self.text


def mapping(value):
    if value is None:
        return None
    names = parse(value.encode())
    require(0 < len(names) <= 16, 'Supply a nonempty field mapping.')
    for name, destination in names.items():
        identifier(name)
        identifier(destination)
    require(len(set(names.values())) == len(names) and 'case_id' not in names
            and 'case_id' not in names.values(), 'Field mappings must be unique and exclude case_id.')
    return names


def normalize(row, columns, inputs):
    if columns:
        require({'id', 'input', 'target'} <= columns.keys() <= {'id', 'input', 'target', 'metadata'}
                and set(columns.values()) == row.keys(), 'Map all source columns to Inspect field names.')
        row = {key: row[name] for key, name in columns.items()}
    validate('flow-case', row)
    if 'input' in row:
        require(not inputs, 'Named input mappings require MLflow records.')
        key, text, target = row['id'], row['input'], row['target']
        metadata = row.get('metadata', {}).copy()
        response = None
    else:
        values = row['inputs'].copy()
        target = row['expectations']['expected_response']
        metadata = row.get('tags', {}).copy()
        key = values.pop('case_id', None)
        if key is None:
            require(row.keys() == {'inputs', 'expectations'} and values.keys() == {'text'}
                    and not inputs, 'Include inputs.case_id in reusable MLflow records.')
            key = 'camp-' + digest(canonical(row))
        if inputs:
            require(inputs.keys() == values.keys(), 'Map every named input exactly once.')
            text = canonical({dest: values[src] for src, dest in inputs.items()}).decode()
        else:
            require(values.keys() == {'text'}, 'Use --fields for named flow inputs.')
            text = values['text']
        response = row.get('outputs', {}).get('response')
        if response is not None:
            case_text(response, empty=True)
    require(metadata.pop('id', key) == key, 'The metadata ID differs from the case ID.')
    case_text(text)
    case_text(target)
    return Case(key, text, target, metadata, response)


def pairs(cases):
    result = {}
    for case in cases:
        if 'pair' in case.metadata:
            paired = result.setdefault(case.metadata['pair'], {})
            variant = case.metadata['variant']
            require(variant not in paired, 'Repeated pair member.')
            paired[variant] = case
    for pair in result.values():
        require(pair.keys() == {'baseline', 'changed'}, 'Each pair needs baseline and changed.')
        require(len({c.metadata.get('split', 'example') for c in pair.values()}) == 1,
                'Keep held-out pairs apart from authoring examples.')
    return result


def dataset(path, columns=None, inputs=None):
    raw = read(path)
    if b'\n' not in raw.strip() or raw.lstrip().split(b'\n', 1)[0].rstrip() == b'{' or path.suffix == '.json':
        obj = parse(raw)
        if obj.get('format') in (PACK, CODER):
            require(not columns and not inputs, 'Column mappings do not apply to labelled packs.')
            if obj['format'] == PACK:
                pack, pin = load_pack(path)
                require(canonical(pack) == canonical(obj), 'The labelled pack changed while reading.')
                return [Case(c['id'], c['query'], c['reference'],
                             {'scenario': c['scenario'], 'rubric': c['rubric']}) for c in pack['cases']], pin
            from replay.coder import load_cases
            pack, pin = load_cases(path)
            require(digest(raw) == pin, 'The coder pack changed while reading.')
            for c in pack['cases']:
                if c['label']['kind'] == 'tool':
                    validate('local-calculate', c['label']['args'])
            return [Case(c['id'], c['query'], c['label'], {}) for c in pack['cases']], pin
    rows = list(lines(raw))
    require(len({'inputs' in row for row in rows}) == 1, 'Use one dataset shape per file.')
    if len(rows) != 1 and 'inputs' in rows[0]:
        require(all(isinstance(row['inputs'], dict) and 'case_id' in row['inputs'] for row in rows),
                'Only a single Camp check may omit inputs.case_id.')
    cases = [normalize(row, columns, inputs) for row in rows]
    require(len({c.id for c in cases}) == len(cases), 'Duplicate case ID.')
    pairs(cases)
    return cases, digest(raw)


def export(cases, kind):
    require(all(type(c.target) is str for c in cases), 'A coder label is not a text reference.')
    if kind == 'camp':
        require(len(cases) == 1 and not cases[0].metadata and cases[0].response is None,
                'Choose one text check without metadata or observations for Camp.')
        return [{'inputs': {'text': cases[0].text}, 'expectations': {'expected_response': cases[0].target}}]
    rows = []
    for c in cases:
        if kind == 'inspect':
            require(c.response is None, 'Inspect export would discard observed answers.')
            rows.append(dict(id=c.id, input=c.text, target=c.target, metadata=c.metadata))
        else:
            row = {'inputs': {'case_id': c.id, 'text': c.text},
                   'expectations': {'expected_response': c.target}, 'tags': c.metadata}
            if c.response is not None:
                row['outputs'] = {'response': c.response}
            rows.append(row)
    require([normalize(row, None, None) for row in rows] == cases, 'Dataset export would lose case information.')
    return rows


def get(data, pointer):
    for token in pointer.split('/')[1:]:
        key = token.replace('~1', '/').replace('~0', '~')
        if isinstance(data, dict):
            data = data.get(key, MISSING)
        elif isinstance(data, list) and re.fullmatch(r'0|[1-9][0-9]*', key) and int(key) < len(data):
            data = data[int(key)]
        else:
            return MISSING
    return data


def same(left, right):
    return left is not MISSING and right is not MISSING and canonical(left) == canonical(right)


def fixtures(path, cases):
    raw = read(path)
    doc = parse(raw)
    validate('flow-fixtures', doc)
    datetime.strptime(doc['source']['observedAt'], '%Y-%m-%dT%H:%M:%SZ')
    if 'sha256' in doc['source']:
        require(is_digest(doc['source']['sha256']), 'Invalid source observation digest.')
    fixtures = doc['cases']
    require(fixtures.keys() == {c.id for c in cases}, 'Fixture IDs must match every case exactly.')
    for c in cases:
        require(c.response is None and type(c.target) is str, 'Simulation needs text targets without recorded outputs.')
        fx = fixtures[c.id]
        require(len(canonical(fx)) <= 512 << 10 and sum(map(len, fx['scripted'].values())) <= 64,
                'Each fixture permits 512 KiB and 64 scripted responses.')
        require(all(rule['tool'] in doc['tools'] for rule in fx['rules']), 'Declare each simulated tool schema.')
        require('change' not in fx or c.metadata.get('variant') == 'changed',
                'Only the changed case declares the variation.')
        for rule in fx['rules']:
            require('read' not in rule or rule['read'] in fx['state'], 'Unknown simulation state key.')
        for check in fx['expect'].get('checks', []):
            require(check['path'].split('/')[1] in ('models', 'calls', 'outputs', 'state', 'outcome', 'routes'),
                    'Unknown observation root.')
    for pair in pairs(cases).values():
        baseline, changed = pair['baseline'], pair['changed']
        first, second = fixtures[baseline.id], fixtures[changed.id]
        require(same(first['state'], second['state']), 'Start paired simulations from identical snapshots.')
        change = second.get('change')
        if change is None:
            require(same(first['rules'], second['rules']), 'Identify the changed observation explicitly.')
            continue
        path = change['path']
        require(baseline.text == changed.text and re.fullmatch(r'/rules/(0|[1-9][0-9]*)/result(?:/.*)?', path)
                and not set(change['visible']) & set(change['hidden']) and (change['visible'] or change['hidden']),
                'Change one observation and specify distinct visible or hidden steps.')
        old = get(first, path)
        new = get(second, path)
        require(old is not MISSING and new is not MISSING and not same(old, new), 'Expected a real field change.')
        restored = deepcopy(second)
        root, token = path.rsplit('/', 1)
        parent = get(restored, root)
        parent[int(token) if isinstance(parent, list) else token.replace('~1', '/').replace('~0', '~')] = old
        require(same(restored['rules'], first['rules']), 'Only the declared observation may vary.')
    return doc, digest(raw)


def recorded(path, cases):
    if path is None:
        return {c.id: {'response': c.response} for c in cases if c.response is not None}, None
    require(all(c.response is None for c in cases), 'Choose inline outputs or a separate observation file.')
    raw = read(path)
    lookup = {c.id: c.text for c in cases}
    result = {}
    for row in lines(raw):
        if 'id' not in row and len(cases) == 1 and cases[0].id.startswith('camp-'):
            row['id'] = cases[0].id
        fields(row, ('id', 'input'), ('status', 'response'))
        identifier(row['id'])
        require(row['id'] not in result and lookup.get(row['id']) == row['input'],
                'Duplicate observation, unknown ID or mismatched input.')
        if 'response' in row:
            case_text(row['response'], empty=True)
            require('status' not in row, 'An observation cannot be both a reply and a failure.')
        else:
            require(row.get('status') in ('missing', 'timeout', 'unsupported', 'invalid', 'error'),
                    'Expected an answer or documented failure status.')
        result[row['id']] = row
    return result, digest(raw)


def coder_proof(path, cases, pack_digest, candidate):
    """Use the offline classifier's recorded decisions. Do not trust its exact flags."""
    require(path and candidate, 'Select a coder proof and --candidate for a coder label pack.')
    identifier(candidate)
    raw = read(path)
    proof = parse(raw)
    require(proof.get('format') == 'trollm.coder-host-replay.v1' and proof.get('toolDispatches') == 0
            and proof.get('casePackSha256') == pack_digest and candidate in proof['candidates']
            and is_digest(proof['classifierSha256']), 'Wrong coder proof, classifier or case pack.')
    labels = {c.id: c.target for c in cases}
    selected = proof['candidates'][candidate]
    pins = {k: selected[k] for k in ('modelSha256', 'settingsSha256')}
    require(all(is_digest(v) for v in pins.values()), 'Expected a pinned model and settings.')
    result = {}
    for trial in proof['trials']:
        if trial['candidate'] != candidate:
            continue
        key = trial['caseId']
        require(key in labels and key not in result and same(trial['expected'], labels[key])
                and is_digest(trial['requestSha256']) and all(trial[k] == v for k, v in pins.items()),
                'Mismatched or duplicate coder decision.')
        decision = trial['outcome']
        kind = decision['kind']
        if kind in ('tool', 'prose', 'route'):
            result[key] = {'response': decision}
        else:
            require(kind in ('timeout', 'unsupported', 'error', 'invalid-reply'), 'Unsupported coder outcome.')
            result[key] = {'status': 'invalid' if kind == 'invalid-reply' else kind}
    require(result.keys() == labels.keys(), 'The selected candidate does not cover the labelled pack.')
    return result, digest(raw), dict(candidate=candidate, classifierSha256=proof['classifierSha256'], **pins)
