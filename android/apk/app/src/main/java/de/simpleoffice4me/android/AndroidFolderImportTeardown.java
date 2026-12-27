package de.simpleoffice4me.android;

/** Local worker teardown barrier; does not decide server commit or grant ownership. */
final class AndroidFolderImportTeardown {
    interface OwnerQueue {
        boolean post(Runnable callback);
    }

    private boolean active;
    private boolean paused;
    private boolean failed;
    private boolean quiescent;
    private boolean registered;
    private boolean dispatched;
    private OwnerQueue ownerQueue;
    private Runnable callback;

    synchronized boolean enter() {
        if (active || paused) return false;
        active = true;
        return true;
    }

    synchronized boolean active() { return active; }
    synchronized boolean paused() { return paused; }
    synchronized boolean failed() { return failed; }
    synchronized boolean quiescent() { return quiescent && !failed; }

    synchronized void requestPause() { paused = true; }

    synchronized void leave(boolean cleanupSucceeded) {
        active = false;
        if (!cleanupSucceeded) fail();
    }

    synchronized void fail() {
        failed = true;
        if (registered) dispatched = true;
        ownerQueue = null;
        callback = null;
    }

    // The owner queue must enqueue, not invoke inline. Android uses Handler.post.
    synchronized boolean register(OwnerQueue queue, Runnable onQuiescent) {
        if (registered || queue == null || onQuiescent == null) return false;
        registered = true;
        if (failed) {
            dispatched = true;
            return true;
        }
        ownerQueue = queue;
        callback = onQuiescent;
        postIfReady();
        return true;
    }

    synchronized void markQuiescent() {
        if (paused && !active && !failed) {
            quiescent = true;
            postIfReady();
        }
    }

    private void postIfReady() {
        if (!quiescent || failed || !registered || dispatched) return;
        dispatched = true;
        try {
            if (!ownerQueue.post(callback)) failed = true;
        } catch (RuntimeException error) {
            failed = true;
        } finally {
            // No second delivery or retained owner if posting was rejected.
            ownerQueue = null;
            callback = null;
        }
    }
}
