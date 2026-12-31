// SPDX-License-Identifier: GPL-3.0-or-later
#include "gguf_cpu_model.hpp"
#include "gguf_jni_text.hpp"
#include "gguf_request_gate.hpp"
#include "gguf_text_decode.hpp"

namespace {
using namespace simpleoffice::gguf;
RequestGate gate;
constexpr std::uint64_t maximum_model_bytes = 8ULL * 1024 * 1024 * 1024;

struct Backend {
    Backend() { llama_backend_init(); }
    ~Backend() { llama_backend_free(); }
};

jbyteArray infer(JNIEnv* env, jint fd, std::uint64_t bytes, std::uint64_t maximum,
        std::uint64_t available, std::uint64_t reserve, std::uint64_t working,
        const TextRequest& request, std::string_view prompt, InferenceStop& stop) {
    // Reject resource limits and a pre-canceled request even before backend init.
    if (stop.stopped() || reserve < minimum_model_reserve || bytes < 24 || bytes > maximum
            || !admits_model_memory(bytes, available, reserve, working)) return nullptr;
    Backend backend;
    auto model = CpuTextModel::load(fd, bytes, maximum, available, reserve, working, stop);
    if (!model) return nullptr;
    const auto tokens = tokenize_text(llama_model_get_vocab(model->get()), prompt, request, stop);
    const auto result = decode_text(model->get(), tokens, request, stop);
    return write_jni_text(env, result.bytes);
}
} // namespace

extern "C" JNIEXPORT jbyteArray JNICALL
Java_de_simpleoffice4me_android_gguf_GgufNativeInference_infer(JNIEnv* env, jclass,
        jlong id, jint fd, jlong bytes, jlong maximum, jlong available, jlong reserve,
        jlong working, jint context, jint output, jint threads, jlong timeout, jbyteArray input) {
    if (id <= 0 || fd < 0 || bytes <= 0 || maximum <= 0 || available <= 0 || reserve <= 0
            || working <= 0 || context <= 0 || output <= 0 || threads <= 0
            || static_cast<std::uint64_t>(maximum) > maximum_model_bytes) return nullptr;
    RequestGate::State state;
    try {
        const TextRequest request{static_cast<std::uint32_t>(context),
            static_cast<std::uint32_t>(output), static_cast<std::uint32_t>(threads)};
        std::string prompt;
        if (!read_jni_prompt(env, input, request, prompt)) return nullptr;
        state = gate.begin(id, RequestGate::Duration(timeout));
        if (!state) return nullptr;
        // The helper destroys model, context and backend before releasing the gate.
        auto result = infer(env, fd, bytes, maximum, available, reserve, working, request, prompt, *state);
        if (!gate.finish(id, state)) {
            if (result) env->DeleteLocalRef(result);
            return nullptr;
        }
        return result;
    } catch (...) {
        if (state) gate.finish(id, state);
        return nullptr;
    }
}

extern "C" JNIEXPORT jboolean JNICALL
Java_de_simpleoffice4me_android_gguf_GgufNativeInference_cancel(JNIEnv*, jclass, jlong id) {
    try {
        return gate.cancel(id) ? JNI_TRUE : JNI_FALSE;
    } catch (...) {
        return JNI_FALSE;
    }
}
