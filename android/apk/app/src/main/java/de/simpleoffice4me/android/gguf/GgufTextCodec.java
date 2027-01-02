// SPDX-License-Identifier: GPL-3.0-or-later
package de.simpleoffice4me.android.gguf;

import java.nio.ByteBuffer;
import java.nio.CharBuffer;
import java.nio.charset.CharacterCodingException;
import java.nio.charset.CodingErrorAction;
import java.nio.charset.StandardCharsets;

/** Strict, bounded Java text boundary matching the native GGUF request contract. */
public final class GgufTextCodec {
    private static final int MAX_PROMPT_BYTES = 16 * 1024;
    private static final int MAX_OUTPUT_BYTES = 64 * 1024;

    private GgufTextCodec() { }

    public static byte[] encodePrompt(String prompt) throws CharacterCodingException {
        // Every valid UTF-16 code unit needs at least one UTF-8 byte.
        if (prompt == null || prompt.isEmpty() || prompt.length() > MAX_PROMPT_BYTES
                || prompt.indexOf('\0') >= 0) {
            throw new CharacterCodingException();
        }
        ByteBuffer encoded = StandardCharsets.UTF_8.newEncoder()
                .onMalformedInput(CodingErrorAction.REPORT)
                .onUnmappableCharacter(CodingErrorAction.REPORT).encode(CharBuffer.wrap(prompt));
        if (encoded.remaining() > MAX_PROMPT_BYTES) throw new CharacterCodingException();
        byte[] bytes = new byte[encoded.remaining()];
        encoded.get(bytes);
        return bytes;
    }

    public static String decodeOutput(byte[] output) throws CharacterCodingException {
        if (output == null || output.length > MAX_OUTPUT_BYTES) throw new CharacterCodingException();
        String text = StandardCharsets.UTF_8.newDecoder()
                .onMalformedInput(CodingErrorAction.REPORT)
                .onUnmappableCharacter(CodingErrorAction.REPORT).decode(ByteBuffer.wrap(output)).toString();
        if (text.indexOf('\0') >= 0) throw new CharacterCodingException();
        return text;
    }
}
