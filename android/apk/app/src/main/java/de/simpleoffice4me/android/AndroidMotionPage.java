package de.simpleoffice4me.android;

import android.app.Activity;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
import android.util.Log;
import android.webkit.CookieManager;
import android.webkit.WebView;
import org.json.JSONObject;
import java.io.EOFException;
import java.io.IOException;
import java.net.HttpURLConnection;
import java.net.Proxy;
import java.net.SocketException;
import java.net.SocketTimeoutException;
import java.net.URL;
import java.util.UUID;
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.RejectedExecutionException;
import java.util.concurrent.ThreadPoolExecutor;
import java.util.concurrent.TimeUnit;
import java.util.function.BooleanSupplier;

/** Dedicated bridge for a signed-in bundled Data Logger page, not a general sensor API. */
final class AndroidMotionPage {
    static final String URL = "http://127.0.0.1:8765/datalogger/android-motion";
    private final AndroidMotionCapture capture;
    private final BooleanSupplier enabled;
    private final Handler main = new Handler(Looper.getMainLooper());
    private final AndroidMotionScreenHold screenHold = new AndroidMotionScreenHold(new AndroidMotionScreenHold.Timer() {
        @Override public boolean later(Runnable action, long millis) { return main.postDelayed(action, millis); }
        @Override public void cancel(Runnable action) { main.removeCallbacks(action); }
    });
    private AndroidMotionScreenHold.Surface screenSurface;
    private final ThreadPoolExecutor checks =
            new ThreadPoolExecutor(1, 1, 0, TimeUnit.MILLISECONDS, new ArrayBlockingQueue<>(1));
    private WebView view;
    private String nonce = "";
    private Request active;

    private record Request(String nonce, String kind, AndroidMotionSample.Kind observation, String csrf,
                           AndroidMotionCookie cookie, String agent, int screenSeries,
                           boolean allowRefresh, boolean allowRetry) {}

    AndroidMotionPage(Activity activity, BooleanSupplier enabled) {
        capture = new AndroidMotionCapture(activity);
        this.enabled = enabled;
    }

    void bind(WebView web, String current, String bridgeToken) {
        if (!URL.equals(current) || !URL.equals(web.getUrl()) || !enabled.getAsBoolean()) return;
        clear();
        view = web;
        screenSurface = new AndroidMotionScreenHold.Surface() {
            @Override public boolean isKeptOn() { return web.getKeepScreenOn(); }
            @Override public void keepOn(boolean enabled) { web.setKeepScreenOn(enabled); }
        };
        nonce = UUID.randomUUID().toString();
        var available = new org.json.JSONArray();
        for (AndroidMotionSample.Kind kind : AndroidMotionSample.Kind.values()) {
            if (capture.available(kind)) available.put(kind.key);
        }
        script("window.SimpleOfficeAndroidMotion?.bind(" + JSONObject.quote(bridgeToken)
                + "," + JSONObject.quote(nonce)
                + "," + capture.available(AndroidMotionSample.Kind.ACCELERATION)
                + "," + capture.available(AndroidMotionSample.Kind.ANGULAR_SPEED)
                + "," + available + ");");
    }

    void requested(String selectedNonce, String key, String csrf, int screenSeries) {
        if (!current(selectedNonce) || !AndroidDeviceSourcePreview.isCsrf(csrf)) return;
        AndroidMotionSample.Kind kind = AndroidMotionSample.Kind.byKey(key);
        if (kind == null || active != null) return;
        String cookie = AndroidMotionSessionCookie.fromHeader(CookieManager.getInstance().getCookie(URL));
        if (cookie == null || cookie.isEmpty()) {
            trace("cookie_missing");
            publish(key, "blocked", null);
            return;
        }
        submit(new Request(nonce, key, kind, csrf, new AndroidMotionCookie(cookie, false),
                view.getSettings().getUserAgentString(), screenSeries, true, true));
    }

    private void submit(Request req) {
        preflight(req);
    }

    private void preflight(Request req) {
        active = req;
        try {
            checks.execute(() -> {
                AndroidMotionPreflight.Check check = authorized(req);
                main.post(() -> {
                    if (!current(req)) return;
                    String currentCookie = AndroidMotionSessionCookie.fromHeader(CookieManager.getInstance().getCookie(URL));
                    switch (AndroidMotionPreflight.afterCheck(check, req.cookie().value(), currentCookie,
                            req.allowRefresh(), req.allowRetry())) {
                        case BLOCK -> block(req);
                        case UNAVAILABLE -> finish(req, "unavailable", null);
                        case RETRY_TRANSPORT -> preflight(new Request(req.nonce(), req.kind(), req.observation(),
                                req.csrf(), req.cookie(), req.agent(), req.screenSeries(), req.allowRefresh(), false));
                        case RECHECK_COOKIE -> {
                            trace("preflight_recheck");
                            preflight(new Request(req.nonce(), req.kind(), req.observation(), req.csrf(),
                                    new AndroidMotionCookie(currentCookie, true), req.agent(), req.screenSeries(),
                                    false, req.allowRetry()));
                        }
                        case CAPTURE -> {
                            if (!authorizedOnCurrentPage(req)) return;
                            holdScreen(req);
                            capture.capture(req.observation(), () -> authorizedOnCurrentPage(req), result -> finish(req,
                                    result.status().name().toLowerCase(java.util.Locale.ROOT), result.sample()));
                        }
                    }
                });
            });
        } catch (RejectedExecutionException unavailable) {
            finish(req, "unavailable", null);
        }
    }

    private static AndroidMotionPreflight.Check authorized(Request req) {
        HttpURLConnection connection = null;
        try {
            connection = (HttpURLConnection) new URL(URL + "/authorize").openConnection(Proxy.NO_PROXY);
            connection.setRequestMethod("POST");
            connection.setDoOutput(true);
            connection.setFixedLengthStreamingMode(0);
            connection.setConnectTimeout(2000);
            connection.setReadTimeout(2000);
            connection.setInstanceFollowRedirects(false);
            connection.setUseCaches(false);
            connection.setRequestProperty("Connection", "close");
            connection.setRequestProperty("Cookie", req.cookie().value());
            connection.setRequestProperty("User-Agent", req.agent());
            connection.setRequestProperty("X-CSRF-Token", req.csrf());
            try (var ignored = connection.getOutputStream()) {
                // Empty preflight: no motion value goes to this route.
            }
            int status = connection.getResponseCode();
            trace(switch (status) {
                case 204 -> "preflight_ok";
                case 301, 302, 303, 307, 308 -> "preflight_redirect";
                case 401, 403 -> "preflight_denied";
                default -> "preflight_unexpected";
            });
            return status == 204 ? AndroidMotionPreflight.Check.ALLOWED : AndroidMotionPreflight.Check.DENIED;
        } catch (SocketTimeoutException | SocketException | EOFException transport) {
            trace("preflight_io");
            return AndroidMotionPreflight.Check.RETRYABLE_IO;
        } catch (IOException | RuntimeException failure) {
            trace("preflight_unexpected");
            return AndroidMotionPreflight.Check.DENIED;
        } finally {
            if (connection != null) connection.disconnect();
        }
    }

    private boolean current(String candidate) {
        return candidate != null && !nonce.isEmpty() && nonce.equals(candidate)
                && enabled.getAsBoolean() && view != null && URL.equals(view.getUrl());
    }

    private boolean current(Request req) {
        return active == req && current(req.nonce());
    }

    private boolean authorizedOnCurrentPage(Request req) {
        if (!current(req)) return false;
        String cookie = AndroidMotionSessionCookie.fromHeader(CookieManager.getInstance().getCookie(URL));
        if (req.cookie().matches(cookie)) return true;
        var replacement = req.allowRefresh() ? req.cookie().replacement(cookie) : null;
        if (replacement != null) {
            // Discard the previous acquisition. A new authorization must match
            // the unchanged page CSRF token; a different login has a new token.
            trace("cookie_reauthorize");
            screenHold.suspend(req.screenSeries());
            submit(new Request(req.nonce(), req.kind(), req.observation(), req.csrf(), replacement, req.agent(),
                    req.screenSeries(), false, req.allowRetry()));
        } else {
            trace("cookie_changed");
            block(req);
        }
        return false;
    }

    void releaseScreen(String selectedNonce, int series) {
        if (current(selectedNonce)) screenHold.stop(series);
    }

    private void holdScreen(Request req) {
        int series = req.screenSeries();
        if (series <= 0 || screenSurface == null) return;
        boolean held = screenHold.hold(series, screenSurface, () -> publishScreen(req.nonce(), series, false));
        publishScreen(req.nonce(), series, held);
    }

    private void publishScreen(String pageNonce, int series, boolean held) {
        if (current(pageNonce)) script("window.SimpleOfficeAndroidMotion?.screenState("
                + JSONObject.quote(pageNonce) + "," + series + "," + held + ");");
    }

    private void block(Request req) {
        if (!current(req)) return;
        active = null;
        screenHold.stop(req.screenSeries());
        publish(req.kind(), "blocked", null);
    }

    private void finish(Request req, String status, AndroidMotionSample sample) {
        if (!authorizedOnCurrentPage(req)) return;
        active = null;
        if (sample != null) trace("sample_ready");
        publish(req.kind(), status, sample);
    }

    private static void trace(String reason) {
        // Debug builds only. Every caller supplies a fixed code, never a cookie or sensor value.
        if (BuildConfig.DEBUG) Log.d("SimpleOfficeMotion", reason);
    }

    private void publish(String key, String status, AndroidMotionSample sample) {
        script("window.SimpleOfficeAndroidMotion?.result(" + JSONObject.quote(nonce)
                + "," + JSONObject.quote(key) + "," + JSONObject.quote(status)
                + "," + (sample == null ? "null,null" : Double.toString(sample.magnitude()) + ","
                        + sample.capturedAtMillis(System.currentTimeMillis(), SystemClock.elapsedRealtimeNanos())) + ");");
    }

    private void script(String statement) {
        if (view != null && URL.equals(view.getUrl())) {
            view.evaluateJavascript("if(location.href===" + JSONObject.quote(URL) + "){" + statement + "}", null);
        }
    }

    void clear() {
        screenHold.clear();
        screenSurface = null;
        if (!nonce.isEmpty()) script("window.SimpleOfficeAndroidMotion?.clear();");
        nonce = "";
        active = null;
        checks.getQueue().clear();
        capture.cancel();
        view = null;
    }

    void close() {
        clear();
        checks.shutdownNow();
    }
}
