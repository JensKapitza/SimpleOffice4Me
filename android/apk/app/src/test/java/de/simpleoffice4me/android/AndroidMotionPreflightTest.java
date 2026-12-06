package de.simpleoffice4me.android;

import org.junit.Test;
import static de.simpleoffice4me.android.AndroidMotionPreflight.Action.*;
import static de.simpleoffice4me.android.AndroidMotionPreflight.Check.*;
import static org.junit.Assert.assertEquals;

public final class AndroidMotionPreflightTest {
    @Test
    public void transportRetryRequiresSameLiveCookieAndIsOnlyAllowedOnce() {
        assertEquals(RETRY_TRANSPORT, AndroidMotionPreflight.afterCheck(RETRYABLE_IO, "one", "one", true, true));
        assertEquals(UNAVAILABLE, AndroidMotionPreflight.afterCheck(RETRYABLE_IO, "one", "one", true, false));
        assertEquals(BLOCK, AndroidMotionPreflight.afterCheck(RETRYABLE_IO, "one", "two", true, true));
        assertEquals(BLOCK, AndroidMotionPreflight.afterCheck(RETRYABLE_IO, "one", "", true, true));
    }

    @Test
    public void refusalNeverRetriesAndOnlyMatchingAuthorizedCookiesCapture() {
        assertEquals(BLOCK, AndroidMotionPreflight.afterCheck(DENIED, "one", "one", true, true));
        assertEquals(BLOCK, AndroidMotionPreflight.afterCheck(DENIED, "one", "two", true, true));
        assertEquals(BLOCK, AndroidMotionPreflight.afterCheck(ALLOWED, "one", "", true, true));
        assertEquals(CAPTURE, AndroidMotionPreflight.afterCheck(ALLOWED, "one", "one", true, true));
    }

    @Test
    public void rotatedCookieMustBeRecheckedAndCannotCarryAnOldAuthorization() {
        assertEquals(RECHECK_COOKIE, AndroidMotionPreflight.afterCheck(ALLOWED, "one", "two", true, false));
        assertEquals(BLOCK, AndroidMotionPreflight.afterCheck(ALLOWED, "one", "two", false, false));
        assertEquals(CAPTURE, AndroidMotionPreflight.afterCheck(ALLOWED, "two", "two", false, false));
    }
}
