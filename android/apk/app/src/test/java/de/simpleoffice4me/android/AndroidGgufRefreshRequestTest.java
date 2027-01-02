// SPDX-License-Identifier: GPL-3.0-or-later
package de.simpleoffice4me.android;

import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;
import org.junit.Test;

public class AndroidGgufRefreshRequestTest {
    @Test public void resumeWhilePreviousOperationStillFinishesDoesNotLoseRefresh() {
        AndroidGgufRefreshRequest request = new AndroidGgufRefreshRequest();
        assertFalse(request.isDue(true, true));
        request.request();
        assertFalse(request.isDue(true, false));
        assertTrue(request.isDue(true, true));
        request.started();
        assertFalse(request.isDue(true, true));
    }

    @Test public void pendingRefreshWaitsForVisibleIdleScreenAndCoalesces() {
        AndroidGgufRefreshRequest request = new AndroidGgufRefreshRequest();
        request.request();
        assertFalse(request.isDue(false, true));
        request.request();
        assertFalse(request.isDue(true, false));
        assertTrue(request.isDue(true, true));
        request.started();
        assertFalse(request.isDue(true, true));
    }

    @Test public void refreshStartedByOperationCompletionSatisfiesPendingResume() {
        AndroidGgufRefreshRequest request = new AndroidGgufRefreshRequest();
        request.request();
        assertFalse(request.isDue(true, false));
        request.started();
        assertFalse(request.isDue(true, true));
    }
}
