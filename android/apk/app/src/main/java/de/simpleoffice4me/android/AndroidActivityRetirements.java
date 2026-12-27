package de.simpleoffice4me.android;

import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.ExecutorService;

/** Process-held executor barriers: ordinary destruction cannot masquerade as a cold start. */
final class AndroidActivityRetirements {
    enum State { PENDING, CLEAN, FAILED }
    static final AndroidActivityRetirements PROCESS = new AndroidActivityRetirements();

    static final class Barrier {
        private final ExecutorService[] workers;
        private boolean destroyed;
        private boolean drainRequested;
        private boolean drained;
        private boolean failed;

        Barrier(ExecutorService... workers) {
            this.workers = workers.clone();
            for (ExecutorService worker : this.workers) {
                if (worker == null) failed = true;
            }
        }

        synchronized void destroyed() { destroyed = true; }

        synchronized State poll(AndroidFolderImportTeardown.OwnerQueue ownerQueue) {
            if (failed) return State.FAILED;
            if (!destroyed) return State.PENDING;
            for (ExecutorService worker : workers) {
                if (!worker.isTerminated()) return State.PENDING;
            }
            if (!drainRequested) {
                drainRequested = true;
                try {
                    // Workers may have queued owner callbacks before termination.
                    // Enqueue the drain only after every executor terminated.
                    if (ownerQueue == null || !ownerQueue.post(this::drained)) failed = true;
                } catch (RuntimeException error) {
                    failed = true;
                }
            }
            if (failed) return State.FAILED;
            return drained ? State.CLEAN : State.PENDING;
        }

        private synchronized void drained() { drained = true; }
    }

    private static final int MAX_PENDING = 32;
    private final List<Barrier> pending = new ArrayList<>();
    private boolean failed;

    synchronized Barrier begin(AndroidFolderImportTeardown.OwnerQueue ownerQueue, ExecutorService... workers) {
        // Ordinary recreation may happen many times without another Bootstrap.
        // Prune completed earlier barriers and enqueue any needed owner drain.
        poll(ownerQueue);
        Barrier barrier = new Barrier(workers);
        if (failed || pending.size() >= MAX_PENDING) {
            failed = true;
            pending.clear();
        } else {
            pending.add(barrier);
        }
        return barrier;
    }

    synchronized State poll(AndroidFolderImportTeardown.OwnerQueue ownerQueue) {
        if (failed) return State.FAILED;
        pending.removeIf(barrier -> {
            State state = barrier.poll(ownerQueue);
            if (state == State.FAILED) failed = true;
            return state != State.PENDING;
        });
        if (failed) {
            pending.clear();
            return State.FAILED;
        }
        return pending.isEmpty() ? State.CLEAN : State.PENDING;
    }
}
