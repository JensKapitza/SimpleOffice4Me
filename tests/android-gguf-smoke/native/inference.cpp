// SPDX-License-Identifier: GPL-3.0-or-later
// Deliberately test-only: known fixture, fixed local prompt, one CPU thread,
// no user data, provider/internet/tool path, no shipping JNI entry point.
#include "llama.h"
#include "../../../android/apk/app/src/main/cpp/gguf/gguf_readonly_file.hpp"

#include <cmath>
#include <cstdio>
#include <memory>
#include <stdexcept>
#include <string>
#include <vector>

namespace {
struct Backend {
    Backend() { llama_backend_init(); }
    ~Backend() { llama_backend_free(); }
};

void require(bool condition) {
    if (!condition) throw std::runtime_error("GGUF native acceptance failed");
}

void load_batch(llama_batch_ext* batch, const llama_token* tokens, int n, llama_pos start) {
    llama_batch_ext_clear(batch);
    for (int i = 0; i < n; ++i) {
        const auto index = llama_batch_ext_add_token(batch, 0, tokens[i]);
        const llama_pos pos = start + i;
        require(index >= 0 && llama_batch_ext_set_pos(batch, index, &pos));
        if (i == n - 1) require(llama_batch_ext_set_output_logits(batch, index, true));
    }
}

constexpr std::uint64_t fixture_max = 16 * 1024 * 1024;

std::string infer_fixture(int descriptor, std::uint64_t expected_bytes) {
    auto file = simpleoffice::gguf::borrow_model_file(descriptor, expected_bytes, fixture_max);
    require(file != nullptr);
    Backend backend;
    auto model_params = llama_model_default_params();
    model_params.n_gpu_layers = 0;
    // The tiny acceptance fixture exercises descriptor loading, not mmap alignment.
    model_params.load_mode = LLAMA_LOAD_MODE_NONE;
    std::unique_ptr<llama_model, decltype(&llama_model_free)> model(
        llama_model_load_from_file_ptr(file.get(), model_params), llama_model_free);
    require(model && !llama_model_has_encoder(model.get()) && llama_model_has_decoder(model.get()));
    const auto* vocab = llama_model_get_vocab(model.get());
    require(vocab && llama_vocab_n_tokens(vocab) == 512);
    constexpr char prompt[] = "One day, Lily";
    const auto prompt_size = -llama_tokenize(vocab, prompt, sizeof(prompt) - 1, nullptr, 0, true, true);
    require(prompt_size > 0 && prompt_size <= 24);
    std::vector<llama_token> prompt_tokens(static_cast<std::size_t>(prompt_size));
    require(llama_tokenize(vocab, prompt, sizeof(prompt) - 1, prompt_tokens.data(), prompt_size, true, true) == prompt_size);
    auto params = llama_context_default_params();
    params.n_ctx = 64;
    params.n_batch = 32;
    params.n_ubatch = 32;
    params.n_seq_max = 1;
    params.n_threads = 1;
    params.n_threads_batch = 1;
    params.offload_kqv = false;
    params.op_offload = false;
    params.no_perf = true;
    std::unique_ptr<llama_context, decltype(&llama_free)> ctx(llama_init_from_model(model.get(), params), llama_free);
    require(ctx != nullptr);
    std::unique_ptr<llama_batch_ext, decltype(&llama_batch_ext_free)> batch(llama_batch_ext_init(ctx.get()), llama_batch_ext_free);
    std::unique_ptr<llama_sampler, decltype(&llama_sampler_free)> sampler(llama_sampler_init_greedy(), llama_sampler_free);
    require(batch && sampler);
    load_batch(batch.get(), prompt_tokens.data(), prompt_size, 0);
    llama_pos position = prompt_size;
    std::string ids;
    std::string hex;
    constexpr char alphabet[] = "0123456789abcdef";
    for (int i = 0; i < 8; ++i) {
        require(llama_process(ctx.get(), LLAMA_PROCESS_TYPE_DECODE, batch.get()) == 0);
        const auto token = llama_sampler_sample(sampler.get(), ctx.get(), -1);
        require(token >= 0 && token < 512);
        const auto* logits = llama_get_logits_ith(ctx.get(), -1);
        require(logits && std::isfinite(logits[token]));
        if (llama_vocab_is_eog(vocab, token)) break;
        char piece[128];
        const auto size = llama_token_to_piece(vocab, token, piece, sizeof(piece), 0, false);
        require(size >= 0 && size <= static_cast<int>(sizeof(piece)));
        if (!ids.empty()) ids += ',';
        ids += std::to_string(token);
        for (int j = 0; j < size; ++j) {
            const auto value = static_cast<unsigned char>(piece[j]);
            hex += alphabet[value >> 4];
            hex += alphabet[value & 15];
        }
        load_batch(batch.get(), &token, 1, position++);
    }
    require(!ids.empty() && !hex.empty()); // No echoed prompt or fake empty output.
    return "tokens=" + ids + ";hex=" + hex;
}
} // namespace

#if defined(__ANDROID__)
#include <jni.h>
#if !defined(__aarch64__)
#error Android GGUF test must compile actual AArch64 code
#endif
extern "C" JNIEXPORT jstring JNICALL
Java_de_simpleoffice4me_ggufsmoke_GgufAcceptance_nativeInfer(JNIEnv* env, jclass, jint descriptor, jlong bytes) {
    if (bytes <= 0) return nullptr;
    try {
        const auto output = infer_fixture(descriptor, static_cast<std::uint64_t>(bytes));
        return env->NewStringUTF(output.c_str());
    } catch (...) {
        // Fixed failure only; no path or model logs are returned.
        return nullptr;
    }
}
#else
int main(int argc, char** argv) {
    if (argc != 2) return 2;
    try {
        simpleoffice::gguf::ReadonlyFile source(std::fopen(argv[1], "rb"));
        require(source != nullptr);
        struct stat info{};
        const int descriptor = fileno(source.get());
        require(fstat(descriptor, &info) == 0 && info.st_size > 0);
        const auto output = infer_fixture(descriptor, static_cast<std::uint64_t>(info.st_size));
        std::printf("%s\n", output.c_str());
        return 0;
    } catch (...) {
        std::fprintf(stderr, "GGUF host acceptance failed\n");
        return 1;
    }
}
#endif
