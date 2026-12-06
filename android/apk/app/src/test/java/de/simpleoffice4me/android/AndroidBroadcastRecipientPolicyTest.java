package de.simpleoffice4me.android;

import static org.junit.Assert.*;

import java.io.IOException;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicLong;
import org.junit.Test;

public final class AndroidBroadcastRecipientPolicyTest {
    private static final String A = "a".repeat(64), B = "b".repeat(64);
    private final AtomicLong now = new AtomicLong(100_000);
    private final Disk disk = new Disk();
    private static final class Disk implements AndroidBroadcastRecipientPolicy.Store {
        byte[] bytes;
        boolean unavailable;
        @Override public byte[] read() { return bytes; }
        @Override public void replace(byte[] payload) throws IOException {
            if (unavailable) throw new IOException("Synthetic disk failure");
            bytes = payload.clone();
        }
    }

    private AndroidBroadcastRecipientPolicy open(String owner) throws IOException {
        return new AndroidBroadcastRecipientPolicy(owner, disk, now::get);
    }

    @Test public void actualGrantsNeedTheRightLocalOwnerAndMatchingReviewedSet() throws Exception {
        var policy = open("owner");
        assertFalse(policy.permits(A));
        assertThrows(IOException.class, () -> policy.changeGrant("other", A, true));
        policy.changeGrant("owner", A, true);
        assertFalse(policy.permits(A));
        assertFalse(policy.activate("owner", Set.of()));
        assertFalse(policy.activate("other", Set.of(A)));
        assertTrue(policy.activate("owner", Set.of(A)));
        assertTrue(policy.permits(A));
        assertFalse(policy.permits(B));
        AtomicInteger played = new AtomicInteger();
        assertTrue(policy.forwardIfAllowed(A, played::incrementAndGet));
        assertFalse(policy.forwardIfAllowed(B, played::incrementAndGet));
        policy.changeGrant("owner", A, false);
        assertFalse(policy.forwardIfAllowed(A, played::incrementAndGet));
        assertEquals(1, played.get());
        assertFalse(open("owner").activate("owner", Set.of(A)));
        assertThrows(IOException.class, () -> open("other"));
    }

    @Test public void replayCannotBeRearmedWithADifferentTimestampOrRestart() throws Exception {
        var policy = open("owner");
        policy.changeGrant("owner", A, true);
        assertTrue(policy.activate("owner", Set.of(A)));
        UUID stream = UUID.randomUUID();
        assertFalse(policy.claimStream(A, stream, now.get() - 1));
        assertFalse(policy.claimStream(A, stream, now.get() + 1501));
        assertFalse(policy.claimStream(B, stream, now.get() + 1000));
        assertTrue(policy.claimStream(A, stream, now.get() + 1000));
        now.addAndGet(3000);
        assertFalse(policy.claimStream(A, stream, now.get() + 1000));
        policy.close();
        var reopened = open("owner");
        assertFalse(reopened.claimStream(A, stream, now.get() + 1000));
        assertTrue(reopened.activate("owner", Set.of(A)));
        assertFalse(reopened.claimStream(A, stream, now.get() + 1000));
        assertTrue(reopened.claimStream(A, UUID.randomUUID(), now.get() + 1000));
    }

    @Test public void aNewReviewedSelectionReplacesOldGrantsButDoesNotStartPlayback() throws Exception {
        var before = open("owner");
        before.changeGrant("owner", A, true);
        before.close();

        var after = open("owner");
        assertThrows(IOException.class, () -> after.replaceReviewedGrants("other", Set.of(B)));
        after.replaceReviewedGrants("owner", Set.of(B));
        assertFalse(after.permits(B));
        assertFalse(after.activate("owner", Set.of(A)));
        assertTrue(after.activate("owner", Set.of(B)));
        assertFalse(after.permits(A));
        assertTrue(after.permits(B));
        assertThrows(IOException.class, () -> after.replaceReviewedGrants("owner", Set.of(A)));
    }

    @Test public void failedDiskOrInvalidFileDoesNotOpenAnyOutput() throws Exception {
        var policy = open("owner");
        policy.changeGrant("owner", A, true);
        assertTrue(policy.activate("owner", Set.of(A)));
        disk.unavailable = true;
        assertFalse(policy.claimStream(A, UUID.randomUUID(), now.get() + 1000));
        assertFalse(policy.permits(A));
        assertFalse(open("owner").permits(A));
        disk.bytes = new byte[] {1, 2, 3};
        assertThrows(IOException.class, () -> open("owner"));
    }
}
