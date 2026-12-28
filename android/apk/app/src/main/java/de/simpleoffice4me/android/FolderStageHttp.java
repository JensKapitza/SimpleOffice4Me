package de.simpleoffice4me.android;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.net.URI;
import java.nio.ByteBuffer;
import java.nio.charset.CodingErrorAction;
import java.nio.charset.StandardCharsets;

/** Fixed loopback staged-folder HTTP transport; never accepts a caller-selected URL. */
final class FolderStageHttp {
    static final String ORIGIN = "http://127.0.0.1:8765/";
    private static final String ROUTE = ORIGIN + "documents/upload/folder-staging";
    static final int MAX_RESPONSE = 16384;
    interface Lifecycle {
        HttpURLConnection open(URL url) throws IOException;
        String cookie();
        void active(HttpURLConnection request) throws IOException;
        void inactive(HttpURLConnection request);
    }
    static final class Rejected extends IOException {
        final int status;
        Rejected(int status) { super("Staged folder request rejected"); this.status = status; }
    }
    private final Lifecycle lifecycle;
    private final String csrf;
    FolderStageHttp(Lifecycle lifecycle, String csrf) {
        if (csrf == null || csrf.length() < 32 || csrf.length() > 256 || !safeHeader(csrf))
            throw new IllegalArgumentException("Invalid staged session");
        this.lifecycle = lifecycle;
        this.csrf = csrf;
    }
    String initialize(byte[] body) throws IOException {
        if (body == null || body.length == 0 || body.length > MAX_RESPONSE)
            throw new IOException("Invalid staged descriptor");
        return send("POST", "", "", body, body.length, "application/json", 0, "", 201);
    }
    String status(String token, String descriptor) throws IOException {
        return send("GET", item(token), descriptor, null, 0, "", 0, "", 200);
    }
    String put(String token, String descriptor, long offset, byte[] body, int length, String digest)
            throws IOException {
        if (body == null || length < 1 || length > FolderStagedTransfer.MAX_CHUNK || length > body.length
                || offset < 0 || offset > FolderStagedTransfer.MAX_TOTAL - length || digest == null || !digest.matches("[0-9a-f]{64}"))
            throw new IOException("Invalid staged chunk");
        return send("PUT", item(token), descriptor, body, length, "application/octet-stream", offset, digest, 200);
    }
    String finish(String token, String descriptor) throws IOException {
        return send("POST", item(token) + "/finalize", descriptor, new byte[0], 0,
                "application/json", 0, "", 200);
    }
    void delete(String token, String descriptor) throws IOException {
        send("DELETE", item(token), descriptor, null, 0, "", 0, "", 204);
    }
    private static String item(String token) throws IOException {
        if (token == null || !token.matches("[0-9a-f]{32}")) throw new IOException("Invalid staged reference");
        return "/" + token;
    }
    private String send(String method, String path, String descriptor, byte[] body, int length,
            String contentType, long offset, String digest, int expected) throws IOException {
        if (!path.isEmpty() && (descriptor == null || descriptor.length() > 8192
                || descriptor.isEmpty() || descriptor.length() % 4 != 0
                || !descriptor.matches("[A-Za-z0-9_-]+={0,2}")))
            throw new IOException("Invalid staged descriptor");
        String cookie = lifecycle.cookie();
        if (cookie == null || cookie.isEmpty() || !safeHeader(cookie))
            throw new IOException("Staged session missing");
        HttpURLConnection request = lifecycle.open(URI.create(ROUTE + path).toURL());
        try {
            lifecycle.active(request);
            request.setInstanceFollowRedirects(false);
            request.setUseCaches(false);
            request.setConnectTimeout(15000);
            request.setReadTimeout(60000);
            request.setRequestMethod(method);
            request.setRequestProperty("Cookie", cookie);
            request.setRequestProperty("X-CSRF-Token", csrf);
            request.setRequestProperty("Accept", "application/json");
            if (!path.isEmpty()) request.setRequestProperty("Upload-Folder-Context", descriptor);
            if ("PUT".equals(method)) {
                request.setRequestProperty("Upload-Offset", Long.toString(offset));
                request.setRequestProperty("Upload-Chunk-SHA256", digest);
            }
            if (body != null) {
                request.setDoOutput(true);
                request.setRequestProperty("Content-Type", contentType);
                request.setFixedLengthStreamingMode(length);
                try (OutputStream out = request.getOutputStream()) {
                    for (int position = 0; position < length;) {
                        int count = Math.min(FolderStagedTransfer.BUFFER_BYTES, length-position);
                        out.write(body, position, count);
                        position += count;
                    }
                }
            }
            int status = request.getResponseCode();
            if (status != expected) throw new Rejected(status);
            if (expected == 204) return "";
            long declared = request.getContentLengthLong();
            if (declared > MAX_RESPONSE) throw new IOException("Oversized staged response");
            byte[] data;
            try (InputStream input = request.getInputStream();
                    ByteArrayOutputStream result = new ByteArrayOutputStream()) {
                byte[] buffer = new byte[4096];
                for (int read; (read = input.read(buffer)) != -1;) {
                    if (read == 0 || result.size() + read > MAX_RESPONSE)
                        throw new IOException("Oversized staged response");
                    result.write(buffer, 0, read);
                }
                data = result.toByteArray();
            }
            if (declared >= 0 && data.length != declared) throw new IOException("Incomplete staged response");
            return StandardCharsets.UTF_8.newDecoder().onMalformedInput(CodingErrorAction.REPORT)
                    .onUnmappableCharacter(CodingErrorAction.REPORT).decode(ByteBuffer.wrap(data)).toString();
        } finally {
            request.disconnect();
            lifecycle.inactive(request);
        }
    }
    private static boolean safeHeader(String value) {
        for (int i=0;i<value.length();i++) {
            char item=value.charAt(i);
            if (item < 32 || item >= 127) return false;
        }
        return true;
    }
}
