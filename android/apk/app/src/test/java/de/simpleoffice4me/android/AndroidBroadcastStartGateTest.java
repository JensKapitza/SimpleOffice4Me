package de.simpleoffice4me.android;

import static org.junit.Assert.*;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.atomic.AtomicLong;
import org.junit.Test;

public final class AndroidBroadcastStartGateTest {
    @Test public void onlyMatchingTicketCanBeUsedExactlyOnce() {
        var gate = new AndroidBroadcastStartGate<String>(() -> 1000, 5000,
                value -> { throw new AssertionError("Unexpected discard"); });
        assertTrue(gate.begin("first", "approved"));
        assertFalse(gate.begin("second", "duplicate"));
        assertNull(gate.consume("second"));
        assertEquals("approved", gate.consume("first"));
        assertNull(gate.consume("first"));
    }

    @Test public void expiredAndStoppedStartsDisposeOfApproval() {
        var clock = new AtomicLong(1000);
        var discarded = new ArrayList<String>();
        var gate = new AndroidBroadcastStartGate<String>(clock::get, 5000, discarded::add);
        assertTrue(gate.begin("old", "expired"));
        clock.set(6000);
        assertNull(gate.consume("old"));
        assertTrue(gate.begin("new", "stopped"));
        gate.cancel("old"); // An old scheduled cleanup must not stop new consent.
        gate.cancelAll();
        assertNull(gate.consume("new"));
        assertEquals(List.of("expired", "stopped"), discarded);
    }
}
