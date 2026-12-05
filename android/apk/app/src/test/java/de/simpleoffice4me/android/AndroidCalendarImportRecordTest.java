package de.simpleoffice4me.android;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertNotEquals;
import static org.junit.Assert.assertNull;

import java.time.Instant;

import org.junit.Test;

public class AndroidCalendarImportRecordTest {
    @Test
    public void preservesMidnightsAcrossDstAndKeepsSameTitleRowsDistinct() {
        var row = AndroidCalendarImportRecord.project(event(1, "2026-03-29T00:00:00Z", "2026-03-30T00:00:00Z", 1, "UTC", null));
        assertEquals(new AndroidCalendarImportRecord.Row("1", "Termin", "2026-03-29", "2026-03-30", true, "UTC", ""),
                row);
        assertNotEquals(row.id(), AndroidCalendarImportRecord.project(
                event(2, "2026-03-29T00:00:00Z", "2026-03-30T00:00:00Z", 1, "UTC", null)).id());
    }

    @Test
    public void separatesTimedUtcFromTheOriginalTimeZone() {
        var row = AndroidCalendarImportRecord.project(event(12, "2026-03-29T00:30:00Z", "2026-03-29T01:30:00Z", 0,
                "Europe/Berlin", "Europe/Berlin"));
        assertEquals(new AndroidCalendarImportRecord.Row("12", "Termin", "2026-03-29T00:30:00Z",
                "2026-03-29T01:30:00Z", false, "Europe/Berlin", ""), row);
        assertNull(AndroidCalendarImportRecord.project(event(12, "2026-03-29T00:30:00Z", "2026-03-29T01:30:00Z",
                0, "Europe/Berlin", "Europe/Paris")));
        assertNull(AndroidCalendarImportRecord.project(event(12, "2026-03-29T00:30:00Z", "2026-03-29T01:30:00Z",
                0, "Unknown/Zone", null)));
    }

    @Test
    public void refusesAmbiguousAllDayAndDataThatWouldLosePrecision() {
        assertNull(AndroidCalendarImportRecord.project(event(1, "2026-03-29T00:01:00Z", "2026-03-30T00:00:00Z",
                1, "UTC", null)));
        assertNull(AndroidCalendarImportRecord.project(event(1, "2026-03-29T00:00:00Z", "2026-03-30T00:00:00Z",
                1, "Europe/Berlin", null)));
        assertNull(AndroidCalendarImportRecord.project(event(1, "2026-03-29T00:00:00.001Z", "2026-03-30T00:00:00Z",
                0, "UTC", null)));
    }

    @Test
    public void neverFlattensSeriesOrImportsDeletedRows() {
        for (boolean recurrence : new boolean[]{true, false}) {
            assertNull(AndroidCalendarImportRecord.project(new AndroidCalendarImportRecord.ProviderEvent(1, "Termin",
                    1000L, 2000L, 0, "UTC", null, "", recurrence, !recurrence)));
        }
        assertNull(AndroidCalendarImportRecord.project(new AndroidCalendarImportRecord.ProviderEvent(1, "Termin",
                1000L, null, 0, "UTC", null, "", false, false)));
        assertNull(AndroidCalendarImportRecord.project(new AndroidCalendarImportRecord.ProviderEvent(1, "Termin\u0000",
                1000L, 2000L, 0, "UTC", null, "", false, false)));
    }

    private static AndroidCalendarImportRecord.ProviderEvent event(long id, String start, String end,
                                                                   int allDay, String zone, String endZone) {
        return new AndroidCalendarImportRecord.ProviderEvent(id, "Termin", Instant.parse(start).toEpochMilli(),
                Instant.parse(end).toEpochMilli(), allDay, zone, endZone, null, false, false);
    }
}
