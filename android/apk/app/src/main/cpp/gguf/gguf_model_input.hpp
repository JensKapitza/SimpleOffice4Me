// SPDX-License-Identifier: GPL-3.0-or-later
#ifndef SIMPLEOFFICE_GGUF_MODEL_INPUT_HPP
#define SIMPLEOFFICE_GGUF_MODEL_INPUT_HPP

#include "gguf_descriptor_preflight.hpp"
#include "gguf_inference_stop.hpp"
#include "gguf_memory_admission.hpp"
#include "gguf_readonly_file.hpp"

namespace simpleoffice::gguf {
inline constexpr std::uint64_t minimum_model_reserve = 256ULL * 1024 * 1024;

// The caller must retain the verified immutable source and exclusive use of its
// shared offset. A successful admission is not a reservation or engine validation.
inline ReadonlyFile open_model_input(int fd, std::uint64_t expected_bytes,
        std::uint64_t maximum_bytes, std::uint64_t available_bytes,
        std::uint64_t reserve_bytes, std::uint64_t working_bytes,
        const InferenceStop& stop) noexcept {
    if (stop.stopped() || reserve_bytes < minimum_model_reserve
            || !admits_model_memory(expected_bytes, available_bytes, reserve_bytes, working_bytes)) return {};
    auto file = borrow_model_file(fd, expected_bytes, maximum_bytes);
    if (!file || !admits_descriptor_header(fileno(file.get()), expected_bytes, maximum_bytes)
            || stop.stopped()) return {};
    return file;
}
} // namespace simpleoffice::gguf
#endif // SIMPLEOFFICE_GGUF_MODEL_INPUT_HPP
