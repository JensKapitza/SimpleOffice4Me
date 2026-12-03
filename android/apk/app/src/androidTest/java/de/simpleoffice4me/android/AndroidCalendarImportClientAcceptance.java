package de.simpleoffice4me.android;

import java.util.List;
import java.util.Objects;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

/** Exercise Android's real bundled org.json, not the mockable JVM SDK jar. */
final class AndroidCalendarImportClientAcceptance {
    private AndroidCalendarImportClientAcceptance() {}

    static void verify() throws Exception {
        sendsOnlySelectedScopeAndLosslessFields();
        rejectsDuplicateRowsAndInvalidDestinations();
        targetChoicesUseStableIdsAndRejectDuplicates();
        approvalAndReceiptMustCountTheSameRecords();
        contactPayloadPreservesSeparateValues();
    }
    private static final String ENROLLMENT = "a".repeat(64);
    private static final String TOKEN = "1234567890." + "b".repeat(64);
    private static final AndroidCalendarImportProvider.Source SOURCE =
            new AndroidCalendarImportProvider.Source(7, "Privater Quellname", "calendar-" + "c".repeat(64));
    private static final AndroidCalendarImportRecord.Row ROW = new AndroidCalendarImportRecord.Row(
            "9", "Termin \"Test\" & ü", "2026-03-29", "2026-03-30", true, "UTC", "");

    private static void sendsOnlySelectedScopeAndLosslessFields() throws Exception {
        var page = new AndroidCalendarImportProvider.Page(List.of(ROW), 2, 9, true);
        var batch = AndroidDeviceImportClient.batch(ENROLLMENT, SOURCE, "default", page);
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

    private static void rejectsDuplicateRowsAndInvalidDestinations() throws Exception {
        var duplicate = new AndroidCalendarImportProvider.Page(List.of(ROW, ROW), 0, 9, false);
        assertThrows(IllegalArgumentException.class,
                () -> AndroidDeviceImportClient.batch(ENROLLMENT, SOURCE, "default", duplicate));
        var page = new AndroidCalendarImportProvider.Page(List.of(ROW), 0, 9, false);
        assertThrows(IllegalArgumentException.class,
                () -> AndroidDeviceImportClient.batch(ENROLLMENT, SOURCE, "../calendar", page));
    }

    private static void targetChoicesUseStableIdsAndRejectDuplicates() throws Exception {
        var first = new JSONObject().put("id", "calendar-a").put("label", "Kalender A");
        var second = new JSONObject().put("id", "calendar-b").put("label", "Kalender B");
        var rows = new JSONArray().put(first).put(second);
        var body = new JSONObject().put("calendars", rows);
        assertEquals(List.of(new AndroidDeviceImportClient.Target("calendar-a", "Kalender A"),
                new AndroidDeviceImportClient.Target("calendar-b", "Kalender B")),
                AndroidDeviceImportClient.parseTargets(body));
        rows.put(first);
        assertThrows(JSONException.class, () -> AndroidDeviceImportClient.parseTargets(body));
    }

    private static void approvalAndReceiptMustCountTheSameRecords() throws Exception {
        JSONObject response = new JSONObject().put("review", TOKEN).put("target", "Mein Kalender")
                .put("new", 1).put("linked", 1);
        var review = AndroidDeviceImportClient.parseReview(response, 2);
        assertEquals("Mein Kalender", review.target());
        assertEquals(1, review.fresh());
        JSONObject receipt = new JSONObject().put("created", 1).put("unchanged", 1);
        assertEquals(1, AndroidDeviceImportClient.parseReceipt(receipt, review, 2).created());
        receipt.put("created", 2).put("unchanged", 0);
        assertThrows(JSONException.class, () -> AndroidDeviceImportClient.parseReceipt(receipt, review, 2));
        response.put("new", "1");
        assertThrows(JSONException.class, () -> AndroidDeviceImportClient.parseReview(response, 2));
        response.put("new", 1).put("review", "invalid");
        assertThrows(JSONException.class, () -> AndroidDeviceImportClient.parseReview(response, 2));
    }

    private static void contactPayloadPreservesSeparateValues() throws Exception {
        var row = new AndroidContactImportRecord.Row("11", "Testkontakt", "Test", "Kontakt",
                List.of("123", "456"), List.of("one@example.test", "two@example.test"), "--02-29");
        var batch = AndroidDeviceImportClient.contactRows(ENROLLMENT, "contacts-" + "c".repeat(64), List.of(row));
        var payload = new JSONObject(batch.json());
        assertEquals("personal", payload.getString("office_scope"));
        var entry = payload.getJSONArray("rows").getJSONObject(0);
        assertEquals("11", entry.getString("id"));
        assertEquals(2, entry.getJSONArray("phones").length());
        assertEquals("456", entry.getJSONArray("phones").getString(1));
        assertEquals("two@example.test", entry.getJSONArray("emails").getString(1));
        assertEquals("--02-29", entry.getString("birthday"));
        assertThrows(IllegalArgumentException.class,
                () -> AndroidDeviceImportClient.contactRows(ENROLLMENT, "contacts-" + "c".repeat(64), List.of(row, row)));
    }

    private interface Checked {
        void run() throws Exception;
    }

    private static void assertEquals(Object expected, Object actual) {
        if (!Objects.equals(expected, actual)) throw new AssertionError("Unexpected calendar protocol value");
    }

    private static void assertFalse(boolean condition) {
        if (condition) throw new AssertionError("Calendar payload included private source label");
    }

    private static void assertThrows(Class<? extends Exception> expected, Checked action) throws Exception {
        try {
            action.run();
        } catch (Exception failure) {
            if (expected.isInstance(failure)) return;
            throw failure;
        }
        throw new AssertionError("Calendar protocol accepted an invalid value");
    }
}
