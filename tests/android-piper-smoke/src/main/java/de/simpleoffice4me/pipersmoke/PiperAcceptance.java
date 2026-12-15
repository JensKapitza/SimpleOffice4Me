// SPDX-License-Identifier: GPL-3.0-or-later
package de.simpleoffice4me.pipersmoke;

import android.app.Activity;
import android.app.Instrumentation;
import android.content.Context;
import android.content.pm.PackageManager;
import android.os.Bundle;
import android.os.Process;
import com.chaquo.python.Python;
import com.chaquo.python.android.AndroidPlatform;
import java.io.File;
import java.io.InputStream;
import java.nio.file.Files;

public final class PiperAcceptance extends Instrumentation {
    @Override public void onCreate(Bundle arguments) {
        super.onCreate(arguments);
        start();
    }

    @Override public void onStart() {
        Bundle output = new Bundle();
        try {
            Context context = getTargetContext();
            if (context.getPackageManager().checkPermission(
                    android.Manifest.permission.INTERNET, context.getPackageName())
                    != PackageManager.PERMISSION_DENIED) {
                throw new IllegalStateException("Acceptance APK must be offline");
            }
            if (!Process.is64Bit()) throw new IllegalStateException("Acceptance process is not 64-bit");
            File root = context.getNoBackupFilesDir();
            String voice = "de_DE-thorsten_scratch-medium.onnx";
            for (String name : new String[]{voice, voice + ".json"}) {
                try (InputStream source = context.getAssets().open(name)) {
                    Files.copy(source, new File(root, name).toPath());
                }
            }
            Python.start(new AndroidPlatform(context));
            Python.getInstance().getModule("piper_acceptance")
                    .callAttr("accept", root.getAbsolutePath());
            output.putString("stream", "PIPER_NATIVE_OFFLINE_ACCEPTANCE_OK");
            finish(Activity.RESULT_OK, output);
        } catch (Exception | LinkageError failure) {
            output.putString("stream", "Piper acceptance failed: " + android.util.Log.getStackTraceString(failure));
            finish(Activity.RESULT_CANCELED, output);
        }
    }
}
