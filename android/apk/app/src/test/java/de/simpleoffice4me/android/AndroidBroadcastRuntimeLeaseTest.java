package de.simpleoffice4me.android;

import java.io.IOException;
import java.net.InetAddress;
import java.util.List;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicLong;
import java.util.concurrent.atomic.AtomicReference;
import org.junit.Test;
import static org.junit.Assert.*;

public class AndroidBroadcastRuntimeLeaseTest {
    private static final AndroidBroadcastOwnerClient.Owner OWNER =
            new AndroidBroadcastOwnerClient.Owner("a".repeat(64), "b".repeat(64));

    @Test public void listenerCannotPlayBeforeProofOrAfterExpiry() {
        var clock = new AtomicLong(100);
        var lease = new AndroidBroadcastRuntimeLease(OWNER, () -> true, () -> OWNER, clock::get);
        assertFalse(lease.active());
        assertTrue(lease.renew());
        assertTrue(lease.active());
        clock.addAndGet(8000);
        assertFalse(lease.active());
    }

    @Test public void OwnerChangesOrNetworkFailureCannotBeRearmed() {
        var session = new AtomicReference<>(OWNER);
        var lease = new AndroidBroadcastRuntimeLease(OWNER, () -> true, session::get, () -> 100);
        assertTrue(lease.renew());
        session.set(new AndroidBroadcastOwnerClient.Owner(OWNER.id(), "d".repeat(64)));
        assertFalse(lease.renew());
        session.set(OWNER);
        assertFalse(lease.renew());
        assertFalse(lease.active());

        var offline = new AndroidBroadcastRuntimeLease(OWNER, () -> true, () -> {
            throw new IOException("loopback backend unavailable");
        }, () -> 100);
        assertFalse(offline.renew());
        assertFalse(offline.active());
    }

    @Test public void nativeRuntimeSwitchInvalidatesImmediately() {
        var runtime = new AtomicBoolean(true);
        var lease = new AndroidBroadcastRuntimeLease(OWNER, runtime::get, () -> OWNER, () -> 100);
        assertTrue(lease.renew());
        runtime.set(false);
        assertFalse(lease.active());
        assertFalse(lease.renew());
    }

    @Test public void onlyAssignedPrivateIpv4IsAvailableForVisibleConsent() {
        var addresses = AndroidBroadcastSetup.privateAddresses(
                "127.0.0.1,0.0.0.0,198.51.100.1,192.168.3.4,not-a-host,10.0.0.8,192.168.3.4,172.16.0.256");
        assertEquals(List.of("192.168.3.4", "10.0.0.8"), addresses.stream().map(InetAddress::getHostAddress).toList());
    }
}
