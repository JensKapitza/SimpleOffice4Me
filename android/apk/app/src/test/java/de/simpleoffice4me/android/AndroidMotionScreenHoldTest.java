package de.simpleoffice4me.android;

import org.junit.Test;
import static org.junit.Assert.*;

public class AndroidMotionScreenHoldTest {
    private static final class Fake implements AndroidMotionScreenHold.Timer, AndroidMotionScreenHold.Surface {
        Runnable pending;
        boolean on;
        boolean canSchedule = true;
        int expirationCount;

        @Override public boolean later(Runnable action, long millis) {
            assertEquals(75_000, millis);
            if (!canSchedule) return false;
            pending = action;
            return true;
        }
        @Override public void cancel(Runnable action) { if (pending == action) pending = null; }
        @Override public boolean isKeptOn() { return on; }
        @Override public void keepOn(boolean state) { on = state; }
        void expired() { expirationCount++; }
    }

    @Test public void renewCancelsTheOldTimerAndExpiryClosesOnlyThisSeries() {
        var fake = new Fake();
        var hold = new AndroidMotionScreenHold(fake);
        assertTrue(hold.hold(1, fake, fake::expired));
        Runnable old = fake.pending;
        assertTrue(hold.hold(1, fake, fake::expired));
        old.run();
        assertTrue(fake.on);
        assertEquals(0, fake.expirationCount);
        fake.pending.run();
        assertFalse(fake.on);
        assertEquals(1, fake.expirationCount);
        assertFalse(hold.hold(1, fake, fake::expired));
        assertTrue(hold.hold(2, fake, fake::expired));
    }

    @Test public void stopWinsAgainstLateAuthorizationAndDoesNotAffectNextSeries() {
        var fake = new Fake();
        var hold = new AndroidMotionScreenHold(fake);
        hold.stop(1);
        assertFalse(hold.hold(1, fake, fake::expired));
        assertTrue(hold.hold(2, fake, fake::expired));
        hold.stop(1);
        assertTrue(fake.on);
        hold.clear();
        assertFalse(fake.on);
        assertNull(fake.pending);
    }

    @Test public void suspensionRequiresAnExplicitRenewalAndPreservesAnExistingFlag() {
        var fake = new Fake();
        var hold = new AndroidMotionScreenHold(fake);
        assertTrue(hold.hold(1, fake, fake::expired));
        hold.suspend(1);
        assertFalse(fake.on);
        fake.on = true;
        assertTrue(hold.hold(1, fake, fake::expired));
        hold.stop(1);
        assertTrue(fake.on);
    }

    @Test public void unavailableTimerDoesNotLeaveScreenFlagSet() {
        var fake = new Fake();
        fake.canSchedule = false;
        var hold = new AndroidMotionScreenHold(fake);
        assertFalse(hold.hold(1, fake, fake::expired));
        assertFalse(fake.on);
    }
}
