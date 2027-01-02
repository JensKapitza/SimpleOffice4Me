// SPDX-License-Identifier: GPL-3.0-or-later
#include "gguf_memory_admission.hpp"
#include <cassert>
#include <cstdio>
#include <limits>

using simpleoffice::gguf::admits_model_memory;

int main() {
    constexpr auto max = std::numeric_limits<std::uint64_t>::max();
    assert(admits_model_memory(10, 100, 60, 30));
    assert(!admits_model_memory(11, 100, 60, 30));
    assert(!admits_model_memory(10, 99, 60, 30));
    assert(!admits_model_memory(10, 59, 60, 30));
    assert(!admits_model_memory(10, 60, 60, 30));
    assert(!admits_model_memory(10, 89, 60, 30));
    assert(!admits_model_memory(0, 100, 60, 30));
    assert(!admits_model_memory(10, 100, 0, 30));
    assert(!admits_model_memory(10, 100, 60, 0));
    assert(!admits_model_memory(max, max, 1, 1));
    assert(!admits_model_memory(1, max, max, max));
    assert(admits_model_memory(max - 2, max, 1, 1));
    std::puts("PASS GGUF memory admission (12 boundary cases)");
}
