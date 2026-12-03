package de.simpleoffice4me.android;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.net.HttpURLConnection;
import java.net.Proxy;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashSet;
import java.util.List;
import java.util.Set;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

/** Fixed loopback review/commit protocol. Call only on an authorized foreground worker. */
final class AndroidCalendarImportClient {
    private static final int MAX_REQUEST_BYTES = 48_000;
    private static final int MAX_RESPONSE_BYTES = 4096;
    private static final int MAX_TARGETS = 100;
    private static final int MAX_TARGET_RESPONSE_BYTES = 192_000;
    private static final String TARGETS_PATH = "import-targets/calendar";
    private static final String REVIEW_PATH = "import-review/calendar";
    private static final String COMMIT_PATH = "import-commit/calendar";

    record Target(String id, String label) {}
    record Review(String token, String target, int fresh, int linked) {}
    record Receipt(int created, int unchanged) {}
    record Batch(String json, int count) {}

    static final class Rejected extends IOException {
        final int status;

        Rejected(int status) {
            super("Calendar import was refused");
            this.status = status;
        }
    }

    private AndroidCalendarImportClient() {}

    static Batch batch(String enrollment, AndroidCalendarImportProvider.Source source, String destination,
                       AndroidCalendarImportProvider.Page page) throws JSONException, IOException {
        if (enrollment == null || !enrollment.matches("[0-9a-f]{64}") || source == null
                || source.scope() == null || !source.scope().matches("calendar-[0-9a-f]{64}")
                || destination == null || !destination.matches("[a-z0-9][a-z0-9-]{0,62}") || page == null
                || page.rows().isEmpty() || page.rows().size() > AndroidCalendarImportProvider.MAX_ROWS)
            throw new IllegalArgumentException("Invalid calendar import selection");
        JSONArray rows = new JSONArray();
        Set<String> seen = new HashSet<>();
        for (AndroidCalendarImportRecord.Row row : page.rows()) {
            if (!seen.add(row.id())) throw new IllegalArgumentException("Duplicate calendar event");
            rows.put(new JSONObject().put("id", row.id()).put("title", row.title()).put("start", row.start())
                    .put("end", row.end()).put("all_day", row.allDay()).put("timezone", row.timezone())
                    .put("location", row.location()));
        }
        String body = new JSONObject().put("enrollment", enrollment).put("android_scope", source.scope())
                .put("office_scope", destination).put("rows", rows).toString();
        // Keep space for the commit wrapper and the token so previewed data can be confirmed.
        if (body.getBytes(StandardCharsets.UTF_8).length > MAX_REQUEST_BYTES - 128)
            throw new IOException("Calendar import exceeds the request limit");
        return new Batch(body, rows.length());
    }

    static List<Target> targets(String cookie, String csrf, String userAgent) throws IOException, JSONException {
        return parseTargets(post(TARGETS_PATH, "", cookie, csrf, userAgent));
    }

    static List<Target> parseTargets(JSONObject value) throws JSONException {
        JSONArray array = value.getJSONArray("calendars");
        if (array.length() < 1 || array.length() > MAX_TARGETS) throw new JSONException("Invalid calendar destinations");
        List<Target> result = new ArrayList<>(array.length());
        Set<String> seen = new HashSet<>();
        for (int i = 0; i < array.length(); i++) {
            JSONObject item = array.getJSONObject(i);
            Object id = item.get("id"), label = item.get("label");
            if (!(id instanceof String key) || !key.matches("[a-z0-9][a-z0-9-]{0,62}") || !seen.add(key)
                    || !(label instanceof String name) || name.trim().isEmpty() || name.length() > 320)
                throw new JSONException("Invalid calendar destination");
            result.add(new Target(key, name));
        }
        return Collections.unmodifiableList(result);
    }

    static Review review(Batch batch, String cookie, String csrf, String userAgent) throws IOException, JSONException {
        return parseReview(post(REVIEW_PATH, batch.json(), cookie, csrf, userAgent), batch.count());
    }

    static Receipt commit(Batch unchanged, Review review, String cookie, String csrf, String userAgent)
            throws IOException, JSONException {
        if (review == null || !validToken(review.token()) || review.fresh() <= 0
                || review.fresh() + review.linked() != unchanged.count())
            throw new IllegalArgumentException("No valid calendar import approval");
        String payload = new JSONObject().put("review", review.token()).put("batch", new JSONObject(unchanged.json()))
                .toString();
        return parseReceipt(post(COMMIT_PATH, payload, cookie, csrf, userAgent), review, unchanged.count());
    }

    static Review parseReview(JSONObject value, int expected) throws JSONException {
        String token = value.getString("review");
        String target = value.getString("target");
        int fresh = count(value, "new", expected);
        int linked = count(value, "linked", expected);
        if (!validToken(token) || target.length() > 320 || target.trim().isEmpty() || fresh + linked != expected)
            throw new JSONException("Invalid calendar review result");
        return new Review(token, target, fresh, linked);
    }

    static Receipt parseReceipt(JSONObject value, Review review, int expected) throws JSONException {
        int created = count(value, "created", expected);
        int unchanged = count(value, "unchanged", expected);
        if (created != review.fresh() || unchanged != review.linked() || created + unchanged != expected)
            throw new JSONException("Invalid calendar commit result");
        return new Receipt(created, unchanged);
    }

    private static boolean validToken(String token) {
        return token != null && token.matches("[1-9][0-9]{0,14}\\.[a-f0-9]{64}");
    }

    private static int count(JSONObject json, String name, int maximum) throws JSONException {
        Object field = json.get(name);
        if (!(field instanceof Integer) || (int) field < 0 || (int) field > maximum)
            throw new JSONException("Invalid calendar result count");
        return (int) field;
    }

    private static JSONObject post(String path, String json, String cookie, String csrf, String userAgent)
            throws IOException, JSONException {
        if (cookie == null || cookie.isEmpty() || !AndroidDeviceSourcePreview.isCsrf(csrf)
                || userAgent == null || userAgent.isEmpty()) throw new IllegalArgumentException("Missing local session");
        byte[] body = json.getBytes(StandardCharsets.UTF_8);
        if (body.length > MAX_REQUEST_BYTES) throw new IOException("Calendar import request is too large");
        HttpURLConnection connection = (HttpURLConnection) new URL(AndroidDeviceSourcePreview.PAGE + path)
                .openConnection(Proxy.NO_PROXY);
        try {
            connection.setInstanceFollowRedirects(false);
            connection.setUseCaches(false);
            connection.setRequestMethod("POST");
            connection.setConnectTimeout(2000);
            connection.setReadTimeout(3000);
            connection.setRequestProperty("Cookie", cookie);
            connection.setRequestProperty("X-CSRF-Token", csrf);
            connection.setRequestProperty("User-Agent", userAgent);
            connection.setRequestProperty("Content-Type", "application/json");
            connection.setRequestProperty("Accept", "application/json");
            connection.setDoOutput(true);
            connection.setFixedLengthStreamingMode(body.length);
            try (var write = connection.getOutputStream()) {
                write.write(body);
            }
            int status = connection.getResponseCode();
            if (status != 200) throw new Rejected(status);
            String contentType = connection.getContentType();
            if (contentType == null || !contentType.split(";", 2)[0].trim().equalsIgnoreCase("application/json"))
                throw new IOException("Unexpected calendar response type");
            try (var read = connection.getInputStream(); var output = new ByteArrayOutputStream()) {
                int maxResponse = TARGETS_PATH.equals(path) ? MAX_TARGET_RESPONSE_BYTES : MAX_RESPONSE_BYTES;
                byte[] buffer = new byte[512];
                for (int n; (n = read.read(buffer)) != -1; ) {
                    if (output.size() + n > maxResponse) throw new IOException("Calendar response is too large");
                    output.write(buffer, 0, n);
                }
                return new JSONObject(new String(output.toByteArray(), StandardCharsets.UTF_8));
            }
        } finally {
            connection.disconnect();
        }
    }
}
