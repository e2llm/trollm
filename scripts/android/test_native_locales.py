import unittest

import check_native_locales as native


class NativeLocalesTest(unittest.TestCase):
    def test_all_languages_have_complete_resources_and_review(self):
        result = native.check_all()
        self.assertEqual(29, len(result))
        self.assertTrue(all(count > 0 for count in result.values()))

    def test_android_uses_legacy_physical_qualifiers_for_canonical_language_tags(self):
        self.assertEqual("values", native.resource_directory("en"))
        self.assertEqual("values-iw", native.resource_directory("he"))
        self.assertEqual("values-in-rID", native.resource_directory("id-ID"))
        self.assertEqual("values-b+es+419", native.resource_directory("es-419"))
        self.assertEqual("values-b+zh+Hans", native.resource_directory("zh-Hans"))
        self.assertEqual("values-b+uz+Latn+UZ", native.resource_directory("uz-Latn-UZ"))

    def test_format_and_brand_contracts(self):
        native.check_text("trollm: %1$s (%2$d%%)", "%2$d%% — trollm: %1$s", "synthetic")
        for bad in ("Trollm: %1$s (%2$d%%)", "trollm: %1$s", "trollm: %1$d (%2$d%%)",
                    "trollm: %1$s (%2$d%)"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                native.check_text("trollm: %1$s (%2$d%%)", bad, "synthetic")
        with self.assertRaises(ValueError):
            native.check_text("SHA-256: %1$s", "SHA-128: %1$s", "synthetic")
        native.check_text("Pause at 20%", "توقف عند ٢٠٪", "ar/benchmark_safety", False)
        with self.assertRaises(ValueError):
            native.check_text("Pause at 20%", "توقف عند ١٠٪", "ar/benchmark_safety", False)
        native.check_text("Run history", "रनचा इतिहास", "mr-IN/run_history")
        with self.assertRaises(ValueError):
            native.check_text("Run history", "Rancha itihas", "mr-IN/run_history")
        native.check_text("+%1$s to +%2$s", "+%1$s ～ +%2$s", "ja/timeline_start_end")
        native.check_text("Run history", "运行历史", "zh-Hans/run_history")
        with self.assertRaises(ValueError):
            native.check_text("Run history", "執行歷史", "zh-Hans/run_history")
        native.check_text("Run history", "Ishga tushirish tarixi", "uz-Latn-UZ/run_history")
        with self.assertRaises(ValueError):
            native.check_text("Run history", "Ишга тушириш тарихи", "uz-Latn-UZ/run_history")



if __name__ == "__main__":
    unittest.main()
