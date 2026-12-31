// SPDX-License-Identifier: GPL-3.0-or-later
#ifndef SIMPLEOFFICE_GGUF_CPU_MODEL_HPP
#define SIMPLEOFFICE_GGUF_CPU_MODEL_HPP

#include "gguf_model_input.hpp"
#include "llama.h"
#include <utility>

namespace simpleoffice::gguf {
// The caller owns a single initialized backend for the entire model lifetime
// and serializes access. No native handle or filename is exposed to the UI.
class CpuTextModel final {
    using Model = std::unique_ptr<llama_model, decltype(&llama_model_free)>;
    ReadonlyFile input_; // Destroy after the engine model, including on failure.
    Model model_;
    CpuTextModel(ReadonlyFile input, Model model) noexcept
        : input_(std::move(input)), model_(std::move(model)) {}
public:
    CpuTextModel(const CpuTextModel&) = delete;
    CpuTextModel& operator=(const CpuTextModel&) = delete;

    // The verified source and stop state stay alive for the model lifetime.
    // All entry paths pass the same descriptor, RAM and deadline checks.
    static std::unique_ptr<CpuTextModel> load(int fd, std::uint64_t expected_bytes,
            std::uint64_t maximum_bytes, std::uint64_t available_bytes,
            std::uint64_t reserve_bytes, std::uint64_t working_bytes, InferenceStop& stop) {
        auto input = open_model_input(fd, expected_bytes, maximum_bytes, available_bytes,
                                      reserve_bytes, working_bytes, stop);
        if (!input || stop.stopped()) return {};
        auto params = llama_model_default_params();
        params.n_gpu_layers = 0;
        params.load_mode = LLAMA_LOAD_MODE_NONE;
        params.progress_callback = InferenceStop::continue_loading;
        params.progress_callback_user_data = &stop;
        Model model(llama_model_load_from_file_ptr(input.get(), params), llama_model_free);
        if (!model || stop.stopped() || llama_model_has_encoder(model.get())
                || !llama_model_has_decoder(model.get())) return {};
        return std::unique_ptr<CpuTextModel>(new CpuTextModel(std::move(input), std::move(model)));
    }

    llama_model* get() const noexcept { return model_.get(); }
};
} // namespace simpleoffice::gguf
#endif // SIMPLEOFFICE_GGUF_CPU_MODEL_HPP
