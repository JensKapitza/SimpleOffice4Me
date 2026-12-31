// SPDX-License-Identifier: GPL-3.0-or-later
#include "gguf_inference_stop.hpp"
#include <cassert>
#include <cstdio>
#include <thread>

using simpleoffice::gguf::InferenceStop;

int main() {
    using namespace std::chrono_literals;
    const auto now = InferenceStop::Clock::now();
    InferenceStop active(now + 1h);
    assert(InferenceStop::continue_loading(0.5f, &active));
    assert(!InferenceStop::abort_decode(&active));
    std::thread cancel([&active] { active.request(); });
    cancel.join();
    assert(!InferenceStop::continue_loading(0.5f, &active));
    assert(InferenceStop::abort_decode(&active));
    InferenceStop expired(now - 1s);
    assert(!InferenceStop::continue_loading(0.0f, &expired));
    assert(InferenceStop::abort_decode(&expired));
    assert(!InferenceStop::continue_loading(0.0f, nullptr));
    assert(InferenceStop::abort_decode(nullptr));
    InferenceStop next(now + 1h);
    assert(!next.stopped());
    std::puts("PASS GGUF cooperative cancellation, deadline and request isolation");
}
