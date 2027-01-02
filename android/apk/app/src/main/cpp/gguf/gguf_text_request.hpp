// SPDX-License-Identifier: GPL-3.0-or-later
#ifndef SIMPLEOFFICE_GGUF_TEXT_REQUEST_HPP
#define SIMPLEOFFICE_GGUF_TEXT_REQUEST_HPP

#include <cstddef>
#include <cstdint>
#include <string_view>

namespace simpleoffice::gguf {
// Strict standard UTF-8 scalar values; reject NUL at the text boundary.
constexpr bool valid_text_utf8(std::string_view text) noexcept {
    for (std::size_t i = 0; i < text.size();) {
        const auto first = static_cast<unsigned char>(text[i++]);
        if (first == 0) return false;
        if (first <= 0x7f) continue;
        if (first < 0xc2 || first > 0xf4) return false;
        const unsigned remaining = first <= 0xdf ? 1 : first <= 0xef ? 2 : 3;
        if (text.size() - i < remaining) return false;
        const auto second = static_cast<unsigned char>(text[i]);
        if ((first == 0xe0 && second < 0xa0) || (first == 0xed && second >= 0xa0)
            || (first == 0xf0 && second < 0x90) || (first == 0xf4 && second >= 0x90)) return false;
        for (unsigned j = 0; j < remaining; ++j) {
            const auto next = static_cast<unsigned char>(text[i++]);
            if (next < 0x80 || next > 0xbf) return false;
        }
    }
    return true;
}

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
            && valid_text_utf8(prompt);
    }
    static constexpr bool admits_output(std::string_view output) noexcept {
        return output.size() <= max_output_bytes && valid_text_utf8(output);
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
