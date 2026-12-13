package de.simpleoffice4me.android;

import android.app.Activity;
import android.app.Instrumentation;
import android.os.Bundle;
import android.provider.Settings;

import com.chaquo.python.PyObject;
import com.chaquo.python.Python;

import java.io.ByteArrayOutputStream;
import java.nio.charset.StandardCharsets;

/** Runs only in the test APK against disposable TLS listeners and the normal package. */
final class AndroidPeerClockAcceptance {
    private AndroidPeerClockAcceptance() {}

    static void verify(Instrumentation test, Bundle resultBundle) throws Exception {
        resultBundle.putString("stage", "offline_guard");
        if (Settings.Global.getInt(test.getTargetContext().getContentResolver(),
                Settings.Global.AIRPLANE_MODE_ON, 0) != 1) {
            throw new IllegalStateException("airplane mode required");
        }
        resultBundle.putString("stage", "launcher");
        Activity activity = AndroidSftpAcceptance.startFromLauncher(test);
        try {
            resultBundle.putString("stage", "bundled_backend");
            AndroidSftpAcceptance.waitForBackend();
            resultBundle.putString("stage", "fixture_import");
            PyObject builtins = Python.getInstance().getModule("builtins");
            PyObject scope = builtins.callAttr("dict");
            try (var source = test.getContext().getAssets().open("peer_clock_acceptance.py")) {
                var out = new ByteArrayOutputStream();
                byte[] buffer = new byte[4096];
                for (int count; (count = source.read(buffer)) != -1; ) out.write(buffer, 0, count);
                builtins.callAttr("exec", new String(out.toByteArray(), StandardCharsets.UTF_8), scope);
            }
            resultBundle.putString("stage", "fixture_call");
            PyObject check = scope.callAttr("get", "android_clock_acceptance");
            String result = check.call(test.getTargetContext().getCacheDir().getAbsolutePath()).toString();
            if (!"pass".equals(result)) {
                if (result != null && result.matches("(runtime|temp|identity|listeners|grants|untrusted|parallel|provider_revoke|consumer_revoke)/[A-Za-z][A-Za-z0-9_]{0,38}")) {
                    resultBundle.putString("stage", result);
                }
                throw new AssertionError("peer clock fixture failed");
            }
            resultBundle.remove("stage");
        } finally {
            test.runOnMainSync(activity::finish);
        }
    }
}
