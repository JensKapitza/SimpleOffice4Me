package de.simpleoffice4me.android;

import java.util.ArrayList;
import java.util.IdentityHashMap;
import java.util.List;
import java.util.Map;

/** Tracks native folder tasks until local retirement, independently of UI task state. */
final class AndroidFolderImportRetirements {
    enum State { PENDING, CLEAN, FAILED }

    interface Task {
        State retirementState();
        void observePause(Runnable onQuiescent);
    }

    static final class Tracker {
        private static final int MAX_OUTSTANDING = 32;
        private final List<Task> tasks = new ArrayList<>();
        private final IdentityHashMap<Object, Boolean> pending = new IdentityHashMap<>();
        private boolean retired;
        private boolean ownerDrained;
        private boolean failed;
        private boolean registered;
        private AndroidFolderImportTeardown.OwnerQueue queue;
        private Runnable observer;

        synchronized boolean track(Task task) {
            if (retired || task == null) return false;
            prune();
            if (tasks.stream().anyMatch(previous -> previous == task) || tasks.size() >= MAX_OUTSTANDING) return false;
            tasks.add(task);
            return true;
        }

        private void prune() {
            tasks.removeIf(task -> {
                State state = task.retirementState();
                if (state == State.FAILED) failed = true;
                return state != State.PENDING;
            });
        }

        private synchronized Map<Object, Task> seal() {
            if (retired) return null;
            retired = true;
            Map<Object, Task> work = new IdentityHashMap<>();
            for (Task task : tasks) {
                Object token = new Object();
                pending.put(token, Boolean.TRUE);
                work.put(token, task);
            }
            // No provider/task lock on the caller's owner thread. The
            // process barrier retains only opaque pending tokens.
            tasks.clear();
            return work;
        }

        void retire(AndroidFolderImportTeardown.OwnerQueue owner) {
            Map<Object, Task> work = seal();
            if (work != null) perform(work, owner);
        }

        void retireAsync(AndroidFolderImportTeardown.OwnerQueue owner, java.util.concurrent.Executor worker) {
            Map<Object, Task> work = seal();
            if (work == null) return;
            try {
                worker.execute(() -> perform(work, owner));
            } catch (RuntimeException error) {
                for (Object token : work.keySet()) reject(token);
                rejectOwnerDrain();
            }
        }

        private void perform(Map<Object, Task> work, AndroidFolderImportTeardown.OwnerQueue owner) {
            for (Map.Entry<Object, Task> item : work.entrySet()) {
                Object token = item.getKey();
                try {
                    State state = item.getValue().retirementState();
                    if (state == State.CLEAN) acknowledge(token);
                    else if (state == State.FAILED) reject(token);
                    else item.getValue().observePause(() -> acknowledge(token));
                } catch (RuntimeException error) {
                    reject(token);
                }
            }
            // Even already-clean workers may have posted terminal UI/resume
            // feedback. FIFO owner drain prevents a false clean observation.
            try {
                if (owner == null || !owner.post(this::ownerDrained)) rejectOwnerDrain();
            } catch (RuntimeException error) {
                rejectOwnerDrain();
            }
        }

        private synchronized void ownerDrained() {
            ownerDrained = true;
            notifyIfClean();
        }

        private synchronized void rejectOwnerDrain() {
            failed = true;
            abandonObserver();
        }

        synchronized State state() {
            if (failed) return State.FAILED;
            return retired && ownerDrained && pending.isEmpty() ? State.CLEAN : State.PENDING;
        }

        synchronized boolean observe(AndroidFolderImportTeardown.OwnerQueue owner, Runnable callback) {
            if (registered || owner == null || callback == null) return false;
            registered = true;
            if (failed) return true;
            queue = owner;
            observer = callback;
            notifyIfClean();
            return true;
        }

        synchronized void abandonObserver() {
            // A timed-out replacement must release its callback, not make
            // this incomplete barrier look clean.
            registered = true;
            queue = null;
            observer = null;
        }

        private synchronized void acknowledge(Object token) {
            if (pending.remove(token) != null) notifyIfClean();
        }

        private synchronized void reject(Object token) {
            if (pending.remove(token) == null) return;
            failed = true;
            abandonObserver();
        }

        private void notifyIfClean() {
            if (state() != State.CLEAN || observer == null) return;
            try {
                if (!queue.post(observer)) failed = true;
            } catch (RuntimeException error) {
                failed = true;
            } finally {
                queue = null;
                observer = null;
            }
        }
    }

    // Retains old retirement barriers after ordinary onDestroy and Activity
    // recreation. Unknown or excessive outstanding state never appears clean.
    private static final int MAX_RETIRED = 32;
    private final List<Tracker> retired = new ArrayList<>();
    private boolean failed;

    synchronized void record(Tracker tracker) {
        prune();
        if (failed || retired.contains(tracker)) return;
        if (tracker == null) {
            failed = true;
            retired.clear();
            return;
        }
        if (retired.size() >= MAX_RETIRED) {
            failed = true;
            retired.clear();
            return;
        }
        retired.add(tracker);
    }

    synchronized State state() {
        prune();
        if (failed) return State.FAILED;
        return retired.isEmpty() ? State.CLEAN : State.PENDING;
    }

    private void prune() {
        retired.removeIf(tracker -> {
            State state = tracker.state();
            if (state == State.FAILED) failed = true;
            return state != State.PENDING;
        });
        if (failed) retired.clear();
    }
}
