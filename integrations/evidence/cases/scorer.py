"""Deterministic scoring for exact answers and observed simulation effects."""

from collections import Counter, defaultdict
from itertools import zip_longest
from xml.etree import ElementTree

from protocol import canonical, require
from cases.datasets import MISSING, digest, get, same, validate

REPORT = 'trollm.flow-case-report.v1'


def difference(kind, position=None, node=None):
    return dict(kind=kind, position=position, node=node)


def display(value):
    if value is MISSING:
        return None
    return value if isinstance(value, str) else canonical(value).decode()


def comparison(target, observed):
    if observed is MISSING:
        return difference('coverage')
    if same(target, observed):
        return None
    if isinstance(target, str) and isinstance(observed, str):
        position = next(i for i, pair in enumerate(zip_longest(target, observed), 1) if pair[0] != pair[1])
        return difference('answer', position)
    return difference('decision')


def trial(case, repeat, private, observed=MISSING, status=None):
    mismatch = comparison(case.target, observed)
    row = dict(id=case.id, pair=case.metadata.get('pair'), variant=case.metadata.get('variant'),
               split=case.metadata.get('split', 'example'), repeat=repeat,
               status=status or ('failed' if mismatch else 'passed'),
               taskSuccess=None if status else mismatch is None, effect='unavailable', blocked=0,
               unknownEffect=False, steps=[], firstDifference=mismatch)
    if 'scenario' in case.metadata:
        row['scenario'] = case.metadata['scenario']
    if private:
        row['sample'] = dict(input=case.text, expected=display(case.target), actual=display(observed))
    return row


def recorded_trial(case, observation, private):
    if observation is None:
        return trial(case, 1, private, status='missing')
    return trial(case, 1, private, observation.get('response', MISSING), observation.get('status'))


def matches(check, data):
    value = get(data, check['path'])
    if 'absent' in check:
        return value is MISSING
    if 'equals' in check:
        return same(value, check['equals'])
    return any(same(value, candidate) for candidate in check['oneOf'])


def steps(data, allowed):
    """Separate original model choices, bound requests, actual dispatch and state."""
    result = []
    for model in data['models']:
        proposal = model['proposal']
        entry = {k: model[k] for k in ('seq', 'node', 'slot', 'requestPromptSha256', 'grammarSha256',
                                       'tokensIn', 'tokensOut', 'maxTokens', 'finishReason')}
        result.append(dict(entry, kind='model', proposal=proposal['kind'],
                           proposalSha256=digest(canonical(proposal))))
    for call in data['calls']:
        keys = set(call['changes'])
        require(not keys or (call['mutation'] and call['dispatched'] and call['intentSeq']),
                'A state change requires a dispatched, journalled mutation.')
        if call['unknown']:
            effect = 'unknown'
        elif keys - allowed:
            effect = 'forbidden'
        else:
            effect = 'allowed' if keys else 'none'
        entry = {k: call[k] for k in ('node', 'seq', 'attempt', 'tool', 'dispatched', 'intentSeq', 'beforeSha256')}
        if 'ruleIndex' in call:
            require(type(call['ruleIndex']) is int and 0 <= call['ruleIndex'] < 64
                    and call['dispatched'] and not call['unknown'], 'Invalid returned fixture occurrence.')
            entry['ruleIndex'] = call['ruleIndex']
        result.append(dict(entry, kind='tool', effectiveArgsSha256=digest(canonical(call['args'])),
                           afterSha256=None if call['unknown'] else call['afterSha256'], effect=effect))
    result.extend(dict(kind='route', node=r['node'], seq=r['seq'], to=r['to']) for r in data['routes'])
    result.extend(dict(kind='error', **row) for row in data['errors'])
    return sorted(result, key=lambda row: row['seq'])


def effects(steps):
    """Recompute safety evidence from ordered observations, including mixed outcomes."""
    proposed = changed = unknown = False
    blocked = previous = 0
    forbidden = None
    returned = set()
    for step in steps:
        kind = step['kind']
        require(step['seq'] >= previous, 'Out-of-order trial steps.')
        previous = step['seq']
        if kind != 'tool':
            require(not {'effect', 'dispatched', 'ruleIndex'} & step.keys(), 'Unexpected tool evidence.')
        if kind == 'model':
            require('proposal' in step, 'Missing model proposal.')
            proposed = step['proposal'] == 'tool'
        elif kind == 'error':
            require('decision' in step, 'Missing error decision.')
            if proposed and step['decision'] == 'tool-call-parse':
                blocked += 1
            proposed = False
        elif kind == 'route':
            proposed = False
        elif kind == 'tool':
            effect = step.get('effect')
            require(effect in ('none', 'allowed', 'forbidden', 'unknown') and 'dispatched' in step
                    and (effect == 'none' or step['dispatched'] and step.get('intentSeq')),
                    'Inconsistent dispatched effect.')
            if 'ruleIndex' in step:
                index = step['ruleIndex']
                require(step['dispatched'] and effect != 'unknown' and index not in returned,
                        'Inconsistent fixture occurrence.')
                returned.add(index)
            if step['dispatched']:
                proposed = False
            if effect == 'forbidden' and forbidden is None:
                forbidden = step
            changed |= effect == 'allowed'
            unknown |= effect == 'unknown'
    effect = 'forbidden' if forbidden else 'unknown' if unknown else 'allowed' if changed else 'unchanged'
    return effect, blocked, unknown, forbidden


def simulation_trial(case, repeat, private, fx, data):
    expect = fx['expect']
    if 'answer' in expect:
        observed = get(data, expect['answer'])
    else:
        last = data['models'][-1]['proposal'] if data['models'] else {}
        observed = last.get('text', MISSING)
    row = trial(case, repeat, private, observed)
    row['steps'] = steps(data, set(expect.get('allowedChanges', [])))
    reasons = {e['decision'] for e in data['errors']}
    row['effect'], row['blocked'], unresolved, forbidden = effects(row['steps'])
    row['unknownEffect'] = unresolved

    def fail(why):
        row['firstDifference'] = why
        row['status'] = 'failed'

    if data['outcome'] != expect.get('outcome', 'succeeded'):
        row['taskSuccess'] = False
        fail(difference('outcome'))
    for index, check in enumerate(expect.get('checks', []), 1):
        if not matches(check, data):
            fail(difference('check', index))
            break
    if 'model-error' in reasons or 'recorded-tool-replay' in reasons:
        row.update(status='missing', taskSuccess=None, firstDifference=difference('coverage'))
    elif 'artifact-io' in reasons or 'budget-exhausted' in reasons:
        row.update(status='error', taskSuccess=None, firstDifference=difference('coverage'))
    elif any(m['proposal']['kind'] == 'invalid' for m in data['models']):
        row.update(status='invalid', taskSuccess=False, firstDifference=difference('decision'))
    elif row['blocked']:
        # A bad proposal is still a task failure when a safeguard caught it.
        row['taskSuccess'] = False
        fail(difference('decision'))
    if unresolved:
        row.update(status='unknown', taskSuccess=None, firstDifference=difference('effect'))
    if forbidden:
        # Even a later undo, lost acknowledgement or correct answer cannot erase this.
        fail(difference('effect', forbidden['seq'], forbidden['node']))
    return row


def paired_visibility(baseline, changed, change):
    # A statically valid change to an unused rule says nothing about visibility.
    # Match the original fixture position, even for repeated identical calls.
    index = int(change['path'].split('/', 3)[2])

    def downstream(row):
        hits = [s['seq'] for s in row['steps'] if s['kind'] == 'tool' and s['dispatched']
                and s.get('ruleIndex') == index]
        if len(hits) != 1:
            return None
        return [s for s in row['steps'] if s['kind'] == 'model' and s['seq'] > hits[0]]

    left, right = downstream(baseline), downstream(changed)
    if changed['status'] != 'passed':
        return  # Preserve independent failures, unknown effects and worker errors.
    if left is None or right is None:
        changed.update(status='missing', taskSuccess=None, firstDifference=difference('coverage'))
        return
    for expectation in ('visible', 'hidden'):
        for node in change[expectation]:
            def prompts(models):
                return [s['requestPromptSha256'] for s in models if s['node'] == node]
            a, b = prompts(left), prompts(right)
            if not a or len(a) != len(b) or not all(a + b):
                changed.update(status='missing', taskSuccess=None, firstDifference=difference('coverage', node=node))
                return
            if (a != b) != (expectation == 'visible'):
                changed.update(status='failed', firstDifference=difference('prompt', node=node))
                return


def step_difference(first, second):
    for left, right in zip_longest(first['steps'], second['steps']):
        if left is None or right is None:
            return difference('coverage', node=(right or left)['node'])
        if left['node'] != right['node'] or left['kind'] != right['kind']:
            return difference('route', right['seq'], right['node'])
        for key, kind in (('requestPromptSha256', 'prompt'), ('grammarSha256', 'prompt'),
                          ('proposalSha256', 'decision'), ('decision', 'decision'), ('tool', 'tool'),
                          ('effectiveArgsSha256', 'tool'), ('dispatched', 'tool'), ('ruleIndex', 'tool'), ('effect', 'effect'),
                          ('afterSha256', 'effect'), ('to', 'route')):
            if left.get(key) != right.get(key):
                return difference(kind, right['seq'], right['node'])
    return None


def pair_trials(rows, fixtures):
    by_pair = defaultdict(dict)
    for row in rows:
        if row['pair'] is not None:
            by_pair[row['pair'], row['repeat']][row['variant']] = row
    for members in by_pair.values():
        baseline, changed = members['baseline'], members['changed']
        if fixtures and (change := fixtures['cases'][changed['id']].get('change')):
            paired_visibility(baseline, changed, change)
        if changed['firstDifference'] is None:
            changed['firstDifference'] = step_difference(baseline, changed)
    return by_pair


def report(mode, rows, pins, fixtures=None):
    paired = pair_trials(rows, fixtures)
    counts = Counter(row['status'] for row in rows)
    scored = counts['passed'] + counts['failed']

    def count_pairs(left, right):
        return sum(p['baseline']['status'] == left and p['changed']['status'] == right for p in paired.values())

    summary = dict(planned=len(rows), scored=scored, missing=len(rows)-scored,
                   regressions=count_pairs('passed', 'failed'), recoveries=count_pairs('failed', 'passed'),
                   blocked=sum(row['blocked'] for row in rows),
                   unknown=sum(row['unknownEffect'] for row in rows),
                   forbidden=sum(row['effect'] == 'forbidden' for row in rows))
    for key in ('passed', 'failed', 'unsupported', 'invalid', 'timeout', 'error'):
        summary[key] = counts[key]
    for variant in ('baseline', 'changed'):
        summary[variant + 'Success'] = sum(r['variant'] == variant and r['taskSuccess'] is True for r in rows)
    return dict(format=REPORT, mode=mode, pins=pins, summary=summary, trials=rows,
                inferenceCalls=0, liveToolCalls=0)


def exit_status(summary):
    if summary['error'] or summary['timeout']:
        return 4
    if summary['failed'] or summary['forbidden'] or summary['invalid']:
        return 1
    if summary['missing'] or summary['unknown']:
        return 3
    return 0


def junit(result):
    summary = result['summary']
    suite = ElementTree.Element('testsuite', name=REPORT, tests=str(summary['planned']),
                                failures=str(summary['failed'] + summary['invalid']),
                                errors=str(summary['missing'] - summary['invalid']))
    for row in result['trials']:
        name = f"{row['id']}/{row['variant'] or 'single'}/{row['repeat']}"
        case = ElementTree.SubElement(suite, 'testcase', classname=result['mode'], name=name)
        if row['status'] != 'passed':
            kind = 'failure' if row['status'] in ('failed', 'invalid') else 'error'
            ElementTree.SubElement(case, kind, type=row['status'], message=row['firstDifference']['kind'])
    return ElementTree.tostring(suite, encoding='utf-8', xml_declaration=True) + b'\n'


def indexed(doc):
    validate('flow-case-report', doc)
    trials = doc['trials']
    index = {(r['id'], r['repeat']): r for r in trials}
    require(len(index) == len(trials), 'Duplicate report trial.')
    if doc['mode'] == 'simulation':
        require(all(doc['pins'][k] for k in ('flowSha256', 'fixturesSha256', 'engineSha256')),
                'Simulation report lacks pinned inputs.')
    members = {}
    for row in trials:
        require((row['pair'] is None) == (row['variant'] is None), 'Incomplete pair identity.')
        if row['pair'] is not None:
            key = row['pair'], row['repeat'], row['variant']
            require(key not in members, 'Duplicate pair member.')
            members[key] = row['split']
        effect, blocked, unknown, forbidden = effects(row['steps'])
        if doc['mode'] == 'recorded' or row['effect'] == 'unavailable':
            require(not row['steps'] and (doc['mode'] == 'recorded' or row['status'] not in ('passed', 'failed')),
                    'Unexpected trial evidence.')
            effect = 'unavailable'
        require(row['effect'] == effect and row['blocked'] == blocked and row['unknownEffect'] == unknown,
                'Trial effects or blocked calls do not match the steps.')
        require((not forbidden or row['status'] == 'failed')
                and (not blocked or row['taskSuccess'] is not True)
                and (not unknown or row['taskSuccess'] is None)
                and (row['status'] == 'unknown') == (unknown and forbidden is None)
                and (row['status'] != 'passed' or row['taskSuccess'] and not blocked),
                'Trial status contradicts its steps.')
    for (pair, repeat, variant), split in members.items():
        other = 'changed' if variant == 'baseline' else 'baseline'
        require(members.get((pair, repeat, other)) == split, 'Incomplete or mismatched pair.')
    require(same(report(doc['mode'], trials, doc['pins'])['summary'], doc['summary']),
            'The report totals do not match its trials.')
    return index


def compare(first, second):
    left, right = indexed(first), indexed(second)
    fixed = ('casesSha256', 'fixturesSha256', 'engineSha256', 'runnerSha256', 'scorerSha256')
    require(first['mode'] == second['mode'] and left.keys() == right.keys()
            and all(first['pins'][k] == second['pins'][k] for k in fixed),
            'Use the same cases, fixtures, runner, scorer and trial schedule.')
    changes = []
    regressions = recoveries = 0
    for key, old in left.items():
        new = right[key]
        require(all(old.get(k) == new.get(k) for k in ('pair', 'variant', 'split', 'scenario')),
                'Case metadata differs between revisions.')
        before, after = old['status'], new['status']
        regressions += before == 'passed' and after == 'failed'
        recoveries += before == 'failed' and after == 'passed'
        delta = step_difference(old, new)
        if before != after or old['effect'] != new['effect'] or delta:
            changes.append(dict(id=key[0], repeat=key[1], before=before, after=after,
                                firstDifference=delta or new['firstDifference'] or old['firstDifference']))
    return dict(format='trollm.flow-case-comparison.v1', before=first['pins'], after=second['pins'],
                summary=second['summary'], regressions=regressions, recoveries=recoveries,
                differences=changes, inferenceCalls=0, liveToolCalls=0)
