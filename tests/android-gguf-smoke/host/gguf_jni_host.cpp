// SPDX-License-Identifier: GPL-3.0-or-later
#include "gguf_jni_text.hpp"

extern "C" JNIEXPORT jbyteArray JNICALL
Java_GgufJniTextAcceptance_roundTrip(JNIEnv* env, jclass, jbyteArray input) {
    try {
        std::string value = "unchanged";
        if (!simpleoffice::gguf::read_jni_prompt(env, input, {64, 8, 1}, value)) {
            if (value != "unchanged") env->FatalError("Failed read changed output");
            return nullptr;
        }
        return simpleoffice::gguf::write_jni_text(env, value);
    } catch (...) {
        return nullptr;
    }
}

extern "C" JNIEXPORT jbyteArray JNICALL
Java_GgufJniTextAcceptance_output(JNIEnv* env, jclass, jint mode) {
    try {
        switch (mode) {
        case 0: return simpleoffice::gguf::write_jni_text(env, "");
        case 1: return simpleoffice::gguf::write_jni_text(env, std::string(65536, 'a'));
        case 2: return simpleoffice::gguf::write_jni_text(env, std::string(65537, 'a'));
        case 3: return simpleoffice::gguf::write_jni_text(env, "\xed\xa0\x80");
        default: return simpleoffice::gguf::write_jni_text(env, std::string("a\0b", 3));
        }
    } catch (...) {
        return nullptr;
    }
}
