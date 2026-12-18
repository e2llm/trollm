# Linux container runtime notices

The Flow Review and Linux desktop images use the Chainguard Wolfi
`glibc-dynamic` runtime, pinned to the following OCI image index.

```text
docker.io/chainguard/glibc-dynamic:latest@sha256:1b4cf2ab0f4b5757fa656026cc2aec75a823fd535f22aca7dc55249ffc3ed4d2
```

The index identifies Linux amd64
`sha256:466ac9f72ee62eb2c2f69a6a7d85e0c4e7adc1dc19da912cdccfdbf78e874f05`
and Linux arm64
`sha256:ca4b777fb43d0ea29bb345bc204e9f146d2699aa15f685e7c3df677365c66e88`.
Flow Review uses amd64. Desktop uses amd64 and arm64.

The image retains Wolfi package records and vendor SPDX documents under
`/usr/lib/apk/db/installed` and `/var/lib/db/sbom/`. These identify the
actual packaged components. The following GNU runtime packages have their
own licenses, including copyright held by the Free Software Foundation and
other contributors.

| Package | Wolfi version | Image | Declared license |
| --- | --- | --- | --- |
| glibc-2.44, glibc-2.44-locale-posix, ld-linux-2.44 | 2.44-r37 | Both | LGPL-2.1-or-later |
| libgcc | 16.2.0-r5 | Both | GPL-3.0-or-later WITH GCC-exception-3.1 |
| libstdc++ | 16.2.0-r5 | Both | GPL-3.0-or-later WITH GCC-exception-3.1 |
| libgomp | 16.2.0-r5 | Desktop | GPL-3.0-or-later WITH GCC-exception-3.1 |

## GNU C Library

The GNU C Library provides the C runtime, dynamic loader and POSIX locale
data. Its declared license is the GNU Lesser General Public License,
version 2.1 or later. The accompanying GNU license texts are in
[glibc/COPYING.LIB](glibc/COPYING.LIB) and [glibc/COPYING](glibc/COPYING).

The retained amd64 and arm64 SPDX documents identify source commit
`130a7a71ac164a3f1027acd4f0448eb77f903423` in the vendor's GNU tools source
repository. The download location is the same for both architectures.

- [Vendor source archive](https://tarballs.cgr.dev/g/9390037ac2ec26cf74ce7c6709d852e0ce67205355e04fbdb9b9549f47a5bb40-130a7a71ac164a3f1027acd4f0448eb77f903423.tar.gz)
- [Source revision](https://gitlab.com/gnutools/glibc/-/tree/130a7a71ac164a3f1027acd4f0448eb77f903423)
- [Wolfi packaging sources](https://github.com/wolfi-dev/os) and [GNU C Library project](https://www.gnu.org/software/libc/)

The vendor SPDX recipe identifiers are `glibc-2.44.yaml` in
`chainguard-dev/stereo`, revision
`12ae35c1b9d839ea17986168e48399a1a116b8ea` for amd64 and
`22e61f793c542d7233cdfed2001508deabf5feaa` for arm64.

## GCC runtime libraries

libgcc supplies compiler runtime helpers and libstdc++ provides the GNU
C++ library. The desktop additionally uses libgomp, the GNU parallel
programming library. The package records declare GNU GPL version 3 or
later with the GCC Runtime Library Exception, version 3.1.
Read the [GPL](gcc/COPYING3) and [runtime exception](gcc/COPYING.RUNTIME)
together. The GCC distribution also supplies the earlier
[GPL](gcc/COPYING), [LGPL 2.1](gcc/COPYING.LIB) and
[LGPL 3](gcc/COPYING3.LIB) license texts.

The retained libgcc and libstdc++ SPDX documents identify GCC source
release `releases/gcc-16.2.0`, commit
`78d4ac73dd391005b895a6148cd9831e28e1208b`, and vendor recipe
`gcc.yaml` in `chainguard-dev/stereo` at
`80acf1077f43d24ba99bb8e06a972aa6a9d2d5ed` for both architectures.
The two official Wolfi libgomp packages declare the same GCC origin,
version and recipe commit.

- [Vendor source archive](https://tarballs.cgr.dev/g/dc3e72361e36d33e861a0662815d63a4f1b8578521cc6935343a4aa87327bdec-78d4ac73dd391005b895a6148cd9831e28e1208b.tar.gz)
- [Source revision](https://gitlab.com/gnutools/gcc/-/tree/78d4ac73dd391005b895a6148cd9831e28e1208b)
- [Wolfi GCC packaging](https://github.com/wolfi-dev/os/blob/main/gcc.yaml) and [GNU Compiler Collection project](https://gcc.gnu.org/)

The desktop uses the official architecture-specific Wolfi libgomp APK.
The build verifies a pinned SHA-256 and installs the exact version against
the signed Wolfi package index.

| Architecture | APK | SHA-256 |
| --- | --- | --- |
| x86_64 | [libgomp-16.2.0-r5.apk](https://packages.wolfi.dev/os/x86_64/libgomp-16.2.0-r5.apk) | `d1cf18494250b3abb6c3bc6b4e12c9b11a512ff7c3e32ed1a2cb2300cae77dd6` |
| aarch64 | [libgomp-16.2.0-r5.apk](https://packages.wolfi.dev/os/aarch64/libgomp-16.2.0-r5.apk) | `149b5901b943882fd9a5192127549e31a4af6ad7504944f358187d1e322dd65b` |

## Source verification

We retrieved the two source archives linked above from the download
locations in the packaged SPDX documents. The license files here are
verbatim copies from those archives. For glibc, `COPYING.LIB` contains
the text of its target `COPYING.LESSERv2`, and `COPYING` contains
`COPYINGv2`. See the [glibc notices](glibc/LICENSES) for the individual
third-party attributions. The release packages retain their own metadata
and the [GPL version 3](glibc/COPYINGv3) is included as well.

| Source archive | SHA-256 |
| --- | --- |
| GNU C Library | `2fa8d90d1faf9b9f27907a076e4fc60190b93a9e001a59be520b131fc16010f7` |
| GNU Compiler Collection | `ae0f30c47b74b1354f959d5315eea1b15488a213484b1c8926b3e08f869e635b` |
