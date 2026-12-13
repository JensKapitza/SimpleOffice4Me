package de.simpleoffice4me.android;

import java.io.IOException;
import java.util.UUID;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicReference;
import org.junit.Test;

import static org.junit.Assert.*;

public class AndroidBroadcastOwnerGateTest {
    private static final AndroidBroadcastOwnerClient.Owner OWNER =
            new AndroidBroadcastOwnerClient.Owner("a".repeat(64), "b".repeat(64));

    private static String secret() { return UUID.randomUUID().toString() + UUID.randomUUID().toString(); }

    @Test public void onlyLatestSuccessfulBootstrapCanConfirm() throws Exception {
        var gate = new AndroidBroadcastOwnerGate();
        var older = gate.begin();
        var current = gate.begin();
        assertFalse(gate.activate(older, secret()));
        assertFalse(gate.activate(current, "-".repeat(72)));
        var active = secret();
        assertTrue(gate.activate(current, active));
        assertFalse(gate.activate(current, active));
        assertSame(OWNER, gate.confirm(() -> true, () -> "current", "csrf", (token, cookie, csrf) -> {
            assertEquals(active, token);
            assertEquals("current", cookie);
            assertEquals("csrf", csrf);
            return OWNER;
        }));
    }

    @Test public void NavigationOrCookieChangeDuringLookupCannotAuthorizeSettings() {
        var gate = new AndroidBroadcastOwnerGate();
        assertTrue(gate.activate(gate.begin(), secret()));
        var page = new AtomicBoolean(true);
        var cookie = new AtomicReference<>("initial");
        assertThrows(IOException.class, () -> gate.confirm(page::get, cookie::get, "csrf", (a, b, c) -> {
            page.set(false);
            return OWNER;
        }));
        page.set(true);
        assertThrows(IOException.class, () -> gate.confirm(page::get, cookie::get, "csrf", (a, b, c) -> {
            cookie.set("renewed");
            return OWNER;
        }));
    }

    @Test public void clearOrFailedBootstrapRejectsEarlierCredential() {
        var gate = new AndroidBroadcastOwnerGate();
        assertTrue(gate.activate(gate.begin(), secret()));
        assertThrows(IOException.class, () -> gate.confirm(() -> true, () -> "cookie", "csrf", (a, b, c) -> {
            gate.clear();
            return OWNER;
        }));
        var next = gate.begin();
        gate.abandon(next);
        assertFalse(gate.activate(next, secret()));
        assertFalse(gate.available());
        assertThrows(IOException.class, () -> gate.confirm(() -> true, () -> "cookie", "csrf", (a, b, c) -> {
            fail("No authorized native runtime should contact the server");
            return OWNER;
        }));
    }

    @Test public void folderOwnerRequiresLiveBootstrapAndRejectsLatePageReuse() throws Exception {
        var gate = new AndroidBroadcastOwnerGate();
        assertTrue(gate.activate(gate.begin(), secret()));
        var page = new AtomicBoolean(true);
        var owner = new AndroidBroadcastOwnerClient.FolderImportOwner("c".repeat(64));
        var verified = gate.confirm(page::get, () -> "cookie", "csrf", (a, b, d) -> owner);
        assertSame(owner, verified);
        assertTrue(verified.matches("c".repeat(64)));
        assertFalse(verified.matches("d".repeat(64)));
        assertFalse(verified.matches(""));
        assertThrows(IOException.class, () -> gate.confirm(page::get, () -> "cookie", "csrf", (a, b, d) -> {
            page.set(false);
            return owner;
        }));
    }

}
