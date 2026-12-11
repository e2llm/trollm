# Android Sharesheet acceptance fixture

Build the synthetic sender and recipient using the installed API 36 platform
and build tools. The APK installs as com.trollm.acceptance.share with a local
fixture key. It needs no model, network permission or NDK.

~~~sh
bash scripts/android/share_acceptance/build.sh /tmp/trollm-share-fixture
~~~

Check the candidate's package, version, native ABI, APK digest and signer before
installation. Preserve an existing different signer by using an isolated
package. The fixture installer only installs the sender and recipient.

~~~sh
export ADB_SERVER_SOCKET=tcp:127.0.0.1:5037
adb -s emulator-5554 install /tmp/trollm-share-fixture/share-fixture.apk
adb -s emulator-5554 shell \
  'am start -n "com.trollm.acceptance.share/.ShareProbe\$Sender" --es fixture text --es target com.trollm.app'
~~~

The sender opens the Android chooser. Add **--ez direct true** to exercise
direct SEND delivery. The fixture's target argument accepts the ordinary and
diagnostic package names.

| Fixture | Expected observation |
| --- | --- |
| text | The editable field contains the synthetic passage. |
| url | The selected URL flow prefills the address. The plain text flow can also appear as a choice. |
| url-list | The URL field contains the address without the comment. |
| image, audio, pdf | A file flow presents the MIME, size and SHA-256. Before importing such a flow, image exercises the no-match screen. |
| multi | The inspector receives three unique items despite overlapping stream extras and ClipData. |
| mismatch | The sender's type disagrees with the provider's type. |
| bad-header | A grant with the advertised PNG type reaches staging, then fails header verification. |
| ungranted | The sender supplies ClipData without a read grant. |
| oversize | The provider sends over 8 MiB through a pipe of unknown length. |

For a completed text-report round trip, generate a synthetic bundle and pin.
Use it only with the stub APK in an isolated app store. The marker file is
test data for the stub, so it cannot run a real model.

~~~sh
python3 scripts/android/share_acceptance/bundle.py /tmp/trollm-share-bundles
adb -s emulator-5554 shell 'am start -n com.trollm.app/com.trollm.app.MainActivity'
adb -s emulator-5554 shell 'run-as com.trollm.app mkdir -p files/trollm/models'
adb -s emulator-5554 shell -T \
  "run-as com.trollm.app sh -c 'set -C; cat > files/trollm/models/acceptance.gguf'" \
  < /tmp/trollm-share-bundles/acceptance.gguf
~~~

Import **android-share-text-fixture.tar** through **Manage flows**. Send the
text fixture and choose **Synthetic share report**. Confirm the input stays
editable and the stub answer appears after Start. Choose **Share result** and
**Trollm acceptance recipient** to verify the report.

Install **Inspect shared files** from the linked example and share the
synthetic items. Verify the form and confirm zero new run folders before Start
after cold and warm delivery, rotation, cancellation and duplicate delivery.
**Start run** produces the exact inventory without a model or remote
connection. Choose **Share file-inventory** and **Trollm acceptance recipient**
in the system chooser. The fixture keeps only the text-stub status or file
MIME, byte count and SHA-256. It accepts text only when it matches the
deterministic stub response.
[Flow sharing guide](../../../docs/ANDROID-FLOW-SHARING.md)

~~~sh
adb -s emulator-5554 shell run-as com.trollm.acceptance.share cat files/receipt.json
~~~

Tap **Synthetic file received** to reopen the granted URI while the recipient
still holds it. Compare the result after a subsequent explicit Start in
trollm. For operator acceptance, use an isolated installation and an authorized
device screen lock. Check remaining on the selected bundle through notifications
and process restart, a clean input after **Start another**, and the screen-lock
prompt on **Owner exit**. Record package, APK and source identity with the
outcome. Use only synthetic data in the receipt.
