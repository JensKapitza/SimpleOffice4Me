package de.simpleoffice4me.android;

import java.util.List;
import org.junit.Test;
import static org.junit.Assert.*;

public class AndroidLocalContactAdditionsTest {
    @Test public void addsNewValuesWhileKeepingExactOtherFields() {
        var old = new AndroidContactImportRecord.Row("7", "Testkontakt", "", "",
                List.of("555-2345"), List.of("old@example.test"), "--02-29");
        var updated = AndroidLocalContactAdditions.after(old, "555-0001", "extra@example.test");
        assertEquals(new AndroidContactImportRecord.Row("7", "Testkontakt", "", "",
                List.of("555-0001", "555-2345"), List.of("extra@example.test", "old@example.test"), "--02-29"),
                updated);
        assertEquals(List.of("555-2345"), old.phones());
    }

    @Test(expected = IllegalArgumentException.class)
    public void rejectsDuplicateEvenIfSecondFieldWouldBeNew() {
        var old = new AndroidContactImportRecord.Row("7", "Testkontakt", "", "",
                List.of("555-2345"), List.of(), "");
        AndroidLocalContactAdditions.after(old, "555-2345", "extra@example.test");
    }

    @Test(expected = IllegalArgumentException.class)
    public void rejectsUnsafeValueBeforeConstructingProviderOperations() {
        var old = new AndroidContactImportRecord.Row("7", "Testkontakt", "", "", List.of(), List.of(), "");
        AndroidLocalContactAdditions.after(old, "", "name\n@example.test");
    }
}
