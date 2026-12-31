// SPDX-License-Identifier: GPL-3.0-or-later
package de.simpleoffice4me.ggufsmoke;

import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;

public final class GgufReplyGateAcceptance {
    private static void require(boolean condition) {
        if (!condition) throw new AssertionError("GGUF reply gate regression");
    }

    private static void reject(Runnable action) {
        try {
            action.run();
        } catch (IllegalStateException expected) {
            return;
        }
        throw new AssertionError("Failed or occupied gate accepted a request");
    }

    public static void main(String[] args) throws Exception {
        GgufReplyGate<String> gate = new GgufReplyGate<>();
        require(!gate.offer(1, "unsolicited"));
        gate.begin(1);
        reject(() -> gate.begin(2));
        require(!gate.offer(0, "stale"));
        require(gate.offer(1, "first"));
        require(!gate.offer(1, "duplicate"));
        require("first".equals(gate.await(1, TimeUnit.SECONDS)));
        gate.begin(2);
        require(!gate.offer(1, "late"));
        require(gate.offer(2, "second"));
        require("second".equals(gate.await(1, TimeUnit.SECONDS)));
        verifyDeath(gate);
        GgufReplyGate<String> timeout = new GgufReplyGate<>();
        timeout.begin(1);
        try {
            timeout.await(5, TimeUnit.MILLISECONDS);
            throw new AssertionError("Missing timeout");
        } catch (IllegalStateException expected) {
            reject(() -> timeout.begin(2));
            require(!timeout.offer(1, "late"));
        }
        GgufReplyGate<String> fresh = new GgufReplyGate<>();
        fresh.begin(1);
        require(fresh.offer(1, "recovered"));
        require("recovered".equals(fresh.await(1, TimeUnit.SECONDS)));
        System.out.println("PASS correlation, duplicate, timeout, death wakeup and fresh session");
    }

    private static void verifyDeath(GgufReplyGate<String> gate) throws Exception {
        gate.begin(3);
        ExecutorService worker = Executors.newSingleThreadExecutor();
        CountDownLatch entered = new CountDownLatch(1);
        try {
            Future<Boolean> failed = worker.submit(() -> {
                entered.countDown();
                try {
                    gate.await(310, TimeUnit.SECONDS);
                    return false;
                } catch (IllegalStateException expected) {
                    return true;
                }
            });
            require(entered.await(1, TimeUnit.SECONDS));
            gate.fail();
            require(failed.get(1, TimeUnit.SECONDS));
            require(!gate.offer(3, "after death"));
            reject(() -> gate.begin(4));
        } finally {
            worker.shutdownNow();
        }
    }
}
