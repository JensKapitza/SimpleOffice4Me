package de.simpleoffice4me.android;

import android.net.Uri;
import android.util.Base64;
import org.json.JSONObject;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.Arrays;

/** Disposable instrumentation: actual adapter/cursor/transfer through a test-only HTTP boundary. */
final class FolderStagedSafContractAcceptance {
    private static final long MIB = 1024L * 1024;
    private static final long SIZE = 257 * MIB + 17;
    private static final String SHA = "710f20aa268a659c0a8e2f1a42db6d9eaa22b1913639d04ae12565c3cbf56b1a";
    private static final String TOKEN = "a".repeat(32);
    private static final String RECEIPT = "b".repeat(32);
    private static final String IMPORT = "c".repeat(32);
    private static final String SNAPSHOT = "d".repeat(64);
    private static final String SOURCE_ID = "e".repeat(64);
    private static final String CSRF = "f".repeat(40);
    private static final String COOKIE = "session=synthetic-fixture";
    private static final String ROUTE = "/documents/upload/folder-staging";

    private FolderStagedSafContractAcceptance() {}

    static void verify() throws Exception {
        verifyStageLimits();
        // The small-file cursor steps below represent already confirmed multipart receipts.
        // A separate real SAF picker scenario proves actual dispatch and originals.
        var entry = entry("m-large.bin", SIZE);
        var server = new Server(true);
        var api = api(server, entry);
        var before = FolderStageCursor.advance(new FolderStageCursor.Value(SNAPSHOT, 0, 0, null), 1, 7, false);
        var store = new CursorStore(before);
        var first = new Lazy(SIZE, 55);
        expectIO(() -> FolderStagedTransfer.transfer(first, api, store, new Observe(), SIZE, api.context()));
        check(server.committedOffset == 256 * MIB, "server did not commit the lost chunk");
        check(store.value.active().offset() == 248 * MIB, "client advanced without ACK");
        check(store.value.completed() == 1 && store.value.bytes() == 7, "folder cursor advanced without receipt");
        check(server.initializations == 1 && server.gets == 0 && server.finishes == 0, "unexpected retry or finalization");
        expectIO(() -> FolderStageCursor.advance(store.value, 1, SIZE, true));

        // Recreate client objects from the serialized metadata, never reuse the stream.
        var restored = new CursorStore(FolderStageCursor.decode(FolderStageCursor.encode(store.value)));
        check(FolderStageCursor.requireSnapshot(restored.value, SNAPSHOT, 1, 7).equals(restored.value), "resume cursor changed");
        expectIO(() -> FolderStageCursor.requireSnapshot(restored.value, "0".repeat(64), 1, 7));
        var same = api(server, entry);
        int requests = server.requests;
        expectIO(() -> FolderStagedTransfer.transfer(new Lazy(SIZE, 56), same, restored, new Observe(), SIZE, same.context()));
        check(server.requests == requests, "changed source contacted server");
        var other = api(server, entry("another-source.bin", SIZE));
        expectIO(() -> FolderStagedTransfer.transfer(new Lazy(SIZE, 55), other, restored, new Observe(), SIZE, other.context()));
        check(server.requests == requests, "different descriptor contacted server");

        var observer = new Observe();
        var reopened = new Lazy(SIZE, 55);
        var receipt = FolderStagedTransfer.transfer(reopened, same, restored, observer, SIZE, same.context());
        check(observer.first == 256 * MIB, "resume did not use authoritative offset");
        check(server.initializations == 1 && server.gets == 1 && server.puts == 33, "not one stage or duplicate PUT");
        check(server.finishes == 1 && receipt.documentId().equals(RECEIPT) && !receipt.replayed(), "bad final receipt");
        check(server.finalHash.equals(SHA) && server.committedOffset == SIZE, "source SHA/size mismatch");
        check(first.maxRead <= 65536 && reopened.maxRead <= 65536 && server.maxWrite <= 65536, "unbounded stream operation");
        var afterLarge = FolderStageCursor.advance(restored.value, 1, SIZE, true);
        var afterSmall = FolderStageCursor.advance(afterLarge, 1, 11, false);
        check(afterSmall.completed() == 3 && afterSmall.bytes() == SIZE + 18 && afterSmall.active() == null,
                "mixed folder cursor order failed");

        // Explicit cancellation is adapter DELETE, not implicit fallback or publication.
        var cancelServer = new Server(false);
        var cancelApi = api(cancelServer, entry("cancel.bin", 17));
        cancelApi.initialize(17, "0".repeat(64));
        cancelApi.delete(TOKEN);
        check(cancelServer.deletes == 1 && cancelServer.finishes == 0, "cancel published or did not delete");
        expectIO(() -> cancelApi.status(TOKEN));
    }


    /** Metadata-only bounds; no 5/8 GiB source allocation, transfer or real network. */
    private static void verifyStageLimits() throws Exception {
        long fiveGiB = 5L * 1024 * MIB;
        long eightGiB = 8L * 1024 * MIB;
        long maximum = (1L << 53) - 1;
        check(FolderStagedTransfer.UNAVAILABLE == -1 && FolderStagedTransfer.MAX_TOTAL == maximum,
                "native stage bounds disagree with protocol");
        check(FolderStagedTransfer.validLimit(-1) && !FolderStagedTransfer.allowedSize(-1, SIZE),
                "absent stage treated as available");
        check(!FolderStagedTransfer.validLimit(-2) && !FolderStagedTransfer.validLimit(maximum + 1),
                "invalid configured bound accepted");
        check(FolderStagedTransfer.validLimit(0) && FolderStagedTransfer.allowedSize(0, SIZE)
                && FolderStagedTransfer.allowedSize(0, fiveGiB)
                && FolderStagedTransfer.allowedSize(0, maximum)
                && !FolderStagedTransfer.allowedSize(0, 0)
                && !FolderStagedTransfer.allowedSize(0, maximum + 1),
                "unlimited stage metadata bounds failed");
        check(FolderStagedTransfer.allowedSize(SIZE, SIZE)
                && !FolderStagedTransfer.allowedSize(SIZE - 1, SIZE),
                "explicit positive cap failed");

        var server = new Server(false);
        var api = api(server, entry("metadata.bin", eightGiB));
        var initialized = api.initialize(eightGiB, SHA);
        check(initialized.total() == eightGiB && initialized.offset() == 0, "64-bit init metadata truncated");
        // Advance synthetic server metadata only; no preceding multi-GiB file was sent.
        server.committedOffset = fiveGiB;
        var status = api.status(TOKEN);
        check(status.total() == eightGiB && status.offset() == fiveGiB, "64-bit authoritative metadata truncated");
        var checkpoint = new FolderStagedTransfer.Checkpoint(TOKEN, eightGiB, SHA, api.context(),
                FolderStagedTransfer.MAX_CHUNK, fiveGiB);
        var cursor = FolderStageCursor.checkpoint(new FolderStageCursor.Value(SNAPSHOT, 0, 0, null), checkpoint);
        check(FolderStageCursor.decode(FolderStageCursor.encode(cursor)).equals(cursor), "64-bit cursor truncated");
        int requests = server.requests;
        var http = new FolderStageHttp(server, CSRF);
        expectIO(() -> http.put(TOKEN, "e30=", maximum, new byte[1], 1, SHA));
        check(server.requests == requests, "out-of-range offset performed a request");
        check(server.finishes == 0, "metadata-only test finalized original");
    }

    private static AndroidFolderImportInventory.Entry entry(String name, long size) {
        return new AndroidFolderImportInventory.Entry(
                Uri.parse("content://synthetic.fixture/document/" + name),
                "folder/" + name, size, SOURCE_ID, 1700000000123L);
    }

    private static AndroidFolderStageApi api(Server server, AndroidFolderImportInventory.Entry entry) throws IOException {
        return new AndroidFolderStageApi(new FolderStageHttp(server, CSRF), IMPORT, entry);
    }

    private static final class CursorStore implements FolderStagedTransfer.Store {
        FolderStageCursor.Value value;
        CursorStore(FolderStageCursor.Value value) { this.value = value; }
        public FolderStagedTransfer.Checkpoint load() { return value.active(); }
        public void save(FolderStagedTransfer.Checkpoint checkpoint) throws IOException {
            value = FolderStageCursor.checkpoint(value, checkpoint);
        }
    }

    private static final class Observe implements FolderStagedTransfer.Observer {
        long first = -1;
        long last = -1;
        public void check() {}
        public void confirmed(long offset, long total) {
            if (first < 0) first = offset;
            FolderStagedSafContractAcceptance.check(offset >= last && offset <= total, "non-monotonic progress");
            last = offset;
        }
        public void beforeFinalize() {}
    }

    private static final class Lazy implements FolderStagedTransfer.Source {
        final long size;
        final int value;
        int maxRead;
        Lazy(long size, int value) { this.size = size; this.value = value; }
        public void verifySnapshot() {}
        public InputStream open() {
            return new InputStream() {
                long position;
                public int read() { return position++ < size ? value : -1; }
                public int read(byte[] bytes, int start, int count) {
                    maxRead = Math.max(maxRead, count);
                    if (position >= size) return -1;
                    int n = (int)Math.min(count, size - position);
                    Arrays.fill(bytes, start, start + n, (byte)value);
                    position += n;
                    return n;
                }
            };
        }
    }

    private static final class Server implements FolderStageHttp.Lifecycle {
        final boolean loseAck;
        final MessageDigest whole = FolderStagedTransfer.digest();
        String descriptor, sha, finalHash;
        long total, committedOffset;
        int initializations, gets, puts, finishes, deletes, requests, maxWrite;
        boolean lost, deleted;
        Connection active;
        Server(boolean loseAck) { this.loseAck = loseAck; }
        public HttpURLConnection open(URL url) {
            check(url.toString().startsWith(FolderStageHttp.ORIGIN + "documents/upload/folder-staging"), "non-loopback route");
            requests++;
            return new Connection(url, this);
        }
        public String cookie() { return COOKIE; }
        public void active(HttpURLConnection request) { check(active == null, "overlap"); active = (Connection)request; }
        public void inactive(HttpURLConnection request) {
            check(active == request && active.closed, "unclean request");
            active = null;
        }
        String status() throws IOException {
            return json("upload_id", TOKEN, "total_bytes", total, "offset", committedOffset,
                    "chunk_bytes", 8 * MIB, "state", committedOffset == total ? "ready" : "open");
        }
    }

    private static final class Connection extends HttpURLConnection {
        final Server server;
        final MessageDigest chunk = FolderStagedTransfer.digest();
        final ByteArrayOutputStream control = new ByteArrayOutputStream();
        int written;
        byte[] response = new byte[0];
        boolean closed;
        Connection(URL url, Server server) { super(url); this.server = server; }
        public void connect() {}
        public void disconnect() { closed = true; }
        public boolean usingProxy() { return false; }
        @Override public OutputStream getOutputStream() {
            return new OutputStream() {
                public void write(int value) { throw new AssertionError("unexpected single-byte HTTP output"); }
                public void write(byte[] bytes, int start, int count) {
                    server.maxWrite = Math.max(server.maxWrite, count);
                    written += count;
                    if ("PUT".equals(getRequestMethod())) {
                        chunk.update(bytes, start, count);
                        server.whole.update(bytes, start, count);
                    } else {
                        check(written <= 16384, "oversized control body");
                        control.write(bytes, start, count);
                    }
                }
            };
        }
        @Override public int getResponseCode() throws IOException {
            check(COOKIE.equals(getRequestProperty("Cookie")) && CSRF.equals(getRequestProperty("X-CSRF-Token")), "session changed");
            check(!getInstanceFollowRedirects() && !getUseCaches(), "unsafe request configuration");
            String path = getURL().getPath(), method = getRequestMethod();
            if (path.equals(ROUTE) && method.equals("POST")) {
                server.initializations++;
                JSONObject body = parse(control.toString(StandardCharsets.UTF_8.name()));
                check(body.length() == 6 && "folder-file".equals(body.optString("purpose")), "invalid init schema");
                server.total = body.optLong("total_bytes");
                server.sha = body.optString("sha256");
                JSONObject d = body.optJSONObject("descriptor");
                check(d != null && d.length() == 5 && IMPORT.equals(d.optString("client_import_id"))
                        && SOURCE_ID.equals(d.optString("source_identity"))
                        && d.optString("relative_path").equals("folder/" + d.optString("filename"))
                        && d.optLong("source_modified_ms") == 1700000000123L, "invalid folder descriptor");
                server.descriptor = d.toString();
                return respond(201, server.status());
            }
            check(path.equals(ROUTE + "/" + TOKEN) || path.equals(ROUTE + "/" + TOKEN + "/finalize"), "token changed");
            String encoded = getRequestProperty("Upload-Folder-Context");
            check(encoded != null && encoded.length() % 4 == 0, "missing padded descriptor");
            String descriptor = new String(Base64.decode(encoded, Base64.URL_SAFE | Base64.NO_WRAP), StandardCharsets.UTF_8);
            check(server.descriptor.equals(descriptor), "descriptor changed");
            if (server.deleted) return 404;
            if (method.equals("GET")) {
                server.gets++;
                return respond(200, server.status());
            }
            if (method.equals("PUT")) {
                check(Long.toString(server.committedOffset).equals(getRequestProperty("Upload-Offset")), "wrong authoritative PUT offset");
                check(written > 0 && written <= 8 * MIB && server.committedOffset + written <= server.total, "invalid chunk length");
                check(FolderStagedTransfer.hex(chunk.digest()).equals(getRequestProperty("Upload-Chunk-SHA256")), "chunk digest mismatch");
                server.puts++;
                server.committedOffset += written;
                if (server.loseAck && !server.lost && server.committedOffset == 256 * MIB) {
                    server.lost = true;
                    throw new IOException("synthetic response lost after commit");
                }
                return respond(200, server.status());
            }
            if (method.equals("DELETE")) {
                server.deletes++;
                server.deleted = true;
                return 204;
            }
            check(method.equals("POST") && path.endsWith("/finalize") && server.committedOffset == server.total, "premature finalize");
            server.finalHash = FolderStagedTransfer.hex(server.whole.digest());
            check(server.finalHash.equals(server.sha), "final digest mismatch");
            server.finishes++;
            return respond(200, json("document_id", RECEIPT, "replayed", false));
        }
        private int respond(int status, String body) { response = body.getBytes(StandardCharsets.UTF_8); return status; }
        public long getContentLengthLong() { return response.length; }
        public InputStream getInputStream() { return new ByteArrayInputStream(response); }
    }

    private static JSONObject parse(String raw) throws IOException {
        try { return new JSONObject(raw); }
        catch (org.json.JSONException error) { throw new IOException("synthetic JSON invalid", error); }
    }
    private static String json(Object... fields) throws IOException {
        try {
            JSONObject value = new JSONObject();
            for (int i = 0; i < fields.length; i += 2) value.put((String)fields[i], fields[i + 1]);
            return value.toString();
        } catch (org.json.JSONException error) { throw new IOException("synthetic JSON invalid", error); }
    }
    private interface IO { void run() throws IOException; }
    private static void expectIO(IO operation) throws Exception {
        try { operation.run(); }
        catch (IOException expected) { return; }
        throw new AssertionError("expected refusal or response loss");
    }
    private static void check(boolean condition, String reason) {
        if (!condition) throw new AssertionError(reason);
    }
}
