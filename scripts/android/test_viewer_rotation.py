"""Keep the Android activity hosting the one-use Perfetto stream on resize."""

from pathlib import Path
import unittest
from xml.etree import ElementTree


class PerfettoRotation(unittest.TestCase):
    def test_viewer_host_handles_window_changes_without_locking_orientation(self):
        android = "{http://schemas.android.com/apk/res/android}"
        root = Path(__file__).resolve().parents[2]
        manifest = root / "apps/android/app/src/main/AndroidManifest.xml"
        activities = ElementTree.parse(manifest).findall("./application/activity")
        main, = [a for a in activities if a.get(android + "name") == ".MainActivity"]
        handled = set(main.get(android + "configChanges", "").split("|"))
        self.assertLessEqual({"orientation", "screenSize", "smallestScreenSize", "screenLayout",
                              "locale", "layoutDirection", "fontScale"}, handled)
        self.assertIsNone(main.get(android + "screenOrientation"))


if __name__ == "__main__":
    unittest.main()
