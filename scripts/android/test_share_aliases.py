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
        text = [
            {action.get(ANDROID + "name") for action in intent.findall("action")}
            for intent in receivers[typed].findall("intent-filter")
            if any(data.get(ANDROID + "mimeType") == "text/plain" for data in intent.findall("data"))
        ]
        self.assertEqual(text, [{"android.intent.action.SEND"}])
        for receiver in receivers.values():
            self.assertEqual(actions(receiver), SEND)
            self.assertEqual(receiver.get(ANDROID + "targetActivity"), ".MainActivity")
            self.assertEqual(receiver.get(ANDROID + "exported"), "true")

    def test_only_scoped_verified_https_link_can_return_from_camp(self):
        root = Path(__file__).resolve().parents[2]
        application = ElementTree.parse(root / "apps/android/app/src/main/AndroidManifest.xml").getroot().find("application")
        links = [
            (component, intent)
            for component in list(application)
            for intent in component.findall("intent-filter")
            if any(data.get(ANDROID + "scheme") == "https" for data in intent.findall("data"))
        ]
        self.assertEqual(len(links), 1)
        activity, intent = links[0]
        self.assertEqual(activity.get(ANDROID + "name"), ".MainActivity")
        self.assertEqual(activity.get(ANDROID + "exported"), "true")
        self.assertEqual(intent.get(ANDROID + "autoVerify"), "true")
        self.assertEqual([node.get(ANDROID + "name") for node in intent.findall("action")], ["android.intent.action.VIEW"])
        self.assertEqual({node.get(ANDROID + "name") for node in intent.findall("category")},
                         {"android.intent.category.DEFAULT", "android.intent.category.BROWSABLE"})
        self.assertEqual([node.attrib for node in intent.findall("data")], [{
            ANDROID + "scheme": "https", ANDROID + "host": "camp.trollm.im", ANDROID + "path": "/auth/android",
        }])


if __name__ == "__main__":
    unittest.main()
