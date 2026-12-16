// SPDX-License-Identifier: GPL-3.0-or-later
#include <cstddef>
#include <cstdint>
#include <cstdio>

extern "C" int simpleoffice_piper_abi();
extern "C" int simpleoffice_piper_render(const char *, const char *, const char *,
    const char *, int (*)(int, const uint8_t *, size_t), int (*)());

namespace {
size_t bytes;
size_t audible;
int emit(int rate, const uint8_t *pcm, size_t count) {
    if (rate != 22050 || !pcm || count % 2) return 0;
    bytes += count;
    for (size_t i = 0; i < count; i += 2) {
        const int packed = pcm[i] | (pcm[i + 1] << 8);
        const int sample = packed > 32767 ? packed - 65536 : packed;
        if (sample < -64 || sample > 64) ++audible;
    }
    return 1;
}
int active() { return 0; }
int stopped() { return 1; }
}

int main(int argc, char **argv) {
    if (argc != 4 || simpleoffice_piper_abi() != 1) return 1;
    if (simpleoffice_piper_render("Abbrechen.", argv[1], argv[2], argv[3], emit, stopped)) return 2;
    if (bytes != 0) return 3;
    // Two successive calls exercise creation/termination of global eSpeak state.
    for (int i = 0; i < 2; ++i) {
        bytes = 0;
        audible = 0;
        if (!simpleoffice_piper_render(
                "Das ist ein Test. Wir sprechen offline.",
                argv[1], argv[2], argv[3], emit, active)
                || bytes < 22050 || audible < 1000) return 4;
        std::printf("Piper native PCM: %zu bytes; %zu audible samples\n", bytes, audible);
    }
    return 0;
}
