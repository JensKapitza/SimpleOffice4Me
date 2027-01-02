// SPDX-License-Identifier: GPL-3.0-or-later
import de.simpleoffice4me.android.gguf.GgufTextCodec;
import java.nio.charset.CharacterCodingException;
import java.nio.charset.StandardCharsets;
import java.util.Arrays;

public final class GgufTextCodecAcceptance {
    private static int checks;

    private static void require(boolean value) {
        if (!value) throw new AssertionError("GGUF Java text contract failed");
        checks++;
    }

    private static void rejectPrompt(String text) throws Exception {
        try {
            GgufTextCodec.encodePrompt(text);
        } catch (CharacterCodingException expected) {
            checks++;
            return;
        }
        throw new AssertionError("Invalid prompt accepted");
    }

    private static void rejectOutput(byte[] bytes) throws Exception {
        try {
            GgufTextCodec.decodeOutput(bytes);
        } catch (CharacterCodingException expected) {
            checks++;
            return;
        }
        throw new AssertionError("Invalid output accepted");
    }

    public static void main(String[] args) throws Exception {
        for (String text : new String[]{"ASCII", "\u00e4\u4e2d\ud83d\ude00", "a".repeat(16384),
                "\u00e4".repeat(8192), "\ud83d\ude00".repeat(4096)}) {
            byte[] encoded = GgufTextCodec.encodePrompt(text);
            require(Arrays.equals(encoded, text.getBytes(StandardCharsets.UTF_8)));
            require(text.equals(GgufTextCodec.decodeOutput(encoded)));
        }
        for (String text : new String[]{null, "", "\0", "x\0y", "\ud800", "\udc00", "a".repeat(16385),
                "\u00e4".repeat(8193), "\ud83d\ude00".repeat(4097)}) rejectPrompt(text);
        require(GgufTextCodec.decodeOutput(new byte[0]).isEmpty());
        require(GgufTextCodec.decodeOutput("\ud83d\ude00".repeat(16384).getBytes(StandardCharsets.UTF_8))
                .equals("\ud83d\ude00".repeat(16384)));
        for (byte[] bytes : new byte[][]{null, {0}, {(byte) 0xc0, (byte) 0x80},
                {(byte) 0xed, (byte) 0xa0, (byte) 0x80}, {(byte) 0xf0, (byte) 0x9f},
                {(byte) 0xff}, "a".repeat(65537).getBytes(StandardCharsets.UTF_8)}) rejectOutput(bytes);
        System.out.println("PASS " + checks + " strict Java UTF-8 boundary checks");
    }
}
