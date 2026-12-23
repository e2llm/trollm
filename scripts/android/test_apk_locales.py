import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

# Keep the same script-directory import setup as the public bundle validator.
import check_store_bundle
from android import check_apk_locales as check


class ApkLocales(unittest.TestCase):
    def test_every_distinct_native_resource_must_be_in_its_configuration(self):
        expected = {'en': {'string/select_language', 'plurals/items'},
                    'he': {'string/select_language'}, 'id-ID': {'plurals/items'},
                    'es-419': {'string/select_language'}, 'zh-Hans': {'string/select_language'},
                    'uz-Latn-UZ': {'string/select_language'}, 'ja': {'string/select_language'}}
        configurations = {'en': '(default)', 'he': 'iw', 'id-ID': 'in-rID',
                          'es-419': 'b+es+419', 'zh-Hans': 'b+zh+Hans',
                          'uz-Latn-UZ': 'b+uz+Latn+UZ', 'ja': 'ja-v21'}

        def report(omit=None):
            lines = []
            for tag, keys in expected.items():
                lines.append(f'      config {configurations[tag]}:')
                for key in keys:
                    if (tag, key) != omit:
                        lines.append(f'        resource 0x7f012345 com.trollm.app:{key}: t=0x03')
                # Dependency resources can exist even when application translations are missing.
                lines.append('        resource 0x7f012346 com.trollm.app:string/abc_cancel: t=0x03')
            return '\n'.join(lines)

        self.assertEqual(check.validate_locale_resources(report(), expected), sorted(expected))
        for tag, keys in expected.items():
            with self.subTest(tag=tag), self.assertRaisesRegex(ValueError, f'locale resources for {tag}'):
                check.validate_locale_resources(report((tag, next(iter(keys)))), expected)
        for old, modern in (('iw', 'he'), ('in-rID', 'id-rID')):
            with self.assertRaisesRegex(ValueError, 'locale resources for'):
                check.validate_locale_resources(report().replace('config ' + old + ':', 'config ' + modern + ':'), expected)
        with self.assertRaisesRegex(ValueError, 'locale resources for ja'):
            check.validate_locale_resources(report().replace('ja-v21', 'ja-v34'), expected)

    def test_contract_accounts_for_values_identical_to_their_parent_locale(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            android = root / 'apps/android'
            (android / 'locales').mkdir(parents=True)
            manifest = android / 'locales/manifest.json'
            manifest.write_text(json.dumps({'locales': [{'code': tag} for tag in ('en', 'es', 'es-419')]}))
            resources = android / 'app/src/main/res'
            for qualifier, values in [('values', ('Language', 'Example')),
                                      ('values-b+es', ('Idioma', 'Ejemplo')),
                                      ('values-b+es+419', ('Idioma', 'Modelo'))]:
                folder = resources / qualifier
                folder.mkdir(parents=True)
                (folder / 'strings.xml').write_text(
                    f'<resources><string name="language">{values[0]}</string>'
                    f'<string name="example">{values[1]}</string></resources>')
            with patch.object(check, 'read_version', return_value={'versionName': '2.5.0'}):
                self.assertEqual(check.locale_contract(root), {
                    'en': {'string/language', 'string/example'},
                    'es': {'string/language', 'string/example'},
                    'es-419': {'string/example'},
                })
                manifest.unlink()
                with self.assertRaisesRegex(ValueError, 'manifest is missing'):
                    check.locale_contract(root)
            with patch.object(check, 'read_version', return_value={'versionName': '2.4.1'}):
                self.assertEqual(check.locale_contract(root), {})
                self.assertEqual(check.verify_packaged_locales(Path('old.apk'), None, {}), [])


if __name__ == '__main__':
    unittest.main()
