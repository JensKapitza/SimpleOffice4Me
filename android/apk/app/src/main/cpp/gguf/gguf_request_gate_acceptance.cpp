// SPDX-License-Identifier: GPL-3.0-or-later
#include "gguf_request_gate.hpp"

#include <cassert>
#include <cstdio>
#include <thread>

using simpleoffice::gguf::RequestGate;
using namespace std::chrono_literals;

int main() {
    RequestGate gate;
    assert(!gate.begin(0, 1s));
    assert(!gate.begin(-1, 1s));
    assert(!gate.begin(1, 0ms));
    assert(!gate.begin(1, -1ms));
    assert(!gate.begin(1, 300001ms));
    auto first = gate.begin(1, 300000ms);
    assert(first && !first->stopped());
    assert(!gate.begin(2, 1s));
    assert(!gate.cancel(2));
    assert(!gate.finish(1, {}));
    assert(!gate.begin(2, 1s));
    std::thread cancel([&] { assert(gate.cancel(1)); });
    cancel.join();
    assert(first->stopped());
    assert(!gate.finish(1, first));
    assert(!gate.cancel(1));
    assert(!gate.begin(1, 1s));
    auto second = gate.begin(2, 30s);
    assert(second && !second->stopped());
    assert(!gate.cancel(1));
    assert(!gate.finish(2, first));
    assert(!gate.finish(1, first));
    assert(!gate.begin(3, 1s));
    assert(gate.finish(2, second));
    assert(!gate.cancel(2));
    auto expired = gate.begin(3, 1ms);
    assert(expired);
    while (!expired->stopped()) std::this_thread::yield();
    assert(!gate.finish(3, expired));
    // Simultaneous admission: exactly one worker may enter the native backend.
    RequestGate parallel;
    RequestGate::State left, right;
    std::thread a([&] { left = parallel.begin(1, 30s); });
    std::thread b([&] { right = parallel.begin(2, 30s); });
    a.join();
    b.join();
    assert(static_cast<bool>(left) != static_cast<bool>(right));
    assert(left ? parallel.finish(1, left) : parallel.finish(2, right));
    std::puts("PASS GGUF request admission, cancellation, deadline and completion ownership");
}
