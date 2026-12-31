// SPDX-License-Identifier: GPL-3.0-or-later
package de.simpleoffice4me.ggufsmoke;

import de.simpleoffice4me.android.gguf.GgufReplyGate;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;

public final class GgufReplyGateAcceptance {
    private static int checks;

    private static void require(boolean condition) {
        if (!condition) throw new AssertionError("GGUF reply gate regression");
        checks++;
    }

    private static void reject(Runnable action) {
        try {
            action.run();
        } catch (IllegalStateException expected) {
            checks++;
            return;
        }
        throw new AssertionError("Failed or occupied gate accepted a request");
    }

    public static void main(String[] args) throws Exception {
        List<String> discarded = new ArrayList<>();
        GgufReplyGate<String> gate = new GgufReplyGate<>(discarded::add);
        require(!gate.offer(1, "unsolicited"));
        reject(() -> gate.begin(0, 1, TimeUnit.SECONDS));
        reject(() -> gate.begin(-1, 1, TimeUnit.SECONDS));
        gate.begin(1, 1, TimeUnit.SECONDS);
        reject(() -> gate.begin(2, 1, TimeUnit.SECONDS));
        require(!gate.offer(0, "stale"));
        require(gate.offer(1, "first"));
        require(!gate.offer(1, "duplicate"));
        require("first".equals(gate.await()));
        reject(() -> gate.begin(1, 1, TimeUnit.SECONDS));
        gate.begin(2, 1, TimeUnit.SECONDS);
        require(!gate.offer(1, "late"));
        require(gate.offer(2, "second"));
        require("second".equals(gate.await()));
        require(discarded.isEmpty());
        verifyDeath(gate);
        require(discarded.isEmpty());
        GgufReplyGate<String> timeout = new GgufReplyGate<>(discarded::add);
        timeout.begin(1, 5, TimeUnit.MILLISECONDS);
        try {
            timeout.await();
            throw new AssertionError("Missing timeout");
        } catch (IllegalStateException expected) {
            reject(() -> timeout.begin(2, 1, TimeUnit.SECONDS));
            require(!timeout.offer(1, "late"));
        }
        GgufReplyGate<String> fresh = new GgufReplyGate<>(discarded::add);
        fresh.begin(1, 1, TimeUnit.SECONDS);
        require(fresh.offer(1, "recovered"));
        require("recovered".equals(fresh.await()));
        fresh.begin(Integer.MAX_VALUE, 1, TimeUnit.SECONDS);
        require(fresh.offer(Integer.MAX_VALUE, "abandoned"));
        fresh.fail();
        fresh.fail();
        require(discarded.equals(List.of("abandoned")));
        try {
            fresh.await();
            throw new AssertionError("Failed gate returned abandoned reply");
        } catch (IllegalStateException expected) {
            checks++;
        }
        reject(() -> fresh.begin(Integer.MIN_VALUE, 1, TimeUnit.SECONDS));
        verifySingleWaiter();
        verifyLateReply();
        verifyInterruptedDelivery();
        verifySendDeadline();
        System.out.println("PASS " + checks + " GGUF reply correlation, ownership and lifecycle checks");
    }

    private static void verifyDeath(GgufReplyGate<String> gate) throws Exception {
        gate.begin(3, 310, TimeUnit.SECONDS);
        ExecutorService worker = Executors.newSingleThreadExecutor();
        CountDownLatch entered = new CountDownLatch(1);
        try {
            Future<Boolean> failed = worker.submit(() -> {
                entered.countDown();
                try {
                    gate.await();
                    return false;
                } catch (IllegalStateException expected) {
                    return true;
                }
            });
            require(entered.await(1, TimeUnit.SECONDS));
            gate.fail();
            require(failed.get(1, TimeUnit.SECONDS));
            require(!gate.offer(3, "after death"));
            reject(() -> gate.begin(4, 1, TimeUnit.SECONDS));
        } finally {
            worker.shutdownNow();
        }
    }

    private static void verifySingleWaiter() throws Exception {
        GgufReplyGate<String> gate = new GgufReplyGate<>(ignored -> { });
        gate.begin(1, 10, TimeUnit.SECONDS);
        var result = new java.util.concurrent.FutureTask<>(() -> gate.await());
        Thread waiter = new Thread(result);
        waiter.start();
        try {
            long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(2);
            while (waiter.getState() != Thread.State.TIMED_WAITING && System.nanoTime() - deadline < 0) {
                Thread.sleep(1);
            }
            require(waiter.getState() == Thread.State.TIMED_WAITING);
            try {
                gate.await();
                throw new AssertionError("Second waiter accepted");
            } catch (IllegalStateException expected) {
                checks++;
            }
            require(gate.offer(1, "owner"));
            require("owner".equals(result.get(1, TimeUnit.SECONDS)));
        } finally {
            gate.fail();
            waiter.join(2000);
        }
    }

    private static void verifyLateReply() throws Exception {
        List<String> discarded = new ArrayList<>();
        GgufReplyGate<String> gate = new GgufReplyGate<>(discarded::add);
        gate.begin(1, 1, TimeUnit.SECONDS);
        var result = new java.util.concurrent.FutureTask<>(() -> {
            try {
                gate.await();
                return false;
            } catch (IllegalStateException expected) {
                return true;
            }
        });
        Thread waiter = new Thread(result);
        waiter.start();
        try {
            long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(2);
            while (waiter.getState() != Thread.State.TIMED_WAITING && System.nanoTime() - deadline < 0) {
                Thread.sleep(1);
            }
            require(waiter.getState() == Thread.State.TIMED_WAITING);
            // Keep the expired waiter from reacquiring the monitor before offer().
            synchronized (gate) {
                Thread.sleep(1050);
                require(!gate.offer(1, "late"));
            }
            require(result.get(1, TimeUnit.SECONDS));
            require(discarded.isEmpty()); // Rejected reply remains caller-owned.
            reject(() -> gate.begin(2, 1, TimeUnit.SECONDS));
        } finally {
            gate.fail();
            waiter.join(2000);
        }
    }

    private static void verifySendDeadline() throws Exception {
        List<String> discarded = new ArrayList<>();
        GgufReplyGate<String> late = new GgufReplyGate<>(discarded::add);
        late.begin(1, 1, TimeUnit.MILLISECONDS);
        Thread.sleep(30);
        require(!late.offer(1, "late before await"));
        try {
            late.await();
            throw new AssertionError("Send delay restarted the deadline");
        } catch (IllegalStateException expected) {
            checks++;
        }
        require(discarded.isEmpty());
        reject(() -> late.begin(2, 1, TimeUnit.SECONDS));

        GgufReplyGate<String> buffered = new GgufReplyGate<>(discarded::add);
        buffered.begin(1, 1, TimeUnit.SECONDS);
        require(buffered.offer(1, "buffered"));
        Thread.sleep(1050);
        try {
            buffered.await();
            throw new AssertionError("Expired buffered reply delivered");
        } catch (IllegalStateException expected) {
            checks++;
        }
        buffered.fail();
        require(discarded.equals(List.of("buffered")));

        GgufReplyGate<String> fresh = new GgufReplyGate<>(ignored -> { });
        try {
            fresh.begin(1, 0, TimeUnit.SECONDS);
            throw new AssertionError("Invalid deadline accepted");
        } catch (IllegalArgumentException expected) {
            checks++;
        }
        fresh.begin(1, 1, TimeUnit.SECONDS);
        require(fresh.offer(1, "valid"));
        require("valid".equals(fresh.await()));
    }

    private static void verifyInterruptedDelivery() throws Exception {
        List<String> discarded = new ArrayList<>();
        GgufReplyGate<String> gate = new GgufReplyGate<>(discarded::add);
        gate.begin(1, 1, TimeUnit.SECONDS);
        require(gate.offer(1, "queued"));
        Thread.currentThread().interrupt();
        try {
            gate.await();
            throw new AssertionError("Interrupted caller received a queued reply");
        } catch (InterruptedException expected) {
            require(discarded.equals(List.of("queued")));
            require(!Thread.currentThread().isInterrupted());
        } finally {
            Thread.interrupted();
        }
        reject(() -> gate.begin(2, 1, TimeUnit.SECONDS));
        gate.fail();
        require(discarded.size() == 1);
    }
}
