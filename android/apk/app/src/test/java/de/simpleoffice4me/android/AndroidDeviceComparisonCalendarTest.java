package de.simpleoffice4me.android;

import java.util.List;
import org.junit.Test;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

public class AndroidDeviceComparisonCalendarTest {
    private static AndroidDeviceComparison.Row row(String state, List<String> toOffice, List<String> toAndroid) {
        return new AndroidDeviceComparison.Row(state, toOffice, toAndroid, List.of());
    }

    @Test public void mixedCalendarOnlyOffersConfirmedTextFirst() {
        var mixed = row("merge", List.of("title"), List.of("start", "end"));
        assertTrue(AndroidDeviceComparison.canUpdateMixedCalendar(mixed));
        assertFalse(AndroidDeviceComparison.canUpdate(mixed, false));
        assertTrue(AndroidDeviceComparison.canUpdateMixedCalendar(row("merge", List.of("location"), List.of("title"))));
    }

    @Test public void unsafeOrUnrelatedFieldsCannotUseMixedCalendarFlow() {
        assertFalse(AndroidDeviceComparison.canUpdateMixedCalendar(row("review", List.of("title"), List.of("start"))));
        assertFalse(AndroidDeviceComparison.canUpdateMixedCalendar(row("merge", List.of("start"), List.of("title"))));
        assertFalse(AndroidDeviceComparison.canUpdateMixedCalendar(row("merge", List.of("location"), List.of("timezone"))));
        assertFalse(AndroidDeviceComparison.canUpdateMixedCalendar(row("merge", List.of("title"), List.of("title"))));
        assertFalse(AndroidDeviceComparison.canUpdateMixedCalendar(row("merge", List.of("title"), List.of())));
        assertFalse(AndroidDeviceComparison.canUpdateMixedCalendar(new AndroidDeviceComparison.Row(
                "merge", List.of("title"), List.of("start"),
                List.of(new AndroidDeviceComparison.Conflict("location", "One", "Two")))));
    }
}
