package de.simpleoffice4me.android;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.net.HttpURLConnection;
import java.net.Proxy;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.regex.Pattern;
import org.json.JSONException;
import org.json.JSONObject;

/** Exact bundled-server challenge; no web arguments for identity/authority, no redirect or external host. */
final class AndroidBroadcastOwnerClient {
    private static final String ENDPOINT = "http://127.0.0.1:8765/auth/android/audio-owner";
    private static final Pattern DIGEST = Pattern.compile("[0-9a-f]{64}");
    private AndroidBroadcastOwnerClient() {}

    record Owner(String id, String generation) {
        Owner {
            if (id == null || !DIGEST.matcher(id).matches() || generation == null || !DIGEST.matcher(generation).matches()) {
                throw new IllegalArgumentException("Invalid Android audio owner confirmation");
            }
        }
        boolean matches(Owner current) {
            return current != null && id.equals(current.id) && MessageDigest.isEqual(
                    generation.getBytes(StandardCharsets.US_ASCII),
                    current.generation.getBytes(StandardCharsets.US_ASCII));
        }
    }

    // Worker only: credentials come from native BootstrapActivity and the current WebView session.
    static Owner lookup(String nativeBootstrapSecret, String currentCookie, String pageCsrf)
            throws IOException {
        if (!header(nativeBootstrapSecret, 32, 200) || !header(currentCookie, 1, 8192) || !header(pageCsrf, 32, 200)) {
            throw new IOException("Local Android audio authorization is unavailable");
        }
        var channel = (HttpURLConnection) new URL(ENDPOINT).openConnection(Proxy.NO_PROXY);
        try {
            channel.setConnectTimeout(1400);
            channel.setReadTimeout(1400);
            channel.setInstanceFollowRedirects(false);
            channel.setRequestMethod("POST");
            channel.setRequestProperty("Accept", "application/json");
            channel.setRequestProperty("Cookie", currentCookie);
            channel.setRequestProperty("X-SimpleOffice-Android-Token", nativeBootstrapSecret);
            channel.setRequestProperty("X-CSRF-Token", pageCsrf);
            if (channel.getResponseCode() != 200 || !"application/json".equals(channel.getContentType())) {
                throw new IOException("The current administrator did not authorize Android audio");
            }
            try (var source = channel.getInputStream(); var target = new ByteArrayOutputStream()) {
                byte[] slab = new byte[256];
                int n;
                while ((n = source.read(slab)) != -1) {
                    if (n == 0 || target.size() + n > 1024) throw new IOException("Invalid Android audio owner response");
                    target.write(slab, 0, n);
                }
                return parse(target.toString(StandardCharsets.UTF_8.name()));
            }
        } finally {
            channel.disconnect();
        }
    }

    static Owner parse(String raw) throws IOException {
        try {
            var response = new JSONObject(raw);
            if (response.length() != 2 || !(response.opt("owner") instanceof String id)
                    || !(response.opt("generation") instanceof String generation)) {
                throw new IOException("Unexpected Android audio owner response");
            }
            return new Owner(id, generation);
        } catch (JSONException | IllegalArgumentException invalid) {
            throw new IOException("Invalid Android audio owner response", invalid);
        }
    }

    private static boolean header(String value, int min, int max) {
        return value != null && value.length() >= min && value.length() <= max
                && value.chars().allMatch(ch -> ch >= 32 && ch < 127);
    }
}
