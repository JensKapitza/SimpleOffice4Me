package de.simpleoffice4me.android;

import android.app.Activity;
import android.app.Instrumentation;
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
        Intent launch = new Intent(test.getTargetContext(), MainActivity.class)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
        Activity activity = test.startActivitySync(launch);
        try {
            waitForBackend();
            Python python = Python.getInstance();
            PyObject builtins = python.getModule("builtins");
            PyObject scope = builtins.callAttr("dict");
            try (var source = test.getContext().getAssets().open("test_android_sftp_integration.py")) {
                var text = new java.io.ByteArrayOutputStream();
                byte[] buffer = new byte[4096];
                for (int count; (count = source.read(buffer)) != -1; ) text.write(buffer, 0, count);
                builtins.callAttr("exec", new String(text.toByteArray(), StandardCharsets.UTF_8), scope);
            }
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
            test.runOnMainSync(activity::finish);
        }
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
