// SPDX-License-Identifier: GPL-3.0-or-later
// Bridge for the pinned OHF-Voice Piper v1.8.0 C API.
// JNI is intentionally not exposed to the WebView: the embedded Python
// server invokes this ABI for authenticated, existing local speech actions.
#include "piper.h"

#include <algorithm>
#include <array>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <memory>
#include <mutex>

namespace {
constexpr int kMaxInputBytes = 16 * 1024;
constexpr size_t kMaxSamples = (32 * 1024 * 1024 - 44) / 2;
constexpr int kMaxChunks = 4096;
std::mutex g_synthesis_mutex;
using EmitPcm = int (*)(int, const uint8_t *, size_t);
using IsStopped = int (*)();
}

extern "C" __attribute__((visibility("default")))
int simpleoffice_piper_abi() {
    return std::strcmp(piper_version(), "1.8.0") == 0 ? 1 : 0;
}

extern "C" __attribute__((visibility("default")))
int simpleoffice_piper_render(const char *text, const char *model,
                              const char *config, const char *espeak_data,
                              EmitPcm emit, IsStopped stopped) {
    if (!text || !model || !config || !espeak_data || !emit || !stopped ||
        strnlen(text, kMaxInputBytes + 1) > kMaxInputBytes || stopped()) {
        return 0;
    }
    // eSpeak keeps process-wide state. Never run two models concurrently.
    std::unique_lock lock(g_synthesis_mutex, std::try_to_lock);
    if (!lock.owns_lock()) return 0;

    // Always prevent C++ exceptions from reaching the Python/ctypes caller.
    try {
        std::unique_ptr<piper_synthesizer, decltype(&piper_free)> synth(
            piper_create(model, config, espeak_data), &piper_free);
        if (!synth || stopped() ||
            piper_synthesize_start(synth.get(), text, nullptr) != PIPER_OK) {
            return 0;
        }
        size_t samples = 0;
        for (int i = 0; i < kMaxChunks && !stopped(); ++i) {
            piper_audio_chunk chunk{};
            const int result = piper_synthesize_next(synth.get(), &chunk);
            if ((result != PIPER_OK && result != PIPER_DONE) || stopped() ||
                chunk.num_samples > kMaxSamples - samples ||
                (chunk.num_samples && !chunk.samples) ||
                chunk.sample_rate < 8000 || chunk.sample_rate > 48000) {
                return 0;
            }
            samples += chunk.num_samples;
            std::array<uint8_t, 8192> pcm{};
            for (size_t base = 0; base < chunk.num_samples;) {
                const size_t count = std::min(pcm.size() / 2, chunk.num_samples - base);
                for (size_t k = 0; k < count; ++k) {
                    const float value = chunk.samples[base + k];
                    if (!std::isfinite(value)) return 0;
                    const auto sample = static_cast<uint16_t>(static_cast<int16_t>(
                        std::clamp(value, -1.0f, 1.0f) * 32767.0f));
                    pcm[k * 2] = static_cast<uint8_t>(sample);
                    pcm[k * 2 + 1] = static_cast<uint8_t>(sample >> 8);
                }
                if (stopped() || !emit(chunk.sample_rate, pcm.data(), count * 2)) return 0;
                base += count;
            }
            // The final call can be PIPER_DONE with real samples; emit them first.
            if (result == PIPER_DONE) return samples != 0 && !stopped();
        }
    } catch (...) {
        return 0;
    }
    return 0;
}
