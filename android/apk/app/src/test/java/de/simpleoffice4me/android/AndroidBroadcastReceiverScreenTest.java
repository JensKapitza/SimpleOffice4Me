package de.simpleoffice4me.android;

import static org.junit.Assert.*;
import java.util.List;
import java.util.Set;
import java.util.UUID;
import org.junit.Test;

public final class AndroidBroadcastReceiverScreenTest {
    private static final String A = "a".repeat(64), B = "b".repeat(64), C = "c".repeat(64), CA = "d".repeat(64);

    private static AndroidBroadcastEnrollment.Sender sender(UUID person, String pin) {
        return new AndroidBroadcastEnrollment.Sender(person, "Alex", pin, CA);
    }

    @Test public void showsSeparateSameNamedPeopleButGroupsTheirOwnDevices() {
        var first = UUID.randomUUID();
        var second = UUID.randomUUID();
        var grouped = AndroidBroadcastReceiverScreen.grouped(List.of(sender(first, A), sender(second, B), sender(first, C)), CA);
        assertEquals(2, grouped.size());
        assertEquals(Set.of(A, C), grouped.get(0).pins());
        assertEquals(Set.of(B), grouped.get(1).pins());
        assertNotEquals(grouped.get(0).display(), grouped.get(1).display());
    }

    @Test public void rejectsDuplicatePinOrDifferentAuthority() {
        var first = UUID.randomUUID();
        var second = UUID.randomUUID();
        assertThrows(IllegalArgumentException.class,
                () -> AndroidBroadcastReceiverScreen.grouped(List.of(sender(first, A), sender(second, A)), CA));
        assertThrows(IllegalArgumentException.class,
                () -> AndroidBroadcastReceiverScreen.grouped(List.of(sender(first, A)), C));
    }
}
