package de.simpleoffice4me.android;

import java.io.*;
import java.nio.*;
import java.nio.charset.*;
import java.util.*;

class PdfTextWindowFrame {
    private static final int MAGIC = 0x534F5731; // SOW1
    static final int MAX_PAGES = 10000, WINDOW = 32, PAGE_BYTES = 256 << 10, WINDOW_BYTES = 1 << 20;
    static final int OK = 0, INVALID_PAGE = 1, TOO_LARGE = 2;
    record Window(int status, int first, int total, List<String> pages) {
        String[] bridgeResult() {
            String[] answer = new String[3 + pages.size()];
            answer[0] = status == OK ? "ok" : status == INVALID_PAGE ? "invalid_page" : "too_much_text";
            answer[1] = Integer.toString(first);
            answer[2] = Integer.toString(total);
            for (int i = 0; i < pages.size(); i++) answer[i + 3] = pages.get(i);
            return answer;
        }
    }
    static void writeError(DataOutput output, int status, int first) throws IOException {
        if ((status != INVALID_PAGE && status != TOO_LARGE) || first < 1 || first > MAX_PAGES) {
            throw new IOException("Invalid PDF window error");
        }
        output.writeInt(MAGIC); output.writeInt(status); output.writeInt(first);
    }
    private static int expectedPages(int first, int total) throws IOException {
        if (first < 1 || first > total || total > MAX_PAGES) throw new IOException("Invalid PDF window bounds");
        return Math.min(WINDOW, total - first + 1);
    }
    static void write(DataOutput out, int first, int total, List<String> pages) throws IOException {
        var writer = new WindowWriter(first, total);
        for (String page : pages) {
            if (!writer.add(page)) throw new IOException("Oversized PDF window");
        }
        writer.write(out);
    }

    /** Collect a complete bounded window before writing a success header. */
    static final class WindowWriter {
        private final int first, total, expected;
        private final List<byte[]> encoded = new ArrayList<>();
        private int remaining = WINDOW_BYTES;
        WindowWriter(int first, int total) throws IOException {
            this.first = first;
            this.total = total;
            expected = expectedPages(first, total);
        }
        boolean add(String page) throws IOException {
            if (encoded.size() >= expected) throw new IOException("Too many PDF pages");
            if (page == null || page.length() > Math.min(PAGE_BYTES, remaining)) return false;
            ByteBuffer utf8 = StandardCharsets.UTF_8.newEncoder().encode(CharBuffer.wrap(page));
            int length = utf8.remaining();
            if (length > PAGE_BYTES || length > remaining) return false;
            byte[] bytes = new byte[length];
            utf8.get(bytes);
            remaining -= length;
            encoded.add(bytes);
            return true;
        }
        void write(DataOutput out) throws IOException {
            if (encoded.size() != expected) throw new IOException("Incomplete PDF window");
            out.writeInt(MAGIC); out.writeInt(OK); out.writeInt(first);
            out.writeInt(total); out.writeInt(encoded.size());
            for (byte[] bytes : encoded) { out.writeInt(bytes.length); out.write(bytes); }
        }
    }
    static Window read(InputStream input, int requestedFirst) throws IOException {
        DataInputStream in = new DataInputStream(input);
        if (in.readInt() != MAGIC) throw new IOException("Unexpected PDF window header");
        int status = in.readInt(), first = in.readInt();
        if (first < 1 || first > MAX_PAGES || first != requestedFirst) {
            throw new IOException("Unexpected PDF window start");
        }
        if (status == INVALID_PAGE || status == TOO_LARGE) {
            if (in.read() != -1) throw new IOException("Unexpected PDF window error payload");
            return new Window(status, first, 0, List.of());
        }
        if (status != OK) throw new IOException("Unknown PDF window status");
        int total = in.readInt(), count = in.readInt();
        if (first != requestedFirst || count != expectedPages(first, total)) throw new IOException("Unexpected PDF window range");
        List<String> pages = new ArrayList<>(count);
        int remaining = WINDOW_BYTES;
        for (int i = 0; i < count; i++) {
            int length = in.readInt();
            if (length < 0 || length > PAGE_BYTES || length > remaining) throw new IOException("Invalid PDF page length");
            byte[] bytes = new byte[length];
            in.readFully(bytes);
            remaining -= length;
            pages.add(StandardCharsets.UTF_8.newDecoder().decode(ByteBuffer.wrap(bytes)).toString());
        }
        if (in.read() != -1) throw new IOException("Unexpected PDF window trailing bytes");
        return new Window(OK, first, total, List.copyOf(pages));
    }
}
