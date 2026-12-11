#!/usr/bin/env bash
# Rebuild the bitmap icons used by APK previewers from the same art as the adaptive icon.
set -euo pipefail
root=$(cd -- "$(dirname -- "$0")/../.." && pwd)
res="$root/apps/android/app/src/main/res"
art="$res/drawable-nodpi/trollm_fuzz.webp"
digest=$(sha256sum "$art" | cut -d ' ' -f 1)
board=$(sed -n 's/.*<color name="launcher_board">\(#[[:xdigit:]]\{6\}\)<\/color>.*/\1/p' "$res/values/colors.xml")
test -n "$board"

for entry in mdpi:48 hdpi:72 xhdpi:96 xxhdpi:144 xxxhdpi:192; do
    density=${entry%:*}
    size=${entry#*:}
    mkdir -p "$res/mipmap-$density"
    magick -size 432x432 xc:none -fill "$board" -draw 'roundrectangle 5,5 426,426 90,90' \
        \( "$art" -resize 372x372 \) -gravity center -composite -resize "${size}x${size}" \
        -set comment "source-sha256=$digest" -define png:exclude-chunks=date,time,exif,iCCP \
        "PNG32:$res/mipmap-$density/ic_launcher.png"
done
