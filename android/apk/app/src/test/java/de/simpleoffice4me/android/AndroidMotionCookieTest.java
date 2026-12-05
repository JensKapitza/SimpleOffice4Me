package de.simpleoffice4me.android;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertTrue;

import org.junit.Test;

public final class AndroidMotionCookieTest {
    @Test
    public void refreshedCookieRequiresNewRequestAndAllowsAtMostOneReplacement() {
        var original = new AndroidMotionCookie("fixture-session", false);
        assertTrue(original.matches("fixture-session"));
        assertFalse(original.matches("fixture-refresh"));
        assertNull(original.replacement("fixture-session"));
        var refresh = original.replacement("fixture-refresh");
        assertEquals(new AndroidMotionCookie("fixture-refresh", true), refresh);
        assertFalse(refresh.matches("fixture-session"));
        assertNull(refresh.replacement("other-fixture-session"));
    }

    @Test
    public void expiredOrRemovedCookieNeverRequestsAnotherCapture() {
        var original = new AndroidMotionCookie("fixture-session", false);
        assertFalse(original.matches(null));
        assertNull(original.replacement(null));
        assertNull(original.replacement(""));
    }
}
