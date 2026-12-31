// SPDX-License-Identifier: GPL-3.0-or-later
#ifndef SIMPLEOFFICE_GGUF_INFERENCE_STOP_HPP
#define SIMPLEOFFICE_GGUF_INFERENCE_STOP_HPP

#include <atomic>
#include <chrono>

namespace simpleoffice::gguf {
// One state per native request, owned until model/context callbacks are released.
// This is cooperative: it cannot interrupt a blocked parser or native allocation.
class InferenceStop final {
public:
    using Clock = std::chrono::steady_clock;
    explicit InferenceStop(Clock::time_point deadline) noexcept : deadline_(deadline) {}

    void request() noexcept { canceled_.store(true, std::memory_order_relaxed); }
    bool stopped() const noexcept {
        return canceled_.load(std::memory_order_relaxed) || Clock::now() >= deadline_;
    }
    static bool continue_loading(float, void* state) noexcept {
        return state && !static_cast<InferenceStop*>(state)->stopped();
    }
    static bool abort_decode(void* state) noexcept {
        return !state || static_cast<InferenceStop*>(state)->stopped();
    }
private:
    const Clock::time_point deadline_;
    std::atomic<bool> canceled_{false};
};
} // namespace simpleoffice::gguf
#endif // SIMPLEOFFICE_GGUF_INFERENCE_STOP_HPP
