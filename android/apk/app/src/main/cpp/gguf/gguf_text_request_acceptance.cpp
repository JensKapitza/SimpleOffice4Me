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
    std::cout << "PASS 23 bounded text-request checks\n";
}
