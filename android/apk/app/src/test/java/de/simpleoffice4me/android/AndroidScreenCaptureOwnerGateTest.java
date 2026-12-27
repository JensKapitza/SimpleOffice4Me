package de.simpleoffice4me.android;

import org.junit.Test;

public class AndroidScreenCaptureOwnerGateTest {
    private static void check(boolean value, String test) {
        if (!value) throw new AssertionError(test);
    }

    @Test
    public void scopedFramesFollowLiveGenerationAndAttachmentOnly() {
        var auth = new AndroidBroadcastOwnerGate();
        var gate = new AndroidScreenCaptureOwnerGate<String>(auth::currentScreenGeneration);
        var oldView = new Object(); var replacementView=new Object();
        String secret = java.util.UUID.randomUUID().toString().repeat(2);
        check(auth.screenGeneration().isEmpty() && !gate.attach("",oldView,"old"), "no bootstrap");
        var attempt=auth.begin();
        check(auth.activate(attempt,secret),"authorized bootstrap");
        String first=auth.screenGeneration();
        check(!first.isEmpty()&&!first.equals(secret)&&auth.currentScreenGeneration(first),"non-secret generation");
        check(gate.attach(first,oldView,"old")&&"old".equals(gate.listenerFor(first)),"first listener");
        check(gate.attach(first,replacementView,"recreated"),"same-session recreation");
        gate.detach(oldView);
        check(gate.attached(first,replacementView)&&"recreated".equals(gate.listenerFor(first)),"old destroy cannot clear new same-session listener");
        check(!gate.attached(first,oldView),"old queued callback must fail");
        var next=auth.begin();
        check(!gate.valid(first)&&gate.listenerFor(first)==null&&!gate.attached(first,replacementView),"session invalidation immediate");
        check(!gate.attach(first,oldView,"stale"),"stale attach denied");
        check(auth.activate(next,secret),"new validated session");
        String second=auth.screenGeneration();
        check(!first.equals(second)&&!auth.currentScreenGeneration(first),"same secret new generation distinct");
        check(gate.attach(second,oldView,"new owner"),"new listener");
        check(gate.listenerFor(first)==null&&"new owner".equals(gate.listenerFor(second)),"old frames denied");
        gate.detach(replacementView);
        check(gate.attached(second,oldView),"stale destroy no effect");
        auth.clear();
        check(!gate.valid(second)&&gate.listenerFor(second)==null,"logout denies frames");
    }
}
