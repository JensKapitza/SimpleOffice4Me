package de.simpleoffice4me.android;

import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;
import org.junit.Test;

public class AndroidBackendReadinessTest {
    @Test public void successfulHttpIsReady() {
        for (int code : new int[]{200, 201, 204, 299}) {
            assertTrue(AndroidBackendReadiness.isReady(code, null));
        }
    }

    @Test public void knownRootRedirectsAreReady() {
        assertTrue(AndroidBackendReadiness.isReady(302, "/auth/login"));
        assertTrue(AndroidBackendReadiness.isReady(302, "/documents/dashboard"));
    }

    @Test public void otherRedirectCodesAreNotReady() {
        for (int code : new int[]{301, 303, 307, 308}) {
            assertFalse(AndroidBackendReadiness.isReady(code, "/auth/login"));
        }
    }

    @Test public void unverifiedRedirectTargetsAreNotReady() {
        for (String location : new String[]{null, "", "https://example.test/auth/login",
                "//example.test/auth/login", "/auth/login?next=/", "/auth/login#fragment",
                " /auth/login", "/unrelated"}) {
            assertFalse(AndroidBackendReadiness.isReady(302, location));
        }
    }

    @Test public void clientErrorsDoNotIndicateBackendReadiness() {
        for (int code : new int[]{400, 401, 403, 404, 429}) {
            assertFalse(AndroidBackendReadiness.isReady(code, "/auth/login"));
        }
    }

    @Test public void serverErrorsAndInformationalResponsesAreNotReady() {
        for (int code : new int[]{100, 199, 500, 503}) {
            assertFalse(AndroidBackendReadiness.isReady(code, null));
        }
    }
}
