package de.simpleoffice4me.android;

import android.app.Activity;
import android.app.Instrumentation;
import android.provider.Settings;

import com.chaquo.python.PyObject;
import com.chaquo.python.Python;

import java.io.ByteArrayOutputStream;
import java.nio.charset.StandardCharsets;

/** Runs only in the test APK against disposable TLS listeners and the normal package. */
final class AndroidPeerClockAcceptance {
    private AndroidPeerClockAcceptance() {}

    static void verify(Instrumentation test) throws Exception {
        if (Settings.Global.getInt(test.getTargetContext().getContentResolver(),
                Settings.Global.AIRPLANE_MODE_ON, 0) != 1) {
            throw new IllegalStateException("airplane mode required");
        }
        Activity activity = AndroidSftpAcceptance.startFromLauncher(test);
        try {
            AndroidSftpAcceptance.waitForBackend();
            PyObject builtins = Python.getInstance().getModule("builtins");
            PyObject scope = builtins.callAttr("dict");
            try (var source = test.getContext().getAssets().open("peer_clock_acceptance.py")) {
                var out = new ByteArrayOutputStream();
                byte[] buffer = new byte[4096];
                for (int count; (count = source.read(buffer)) != -1; ) out.write(buffer, 0, count);
                builtins.callAttr("exec", new String(out.toByteArray(), StandardCharsets.UTF_8), scope);
            }
            scope.callAttr("__setitem__", "fixture_root", test.getTargetContext().getCacheDir().getAbsolutePath());
            String result = builtins.callAttr("eval", "verify_clock_proxy(fixture_root)", scope).toString();
            if (!"pass".equals(result)) throw new AssertionError("peer clock fixture failed");
        } finally {
            test.runOnMainSync(activity::finish);
        }
    }
}
