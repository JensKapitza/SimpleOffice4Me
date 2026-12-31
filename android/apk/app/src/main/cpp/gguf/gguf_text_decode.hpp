// SPDX-License-Identifier: GPL-3.0-or-later
#ifndef SIMPLEOFFICE_GGUF_TEXT_DECODE_HPP
#define SIMPLEOFFICE_GGUF_TEXT_DECODE_HPP

#include "gguf_inference_stop.hpp"
#include "gguf_text_request.hpp"
#include "llama.h"

#include <algorithm>
#include <array>
#include <cmath>
#include <memory>
#include <stdexcept>
#include <string>
#include <vector>

namespace simpleoffice::gguf {
// The caller must own the verified immutable model, admit its memory separately,
// and keep the backend/model alive. No provider, network or JNI entry point here.
inline void require_text(bool condition) {
    if (!condition) throw std::runtime_error("GGUF text request failed");
}

inline std::vector<llama_token> tokenize_text(const llama_vocab* vocab,
        std::string_view prompt, const TextRequest& request, const InferenceStop& stop) {
    require_text(vocab && request.admits_prompt(prompt) && !stop.stopped());
    // Plain text input: do not interpret user-supplied special-token spelling.
    const auto length = static_cast<std::int32_t>(prompt.size());
    const auto required = llama_tokenize(vocab, prompt.data(), length, nullptr, 0, true, false);
    require_text(request.admits_token_count(required) && !stop.stopped());
    const auto count = -required;
    std::vector<llama_token> tokens(static_cast<std::size_t>(count));
    require_text(llama_tokenize(vocab, prompt.data(), length, tokens.data(), count, true, false) == count
        && !stop.stopped());
    return tokens;
}

inline llama_context_params text_context_params(const TextRequest& request) {
    require_text(request.valid());
    auto params = llama_context_default_params();
    params.n_ctx = request.context_tokens;
    params.n_batch = 32;
    params.n_ubatch = 32;
    params.n_seq_max = 1;
    params.n_threads = static_cast<std::int32_t>(request.threads);
    params.n_threads_batch = static_cast<std::int32_t>(request.threads);
    params.offload_kqv = false;
    params.op_offload = false;
    params.no_perf = true;
    return params;
}

inline void load_text_batch(llama_batch_ext* batch, const llama_token* tokens, int n, llama_pos start) {
    llama_batch_ext_clear(batch);
    for (int i = 0; i < n; ++i) {
        const auto index = llama_batch_ext_add_token(batch, 0, tokens[i]);
        const llama_pos pos = start + i;
        require_text(index >= 0 && llama_batch_ext_set_pos(batch, index, &pos));
        if (i == n - 1) require_text(llama_batch_ext_set_output_logits(batch, index, true));
    }
}

struct TextResult {
    std::vector<llama_token> tokens;
    std::string bytes; // Complete, validated standard UTF-8 (not JNI modified UTF-8).
};

// One bounded greedy request, one context. A canceled or failed request never
// returns partial text or reuses its possibly partial KV state.
inline TextResult decode_text(llama_model* model, const std::vector<llama_token>& prompt,
        const TextRequest& request, InferenceStop& stop) {
    require_text(model && request.valid() && !prompt.empty()
        && prompt.size() <= request.context_tokens - request.output_tokens && !stop.stopped());
    require_text(!llama_model_has_encoder(model) && llama_model_has_decoder(model));
    const auto* vocab = llama_model_get_vocab(model);
    require_text(vocab != nullptr);
    const auto vocab_size = llama_vocab_n_tokens(vocab);
    require_text(vocab_size > 0);
    for (const auto token : prompt) require_text(token >= 0 && token < vocab_size);
    auto params = text_context_params(request);
    params.abort_callback = InferenceStop::abort_decode;
    params.abort_callback_data = &stop;
    std::unique_ptr<llama_context, decltype(&llama_free)> ctx(llama_init_from_model(model, params), llama_free);
    require_text(ctx && !stop.stopped());
    std::unique_ptr<llama_batch_ext, decltype(&llama_batch_ext_free)> batch(
        llama_batch_ext_init(ctx.get()), llama_batch_ext_free);
    std::unique_ptr<llama_sampler, decltype(&llama_sampler_free)> sampler(llama_sampler_init_greedy(), llama_sampler_free);
    require_text(batch && sampler);
    llama_pos position = 0;
    for (std::size_t offset = 0; offset < prompt.size();) {
        require_text(!stop.stopped());
        const auto count = std::min<std::size_t>(params.n_batch, prompt.size() - offset);
        load_text_batch(batch.get(), prompt.data() + offset, static_cast<int>(count), position);
        require_text(llama_process(ctx.get(), LLAMA_PROCESS_TYPE_DECODE, batch.get()) == 0 && !stop.stopped());
        offset += count;
        position += static_cast<llama_pos>(count);
    }
    TextResult result;
    result.tokens.reserve(request.output_tokens);
    for (std::uint32_t i = 0; i < request.output_tokens; ++i) {
        require_text(!stop.stopped());
        const auto token = llama_sampler_sample(sampler.get(), ctx.get(), -1);
        require_text(token >= 0 && token < vocab_size);
        const auto* logits = llama_get_logits_ith(ctx.get(), -1);
        require_text(logits && std::isfinite(logits[token]));
        if (llama_vocab_is_eog(vocab, token)) break;
        std::array<char, TextRequest::max_piece_bytes> piece{};
        const auto size = llama_token_to_piece(vocab, token, piece.data(), static_cast<std::int32_t>(piece.size()), 0, false);
        require_text(TextRequest::admits_piece(result.bytes.size(), size));
        result.tokens.push_back(token);
        result.bytes.append(piece.data(), static_cast<std::size_t>(size));
        if (i + 1 < request.output_tokens) {
            load_text_batch(batch.get(), &token, 1, position++);
            require_text(llama_process(ctx.get(), LLAMA_PROCESS_TYPE_DECODE, batch.get()) == 0 && !stop.stopped());
        }
    }
    // Token pieces may split a code point; validate only the complete response.
    require_text(!stop.stopped() && TextRequest::admits_output(result.bytes));
    return result;
}
} // namespace simpleoffice::gguf
#endif // SIMPLEOFFICE_GGUF_TEXT_DECODE_HPP
