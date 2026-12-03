package de.simpleoffice4me.android;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertThrows;

import java.util.List;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;
import org.junit.Test;

public final class AndroidCalendarImportClientTest {
    private static final String ENROLLMENT = "a".repeat(64);
    private static final String TOKEN = "1234567890." + "b".repeat(64);
    private static final AndroidCalendarImportProvider.Source SOURCE =
            new AndroidCalendarImportProvider.Source(7, "Privater Quellname", "calendar-" + "c".repeat(64));
    private static final AndroidCalendarImportRecord.Row ROW = new AndroidCalendarImportRecord.Row(
            "9", "Termin \"Test\" & ü", "2026-03-29", "2026-03-30", true, "UTC", "");

    @Test
    public void sendsOnlySelectedScopeAndLosslessFields() throws Exception {
        var page = new AndroidCalendarImportProvider.Page(List.of(ROW), 2, 9, true);
        var batch = AndroidCalendarImportClient.batch(ENROLLMENT, SOURCE, "default", page);
        assertEquals(1, batch.count());
        assertFalse(batch.json().contains(SOURCE.label()));
        JSONObject json = new JSONObject(batch.json());
        assertEquals(4, json.length());
        assertEquals(ENROLLMENT, json.getString("enrollment"));
        assertEquals(SOURCE.scope(), json.getString("android_scope"));
        assertEquals("default", json.getString("office_scope"));
        JSONObject row = json.getJSONArray("rows").getJSONObject(0);
        assertEquals(7, row.length());
        assertEquals(ROW.title(), row.getString("title"));
        assertEquals("2026-03-30", row.getString("end"));
        assertEquals(true, row.getBoolean("all_day"));
    }

    @Test
    public void rejectsDuplicateRowsAndInvalidDestinations() {
        var duplicate = new AndroidCalendarImportProvider.Page(List.of(ROW, ROW), 0, 9, false);
        assertThrows(IllegalArgumentException.class,
                () -> AndroidCalendarImportClient.batch(ENROLLMENT, SOURCE, "default", duplicate));
        var page = new AndroidCalendarImportProvider.Page(List.of(ROW), 0, 9, false);
        assertThrows(IllegalArgumentException.class,
                () -> AndroidCalendarImportClient.batch(ENROLLMENT, SOURCE, "../calendar", page));
    }

    @Test
    public void targetChoicesUseStableIdsAndRejectDuplicates() throws Exception {
        var first = new JSONObject().put("id", "calendar-a").put("label", "Kalender A");
        var second = new JSONObject().put("id", "calendar-b").put("label", "Kalender B");
        var rows = new JSONArray().put(first).put(second);
        var body = new JSONObject().put("calendars", rows);
        assertEquals(List.of(new AndroidCalendarImportClient.Target("calendar-a", "Kalender A"),
                new AndroidCalendarImportClient.Target("calendar-b", "Kalender B")),
                AndroidCalendarImportClient.parseTargets(body));
        rows.put(first);
        assertThrows(JSONException.class, () -> AndroidCalendarImportClient.parseTargets(body));
    }

    @Test
    public void approvalAndReceiptMustCountTheSameRecords() throws Exception {
        JSONObject response = new JSONObject().put("review", TOKEN).put("target", "Mein Kalender")
                .put("new", 1).put("linked", 1);
        var review = AndroidCalendarImportClient.parseReview(response, 2);
        assertEquals("Mein Kalender", review.target());
        assertEquals(1, review.fresh());
        JSONObject receipt = new JSONObject().put("created", 1).put("unchanged", 1);
        assertEquals(1, AndroidCalendarImportClient.parseReceipt(receipt, review, 2).created());
        receipt.put("created", 2).put("unchanged", 0);
        assertThrows(JSONException.class, () -> AndroidCalendarImportClient.parseReceipt(receipt, review, 2));
        response.put("new", "1");
        assertThrows(JSONException.class, () -> AndroidCalendarImportClient.parseReview(response, 2));
        response.put("new", 1).put("review", "invalid");
        assertThrows(JSONException.class, () -> AndroidCalendarImportClient.parseReview(response, 2));
    }
}
