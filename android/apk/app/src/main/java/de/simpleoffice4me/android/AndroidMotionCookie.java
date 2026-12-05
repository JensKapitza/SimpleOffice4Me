package de.simpleoffice4me.android;

/** A changed cookie can only start a new authenticated capture, never publish an old sample. */
record AndroidMotionCookie(String value, boolean refreshed) {
    boolean matches(String current) {
        return value.equals(current);
    }

    AndroidMotionCookie replacement(String current) {
        return refreshed || current == null || current.isEmpty() || matches(current)
                ? null : new AndroidMotionCookie(current, true);
    }
}
