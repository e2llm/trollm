from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from . import coder, compare


class CoderContractTest(unittest.TestCase):
    def test_supports_exact_prose_and_only_unbound_native_read(self):
        event = {"slot": "coder"}
        prose = {"model": "coder", "tools": []}
        self.assertEqual(coder.coder_contract(event, prose, {}, {}, {"grammarGbnf": None}),
                         {"mode": "prose", "modelFields": None})
        calc = {"model": "coder", "tools": ["local.calculate"], "completion": "tool-result",
                "toolArguments": {"local.calculate": {"modelFields": ["operation", "left", "right"]}}}
        request = {"grammarGbnf": 'root ::= "local"'}
        root = {"mcp": {"policies": {"local.calculate": {"class": "read"}}}}
        self.assertEqual(coder.coder_contract(event, calc, {}, root, request),
                         {"mode": "calculate", "modelFields": ["operation", "left", "right"]})
        for change in (
            {"tools": ["remote.read_page"]},
            {"toolArguments": {"local.calculate": {"fixed": {"operation": "add"}}}},
            {"toolArguments": {"local.calculate": {"modelFields": ["left", "right"]}}},
            {"completion": "tool-or-route"},
        ):
            with self.assertRaises(coder.EvidenceError):
                coder.coder_contract(event, calc | change, {}, root, request)
        with self.assertRaisesRegex(coder.EvidenceError, "verified root setup bindings"):
            coder.coder_contract(event, calc, {}, root | {"setup": {"path": "setup.json"}}, request)
        setup = {"format": "trollm.flow-setup.v1", "models": {"coder": {"sha256": "a" * 64}}}
        self.assertEqual(coder.coder_contract(event, calc, {}, root | {"setup": setup}, request)["mode"],
                         "calculate")
        setup["input"] = {"toolArguments": {"local.calculate": {"fixed": {"left": 3}}}}
        with self.assertRaisesRegex(coder.EvidenceError, "Setup-bound calculator"):
            coder.coder_contract(event, calc, {}, root | {"setup": setup}, request)
        with self.assertRaisesRegex(coder.EvidenceError, "authored coder"):
            coder.coder_contract({"slot": "reasoner"}, prose, {}, {}, {"grammarGbnf": None})
        with self.assertRaisesRegex(coder.EvidenceError, "authored read"):
            coder.coder_contract(event, calc, {}, {"mcp": {"policies": {
                "local.calculate": {"class": "mutation"}}}}, request)

    def test_classifies_native_reply_only_after_a_stop(self):
        parser = object()
        contract = {"mode": "calculate", "modelFields": None}
        with patch.object(coder, "classify", return_value={"kind": "tool"}) as judge:
            reply = {"finish": "stop", "response": "raw"}
            self.assertEqual(coder.outcome(parser, contract, reply), {"kind": "tool"})
            judge.assert_called_once_with(parser, contract, "raw")
            for tag, kind in (
                ("watchdog_timeout", "timeout"), ("timeout", "timeout"),
                ("generate_error", "error"), ("length", "error"), ("load_error", "error"),
                ("grammar_reject", "invalid-reply"), ("unsupported-bitnet-grammar", "unsupported"),
            ):
                self.assertEqual(coder.outcome(parser, contract, {"finish": tag})["kind"], kind)
            judge.assert_called_once()

    def test_independent_tool_labels_are_checked_as_native_fences(self):
        label = {"kind": "tool", "server": "local", "tool": "calculate",
                 "args": {"operation": "add", "left": "2", "right": "3"}}
        contract = {"mode": "calculate", "modelFields": None}
        with patch.object(coder, "classify", return_value=label) as judge:
            coder.validate_label("classifier", contract, label)
            frame = judge.call_args.args[2]
            self.assertTrue(frame.startswith("<tool_call>"))
            self.assertTrue(frame.endswith("</tool_call>"))
        with self.assertRaisesRegex(coder.EvidenceError, "authored task mode"):
            coder.validate_label("classifier", {"mode": "prose"}, label)


class RoutedCoderContractTest(unittest.TestCase):
    event = {'slot': 'coder', 'modelCallOrdinal': 1}
    request = {'grammarGbnf': 'original grammar\n', 'maxTokens': 100,
               'maxDuration': {'secs': 3, 'nanos': 123}}
    node = {'kind': 'task', 'routes': {'again-2': 'decide', '_Done': 'end',
                                     'Pause': {'status': 'paused', 'resumeAt': 'end'}}}
    root = {'replayNodes': {'decide': node, 'end': {'kind': 'end'}},
            'replayRegistryPath': 'tasks.yaml', 'replayBundleMembers': {'tasks.yaml', 'prompt.md'}}
    flow = {'model': 'coder', 'prompt': 'prompt.md', 'completion': 'flow-route', 'tools': ['flow.choose']}
    mixed = dict(flow, completion='tool-or-route', tools=['flow.choose', 'local.calculate'])

    def contract(self, task, node=None, root=None, request=None):
        return coder.coder_contract(self.event, task, self.node if node is None else node,
                                    self.root if root is None else root,
                                    self.request if request is None else request)

    def test_freezes_grammar_hash_ordered_grants_and_sorted_names_for_each_mode(self):
        expected = {'mode': 'flow-route', 'modelFields': None, 'tools': ['flow.choose'],
                    'routes': ['Pause', '_Done', 'again-2'],
                    'grammarSha256': coder.sha(self.request['grammarGbnf'].encode())}
        self.assertEqual(self.contract(self.flow), expected)
        fields = ['right', 'operation', 'left']
        for tools in (self.mixed['tools'], list(reversed(self.mixed['tools']))):
            for bindings in (None, {'local.calculate': {'modelFields': fields}}):
                task = dict(self.mixed, tools=tools, toolArguments=bindings)
                self.assertEqual(self.contract(task, self.node | {'onVerified': 'end'}),
                                 dict(expected, mode='tool-or-route', tools=tools,
                                      modelFields=fields if bindings else None))

    def test_refuses_unauthored_or_unreconstructable_routed_modes(self):
        for change in (
            {'tools': ['flow.choose', 'remote.read']},
            {'tools': ['flow.choose', 'flow.choose']},
            {'tools': ['flow.pick']},
            {'execution': 'tool'},
            {'prompt': None},
            {'toolArguments': {}},
            {'outputContract': {'outputs': {'report': {'from': 'model'}}}},
            {'loop': {'maxSteps': 0}},
        ):
            with self.subTest(change=change), self.assertRaises(coder.EvidenceError):
                self.contract(self.flow | change)
        for change in (
            {'routes': None},
            {'routes': {}},
            {'routes': {'a' + str(i): 'end' for i in range(17)}},
            {'routes': {'a' * 65: 'end'}},
            {'routes': {'dash.inside': 'end'}},
            {'routes': {'déjà': 'end'}},
            {'routes': {'2early': 'end'}},
            {'routes': {'yes': 'missing'}},
            {'routes': {'yes': {'status': 'paused'}}},
            {'routes': {'yes': {'status': 'paused', 'resumeAt': 'missing'}}},
            {'routes': {'yes': {'status': 'failed', 'resumeAt': 'end'}}},
            {'routes': {'yes': {'status': 'failed', 'resumeAt': None}}},
            {'onVerified': 'end'},
            {'outputs': {'result': {'from': 'model'}}},
        ):
            with self.subTest(change=change), self.assertRaises(coder.EvidenceError):
                self.contract(self.flow, self.node | change)
        self.assertEqual(
            self.contract(self.flow, self.node | {'routes': {'A' * 64: 'end'}})['routes'], ['A' * 64])
        with self.assertRaises(coder.EvidenceError):
            self.contract(self.flow, request={'grammarGbnf': None})
        with self.assertRaises(coder.EvidenceError):
            self.contract(self.mixed)
        mixed_node = self.node | {'onVerified': 'end'}
        for change in (
            {'tools': ['flow.choose']},
            {'tools': ['flow.choose', 'local.calculate', 'remote.other']},
            {'loop': {'maxSteps': 2}},
            {'toolArguments': {'flow.choose': {'modelFields': ['route']}}},
            {'toolArguments': {'local.calculate': {'fixed': {'right': '3'}}}},
            {'toolArguments': {'local.calculate': {'modelFields': None}}},
            {'outputContract': {'allowNoop': True}},
        ):
            with self.subTest(change=change), self.assertRaises(coder.EvidenceError):
                self.contract(self.mixed | change, mixed_node)
        setup = {'format': 'trollm.flow-setup.v1', 'input': {'toolArguments': {
            'local.calculate': {'require': ['left']}}}}
        with self.assertRaisesRegex(coder.EvidenceError, 'Setup-bound calculator'):
            self.contract(self.mixed, mixed_node, self.root | {'setup': setup})

    def test_route_pack_uses_a_closed_shape_and_runtime_identifier(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'pack.json'

            def load(label):
                pack = {'format': coder.FORMAT, 'id': 'route-pack',
                        'cases': [{'id': 'decision', 'query': 'input', 'label': label}]}
                path.write_bytes(coder.protocol.canonical(pack))
                return coder.load_cases(path)[0]['cases'][0]['label']

            for route in ('_retake-1', 'A' * 64):
                label = {'kind': 'route', 'route': route}
                self.assertEqual(load(label), label)
            for label in (
                {'kind': 'route', 'route': 'A' * 65},
                {'kind': 'route', 'route': '2later'},
                {'kind': 'route', 'route': 'a\n'},
                {'kind': 'route', 'route': 'other', 'args': {}},
                {'kind': 'tool', 'server': 'flow', 'tool': 'choose', 'args': {'route': 'other'}},
            ):
                with self.subTest(label=label), self.assertRaises(coder.EvidenceError):
                    load(label)

    def test_independent_route_labels_pass_through_the_native_fence_checker(self):
        label = {'kind': 'route', 'route': '_Done'}
        for contract in (self.contract(self.flow), self.contract(self.mixed, self.node | {'onVerified': 'end'})):
            with patch.object(coder, 'classify', return_value=label) as judge:
                coder.validate_label('classifier', contract, label)
                parser, native_contract, reply = judge.call_args.args
                self.assertEqual(parser, 'classifier')
                self.assertEqual(native_contract, contract)
                call = reply.removeprefix('<tool_call>').removesuffix('</tool_call>')
                self.assertEqual(coder.protocol.document(call.encode()),
                                 {'server': 'flow', 'tool': 'choose', 'args': {'route': '_Done'}})
            with patch.object(coder, 'classify', return_value={'kind': 'invalid-reply', 'reason': 'argument-schema'}):
                with self.assertRaisesRegex(coder.EvidenceError, 'native reply contract'):
                    coder.validate_label('classifier', contract, {'kind': 'route', 'route': 'invented'})
        for mode in ('prose', 'calculate'):
            with self.assertRaisesRegex(coder.EvidenceError, 'authored task mode'):
                coder.validate_label('classifier', {'mode': mode}, label)

    def test_plan_loader_keeps_typed_identifier_spelling_and_yaml_field_checks(self):
        parsed = compare.yaml.load("""
id: on
entryStep: yes
nodes:
  yes:
    taskRef: true
    onVerified: off
    routes: &exits {on: off, off: {status: paused, reason: yes, resumeAt: off},
                    yes: done, no: done, true: done, null: done}
    data:
      flag: true
      value: null
      onSwitch: on
      number: 42
      nodes: {on: {taskRef: true}}
      routes: {off: on}
      untypedExits: *exits
  off:
    kind: foreach
    taskRef: null
    body: {flowRef: on}
    between: {flowRef: 012}
""", Loader=compare.PlanBundleLoader)
        self.assertEqual((parsed['id'], parsed['entryStep']), ('on', 'yes'))
        self.assertEqual(list(parsed['nodes']), ['yes', 'off'])
        node = parsed['nodes']['yes']
        self.assertEqual(list(node['routes']), ['on', 'off', 'yes', 'no', 'true', 'null'])
        self.assertEqual(node['routes']['on'], 'off')
        self.assertEqual(node['routes']['off'], {'status': 'paused', 'reason': 'yes', 'resumeAt': 'off'})
        self.assertEqual(node['taskRef'], 'true')
        self.assertEqual(node['onVerified'], 'off')
        metadata = node['data']
        self.assertEqual(metadata['untypedExits'][True], 'done')
        self.assertEqual(metadata['untypedExits'][None], 'done')
        ordinary = {key: value for key, value in metadata.items() if key != 'untypedExits'}
        self.assertEqual(ordinary, {'flag': True, 'value': None, 'onSwitch': 'on', 'number': 42,
                                    'nodes': {'on': {'taskRef': True}}, 'routes': {'off': 'on'}})
        foreach = parsed['nodes']['off']
        self.assertIsNone(foreach['taskRef'])
        self.assertEqual((foreach['body']['flowRef'], foreach['between']['flowRef']), ('on', '012'))
        required = compare.yaml.load('id: null\nentryStep: 012\n', Loader=compare.PlanBundleLoader)
        self.assertEqual(required, {'id': 'null', 'entryStep': '012'})

        registry = compare.yaml.load('tasks: {true: {data: {tasks: {yes: true, on: false}}}, yes: {}}',
                                     Loader=compare.RegistryBundleLoader)
        self.assertEqual(registry['tasks'], {'true': {'data': {'tasks': {'yes': True, 'on': False}}}, 'yes': {}})
        for raw, expected in [('true: false', {'true': False}), ('null: null', {'null': None})]:
            parsed = compare.yaml.load('nodes: {n: {routes: {' + raw + '}}}', Loader=compare.PlanBundleLoader)
            self.assertEqual(parsed['nodes']['n']['routes'], expected)
        with self.assertRaisesRegex(coder.EvidenceError, 'Duplicate'):
            compare.yaml.load('nodes: {n: {routes: {off: done, "off": done}}}', Loader=compare.PlanBundleLoader)
        with self.assertRaisesRegex(coder.EvidenceError, 'merged'):
            compare.yaml.load('nodes: {n: {routes: {<<: {x: done}}}}', Loader=compare.PlanBundleLoader)
        with self.assertRaises(compare.yaml.YAMLError):
            compare.yaml.load('nodes: {n: {routes: {? [x, y]: done}}}', Loader=compare.PlanBundleLoader)
