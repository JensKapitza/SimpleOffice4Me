package de.simpleoffice4me.android;

import org.junit.Test;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertNotEquals;

public class AndroidMotionSessionCookieTest {
    @Test public void authCookieStaysStableAcrossUnrelatedChanges() {
        String before = AndroidMotionSessionCookie.fromHeader("notice=old; session=.token.signature; preferences=x");
        assertEquals("session=.token.signature", before);
        assertEquals(before, AndroidMotionSessionCookie.fromHeader("preferences=y; session=.token.signature"));
        assertNotEquals(before, AndroidMotionSessionCookie.fromHeader("session=another.signature"));
    }

    @Test public void malformedOrAmbiguousCookieDoesNotAuthorize() {
        assertEquals("", AndroidMotionSessionCookie.fromHeader(null));
        assertEquals("", AndroidMotionSessionCookie.fromHeader("notice=old"));
        assertEquals("", AndroidMotionSessionCookie.fromHeader("session=one; session=two"));
        assertEquals("", AndroidMotionSessionCookie.fromHeader("session=; session=two"));
        assertEquals("", AndroidMotionSessionCookie.fromHeader("session=\"quoted\""));
        assertEquals("", AndroidMotionSessionCookie.fromHeader("session=" + "a".repeat(4097)));
    }
}
