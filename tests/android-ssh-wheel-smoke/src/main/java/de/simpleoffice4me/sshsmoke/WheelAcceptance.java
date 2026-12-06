package de.simpleoffice4me.sshsmoke;

import android.app.Activity;
import android.app.Instrumentation;
import android.os.Build;
import android.os.Bundle;
import com.chaquo.python.Python;
import com.chaquo.python.android.AndroidPlatform;

/** Separate test-only APK, with no activities or services exposed. */
public final class WheelAcceptance extends Instrumentation {
    @Override public void onCreate(Bundle args) {
        super.onCreate(args);
        if (args == null || !"yes".equals(args.getString("disposable"))
                || !("ranchu".equals(Build.HARDWARE) || "goldfish".equals(Build.HARDWARE))) {
            finish(Activity.RESULT_CANCELED, new Bundle());
            return;
        }
        start();
    }

    @Override public void onStart() {
        Bundle result = new Bundle();
        try {
            if (!Python.isStarted()) Python.start(new AndroidPlatform(getTargetContext()));
            String marker = Python.getInstance().getModule("ssh_wheel_smoke").callAttr("run").toString();
            if (!"pass".equals(marker)) throw new IllegalStateException("missing SSH smoke marker");
            result.putString("simpleoffice_ssh_wheels", marker);
            finish(Activity.RESULT_OK, result);
        } catch (RuntimeException | LinkageError failure) {
            // Inputs and error details are limited to the disposable synthetic fixture.
            result.putString("failure", failure.toString());
            finish(Activity.RESULT_CANCELED, result);
        }
    }
}
