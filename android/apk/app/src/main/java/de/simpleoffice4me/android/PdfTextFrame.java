package de.simpleoffice4me.android;

import java.io.DataInputStream;
import java.io.DataOutput;
import java.io.IOException;
import java.io.InputStream;
import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;

/** Bounded text-only response on the private PDF descriptor pipe. */
final class PdfTextFrame {
    static final int MAX_BYTES = 256 * 1024;
    static final int OK = 0;
    static final int INVALID_PAGE = 1;
    static final int TOO_LARGE = 2;
    private static final int MAGIC = 0x534f5431; // SOT1

    private PdfTextFrame() { }

    static void write(DataOutput output, int status, String text) throws IOException {
        if (status != OK && status != INVALID_PAGE && status != TOO_LARGE) {
            throw new IOException("Invalid PDF text status");
        }
        if (status != OK && !text.isEmpty()) throw new IOException("Unexpected PDF error content");
        byte[] bytes = new byte[0];
        if (status == OK) {
            if (text.length() > MAX_BYTES) status = TOO_LARGE;
            else {
                ByteBuffer encoded = StandardCharsets.UTF_8.newEncoder().encode(java.nio.CharBuffer.wrap(text));
                if (encoded.remaining() > MAX_BYTES) status = TOO_LARGE;
                else {
                    bytes = new byte[encoded.remaining()];
                    encoded.get(bytes);
                }
            }
        }
        output.writeInt(MAGIC);
        output.writeInt(status);
        output.writeInt(bytes.length);
        output.write(bytes);
    }

    static String[] read(InputStream input) throws IOException {
        DataInputStream stream = new DataInputStream(input);
        if (stream.readInt() != MAGIC) throw new IOException("Invalid PDF text framing");
        int status = stream.readInt();
        int length = stream.readInt();
        if ((status != OK && status != INVALID_PAGE && status != TOO_LARGE)
                || length < 0 || length > MAX_BYTES || (status != OK && length != 0)) {
            throw new IOException("Invalid PDF text response");
        }
        byte[] bytes = new byte[length];
        stream.readFully(bytes);
        if (stream.read() != -1) throw new IOException("Unexpected PDF text trailing data");
        String text = StandardCharsets.UTF_8.newDecoder().decode(ByteBuffer.wrap(bytes)).toString();
        String name = status == OK ? "ok" : status == INVALID_PAGE ? "invalid_page" : "too_much_text";
        return new String[]{name, text};
    }
}
