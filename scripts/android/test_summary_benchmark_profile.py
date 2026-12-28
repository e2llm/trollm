"""Offline checks of the input-only projection used by the ordinary app."""
import base64
import json
import unittest

import summary_benchmark_profile as builder


class SummaryBenchmarkProfile(unittest.TestCase):
    def test_workload_attribution_tracks_the_approved_kit(self):
        notices = (builder.REPO / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
        section = notices.split("### Summary-30 benchmark inputs")[1].split("### ")[0]
        self.assertIn(f"/tree/{builder.KIT_REVISION}/protocol", section)
        for path in [builder.TASKS, builder.PROFILE, builder.REPO / "flows/starters/text-summary/prompts/minimal-summary.md"]:
            self.assertIn("(" + path.relative_to(builder.REPO).as_posix() + ")", section)

    def test_pinned_workload_matches_every_rendered_prompt(self):
        profile = json.loads(builder.PROFILE.read_bytes())
        rows = json.loads(builder.TASKS.read_bytes())
        self.assertEqual(profile['kitRevision'], builder.KIT_REVISION)
        self.assertEqual(profile['kitTasksSha256'], builder.PINS['protocol/tasks30.json'])
        self.assertEqual(profile['kitPlanSha256'], builder.PINS['protocol/plan.json'])
        prompt = (builder.REPO / 'flows/starters/text-summary/prompts/minimal-summary.md').read_bytes()
        self.assertEqual(builder.digest(prompt), builder.PINS['protocol/prompt.md'])
        self.assertEqual(profile['promptSha256'], builder.digest(prompt))
        self.assertEqual(len(rows), 30)
        self.assertTrue(all(set(row) == {'id', 'input'} for row in rows))
        tasks = {row['id']: row['input'] for row in rows}
        self.assertEqual(set(tasks), {f'T{n:02}' for n in range(1, 31)})
        models = profile['models']
        self.assertEqual(len(models), 6)
        self.assertEqual({row['configId'] for row in models}, set(builder.LABELS))
        self.assertEqual(sum(row['sizeBytes'] for row in models), 7_353_512_288)
        for row in models:
            self.assertRegex(row['ggufTemplateSha256'], r'^[0-9a-f]{64}$')
            if row['engine'] == 'bitnet':
                self.assertEqual(row['effectiveTemplateSha256'], builder.BITNET_EFFECTIVE)
                self.assertNotEqual(row['effectiveTemplateSha256'], row['ggufTemplateSha256'])
            else:
                self.assertEqual(row['effectiveTemplateSha256'], row['ggufTemplateSha256'])
        schedule = profile['schedule']
        self.assertEqual([row['number'] for row in schedule], list(range(1, 181)))
        self.assertEqual({(row['configId'], row['taskId']) for row in schedule},
                         {(model, task) for model in builder.LABELS for task in tasks})
        self.assertTrue(all(a['configId'] != b['configId'] for a, b in zip(schedule, schedule[1:])))
        for row in schedule:
            rendered = prompt.replace(b'{{ user_input }}', tasks[row['taskId']].encode())
            self.assertEqual((row['promptSha256'], row['promptBytes']),
                             (builder.digest(rendered), len(rendered)))

    def test_generator_rejects_an_unpinned_or_missing_kit(self):
        with self.assertRaisesRegex(ValueError, 'Missing kit'):
            builder.profile_from_page(b'<html>no embedded kit</html>')
        files = {name: base64.b64encode(b'changed bytes').decode() for name in builder.PINS}
        page = b'<script type="application/json" id="profileKit">' + json.dumps(files).encode() + b'</script>'
        with self.assertRaisesRegex(ValueError, 'Pinned kit file differs'):
            builder.profile_from_page(page)


if __name__ == '__main__':
    unittest.main()
