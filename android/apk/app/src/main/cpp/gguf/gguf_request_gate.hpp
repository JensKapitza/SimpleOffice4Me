// SPDX-License-Identifier: GPL-3.0-or-later
#ifndef SIMPLEOFFICE_GGUF_REQUEST_GATE_HPP
#define SIMPLEOFFICE_GGUF_REQUEST_GATE_HPP

#include "gguf_inference_stop.hpp"
#include <cstdint>
#include <memory>
#include <mutex>

namespace simpleoffice::gguf {
// Process-local, single-engine admission. The worker keeps its state alive
// until all engine callbacks have been released. No reused IDs or stale cancel.
class RequestGate final {
public:
    using State = std::shared_ptr<InferenceStop>;
    using Duration = std::chrono::milliseconds;
    static constexpr Duration maximum_duration{300000};

    State begin(std::int64_t id, Duration duration) {
        std::lock_guard<std::mutex> lock(mutex_);
        if (active_ || id <= last_id_ || duration.count() <= 0 || duration > maximum_duration) return {};
        auto state = std::make_shared<InferenceStop>(InferenceStop::Clock::now() + duration);
        last_id_ = id;
        active_ = state;
        return state;
    }

    bool cancel(std::int64_t id) {
        std::lock_guard<std::mutex> lock(mutex_);
        if (!active_ || id != last_id_) return false;
        active_->request();
        return true;
    }

    // Linearize completion against cancellation. Call only after all native
    // model/context/backend objects are gone. Failed/stale completion cannot
    // release another request. A false result must never publish output.
    bool finish(std::int64_t id, const State& state) {
        std::lock_guard<std::mutex> lock(mutex_);
        if (!active_ || id != last_id_ || active_ != state) return false;
        const bool completed = !state->stopped();
        active_.reset();
        return completed;
    }
private:
    std::mutex mutex_;
    std::int64_t last_id_ = 0;
    State active_;
};
} // namespace simpleoffice::gguf
#endif // SIMPLEOFFICE_GGUF_REQUEST_GATE_HPP
