"""Static resolver defaults for an Android install before the app opens."""

from pathlib import Path
import unittest
from xml.etree import ElementTree

ANDROID = "{http://schemas.android.com/apk/res/android}"
SEND = {"android.intent.action.SEND", "android.intent.action.SEND_MULTIPLE"}


def actions(component):
    return {entry.get(ANDROID + "name") for entry in component.findall("./intent-filter/action")}


class ShareAliases(unittest.TestCase):
    def test_only_typed_alias_advertises_sharing_by_default(self):
        root = Path(__file__).resolve().parents[2]
        manifest = root / "apps/android/app/src/main/AndroidManifest.xml"
        application = ElementTree.parse(manifest).getroot().find("application")
        components = application.findall("activity") + application.findall("activity-alias")
        receivers = {
            node.get(ANDROID + "name"): node for node in components if actions(node) & SEND
        }
        typed = "com.trollm.app.TypedFlowShare"
        generic = "com.trollm.app.GenericFlowShare"
        self.assertEqual(set(receivers), {typed, generic})
        self.assertEqual(receivers[typed].get(ANDROID + "enabled"), "true")
        self.assertEqual(receivers[generic].get(ANDROID + "enabled"), "false")
        for receiver in receivers.values():
            self.assertEqual(actions(receiver), SEND)
            self.assertEqual(receiver.get(ANDROID + "targetActivity"), ".MainActivity")
            self.assertEqual(receiver.get(ANDROID + "exported"), "true")


if __name__ == "__main__":
    unittest.main()
