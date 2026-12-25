package de.simpleoffice4me.android;

import android.graphics.Insets;
import android.os.Build;
import android.view.View;
import android.view.WindowInsets;

/** Keep the application content clear of Android's enforced edge-to-edge bars. */
final class AndroidContentInsets {
    private AndroidContentInsets() {}

    static int bottomPadding(int navigation, int keyboard) {
        return Math.max(navigation, keyboard);
    }

    static void apply(View root) {
        // Old Android versions already fit the content to the window by default.
        if (Build.VERSION.SDK_INT < 35) return;
        final int left = root.getPaddingLeft();
        final int top = root.getPaddingTop();
        final int right = root.getPaddingRight();
        final int bottom = root.getPaddingBottom();
        root.setOnApplyWindowInsetsListener((view, insets) -> {
            Insets bars = insets.getInsets(
                    WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout());
            Insets keyboard = insets.getInsets(WindowInsets.Type.ime());
            view.setPadding(left + bars.left, top + bars.top, right + bars.right,
                    bottom + bottomPadding(bars.bottom, keyboard.bottom));
            // The root has already fitted the system bars and keyboard.
            return WindowInsets.CONSUMED;
        });
        root.requestApplyInsets();
    }
}
