// Standalone greedy comparison for Microsoft's pinned reference and the pilot.
#include "ggml-backend.h"
#include "llama.h"

#include <algorithm>
#include <cstdio>
#include <cstring>
#include <memory>
#include <string>
#include <vector>

int main(int argc, char ** argv) {
    if (argc != 3) {
        std::fprintf(stderr, "usage: bitnet-reference MODEL.gguf 'user message'\n");
        return 2;
    }
    ggml_backend_load_all();
    llama_backend_init();
    auto params = llama_model_default_params();
    params.n_gpu_layers = 0;
    llama_model_kv_override overrides[3] = {};
    std::strcpy(overrides[0].key, "tokenizer.ggml.pre");
    overrides[0].tag = LLAMA_KV_OVERRIDE_TYPE_STR;
    std::strcpy(overrides[0].val_str, "llama3");
    std::strcpy(overrides[1].key, "trollm.bitnet.i2_s");
    overrides[1].tag = LLAMA_KV_OVERRIDE_TYPE_BOOL;
    overrides[1].val_bool = true;
    params.kv_overrides = overrides;
    std::unique_ptr<llama_model, decltype(&llama_model_free)> model(
        llama_model_load_from_file(argv[1], params), llama_model_free);
    if (!model) return 3;
    auto vocab = llama_model_get_vocab(model.get());
    auto context_params = llama_context_default_params();
    context_params.n_ctx = 512;
    context_params.n_threads = context_params.n_threads_batch = 2;
    std::unique_ptr<llama_context, decltype(&llama_free)> context(
        llama_init_from_model(model.get(), context_params), llama_free);
    if (!context) return 4;

    const std::string prompt = std::string("User: ") + argv[2] + "<|eot_id|>Assistant: ";
    std::vector<llama_token> tokens(context_params.n_ctx);
    const int count = llama_tokenize(vocab, prompt.data(), prompt.size(), tokens.data(), tokens.size(), false, true);
    if (count <= 0 || count + 16 > int(context_params.n_ctx)) return 5;
    std::printf("prompt tokens");
    for (int i = 0; i < count; ++i) std::printf(" %d", tokens[i]);
    std::puts("");
    auto batch = llama_batch_get_one(tokens.data(), count);
    for (int i = 0; i < 16; ++i) {
        if (llama_decode(context.get(), batch) != 0) return 6;
        const float * logits = llama_get_logits_ith(context.get(), -1);
        const llama_token next = std::max_element(logits, logits + llama_vocab_n_tokens(vocab)) - logits;
        char piece[256];
        const int size = llama_token_to_piece(vocab, next, piece, sizeof(piece), 0, true);
        if (size < 0) return 7;
        std::printf("%d %.5f %.*s\n", next, logits[next], size, piece);
        if (llama_vocab_is_eog(vocab, next)) break;
        tokens[0] = next;
        batch = llama_batch_get_one(tokens.data(), 1);
    }
}
