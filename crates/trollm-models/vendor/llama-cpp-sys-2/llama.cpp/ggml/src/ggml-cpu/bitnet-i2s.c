// CPU inference for the file layout of Microsoft's BitNet b1.58 2B4T I2_S GGUF.
// Each byte packs four ternary values spaced 32 columns apart on disk, on every CPU.
#include "bitnet-i2s.h"
#include "ggml-cpu.h"

#include <math.h>
#include <stdint.h>
#include <string.h>

size_t ggml_bitnet_i2s_work_size(const struct ggml_tensor * dst) {
    const struct ggml_tensor * activations = dst->src[1];
    return ggml_nrows(activations) * (activations->ne[0] + sizeof(float));
}

static size_t row_offset(const struct ggml_tensor * t, int64_t row) {
    const int64_t plane = row / t->ne[1];
    return (row % t->ne[1]) * t->nb[1] + (plane % t->ne[2]) * t->nb[2] + (plane / t->ne[2]) * t->nb[3];
}

static float quantize_activations(const float * x, int8_t * out, int64_t n, float weight_scale) {
    float amax = 0.0f;
    for (int64_t i = 0; i < n; ++i) {
        amax = fmaxf(amax, fabsf(x[i]));
    }
    if (amax == 0.0f) {
        memset(out, 0, n);
        return 0.0f;
    }
    const float multiplier = 127.0f / amax;
    for (int64_t i = 0; i < n; ++i) {
        out[i] = (int8_t) roundf(x[i] * multiplier);
    }
    return weight_scale / multiplier;
}

static int32_t dot_i2s_i8(const uint8_t * packed, const int8_t * activation, int64_t n) {
    int32_t dot = 0;
    for (int64_t i = 0; i < n; i += 128) {
        for (int j = 0; j < 32; ++j) {
            const uint8_t b = packed[j];
            dot += ((b >> 6) - 1)       * activation[j]
                + (((b >> 4) & 3) - 1) * activation[j + 32]
                + (((b >> 2) & 3) - 1) * activation[j + 64]
                + (( b       & 3) - 1) * activation[j + 96];
        }
        packed += 32;
        activation += 128;
    }
    return dot;
}

void ggml_compute_forward_bitnet_i2s(const struct ggml_compute_params * params, struct ggml_tensor * dst) {
    const struct ggml_tensor * w = dst->src[0];
    const struct ggml_tensor * x = dst->src[1];
    const int64_t k = w->ne[0], m = w->ne[1], tokens = ggml_nrows(x);
    GGML_ASSERT(w->type == GGML_TYPE_I2_S && ggml_is_matrix(w) && ggml_is_contiguous(w) && k % 128 == 0);
    GGML_ASSERT(x->type == GGML_TYPE_F32 && x->ne[0] == k && x->nb[0] == sizeof(float));
    GGML_ASSERT(dst->type == GGML_TYPE_F32 && dst->ne[0] == m && dst->nb[0] == sizeof(float));
    GGML_ASSERT(params->wsize >= ggml_bitnet_i2s_work_size(dst));

    int8_t * quantized = params->wdata;
    float * scales = (float *) (quantized + tokens * k);
    const uint8_t * packed = w->data;
    float weight_scale;
    memcpy(&weight_scale, packed + m * w->nb[1], sizeof(weight_scale));

    for (int64_t t = params->ith; t < tokens; t += params->nth) {
        const float * input = (const float *) ((const char *) x->data + row_offset(x, t));
        scales[t] = quantize_activations(input, quantized + t * k, k, weight_scale);
    }
    ggml_barrier(params->threadpool);

    const int64_t start = m * params->ith / params->nth;
    const int64_t end = m * (params->ith + 1) / params->nth;
    for (int64_t t = 0; t < tokens; ++t) {
        float * output = (float *) ((char *) dst->data + row_offset(dst, t));
        for (int64_t row = start; row < end; ++row) {
            const int32_t dot = dot_i2s_i8(packed + row * w->nb[1], quantized + t * k, k);
            output[row] = (float) dot * scales[t];
        }
    }
}
