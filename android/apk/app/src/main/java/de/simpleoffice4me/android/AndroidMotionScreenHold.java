package de.simpleoffice4me.android;

/** Screen-only lease, owned by a single visible native Motion page. UI thread only. */
final class AndroidMotionScreenHold {
    static final long LEASE_MS = 75_000;

    interface Surface {
        boolean isKeptOn();
        void keepOn(boolean enabled);
    }

    interface Timer {
        boolean later(Runnable action, long millis);
        void cancel(Runnable action);
    }

    private final Timer timer;
    private Runnable expiry;
    private Surface surface;
    private boolean ownsFlag;
    private int generation;
    private boolean closed;

    AndroidMotionScreenHold(Timer timer) {
        this.timer = timer;
    }

    boolean hold(int series, Surface target, Runnable expired) {
        if (series <= 0 || series < generation || (series == generation && closed)) return false;
        if (series != generation || surface != target) release();
        generation = series;
        closed = false;
        surface = target;
        if (!surface.isKeptOn()) {
            surface.keepOn(true);
            ownsFlag = true;
        }
        if (expiry != null) timer.cancel(expiry);
        Runnable timerTask = new Runnable() {
            @Override public void run() {
                if (expiry != this) return;
                stop(series);
                expired.run();
            }
        };
        expiry = timerTask;
        if (timer.later(timerTask, LEASE_MS)) return true;
        stop(series);
        return false;
    }

    void stop(int series) {
        if (series <= 0 || series < generation) return;
        release();
        generation = series;
        closed = true;
    }

    void suspend(int series) {
        if (series > 0 && series == generation && !closed) release();
    }

    void clear() {
        release();
        generation = 0;
        closed = false;
    }

    private void release() {
        if (expiry != null) timer.cancel(expiry);
        expiry = null;
        if (ownsFlag && surface != null) surface.keepOn(false);
        surface = null;
        ownsFlag = false;
    }
}
