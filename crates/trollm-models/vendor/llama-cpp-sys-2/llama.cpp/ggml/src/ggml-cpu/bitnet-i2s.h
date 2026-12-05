#pragma once

#include "ggml-cpu-impl.h"

size_t ggml_bitnet_i2s_work_size(const struct ggml_tensor * dst);
void ggml_compute_forward_bitnet_i2s(const struct ggml_compute_params * params, struct ggml_tensor * dst);
