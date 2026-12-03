package de.simpleoffice4me.android;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertNotEquals;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertTrue;

import java.util.List;

import org.junit.Test;

public final class AndroidContactImportRecordTest {
    private static final List<AndroidContactImportRecord.Name> NAME = List.of(
            new AndroidContactImportRecord.Name("Gleicher Name", "Gleicher", "Name"));

    @Test
    public void preservesMultipleValuesAndYearlessLeapBirthday() {
        var row = AndroidContactImportRecord.project(81, NAME,
                List.of("987", " 012 ", "987"), List.of("B@example.test", "a@example.test"),
                List.of("--02-29", "--02-29")).row();
        assertEquals("81", row.id());
        assertEquals(List.of("012", "987"), row.phones());
        assertEquals(List.of("B@example.test", "a@example.test"), row.emails());
        assertEquals("--02-29", row.birthday());
        assertNotEquals(row.id(), AndroidContactImportRecord.project(82, NAME, List.of(), List.of(), List.of()).row().id());
    }

    @Test
    public void conflictingBirthdaysAreNotCollapsedIntoOne() {
        var row = AndroidContactImportRecord.project(1, NAME, List.of(), List.of(),
                List.of("1992-03-04", "1993-03-04"));
        assertTrue(row.birthdayConflict());
        assertNull(row.row());
        assertNull(AndroidContactImportRecord.project(1, NAME, List.of(), List.of(), List.of("1900-02-29")).row());
        assertNull(AndroidContactImportRecord.project(1, NAME, List.of("123\n456"), List.of(), List.of()).row());
    }

    @Test
    public void accountTupleChangesTheStableScopeWithoutRevealingAddress() {
        String scope = AndroidContactImportProvider.scope("local", "office@example.test", null);
        assertTrue(scope.matches("contacts-[0-9a-f]{64}"));
        assertEquals(scope, AndroidContactImportProvider.scope("local", "office@example.test", null));
        assertNotEquals(scope, AndroidContactImportProvider.scope("local", "office@example.test", ""));
        assertNotEquals(scope, AndroidContactImportProvider.scope("local", "other@example.test", null));
        assertNotEquals(AndroidContactImportProvider.scope("ab", "c", null),
                AndroidContactImportProvider.scope("a", "bc", null));
    }
}
