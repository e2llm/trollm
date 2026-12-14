# Sourced by the desktop build stages. All targets use a portable CPU baseline.
desktop_host=$(dpkg --print-architecture)
desktop_arch=${TARGETARCH:-$desktop_host}
case "$desktop_arch" in
    amd64)
        desktop_target=x86_64-unknown-linux-gnu
        desktop_triplet=x86_64-linux-gnu
        desktop_loader=ld-linux-x86-64.so.2
        export RUSTFLAGS="-C target-cpu=x86-64"
        export GGML_SSE42=OFF GGML_AVX=OFF GGML_AVX2=OFF GGML_AVX512=OFF
        export GGML_BMI2=OFF GGML_FMA=OFF GGML_F16C=OFF
        ;;
    arm64)
        desktop_target=aarch64-unknown-linux-gnu
        desktop_triplet=aarch64-linux-gnu
        desktop_loader=ld-linux-aarch64.so.1
        ;;
    *) echo "Unsupported desktop architecture: $desktop_arch" >&2; exit 1 ;;
esac
if [ "$desktop_arch" != "$desktop_host" ]; then
    if [ "$desktop_host/$desktop_arch" != amd64/arm64 ]; then
        echo "Use a native builder for $desktop_arch on $desktop_host." >&2
        exit 1
    fi
    export CC_aarch64_unknown_linux_gnu=aarch64-linux-gnu-gcc
    export CXX_aarch64_unknown_linux_gnu=aarch64-linux-gnu-g++
    export CARGO_TARGET_AARCH64_UNKNOWN_LINUX_GNU_LINKER=aarch64-linux-gnu-gcc
fi
