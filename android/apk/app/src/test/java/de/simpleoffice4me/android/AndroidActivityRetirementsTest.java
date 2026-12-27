package de.simpleoffice4me.android;

import org.junit.Test;

public class AndroidActivityRetirementsTest {
    private static void check(boolean value, String test) {
        if (!value) throw new AssertionError(test);
    }

    @Test
    public void retainsDestroyedActivityUntilExecutorAndOwnerDrainComplete() throws Exception {
        var registry=new AndroidActivityRetirements();
        var owner=new java.util.ArrayDeque<Runnable>();
        var worker=java.util.concurrent.Executors.newSingleThreadExecutor(run -> {
            Thread thread = new Thread(run, "retirement-test");
            thread.setDaemon(true);
            return thread;
        });
        var latch=new java.util.concurrent.CountDownLatch(1);
        var started=new java.util.concurrent.CountDownLatch(1);
        worker.execute(()->{started.countDown();try{latch.await();}catch(InterruptedException ignored){}});
        check(started.await(1,java.util.concurrent.TimeUnit.SECONDS),"actual worker started");
        var barrier=registry.begin(owner::offer,worker);
        worker.shutdown();
        check(registry.poll(owner::offer)==AndroidActivityRetirements.State.PENDING&&owner.isEmpty(),"not destroyed or terminated");
        barrier.destroyed();
        check(registry.poll(owner::offer)==AndroidActivityRetirements.State.PENDING&&owner.isEmpty(),"destroyed still running");
        latch.countDown();
        check(worker.awaitTermination(1,java.util.concurrent.TimeUnit.SECONDS),"actual worker terminated");
        owner.offer(()->{});
        check(registry.poll(owner::offer)==AndroidActivityRetirements.State.PENDING&&owner.size()==2,"drain queued after prior feedback");
        owner.remove().run();
        check(registry.poll(owner::offer)==AndroidActivityRetirements.State.PENDING,"before drain");
        owner.remove().run();
        check(registry.poll(owner::offer)==AndroidActivityRetirements.State.CLEAN,"all retired");
    
        var first=java.util.concurrent.Executors.newSingleThreadExecutor();
        var second=java.util.concurrent.Executors.newSingleThreadExecutor();
        var a=registry.begin(owner::offer,first);var b=registry.begin(owner::offer,second);
        a.destroyed();b.destroyed();
        first.shutdown();first.awaitTermination(1,java.util.concurrent.TimeUnit.SECONDS);
        registry.poll(owner::offer);owner.remove().run();
        check(registry.poll(owner::offer)==AndroidActivityRetirements.State.PENDING,"new destroy cannot hide older pending executor");
        second.shutdown();second.awaitTermination(1,java.util.concurrent.TimeUnit.SECONDS);
        registry.poll(owner::offer);owner.remove().run();
        check(registry.poll(owner::offer)==AndroidActivityRetirements.State.CLEAN,"both barriers");
        var rejected=registry.begin(owner::offer,first);rejected.destroyed();
        check(registry.poll(run->false)==AndroidActivityRetirements.State.FAILED,"owner queue rejects");
        check(registry.poll(owner::offer)==AndroidActivityRetirements.State.FAILED,"failure sticky");
    }
}
