// SPDX-License-Identifier: GPL-3.0-or-later
package de.simpleoffice4me.android;

import android.app.Activity;
import android.app.Instrumentation;
import android.os.Bundle;
import android.os.SystemClock;
import com.chaquo.python.PyObject;
import com.chaquo.python.Python;
import java.io.File;
import java.io.InputStream;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;

/** Fresh emulator only: run the installed application, not instrumentation's native libraries. */
public final class AndroidPiperAcceptance extends Instrumentation {
    @Override public void onCreate(Bundle arguments) {
        super.onCreate(arguments);
        start();
    }

    @Override public void onStart() {
        Bundle output = new Bundle();
        Activity activity = null;
        int result = Activity.RESULT_CANCELED;
        try {
            // Same disposable first-run local account as the existing regular APK smoke.
            activity = AndroidSftpAcceptance.startFromLauncher(this);
            awaitBackend();

            var python = Python.getInstance();
            var builtins = python.getModule("builtins");
            PyObject scope = builtins.callAttr("dict");
            try (InputStream source = getContext().getAssets().open("ordinary_piper_acceptance.py")) {
                builtins.callAttr("exec", new String(source.readAllBytes(), StandardCharsets.UTF_8), scope);
            }
            File fixture = new File(scope.callAttr("__getitem__", "fixture_dir").toString());
            String voice = "de_DE-thorsten_scratch-medium.onnx";
            for (String name : new String[]{voice, voice + ".json"}) {
                try (InputStream source = getContext().getAssets().open(name)) {
                    Files.copy(source, new File(fixture, name).toPath());
                }
            }
            builtins.callAttr("exec", "verify_installed_apk()", scope);
            output.putString("stream", "PIPER_NATIVE_OFFLINE_ACCEPTANCE_OK");
            result = Activity.RESULT_OK;
        } catch (Exception | LinkageError | AssertionError failure) {
            output.putString("stream", "Installed Android Piper acceptance failed: " + android.util.Log.getStackTraceString(failure));
        } finally {
            if (activity != null) {
                Activity launched = activity;
                runOnMainSync(launched::finish);
            }
        }
        finish(result, output);
    }

    private static void awaitBackend() throws Exception {
        long deadline = SystemClock.elapsedRealtime() + 150_000;
        while (SystemClock.elapsedRealtime() < deadline) {
            if (Python.isStarted()) {
                try (var socket = new Socket()) {
                    socket.connect(new InetSocketAddress("127.0.0.1", 8765), 1000);
                    return;
                } catch (java.io.IOException expected) {
                    // The actual APK is still unpacking or starting Flask.
                }
            }
            SystemClock.sleep(250);
        }
        throw new AssertionError("The installed APK did not start Flask");
    }
}
