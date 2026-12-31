// SPDX-License-Identifier: GPL-3.0-or-later
#ifndef SIMPLEOFFICE_GGUF_JNI_TEXT_HPP
#define SIMPLEOFFICE_GGUF_JNI_TEXT_HPP

#include "gguf_text_request.hpp"
#include <jni.h>
#include <string>

namespace simpleoffice::gguf {
// Transfer standard UTF-8 bytes, never JNI modified UTF-8. A failed read
// leaves the caller's output unchanged; reject size before allocating.
inline bool read_jni_prompt(JNIEnv* env, jbyteArray input, const TextRequest& request,
                            std::string& output) {
    if (!input || !request.valid() || env->ExceptionCheck()) return false;
    const auto size = env->GetArrayLength(input);
    if (size <= 0 || static_cast<std::size_t>(size) > TextRequest::max_prompt_bytes) return false;
    std::string candidate(static_cast<std::size_t>(size), '\0');
    env->GetByteArrayRegion(input, 0, size, reinterpret_cast<jbyte*>(candidate.data()));
    if (env->ExceptionCheck() || !request.admits_prompt(candidate)) return false;
    output.swap(candidate);
    return true;
}

inline jbyteArray write_jni_text(JNIEnv* env, std::string_view output) {
    if (env->ExceptionCheck() || !TextRequest::admits_output(output)) return nullptr;
    const auto size = static_cast<jsize>(output.size());
    auto result = env->NewByteArray(size);
    if (!result || env->ExceptionCheck()) return nullptr;
    if (size != 0) {
        env->SetByteArrayRegion(result, 0, size, reinterpret_cast<const jbyte*>(output.data()));
        if (env->ExceptionCheck()) {
            env->DeleteLocalRef(result);
            return nullptr;
        }
    }
    return result;
}
} // namespace simpleoffice::gguf
#endif // SIMPLEOFFICE_GGUF_JNI_TEXT_HPP
