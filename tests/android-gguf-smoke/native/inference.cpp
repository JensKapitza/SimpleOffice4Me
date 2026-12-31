// SPDX-License-Identifier: GPL-3.0-or-later
// Deliberately test-only: known fixture, fixed local prompt, one CPU thread,
// no user data, provider/internet/tool path, no shipping JNI entry point.
#include "llama.h"
#include "../../../android/apk/app/src/main/cpp/gguf/gguf_descriptor_preflight.hpp"
#include "../../../android/apk/app/src/main/cpp/gguf/gguf_inference_stop.hpp"
#include "../../../android/apk/app/src/main/cpp/gguf/gguf_memory_admission.hpp"
#include "../../../android/apk/app/src/main/cpp/gguf/gguf_readonly_file.hpp"
#include "../../../android/apk/app/src/main/cpp/gguf/gguf_text_decode.hpp"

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

constexpr std::uint64_t fixture_max = 16 * 1024 * 1024;
// Test-only allowance for this small, fixed fixture; not a general model estimate.
constexpr std::uint64_t fixture_working_bytes = 128ULL * 1024 * 1024;
constexpr std::uint64_t minimum_reserve = 256ULL * 1024 * 1024;
using simpleoffice::gguf::InferenceStop;
using simpleoffice::gguf::TextRequest;
using simpleoffice::gguf::load_text_batch;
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
    load_text_batch(batch.get(), prompt.data(), static_cast<int>(prompt.size()), 0);
    require(llama_process(ctx.get(), LLAMA_PROCESS_TYPE_DECODE, batch.get()) == 2 && stop.stopped());
    // Discard the aborted context; do not reuse potentially partial KV state.
}

std::string infer_fixture(int descriptor, std::uint64_t expected_bytes,
                          std::uint64_t available_bytes, std::uint64_t reserve_bytes, std::string_view prompt) {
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
    constexpr TextRequest request{64, 8, 1};
    const auto prompt_tokens = simpleoffice::gguf::tokenize_text(vocab, prompt, request, stop);
    require(!prompt_tokens.empty() && prompt_tokens.size() <= 24);
    verify_decode_cancel(model.get(), simpleoffice::gguf::text_context_params(request), prompt_tokens);
    // Exercise multiple native prompt batches in the same shared generation path.
    std::vector<llama_token> long_prompt;
    while (long_prompt.size() <= 32) {
        long_prompt.insert(long_prompt.end(), prompt_tokens.begin(), prompt_tokens.end());
    }
    require(long_prompt.size() <= request.context_tokens - request.output_tokens);
    const auto long_result = simpleoffice::gguf::decode_text(model.get(), long_prompt, request, stop);
    require(long_result.tokens.size() <= request.output_tokens);
    // Reject a context that cannot leave room for the requested output.
    bool rejected = false;
    try {
        simpleoffice::gguf::decode_text(model.get(), long_prompt, TextRequest{32, 8, 1}, stop);
    } catch (const std::runtime_error&) {
        rejected = true;
    }
    require(rejected && !stop.stopped());
    const auto result = simpleoffice::gguf::decode_text(model.get(), prompt_tokens, request, stop);
    require(!result.tokens.empty() && !result.bytes.empty());
    std::string ids;
    std::string hex;
    constexpr char alphabet[] = "0123456789abcdef";
    for (const auto token : result.tokens) {
        if (!ids.empty()) ids += ',';
        ids += std::to_string(token);
    }
    for (const unsigned char value : result.bytes) {
        hex += alphabet[value >> 4];
        hex += alphabet[value & 15];
    }
    return "tokens=" + ids + ";hex=" + hex;
}
} // namespace

#if defined(__ANDROID__)
#include "../../../android/apk/app/src/main/cpp/gguf/gguf_jni_text.hpp"
#if !defined(__aarch64__)
#error Android GGUF test must compile actual AArch64 code
#endif
extern "C" JNIEXPORT jbyteArray JNICALL
Java_de_simpleoffice4me_ggufsmoke_GgufAcceptance_nativeInfer(JNIEnv* env, jclass, jint descriptor, jlong bytes,
                                                           jlong available, jlong reserve, jbyteArray prompt_bytes) {
    if (bytes <= 0 || available <= 0 || reserve <= 0) return nullptr;
    try {
        std::string prompt;
        if (!simpleoffice::gguf::read_jni_prompt(env, prompt_bytes, {64, 8, 1}, prompt)) return nullptr;
        const auto output = infer_fixture(descriptor, static_cast<std::uint64_t>(bytes),
                                          static_cast<std::uint64_t>(available), static_cast<std::uint64_t>(reserve), prompt);
        return simpleoffice::gguf::write_jni_text(env, output);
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
                                          512ULL * 1024 * 1024, minimum_reserve, "One day, Lily");
        std::printf("%s\n", output.c_str());
        return 0;
    } catch (...) {
        std::fprintf(stderr, "GGUF host acceptance failed\n");
        return 1;
    }
}
#endif
