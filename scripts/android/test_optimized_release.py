"""Offline tests for the R8 and ordinary bridge evidence. No production credentials."""
import hashlib
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import check_optimized_release as trial
from check_store_bundle import REQUIRED_LIBRARIES

REV = 'a' * 40
BRIDGE = 'libtrollm_uniffi.so'


def mapping(body=b'com.trollm.app.Summary -> a.b:\n    8:10:int completed():42:42 -> a\n'):
    checksum = hashlib.sha256(body).hexdigest().encode()
    return (b'# compiler: R8\n# compiler_version: 8.10.24\n# pg_map_id: ' + checksum[:7] + b'\n# pg_map_hash: SHA-256 ' +
            checksum + b'\n' + body)


def dex(pin, mode='release'):
    meta = {'backend': 'dex', 'compilation-mode': mode, 'version': trial.COMPILER, 'min-api': 33, 'pg-map-id': pin}
    return (b'dex\n038\x00~~R8' + json.dumps(meta).encode() + b'\x00' + REV.encode() + b'\x00' +
            b'\0'.join(sorted(trial.REQUIRED_DEX_NAMES)) + b'\0')


class OptimizationTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.apk = self.root / 'test.apk'
        self.aab = self.root / 'test.aab'
        self.file = self.root / 'first-mapping.txt'
        self.file.write_bytes(mapping())
        self.pin = trial.mapping_id(mapping())
        self.out = self.root / 'proof'
        self.make_pair()

    def make_pair(self, *, direct=None, store=None, saved=None, omit=None, extra=None):
        with ZipFile(self.apk, 'w') as apk, ZipFile(self.aab, 'w') as bundle:
            apk.writestr('classes.dex', direct or dex(self.pin))
            bundle.writestr('base/dex/classes.dex', store or dex(self.pin))
            bundle.writestr(trial.MAPPING, saved or mapping())
            if extra:
                apk.writestr(extra, dex(self.pin))
            for abi in trial.ABIS:
                for name in REQUIRED_LIBRARIES:
                    data = f'{abi}/{name}'.encode()
                    apk.writestr(f'lib/{abi}/{name}', data)
                    bundle.writestr(f'base/lib/{abi}/{name}', data)
                if abi != omit:
                    bundle.writestr(f'{trial.SYMBOLS}{abi}/{BRIDGE}.sym', abi.encode())

    def run_check(self, duplicate=False, fail_symbols=False):
        def original(source, *args):
            return 'a'*40 if duplicate else trial.digest(source.parent.name.encode())[:40]

        with patch.object(trial, 'check_retrace', return_value={'compiler': trial.COMPILER}), \
                patch.object(trial, 'check_native_input', side_effect=original), \
                patch.object(trial, 'check_symbolization', return_value={'pc': '0x1004'},
                             side_effect=ValueError('unresolved address') if fail_symbols else None):
            return trial.verify(self.apk, self.aab, self.file, REV, self.root, self.out, self.root, self.root)

    def test_real_contract_requires_obfuscation_and_exact_retained_map(self):
        for invalid in (b'', b'# compiler: R8\n', mapping()[:-2], mapping()+b'changed',
                        mapping().replace(self.pin.encode(), b'abcdef0'),
                        mapping(b'example.Type -> example.Type:\n'), mapping()+mapping()):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                trial.mapping_id(invalid)
        for change in (dict(direct=dex('b'*7)), dict(store=dex(self.pin)+b'x'),
                       dict(saved=mapping(b'other.Type -> c.d:\n')), dict(extra='classes2.dex'),
                       dict(direct=dex(self.pin, 'debug')), dict(direct=b'dex\nno marker'),
                       dict(extra='assets/mapping.txt'), dict(extra='lib/arm64-v8a/libtrollm_uniffi.so.sym'),
                       dict(direct=dex(self.pin).replace(b'UniffiLib;', b'a;'),
                            store=dex(self.pin).replace(b'UniffiLib;', b'a;'))):
            self.make_pair(**change)
            with self.assertRaises(ValueError):
                trial.verify_code(self.apk, self.aab, self.file)
            self.assertFalse(self.out.exists())

    @staticmethod
    def companion(apk, expected, symbols, path, tools, abi, *, diagnostic):
        assert not diagnostic
        if symbols.read_bytes() != abi.encode():
            raise ValueError('wrong symbol input')
        path.write_bytes(b'filtered')
        return {'elfBuildId': trial.digest(abi.encode())[:40], 'abi': abi}

    def test_keyless_pair_checks_three_companions_and_publishes_once(self):
        with patch.object(trial.apk_check,'bridge_symbols',side_effect=self.companion) as companion:
            report = self.run_check()
            self.assertEqual(companion.call_count, 3)
            self.assertEqual(set(report['bridges']), set(trial.ABIS))
            self.assertEqual(report['format'], 'trollm.ordinary-optimization.v2')
            self.assertEqual(report['code']['retrace']['compiler'], trial.COMPILER)
            self.assertTrue(all(b['symbolization']['pc'] == '0x1004' for b in report['bridges'].values()))
            self.assertEqual(report['code']['mapId'], self.pin)
            self.assertEqual(report['code']['uncompressedDexBytes'], len(dex(self.pin)))
            self.assertEqual((self.out/'mapping.txt').read_bytes(), mapping())
            self.assertEqual(json.loads((self.out/'result.json').read_bytes()), report)
            with self.assertRaisesRegex(ValueError, 'new private'):
                self.run_check()

    def test_damaged_final_companion_and_wrong_producer_leave_no_partial_proof(self):
        with patch.object(trial.apk_check,'bridge_symbols',side_effect=self.companion):
            self.make_pair(omit=trial.ABIS[-1])
            with self.assertRaises(KeyError):
                self.run_check()
            self.assertFalse(self.out.exists())
        self.make_pair()
        with patch.object(trial.apk_check,'bridge_symbols', return_value={'elfBuildId':'a'*40}):
            with self.assertRaisesRegex(ValueError,'Duplicate bridge'):
                self.run_check(duplicate=True)
            self.assertFalse(self.out.exists())
        with patch.object(trial.apk_check, 'bridge_symbols', side_effect=self.companion):
            with self.assertRaisesRegex(ValueError, 'unresolved address'):
                self.run_check(fail_symbols=True)
            self.assertFalse(self.out.exists())
        with ZipFile(self.apk,'a') as z:
            z.writestr('META-INF/TEST.RSA',b'signed')
        with self.assertRaisesRegex(ValueError,'signature'):
            self.run_check()

    def test_retrace_checks_exact_compiler_input_class_method_and_source_line(self):
        jar = self.root / trial.BUILDER / 'cache/builder-8.10.1.jar'
        jar.parent.mkdir(parents=True)
        jar.write_bytes(b'fixture')
        args = (self.file, mapping(), self.root, self.root)
        with self.assertRaisesRegex(ValueError, 'builder JAR'):
            trial.check_retrace(*args)
        frame, method, line = trial.application_frame(mapping())
        self.assertEqual((frame, method, line), (b'a.b.a(SourceFile:8)', b'com.trollm.app.Summary.completed', b'42'))
        with self.assertRaisesRegex(ValueError, 'application method'):
            trial.application_frame(mapping(b'com.example.Dependency -> c.d:\n    2:3:void call():5:5 -> b\n'))
        with patch.object(trial, 'BUILDER_SHA256', trial.digest(b'fixture')), \
                patch.object(trial.apk_check, 'run_tool') as run:
            run.return_value = '    at com.trollm.app.Summary.completed(Summary.kt:42)\n'
            record = trial.check_retrace(*args)
            self.assertIn('com.android.tools.r8.retrace.Retrace', run.call_args.args[0])
            self.assertEqual((self.root / 'stack.txt').read_text(), '    at a.b.a(SourceFile:8)\n')
            self.assertEqual(record['restoredSha256'], trial.digest(method+b':'+line))
            with self.assertRaisesRegex(ValueError, 'mapping compiler'):
                trial.check_retrace(self.file, mapping().replace(b'8.10.24', b'8.10.23'), self.root, self.root)
            for wrong in ('    at a.b.a(SourceFile:8)', '    at com.trollm.app.Summary.completed(Summary.kt:41)',
                          '    at com.trollm.app.Summary.other(Summary.kt:42)'):
                run.return_value = wrong
                with self.assertRaisesRegex(ValueError, 'Retrace did not'):
                    trial.check_retrace(*args)

    def test_prestrip_identity_and_ordinary_imports_are_required(self):
        src = self.root/'source'
        src.write_bytes(b'12345')
        args = (src, src, src, self.root/'llvm-readelf', 'x86_64')
        sections = {'.symtab': ('SYMTAB', 0, 0, 0, ''), '.text': ('PROGBITS', 4096, 0, 5, 'AX')}
        original = ('1'*40, sections, 4096)
        with patch.object(trial.apk_check, 'read_native_elf') as inspect, \
                patch.object(trial.apk_check, 'run_tool', return_value='') as symbols:
            inspect.return_value = original
            self.assertEqual(trial.check_native_input(*args), '1'*40)
            symbols.return_value = '    88: 0000 0 FUNC GLOBAL DEFAULT UND ATrace_isEnabled@LIBANDROID (2)\n'
            with self.assertRaisesRegex(ValueError, 'ATrace'):
                trial.check_native_input(*args)
            for other in (('2'*40, sections, 4096), ('1'*40, sections, 2048),
                          ('1'*40, {'.text': sections['.text']}, 4096),
                          ('1'*40, sections | {'.debug_info': ()}, 4096)):
                inspect.side_effect = [original, other]
                with self.assertRaisesRegex(ValueError, 'identities|debug sections'):
                    trial.check_native_input(*args)

    def test_symbol_lookup_uses_the_sanitized_companion_and_original_thumb_address(self):
        archive = self.root/'private.zip'
        with ZipFile(archive, 'w') as contents:
            contents.writestr('lib/armeabi-v7a/libtrollm_uniffi.so', b'metadata-only')
        source = self.root/'original.so'
        args = (archive, 'armeabi-v7a', source, self.root, self.root)
        table = ('  5: 00000020 10 FUNC GLOBAL DEFAULT 6 exported\n'
                 '  6: 00001001 64 FUNC LOCAL HIDDEN 6 original_function\n')
        with patch.object(trial.apk_check, 'run_tool', side_effect=[table, 'original_function\n??:0\n']) as tool:
            result = trial.check_symbolization(*args)
            self.assertEqual(result, {'pc': '0x1004', 'functionSha256': trial.digest(b'original_function')})
            self.assertEqual(tool.call_args_list[0].args[0][-1], source)
            command = tool.call_args_list[1].args[0]
            self.assertEqual(command[0].name, 'llvm-addr2line')
            self.assertEqual(command[-2].read_bytes(), b'metadata-only')
            self.assertEqual(command[-1], '0x1004')
        for invalid in ('', '??\n??:0\n', 'exported\n??:0\n'):
            with patch.object(trial.apk_check, 'run_tool', side_effect=[table, invalid]), self.assertRaises(ValueError):
                trial.check_symbolization(*args)

    def test_address_matching_cannot_mask_an_executable_difference(self):
        first = self.root/'source'
        other = self.root/'shipped'
        sections = {'.text': ('PROGBITS', 4096, 5, 5, 'AX')}
        first.write_bytes(b'aaaaa12345')
        other.write_bytes(b'bbbbb12345')
        test = trial.apk_check.check_executable_bytes
        test(first,sections,other,sections)
        for invalid in (b'aaaaa12346',b'aaaaa1234'):
            other.write_bytes(invalid)
            with self.assertRaisesRegex(ValueError,'bytes'):
                test(first,sections,other,sections)
        with self.assertRaisesRegex(ValueError,'inventory'):
            test(first,sections,first,{})
        with self.assertRaisesRegex(ValueError,'layout'):
            test(first,sections,first,{'.text':('PROGBITS', 4097, 5, 5, 'AX')})

    def test_supported_elf_headers_and_metadata_only_copy(self):
        for abi, (width, machine) in trial.apk_check.ELF_ARCHITECTURES.items():
            with self.subTest(abi=abi):
                header = bytearray(512)
                header[:7] = b'\x7fELF'+bytes([width,1,1])
                struct.pack_into('<HH',header,16,3,machine)
                if width == 1:
                    struct.pack_into('<II',header,28,52,256)
                    struct.pack_into('<HHHHH',header,40,52,32,1,40,2)
                else:
                    struct.pack_into('<QQ',header,32,64,256)
                    struct.pack_into('<HHHHH',header,52,64,56,1,64,2)
                header[133:141] = b'secret!!'
                header[154:157] = b'sym'
                original = self.root/'source'
                output = self.root/'copy'
                original.write_bytes(header)
                trial.apk_check.write_symbol_image(original,output,[('',0,154,3,'')])
                text = ('[ 1] .note.gnu.build-id NOTE 0000 000090 000024 00 A 0 0 4\n'
                        '[ 2] .text PROGBITS 1040 000080 000009 00 AX 0 0 4\n'
                        'LOAD 0x80 0x1040 0x1040 0x10 0x10 R E 0x1000\nBuild ID: abcdef\n')
                with patch.object(trial.apk_check,'run_tool',return_value=text):
                    self.assertEqual(trial.apk_check.read_native_elf(None,output,abi)[0],'abcdef')
                    for other in set(trial.ABIS)-{abi}:
                        with self.assertRaisesRegex(ValueError, 'ELF'):
                            trial.apk_check.read_native_elf(None,output,other)
                self.assertEqual(output.read_bytes()[154:157], b'sym')
                self.assertNotIn(b'secret!!',output.read_bytes())


if __name__ == '__main__':
    unittest.main()
