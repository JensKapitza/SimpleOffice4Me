package de.simpleoffice4me.android;

import org.junit.Test;

public class AndroidFolderImportRetirementsTest {
    private static final class TestTask implements AndroidFolderImportRetirements.Task {
        AndroidFolderImportRetirements.State status=AndroidFolderImportRetirements.State.PENDING;
        Runnable callback;
        int pauses;
        boolean reject;
        public AndroidFolderImportRetirements.State retirementState() {return status;}
        public void observePause(Runnable value) {
            pauses++;
            if(reject)throw new IllegalStateException();
            callback=value;
        }
        void complete(){status=AndroidFolderImportRetirements.State.CLEAN;callback.run();}
    }

    private static void check(boolean value, String test) { if (!value) throw new AssertionError(test); }
    @Test
    public void tracksAllWorkersAndRetainsOwnerDrainBarrier() {
        var registry = new AndroidFolderImportRetirements();
        var tracker = new AndroidFolderImportRetirements.Tracker();
        var owner = new java.util.ArrayDeque<Runnable>();
        var done = new java.util.concurrent.atomic.AtomicInteger();
        var earlier = new TestTask(); var current = new TestTask();
        check(tracker.track(earlier) && tracker.track(current) && !tracker.track(earlier), "track both including older UI-cleared");
        registry.record(tracker);
        check(registry.state()==AndroidFolderImportRetirements.State.PENDING, "record before destroy not clean");
        check(tracker.observe(owner::offer, done::incrementAndGet), "one observer");
        tracker.retire(owner::offer);
        check(earlier.pauses==1&&current.pauses==1&&!tracker.track(new TestTask()), "all paused, no new task");
        check(registry.state()==AndroidFolderImportRetirements.State.PENDING&&done.get()==0, "pending old work");
        owner.remove().run(); // owner queue drain marker
        earlier.complete();
        check(registry.state()==AndroidFolderImportRetirements.State.PENDING, "only earlier completed");
        earlier.callback.run();
        check(registry.state()==AndroidFolderImportRetirements.State.PENDING, "duplicate ACK cannot clear current");
        current.complete();
        check(registry.state()==AndroidFolderImportRetirements.State.CLEAN&&done.get()==0&&owner.size()==1, "all proved; observer queued");
        owner.remove().run();
        check(done.get()==1&&!tracker.observe(owner::offer,done::incrementAndGet), "one delivery");
    
        var idle = new AndroidFolderImportRetirements.Tracker();
        var terminal = new TestTask(); terminal.status=AndroidFolderImportRetirements.State.CLEAN;
        check(idle.track(terminal), "terminal task tracked");
        owner.offer(() -> done.addAndGet(10)); // terminal owner feedback already posted
        registry.record(idle); idle.retire(owner::offer);
        check(terminal.pauses==0&&registry.state()==AndroidFolderImportRetirements.State.PENDING, "completed task still requires owner drain");
        owner.remove().run();
        check(done.get()==11&&registry.state()==AndroidFolderImportRetirements.State.PENDING, "terminal UI feedback before barrier");
        owner.remove().run();
        check(registry.state()==AndroidFolderImportRetirements.State.CLEAN, "empty owner drain complete");
    
        var pending = new AndroidFolderImportRetirements.Tracker();
        var pendingTask = new TestTask();
        pending.track(pendingTask); registry.record(pending); pending.retire(owner::offer);
        owner.remove().run(); 
        var later = new AndroidFolderImportRetirements.Tracker();
        registry.record(later); later.retire(owner::offer); owner.remove().run();
        check(registry.state()==AndroidFolderImportRetirements.State.PENDING, "recreated Activity cannot hide earlier barrier");
        pendingTask.complete();
        check(registry.state()==AndroidFolderImportRetirements.State.CLEAN, "earlier completion releases registry");
    
        var blocked = new AndroidFolderImportRetirements.Tracker();
        var rejected = new TestTask(); rejected.reject=true;
        blocked.track(rejected); registry.record(blocked); blocked.retire(owner::offer); owner.remove().run();
        check(registry.state()==AndroidFolderImportRetirements.State.FAILED, "rejected pause sticks");
        var after = new AndroidFolderImportRetirements.Tracker();
        registry.record(after); after.retire(owner::offer); owner.remove().run();
        check(registry.state()==AndroidFolderImportRetirements.State.FAILED, "cold false clear rejected");
    
        var queueFailure = new AndroidFolderImportRetirements.Tracker();
        queueFailure.retire(callback->false);
        check(queueFailure.state()==AndroidFolderImportRetirements.State.FAILED, "owner drain rejected");
    
        var limit = new AndroidFolderImportRetirements.Tracker();
        for(int i=0;i<32;i++)check(limit.track(new TestTask()),"bounded tracking");
        check(!limit.track(new TestTask()),"33rd unresolved task denied");
        var forgotten = new AndroidFolderImportRetirements.Tracker();
        var late = new TestTask();
        forgotten.track(late); forgotten.observe(owner::offer,done::incrementAndGet);
        forgotten.retire(owner::offer); owner.remove().run(); forgotten.abandonObserver(); late.complete();
        check(owner.isEmpty()&&forgotten.state()==AndroidFolderImportRetirements.State.CLEAN&&done.get()==11,"timeout observer abandoned without false clean");
    }
    @Test
    public void asyncRetirementSealsBeforePotentiallyBlockingProviderWork() {
        var registry = new AndroidFolderImportRetirements();
        var tracker = new AndroidFolderImportRetirements.Tracker();
        var worker = new java.util.ArrayDeque<Runnable>();
        var owner = new java.util.ArrayDeque<Runnable>();
        var task = new TestTask();
        check(tracker.track(task), "track");
        registry.record(tracker);
        tracker.retireAsync(owner::offer, worker::add);
        check(!tracker.track(new TestTask()) && task.pauses == 0
                && registry.state() == AndroidFolderImportRetirements.State.PENDING, "seal before async work");
        tracker.retire(owner::offer);
        check(task.pauses == 0 && worker.size() == 1, "ordinary destroy cannot duplicate pending cancellation");
        worker.remove().run();
        check(task.pauses == 1 && owner.size() == 1, "async work then owner drain");
        owner.remove().run();
        check(registry.state() == AndroidFolderImportRetirements.State.PENDING, "worker not yet quiescent");
        task.complete();
        check(registry.state() == AndroidFolderImportRetirements.State.CLEAN, "all proved");
        var rejected = new AndroidFolderImportRetirements.Tracker();
        rejected.track(new TestTask());
        rejected.retireAsync(owner::offer, run -> { throw new java.util.concurrent.RejectedExecutionException(); });
        check(rejected.state() == AndroidFolderImportRetirements.State.FAILED, "executor rejection fail closed");
    }

}
