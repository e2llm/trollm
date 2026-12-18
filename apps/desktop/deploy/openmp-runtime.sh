#!/bin/sh
# Fetch only in the build stage. Stage the target packages without executing
# any of their code, including for the ARM64 build on an amd64 runner.
set -eu

version=16.2.0-r5
case "$2" in
    amd64|x86_64)
        arch=x86_64
        digest=d1cf18494250b3abb6c3bc6b4e12c9b11a512ff7c3e32ed1a2cb2300cae77dd6
        ;;
    arm64|aarch64)
        arch=aarch64
        digest=149b5901b943882fd9a5192127549e31a4af6ad7504944f358187d1e322dd65b
        ;;
    *) echo "Unsupported runtime architecture: $2" >&2; exit 1 ;;
esac
package="libgomp-$version.apk"

case "$1" in
    fetch)
        mkdir -p "/out/wolfi/$arch"
        cd "/out/wolfi/$arch"
        for name in APKINDEX.tar.gz "$package"; do
            curl --fail --silent --show-error --retry 3 --location --proto '=https' \
                --max-time 120 --max-filesize 33554432 --output "$name" \
                "https://packages.wolfi.dev/os/$arch/$name"
        done
        echo "$digest  $package" | sha256sum -c -
        ;;
    stage)
        test "$(cat /stage/etc/apk/arch)" = "$arch"
        echo "$digest  /repo/$arch/$package" | sha256sum -c -
        # Preserve the complete glibc-dynamic inventory. Trust only the
        # official Wolfi key from the pinned build image for this addition.
        key=/etc/apk/keys/wolfi-signing.rsa.pub
        echo "f0031424cf46f7db780ce63a45f0fd6aa6f85f601e6bb3b7a91fe3d4d5b7d2cc  $key" | sha256sum -c -
        mkdir -p /stage/etc/apk/keys /stage/var/cache/apk /stage/var/lib/apk /stage/var/log /stage/tmp
        cp "$key" /stage/etc/apk/keys/
        echo /repo > /stage/etc/apk/repositories
        ln -s usr/lib /stage/lib
        db=usr/lib/apk/db/installed
        grep -Fx "libgcc=$version" /stage/etc/apk/world
        grep -Fx "libstdc++=$version" /stage/etc/apk/world
        grep '^P:' "/stage/$db" > /tmp/before
        echo P:libgomp >> /tmp/before
        sort /tmp/before > /tmp/expected
        # apk authenticates the index and verifies the referenced package.
        apk --root /stage --arch "$arch" --no-network --no-cache --no-scripts --initdb \
            add "libgomp=$version"
        grep '^P:' "/stage/$db" | sort > /tmp/installed
        cmp /tmp/expected /tmp/installed
        test -L /stage/usr/lib/libgomp.so.1
        test -f /stage/usr/lib/libgomp.so.1
        sbom="var/lib/db/sbom/libgomp-$version.spdx.json"
        test -s "/stage/$sbom"

        # Only the package payload, updated inventory and private volume
        # cross this boundary. The builder's keys and local repository stay here.
        out=/out/runtime-root
        mkdir -p "$out/etc/apk" "$out/usr/lib/apk/db" "$out/var/lib/db/sbom"
        cp -a /stage/usr/lib/libgomp.so.1* "$out/usr/lib/"
        cp "/stage/$db" "$out/$db"
        cp "/stage/$sbom" "$out/$sbom"
        cp /stage/etc/apk/world "$out/etc/apk/"
        mkdir -m 0700 "$out/data"
        chown 10001:10001 "$out/data"
        test "$(stat -c '%u:%g:%a' "$out/data")" = 10001:10001:700
        ;;
    *) echo "Expected fetch or stage" >&2; exit 1 ;;
esac
