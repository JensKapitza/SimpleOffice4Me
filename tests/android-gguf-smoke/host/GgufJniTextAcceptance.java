// SPDX-License-Identifier: GPL-3.0-or-later
import java.nio.charset.StandardCharsets;
import java.util.Arrays;

public final class GgufJniTextAcceptance {
    private static native byte[] roundTrip(byte[] input);
    private static native byte[] output(int mode);

    private static void require(boolean value) {
        if (!value) throw new AssertionError("JNI UTF-8 boundary failed");
    }

    public static void main(String[] args) {
        System.load(args[0]);
        for (String text : new String[]{"ASCII", "\u00e4\u4e2d\ud83d\ude00", "a".repeat(16384)}) {
            byte[] expected = text.getBytes(StandardCharsets.UTF_8);
            require(Arrays.equals(expected, roundTrip(expected)));
        }
        for (byte[] bad : new byte[][]{null, {}, {0}, {(byte) 0xc0, (byte) 0x80},
                {(byte) 0xed, (byte) 0xa0, (byte) 0x80}, {(byte) 0xf0, (byte) 0x9f},
                "a".repeat(16385).getBytes(StandardCharsets.UTF_8)}) {
            require(roundTrip(bad) == null);
        }
        require(output(0).length == 0);
        require(output(1).length == 65536);
        require(output(2) == null);
        require(output(3) == null);
        require(output(4) == null);
        System.out.println("PASS 15 real JVM/JNI UTF-8 boundary checks");
    }
}
