package de.simpleoffice4me.android;

import android.app.Activity;
import android.app.Application;
import android.app.Instrumentation;
import android.content.Context;
import android.content.Intent;
import android.graphics.Insets;
import android.graphics.Rect;
import android.os.Build;
import android.os.Bundle;
import android.view.View;
import android.view.ViewGroup;
import android.view.ViewTreeObserver;
import android.view.WindowInsets;
import android.view.WindowMetrics;
import android.widget.ProgressBar;
import android.widget.TextView;

import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;

/** Observe the production BootstrapActivity's real first layout before it can transition.
 * No test-only Activity, replacement content, startup pause or modification to app code.
 * The caller runs only on a newly provisioned disposable API 35 emulator.
 */
final class AndroidBootstrapInsetsAcceptance {
    static void verify(Instrumentation runner, Bundle result) throws Exception {
        require(Build.VERSION.SDK_INT == 35, "API 35 emulator required");
        Context target = runner.getTargetContext();
        Application application = (Application) target.getApplicationContext();
        // Same empty local-identity selection as the ordinary fresh emulator smoke.
        require(!target.getSharedPreferences("simpleoffice-android-identity", Context.MODE_PRIVATE)
                .contains("identity-ready"), "Fresh identity required");
        require(target.getSharedPreferences("simpleoffice-android-identity", Context.MODE_PRIVATE)
                .edit().putBoolean("identity-ready", true).putString("google-email", "").commit(),
                "Could not seed disposable local identity");

        CountDownLatch measured = new CountDownLatch(1);
        AtomicReference<AssertionError> failure = new AtomicReference<>();
        Application.ActivityLifecycleCallbacks observer = new Application.ActivityLifecycleCallbacks() {
            @Override public void onActivityPostCreated(Activity activity, Bundle state) {
                if (!(activity instanceof BootstrapActivity)) return;
                View decor = activity.getWindow().getDecorView();
                decor.getViewTreeObserver().addOnPreDrawListener(new ViewTreeObserver.OnPreDrawListener() {
                    @Override public boolean onPreDraw() {
                        WindowInsets insets = decor.getRootWindowInsets();
                        if (insets == null || !insets.isVisible(WindowInsets.Type.statusBars())
                                || !insets.isVisible(WindowInsets.Type.navigationBars())
                                || decor.getWidth() == 0 || decor.getHeight() == 0) return true;
                        decor.getViewTreeObserver().removeOnPreDrawListener(this);
                        try {
                            verifyGeometry(activity, insets, result);
                        } catch (AssertionError error) {
                            failure.set(error);
                        } finally {
                            measured.countDown();
                        }
                        return true; // Never block a frame or hold startup open.
                    }
                });
            }

            @Override public void onActivityCreated(Activity a, Bundle b) {}
            @Override public void onActivityStarted(Activity a) {}
            @Override public void onActivityResumed(Activity a) {}
            @Override public void onActivityPaused(Activity a) {}
            @Override public void onActivityStopped(Activity a) {}
            @Override public void onActivitySaveInstanceState(Activity a, Bundle b) {}
            @Override public void onActivityDestroyed(Activity a) {}
        };
        runner.runOnMainSync(() -> application.registerActivityLifecycleCallbacks(observer));
        try {
            Intent intent = new Intent(Intent.ACTION_MAIN)
                    .addCategory(Intent.CATEGORY_LAUNCHER)
                    .setClassName(target.getPackageName(), BootstrapActivity.class.getName())
                    .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            // Register before launching, don't depend on adb am start -W timing.
            target.startActivity(intent);
            require(measured.await(30, TimeUnit.SECONDS),
                    "No actual BootstrapActivity pre-draw with visible system bars");
            if (failure.get() != null) throw failure.get();
        } finally {
            runner.runOnMainSync(() -> application.unregisterActivityLifecycleCallbacks(observer));
        }
    }

    private static void verifyGeometry(Activity activity, WindowInsets insets, Bundle result) {
        WindowMetrics metrics = activity.getWindowManager().getCurrentWindowMetrics();
        Rect window = metrics.getBounds();
        int flags = WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout();
        Insets bars = insets.getInsets(flags);
        require(bars.top > 0 && bars.bottom > 0 && !insets.isVisible(WindowInsets.Type.ime()),
                "Expected measured top and bottom bars with keyboard closed");
        require(bars.equals(metrics.getWindowInsets().getInsets(flags)),
                "Window and root system insets disagree");
        Rect safe = new Rect(window.left + bars.left, window.top + bars.top,
                window.right - bars.right, window.bottom - bars.bottom);
        ViewGroup content = activity.findViewById(android.R.id.content);
        require(content != null && content.getChildCount() == 1
                && content.getChildAt(0) instanceof ViewGroup, "Unexpected bootstrap root");
        ViewGroup root = (ViewGroup) content.getChildAt(0);
        require(root.getChildCount() == 2 && root.getChildAt(0) instanceof TextView
                && root.getChildAt(1) instanceof ProgressBar, "Unexpected production splash children");
        View statusView = root.getChildAt(0), progressView = root.getChildAt(1);
        Rect status = bounds(statusView), progress = bounds(progressView);
        require(statusView.isShown() && status.left == safe.left && status.top == safe.top
                && status.right == safe.right && status.height() > 0 && safe.contains(status),
                "Bootstrap text bounds differ from native safe rectangle");
        require(progressView.isShown() && progress.width() > 0 && progress.height() > 0
                && safe.contains(progress), "Bootstrap progress overlaps native system bars");
        result.putString("simpleoffice_android_bootstrap_safe", safe.toShortString());
        result.putString("simpleoffice_android_bootstrap_status", status.toShortString());
        result.putString("simpleoffice_android_bootstrap_progress", progress.toShortString());
    }

    private static Rect bounds(View view) {
        int[] location = new int[2];
        view.getLocationOnScreen(location);
        // Actual, unclipped native view dimensions, not accessibility clipping.
        return new Rect(location[0], location[1], location[0] + view.getWidth(),
                location[1] + view.getHeight());
    }

    private static void require(boolean valid, String message) {
        if (!valid) throw new AssertionError(message);
    }
}
