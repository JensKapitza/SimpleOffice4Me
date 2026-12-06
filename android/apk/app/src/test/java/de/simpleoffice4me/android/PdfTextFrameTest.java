package de.simpleoffice4me.android;

import static org.junit.Assert.assertArrayEquals;
import static org.junit.Assert.fail;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.DataOutputStream;
import java.io.IOException;
import java.util.Arrays;

import org.junit.Test;

public class PdfTextFrameTest {
    private static String[] read(byte[] bytes) throws IOException {
        return PdfTextFrame.read(new ByteArrayInputStream(bytes));
    }

    private static byte[] frame(int status, String text) throws IOException {
        ByteArrayOutputStream bytes = new ByteArrayOutputStream();
        PdfTextFrame.write(new DataOutputStream(bytes), status, text);
        return bytes.toByteArray();
    }

    private static byte[] raw(int magic, int status, int length, byte... payload) throws IOException {
        ByteArrayOutputStream bytes = new ByteArrayOutputStream();
        DataOutputStream output = new DataOutputStream(bytes);
        output.writeInt(magic);
        output.writeInt(status);
        output.writeInt(length);
        output.write(payload);
        return bytes.toByteArray();
    }

    private static void rejects(byte[] bytes) throws IOException {
        try {
            read(bytes);
            fail("Malformed text frame accepted");
        } catch (IOException expected) {
            // No partial result may escape the reader.
        }
    }

    @Test public void acceptsEmptyUnicodeAndExactByteLimit() throws IOException {
        assertArrayEquals(new String[]{"ok", ""}, read(frame(0, "")));
        assertArrayEquals(new String[]{"ok", "Text ä 😀"}, read(frame(0, "Text ä 😀")));
        char[] chars = new char[PdfTextFrame.MAX_BYTES / 2];
        Arrays.fill(chars, 'ä');
        String maximum = new String(chars);
        assertArrayEquals(new String[]{"ok", maximum}, read(frame(0, maximum)));
        assertArrayEquals(new String[]{"too_much_text", ""}, read(frame(0, maximum + "x")));
        assertArrayEquals(new String[]{"invalid_page", ""}, read(frame(1, "")));
    }

    @Test public void rejectsWrongMagicStatusSizeUtf8TruncationAndTrailingData() throws IOException {
        int magic = 0x534f5431;
        rejects(raw(0, 0, 0));
        rejects(raw(magic, 4, 0));
        rejects(raw(magic, 0, -1));
        rejects(raw(magic, 0, PdfTextFrame.MAX_BYTES + 1));
        rejects(raw(magic, 1, 1, (byte) 65));
        rejects(raw(magic, 0, 2, (byte) 65));
        rejects(raw(magic, 0, 0, (byte) 65));
        rejects(raw(magic, 0, 1, (byte) 0xff));
    }
}
