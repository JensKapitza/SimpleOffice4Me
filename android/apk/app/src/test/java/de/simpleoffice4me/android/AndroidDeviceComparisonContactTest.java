package de.simpleoffice4me.android;

import java.util.List;
import org.junit.Test;
import static org.junit.Assert.*;

public class AndroidDeviceComparisonContactTest {
    @Test public void reviewedAdditionsAreVisibleAndExistingValuesAreKept() {
        var selection = new AndroidDeviceComparison.Row("import", List.of("phones", "emails"), List.of(), List.of());
        assertTrue(AndroidDeviceComparison.canUpdate(selection, true));
        var contact = new AndroidContactImportRecord.Row("7", "Testkontakt", "", "",
                List.of("555-2345", "555-0001"), List.of("new@example.test"), "--02-29");
        var output = new StringBuilder();
        AndroidDeviceComparison.appendContactApproval(output, contact, selection.toOffice(), false);
        assertTrue(output.toString().contains("bleiben erhalten"));
        assertTrue(output.toString().contains("555-2345 · 555-0001"));
        assertTrue(output.toString().contains("new@example.test"));
    }

    @Test public void removalWarningNeverOffersASingleDirectionCommit() {
        var conflict = new AndroidDeviceComparison.Conflict("phones", "555-0001", "555-2345");
        var choice = new AndroidDeviceComparison.Row("review", List.of(), List.of(), List.of(conflict));
        assertFalse(AndroidDeviceComparison.canUpdate(choice, true));
    }
}
