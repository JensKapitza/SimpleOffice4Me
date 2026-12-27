package de.simpleoffice4me.android;

import org.junit.Test;

public class AndroidFolderImportTeardownTest {
    private static void check(boolean value, String test) {
        if (!value) throw new AssertionError(test);
    }

    @Test
    public void localWorkerTeardownNotifiesOwnerExactlyOnceAfterCleanup() throws Exception {
        var active = new AndroidFolderImportTeardown();
        var queue = new java.util.concurrent.LinkedBlockingQueue<Runnable>();
        var observed = new java.util.concurrent.atomic.AtomicInteger();
        var actualThread = new java.util.concurrent.atomic.AtomicReference<Thread>();
        check(active.enter() && !active.enter(), "one worker");
        active.requestPause();
        check(active.register(queue::offer, () -> { actualThread.set(Thread.currentThread()); observed.incrementAndGet(); }), "one observer");
        check(!active.register(queue::offer, observed::incrementAndGet), "duplicate observer rejected");
        active.markQuiescent();
        check(queue.isEmpty() && observed.get()==0 && !active.quiescent(), "running not quiescent");
        active.leave(true);
        check(queue.isEmpty(), "worker completion alone is not final cleanup proof");
        active.markQuiescent();
        active.markQuiescent();
        check(queue.size()==1 && observed.get()==0 && active.quiescent() && !active.enter(), "posted once, no new worker");
        var owner = new Thread(queue.take(), "test-owner");
        owner.start(); owner.join(1000);
        check(!owner.isAlive() && observed.get()==1 && actualThread.get()==owner, "owner dispatch");
    
        var idle = new AndroidFolderImportTeardown();
        idle.requestPause();
        check(idle.register(queue::offer, observed::incrementAndGet), "idle observer");
        check(queue.isEmpty(), "idle before resource cleanup");
        idle.markQuiescent();
        check(queue.size()==1, "idle after cleanup");
        queue.take().run();
        check(observed.get()==2 && !idle.enter(), "idle one delivery and queued work denied");
    
        var late = new AndroidFolderImportTeardown();
        late.requestPause(); late.markQuiescent();
        check(late.register(queue::offer, observed::incrementAndGet), "late observer");
        check(queue.size()==1, "late observer one enqueue");
        queue.take().run();
        check(observed.get()==3, "late exactly once");
    
        var retry = new AndroidFolderImportTeardown();
        check(retry.enter(), "normal run");
        retry.leave(true);
        check(retry.enter(), "retry allowed before pause");
        retry.leave(true); retry.requestPause(); retry.markQuiescent();
        check(!retry.enter(), "paused retry denied");
    
        var failure = new AndroidFolderImportTeardown();
        check(failure.enter(), "faulted worker");
        failure.requestPause(); failure.register(queue::offer, observed::incrementAndGet);
        failure.leave(false); failure.markQuiescent();
        check(queue.isEmpty() && !failure.quiescent() && !failure.enter(), "cleanup failure no callback");
        var lateFailure = new AndroidFolderImportTeardown();
        lateFailure.requestPause(); lateFailure.fail();
        check(lateFailure.register(queue::offer, observed::incrementAndGet), "late failure observer held closed");
        lateFailure.markQuiescent();
        check(queue.isEmpty() && !lateFailure.quiescent(), "late failure no enqueue");
    
        var idleFailure = new AndroidFolderImportTeardown();
        idleFailure.requestPause(); idleFailure.register(queue::offer, observed::incrementAndGet);
        idleFailure.fail(); idleFailure.markQuiescent();
        check(queue.isEmpty() && !idleFailure.quiescent(), "idle cleanup failure");
    
        var refused = new AndroidFolderImportTeardown();
        refused.requestPause(); refused.register(callback -> false, observed::incrementAndGet);
        refused.markQuiescent(); refused.markQuiescent();
        check(!refused.quiescent() && !refused.register(queue::offer, observed::incrementAndGet), "queue refusal no retry");
    
        var throwing = new AndroidFolderImportTeardown();
        throwing.requestPause(); throwing.register(callback -> { throw new IllegalStateException(); }, observed::incrementAndGet);
        throwing.markQuiescent();
        check(!throwing.quiescent() && queue.isEmpty() && observed.get()==3, "queue exception no callback");
    }
}
