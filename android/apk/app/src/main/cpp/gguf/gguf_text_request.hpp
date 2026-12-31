// SPDX-License-Identifier: GPL-3.0-or-later
#ifndef SIMPLEOFFICE_GGUF_TEXT_REQUEST_HPP
#define SIMPLEOFFICE_GGUF_TEXT_REQUEST_HPP

#include <cstddef>
#include <cstdint>
#include <string_view>

namespace simpleoffice::gguf {
// Conservative CPU text-only limits, not an estimate of native model memory.
struct TextRequest {
    static constexpr std::size_t max_prompt_bytes = 16 * 1024;
    static constexpr std::size_t max_output_bytes = 64 * 1024;
    static constexpr std::size_t max_piece_bytes = 4096;
    std::uint32_t context_tokens;
    std::uint32_t output_tokens;
    std::uint32_t threads;

    constexpr bool valid() const noexcept {
        return context_tokens >= 32 && context_tokens <= 2048
            && output_tokens > 0 && output_tokens <= 256 && output_tokens < context_tokens
            && threads > 0 && threads <= 4;
    }
    constexpr bool admits_prompt(std::string_view prompt) const noexcept {
        return valid() && !prompt.empty() && prompt.size() <= max_prompt_bytes
            && prompt.find('\0') == std::string_view::npos;
    }
    // llama_tokenize reports a negative required count. Check it before negation
    // (including INT32_MIN) and before allocating the token vector.
    constexpr bool admits_token_count(std::int32_t required) const noexcept {
        return valid() && required < 0
            && required >= -static_cast<std::int32_t>(context_tokens - output_tokens);
    }
    static constexpr bool admits_piece(std::size_t written, std::int32_t piece) noexcept {
        return written <= max_output_bytes && piece >= 0
            && static_cast<std::size_t>(piece) <= max_piece_bytes
            && static_cast<std::size_t>(piece) <= max_output_bytes - written;
    }
};
} // namespace simpleoffice::gguf
#endif // SIMPLEOFFICE_GGUF_TEXT_REQUEST_HPP
