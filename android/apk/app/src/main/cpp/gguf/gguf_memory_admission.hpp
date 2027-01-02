// SPDX-License-Identifier: GPL-3.0-or-later
#ifndef SIMPLEOFFICE_GGUF_MEMORY_ADMISSION_HPP
#define SIMPLEOFFICE_GGUF_MEMORY_ADMISSION_HPP

#include <cstdint>

namespace simpleoffice::gguf {
// Admission only, not a reservation or an upper bound on engine allocations.
// A trusted caller supplies the non-model allowance and protected RAM reserve.
// Never derive either allowance from untrusted GGUF metadata.
constexpr bool admits_model_memory(std::uint64_t model_bytes,
                                  std::uint64_t available_bytes,
                                  std::uint64_t protected_bytes,
                                  std::uint64_t working_bytes) noexcept {
    if (model_bytes == 0 || working_bytes == 0 || protected_bytes == 0
            || available_bytes < protected_bytes) return false;
    const auto budget = available_bytes - protected_bytes;
    return working_bytes <= budget && model_bytes <= budget - working_bytes;
}
} // namespace simpleoffice::gguf
#endif // SIMPLEOFFICE_GGUF_MEMORY_ADMISSION_HPP
