// SPDX-License-Identifier: GPL-3.0-or-later
#include "gguf_text_request.hpp"
#include <cassert>
#include <climits>
#include <iostream>
#include <string>

using simpleoffice::gguf::TextRequest;
int main() {
    constexpr TextRequest limits{64, 8, 1};
    assert(limits.valid());
    assert((!TextRequest{31, 8, 1}.valid()));
    assert((!TextRequest{2049, 8, 1}.valid()));
    assert((!TextRequest{64, 0, 1}.valid()));
    assert((!TextRequest{64, 64, 1}.valid()));
    assert((!TextRequest{512, 257, 1}.valid()));
    assert((!TextRequest{64, 8, 0}.valid()));
    assert((!TextRequest{64, 8, 5}.valid()));
    assert(limits.admits_prompt("One day, Lily"));
    assert(!limits.admits_prompt(""));
    assert(!limits.admits_prompt(std::string("x\0y", 3)));
    assert(limits.admits_prompt(std::string(TextRequest::max_prompt_bytes, 'x')));
    assert(!limits.admits_prompt(std::string(TextRequest::max_prompt_bytes + 1, 'x')));
    assert(limits.admits_token_count(-56));
    assert(!limits.admits_token_count(-57));
    assert(!limits.admits_token_count(INT32_MIN));
    assert(!limits.admits_token_count(0));
    assert(!limits.admits_token_count(1));
    assert(TextRequest::admits_piece(TextRequest::max_output_bytes - 1, 1));
    assert(!TextRequest::admits_piece(TextRequest::max_output_bytes - 1, 2));
    assert(!TextRequest::admits_piece(0, -1));
    assert(!TextRequest::admits_piece(0, TextRequest::max_piece_bytes + 1));
    assert(!TextRequest::admits_piece(SIZE_MAX, 0));
    const std::string good[] = {"abc", "\xc2\x80", "\xdf\xbf", "\xe0\xa0\x80", "\xed\x9f\xbf",
        "\xee\x80\x80", "\xef\xbf\xbf", "\xf0\x90\x80\x80", "\xf4\x8f\xbf\xbf", "\xc3\xa4 \xf0\x9f\x98\x80"};
    const std::string bad[] = {"\x80", "\xc0\x80", "\xc1\xbf", "\xc2", "\xc2x", "\xe0\x9f\xbf",
        "\xed\xa0\x80", "\xed\xbf\xbf", "\xe2\x82", "\xf0\x8f\xbf\xbf", "\xf4\x90\x80\x80",
        "\xf5\x80\x80\x80", "\xff", std::string("x\0y", 3)};
    for (const auto& value : good) {
        assert(limits.admits_prompt(value));
        assert(TextRequest::admits_output(value));
    }
    for (const auto& value : bad) {
        assert(!limits.admits_prompt(value));
        assert(!TextRequest::admits_output(value));
    }
    std::string assembled = "\xf0\x9f";
    assert(!TextRequest::admits_output(assembled));
    assembled += "\x98\x80";
    assert(TextRequest::admits_output(assembled));
    assert(TextRequest::admits_output(""));
    assert(TextRequest::admits_output(std::string(TextRequest::max_output_bytes, 'x')));
    assert(!TextRequest::admits_output(std::string(TextRequest::max_output_bytes + 1, 'x')));
    std::cout << "PASS 76 bounded text-request and UTF-8 checks\n";
}
