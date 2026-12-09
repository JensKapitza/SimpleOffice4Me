package de.simpleoffice4me.android;

import android.app.Activity;
import android.app.Instrumentation;
import android.content.Context;
import android.content.Intent;
import android.os.SystemClock;
import com.chaquo.python.PyObject;
import com.chaquo.python.Python;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.nio.charset.StandardCharsets;

/** Uses the regular installed APK and its packaged Python modules on a fresh AVD. */
final class AndroidSftpAcceptance {
    private AndroidSftpAcceptance() {}

    static void verify(Instrumentation test) throws Exception {
        verifyDiagnosticCodes();
        Intent launch = new Intent(test.getTargetContext(), NavigationActivity.class)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
        Activity activity = startFromLauncher(test);
        try {
            android.util.Log.i("SftpApkAcceptance", "wait for bundled backend");
            waitForBackend();
            android.util.Log.i("SftpApkAcceptance", "bundled backend listening");
            Python python = Python.getInstance();
            PyObject builtins = python.getModule("builtins");
            PyObject scope = builtins.callAttr("dict");
            try (var source = test.getContext().getAssets().open("test_android_sftp_integration.py")) {
                var text = new java.io.ByteArrayOutputStream();
                byte[] buffer = new byte[4096];
                for (int count; (count = source.read(buffer)) != -1; ) text.write(buffer, 0, count);
                android.util.Log.i("SftpApkAcceptance", "load synthetic SFTP fixture");
                builtins.callAttr("exec", new String(text.toByteArray(), StandardCharsets.UTF_8), scope);
            }
            android.util.Log.i("SftpApkAcceptance", "verify real Activity resume");
            assertForegroundReady(python);
            android.util.Log.i("SftpApkAcceptance", "start listener through Mini Services fixture");
            builtins.callAttr("exec", "lifecycle, lifecycle_status = prepare_apk_sftp_lifecycle()", scope);
            String lifecycleStatus = scope.callAttr("__getitem__", "lifecycle_status").toString();
            if (!"ok".equals(lifecycleStatus)) {
                if (!safeSetupStatus(lifecycleStatus)) {
                    lifecycleStatus = "unknown";
                }
                throw new AssertionError("SFTP setup stage: " + lifecycleStatus);
            }
            // Preserve a restart assertion if cleanup also fails.
            try (AutoCloseable ignored = () -> checkFixture(builtins, scope, "close")) {
                int port = scope.callAttr("__getitem__", "lifecycle").get("port").toInt();
                android.util.Log.i("SftpApkAcceptance", "connect to real SSH listener");
                try (Socket connection = new Socket("127.0.0.1", port)) {
                    connection.setSoTimeout(8_000);
                    if (connection.getInputStream().read() != 'S') {
                        throw new AssertionError("Mini Services did not send a real SSH banner");
                    }
                    // Exercise the same system lifecycle as Home, without timing a UI tap.
                    android.util.Log.i("SftpApkAcceptance", "move real Activity to background");
                    Activity first = activity;
                    var moved = new java.util.concurrent.atomic.AtomicBoolean();
                    test.runOnMainSync(() -> moved.set(first.moveTaskToBack(true)));
                    if (!moved.get()) throw new AssertionError("failed to background the APK task");
                    var input = connection.getInputStream();
                    for (int count = 0; ; count++) {
                        if (count > 255) throw new AssertionError("SSH did not disconnect in background");
                        try {
                            if (input.read() == -1) break;
                        } catch (java.net.SocketException disconnected) {
                            break;  // A reset also proves the active connection was closed.
                        }
                    }
                }
                android.util.Log.i("SftpApkAcceptance", "background closed active SSH socket");
                Activity old = activity;
                test.runOnMainSync(old::finish);
                activity = test.startActivitySync(launch);
                android.util.Log.i("SftpApkAcceptance", "verify no restart until manually requested");
                checkFixture(builtins, scope, "restart");
            }
            android.util.Log.i("SftpApkAcceptance", "run real SFTP transfer and denial tests");
            builtins.callAttr("exec", """
                    import sys
                    from importlib.metadata import version
                    assert sys.platform == 'android' and sys.maxsize > 2**32, 'not Android 64-bit'
                    assert [version(n) for n in ('paramiko', 'bcrypt', 'PyNaCl')] == ['5.1.0', '5.1.0', '1.6.2'], 'APK dependency pins'
                    result = unittest.TextTestRunner().run(unittest.defaultTestLoader.loadTestsFromTestCase(AndroidSftpIntegrationTest))
                    if not result.wasSuccessful() or result.testsRun < 3 or result.skipped:
                        raise AssertionError('The packaged SFTP client/server fixture failed')
                    """, scope);
        } finally {
            Activity last = activity;
            test.runOnMainSync(last::finish);
        }
    }

    private static void checkFixture(PyObject builtins, PyObject scope, String operation) {
        String call = switch (operation) {
            case "restart" -> "apk_sftp_fixture_status(lifecycle.verify_after_foreground_return)";
            case "close" -> "apk_sftp_fixture_status(lifecycle.close)";
            default -> throw new IllegalArgumentException("Invalid SFTP acceptance operation");
        };
        String status = builtins.callAttr("eval", call, scope).toString();
        if (!"ok".equals(status)) {
            String safeStatus = switch (status) {
                case "assertion", "filesystem", "runtime", "unexpected" -> status;
                default -> "close".equals(operation) ? summarizeCleanupStatus(status) : "unexpected";
            };
            android.util.Log.e("SftpApkAcceptance", operation + " failed: " + safeStatus);
            throw new AssertionError("SFTP lifecycle " + operation + " failed: " + safeStatus);
        }
    }

    private static String summarizeCleanupStatus(String status) {
        if (!safeCleanupStatus(status)) return "unexpected";
        // Keep the historical filesystem signature searchable for CI triage.
        return status.contains("=filesystem-") ? "filesystem " + status : status;
    }

    private static boolean safeSetupStatus(String status) {
        String[] parts = status.split(";", -1);
        return parts.length <= 2 && parts[0].matches("(configure|database|login(?:-form|-submit|-session)?|permissions|port|settings|stopped|start)"
                + "/(http-[1-5][0-9]{2}|OSError|ValueError|RuntimeError|AssertionError|exception)")
                && (parts.length == 1 || safeCleanupStatus(parts[1]));
    }

    private static void verifyDiagnosticCodes() {
        if (!safeSetupStatus("login-submit/http-403")
                || !safeSetupStatus("start/OSError;cleanup/listener=filesystem-ebusy,temp-dir=filesystem-enotempty")
                || !safeSetupStatus("start/OSError;cleanup/temp-dir=filesystem-enotempty-database")
                || !safeSetupStatus("configure/RuntimeError;cleanup/http-gate=runtime")
                || safeSetupStatus("start/OSError;cleanup/http-gate=filesystem-enotempty-database")
                || safeSetupStatus("start/OSError;cleanup/listener=filesystem-enotempty-database")
                || safeSetupStatus("start/OSError;cleanup/temp-dir=filesystem-enotempty-private")
                || safeSetupStatus("start/OSError;cleanup/temp-dir=filesystem-/private/path")
                || safeSetupStatus("start/OSError;cleanup/temp-dir=runtime;extra")
                || safeSetupStatus("start/OSError;")) {
            throw new AssertionError("SFTP setup diagnostic allowlist regression");
        }
    }

    private static boolean safeCleanupStatus(String status) {
        String kind = "(?:assertion|runtime|unexpected|filesystem-(?:"
                + "eacces|ebusy|eexist|eio|einval|emfile|enoent|enospc|enotempty|eperm|erofs|estale|other))";
        String classified = "filesystem-enotempty-(?:archive|database|configuration|other|mixed|empty|limited|unavailable)";
        String pair = "(?:(?:listener|app-config|environment|http-gate)=" + kind + "|temp-dir=(?:" + kind
                + "|" + classified + "))";
        return status.length() <= 200 && status.matches("cleanup/" + pair + "(?:," + pair + "){0,4}");
    }

    private static Activity startFromLauncher(Instrumentation test) {
        Context context = test.getTargetContext();
        // Exactly the first-run "lokal fortfahren" choice used by the other
        // disposable APK checks; BootstrapActivity still runs native auth.
        if (!context.getSharedPreferences("simpleoffice-android-identity", Context.MODE_PRIVATE)
                .edit().putBoolean("identity-ready", true).putString("google-email", "").commit()) {
            throw new AssertionError("Could not save the disposable local-only launch choice");
        }
        Instrumentation.ActivityMonitor navigation = test.addMonitor(NavigationActivity.class.getName(), null, false);
        Intent launcher = new Intent(Intent.ACTION_MAIN)
                .addCategory(Intent.CATEGORY_LAUNCHER)
                .setClass(context, BootstrapActivity.class)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
        android.util.Log.i("SftpApkAcceptance", "launch regular BootstrapActivity");
        test.startActivitySync(launcher);
        Activity activity = test.waitForMonitorWithTimeout(navigation, 150_000);
        if (activity == null) throw new AssertionError("The regular launcher did not open NavigationActivity");
        android.util.Log.i("SftpApkAcceptance", "authenticated launcher opened NavigationActivity");
        return activity;
    }

    private static void assertForegroundReady(Python python) {
        long deadline = SystemClock.elapsedRealtime() + 12_000;
        while (SystemClock.elapsedRealtime() < deadline) {
            var owner = python.getModule("app.android_sftp_server").get("_foreground_owner");
            if (owner != null && !owner.toString().isEmpty()) return;
            SystemClock.sleep(120);
        }
        throw new AssertionError("Android SFTP did not receive the real Activity resume");
    }

    private static void waitForBackend() throws Exception {
        long deadline = SystemClock.elapsedRealtime() + 55_000;
        while (SystemClock.elapsedRealtime() < deadline) {
            if (Python.isStarted()) {
                try (Socket ready = new Socket()) {
                    ready.connect(new InetSocketAddress("127.0.0.1", 8765), 300);
                    return;
                } catch (java.io.IOException notReady) {
                    // The ordinary APK still initializes its local backend.
                }
            }
            SystemClock.sleep(300);
        }
        throw new AssertionError("The ordinary APK did not start its bundled backend");
    }
}
