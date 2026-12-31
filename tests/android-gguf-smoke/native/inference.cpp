// SPDX-License-Identifier: GPL-3.0-or-later
// Deliberately test-only: known fixture, fixed local prompt, one CPU thread,
// no user data, provider/internet/tool path, no shipping JNI entry point.
#include "llama.h"
#include "../../../android/apk/app/src/main/cpp/gguf/gguf_descriptor_preflight.hpp"
#include "../../../android/apk/app/src/main/cpp/gguf/gguf_inference_stop.hpp"
#include "../../../android/apk/app/src/main/cpp/gguf/gguf_memory_admission.hpp"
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
// Test-only allowance for this small, fixed fixture; not a general model estimate.
constexpr std::uint64_t fixture_working_bytes = 128ULL * 1024 * 1024;
constexpr std::uint64_t minimum_reserve = 256ULL * 1024 * 1024;
using simpleoffice::gguf::InferenceStop;
using namespace std::chrono_literals;

// Deterministic cancellation at a real engine callback, not a mock result.
void verify_load_cancel(std::FILE* file, llama_model_params params) {
    InferenceStop stop(InferenceStop::Clock::now() + 5min);
    params.progress_callback = [](float progress, void* data) {
        static_cast<InferenceStop*>(data)->request();
        return InferenceStop::continue_loading(progress, data);
    };
    params.progress_callback_user_data = &stop;
    std::unique_ptr<llama_model, decltype(&llama_model_free)> rejected(
        llama_model_load_from_file_ptr(file, params), llama_model_free);
    require(stop.stopped() && !rejected);
    require(std::fseek(file, 0, SEEK_SET) == 0);
}

void verify_decode_cancel(llama_model* model, llama_context_params params,
                          const std::vector<llama_token>& prompt) {
    InferenceStop stop(InferenceStop::Clock::now() + 5min);
    params.abort_callback = [](void* data) {
        static_cast<InferenceStop*>(data)->request();
        return InferenceStop::abort_decode(data);
    };
    params.abort_callback_data = &stop;
    std::unique_ptr<llama_context, decltype(&llama_free)> ctx(
        llama_init_from_model(model, params), llama_free);
    require(ctx != nullptr);
    std::unique_ptr<llama_batch_ext, decltype(&llama_batch_ext_free)> batch(
        llama_batch_ext_init(ctx.get()), llama_batch_ext_free);
    require(batch != nullptr);
    load_batch(batch.get(), prompt.data(), static_cast<int>(prompt.size()), 0);
    require(llama_process(ctx.get(), LLAMA_PROCESS_TYPE_DECODE, batch.get()) == 2 && stop.stopped());
    // Discard the aborted context; do not reuse potentially partial KV state.
}

std::string infer_fixture(int descriptor, std::uint64_t expected_bytes,
                          std::uint64_t available_bytes, std::uint64_t reserve_bytes) {
    require(reserve_bytes >= minimum_reserve && simpleoffice::gguf::admits_model_memory(
        expected_bytes, available_bytes, reserve_bytes, fixture_working_bytes));
    auto file = simpleoffice::gguf::borrow_model_file(descriptor, expected_bytes, fixture_max);
    require(file && simpleoffice::gguf::admits_descriptor_header(
        fileno(file.get()), expected_bytes, fixture_max));
    Backend backend;
    auto model_params = llama_model_default_params();
    model_params.n_gpu_layers = 0;
    // The tiny acceptance fixture exercises descriptor loading, not mmap alignment.
    model_params.load_mode = LLAMA_LOAD_MODE_NONE;
    verify_load_cancel(file.get(), model_params);
    InferenceStop stop(InferenceStop::Clock::now() + 5min);
    model_params.progress_callback = InferenceStop::continue_loading;
    model_params.progress_callback_user_data = &stop;
    std::unique_ptr<llama_model, decltype(&llama_model_free)> model(
        llama_model_load_from_file_ptr(file.get(), model_params), llama_model_free);
    require(!stop.stopped() && model && !llama_model_has_encoder(model.get()) && llama_model_has_decoder(model.get()));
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
    verify_decode_cancel(model.get(), params, prompt_tokens);
    params.abort_callback = InferenceStop::abort_decode;
    params.abort_callback_data = &stop;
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
        require(!stop.stopped());
        require(llama_process(ctx.get(), LLAMA_PROCESS_TYPE_DECODE, batch.get()) == 0 && !stop.stopped());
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
    require(!stop.stopped() && !ids.empty() && !hex.empty()); // No echoed prompt or fake empty output.
    return "tokens=" + ids + ";hex=" + hex;
}
} // namespace

#if defined(__ANDROID__)
#include <jni.h>
#if !defined(__aarch64__)
#error Android GGUF test must compile actual AArch64 code
#endif
extern "C" JNIEXPORT jstring JNICALL
Java_de_simpleoffice4me_ggufsmoke_GgufAcceptance_nativeInfer(JNIEnv* env, jclass, jint descriptor, jlong bytes,
                                                           jlong available, jlong reserve) {
    if (bytes <= 0 || available <= 0 || reserve <= 0) return nullptr;
    try {
        const auto output = infer_fixture(descriptor, static_cast<std::uint64_t>(bytes),
                                          static_cast<std::uint64_t>(available), static_cast<std::uint64_t>(reserve));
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
        // The host fixture exercises a fixed synthetic admission budget, not host RAM detection.
        const auto output = infer_fixture(descriptor, static_cast<std::uint64_t>(info.st_size),
                                          512ULL * 1024 * 1024, minimum_reserve);
        std::printf("%s\n", output.c_str());
        return 0;
    } catch (...) {
        std::fprintf(stderr, "GGUF host acceptance failed\n");
        return 1;
    }
}
#endif
