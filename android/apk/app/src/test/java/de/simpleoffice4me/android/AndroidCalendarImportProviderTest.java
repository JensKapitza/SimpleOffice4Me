package de.simpleoffice4me.android;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNotEquals;
import static org.junit.Assert.assertThrows;
import static org.junit.Assert.assertTrue;

import org.junit.Test;

public final class AndroidCalendarImportProviderTest {
    @Test
    public void calendarScopeIsStableAndDoesNotContainAccountNames() {
        String scope = AndroidCalendarImportProvider.scope(50, "test.type", "account@local.test", "Ada");
        assertTrue(scope.matches("calendar-[0-9a-f]{64}"));
        assertFalse(scope.contains("account"));
        assertEquals(scope, AndroidCalendarImportProvider.scope(50, "test.type", "account@local.test", "Ada"));
        assertNotEquals(scope, AndroidCalendarImportProvider.scope(51, "test.type", "account@local.test", "Ada"));
        assertNotEquals(scope, AndroidCalendarImportProvider.scope(50, "test.type", "different@local.test", "Ada"));
    }

    @Test
    public void adjacentFieldsAndAbsentValuesDoNotCollide() {
        assertNotEquals(AndroidCalendarImportProvider.scope(1, "ab", "c", null),
                AndroidCalendarImportProvider.scope(1, "a", "bc", null));
        assertNotEquals(AndroidCalendarImportProvider.scope(1, "test", null, ""),
                AndroidCalendarImportProvider.scope(1, "test", "", null));
        assertThrows(IllegalArgumentException.class,
                () -> AndroidCalendarImportProvider.scope(1, "test", "x".repeat(1025), null));
    }
}
