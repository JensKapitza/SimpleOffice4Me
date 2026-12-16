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
        comparisonBindsRowsAndLabelsBothValues();
        contactEditApprovalAndReceiptBindExplicitFields();
        reverseContactAdditionsApprovalIsExact();
        calendarEditApprovalPreservesDateAndScope();
        mixedCalendarWireChoosesSeparateApprovedDirections();
        birthdayExportReviewRejectsEmptyOrInvalidDate();
        calendarExportReviewOnlyAcceptsSelectedText();
        confirmationOfEqualStateCannotCarryEdits();
        birthdayConflictRequiresTwoDatesAndOneField();
        boundedRecurrenceIsNeverFlattened();
    }
    private static final String ENROLLMENT = "a".repeat(64);
    private static final String TOKEN = "1234567890." + "b".repeat(64);
    private static final AndroidCalendarImportProvider.Source SOURCE =
            new AndroidCalendarImportProvider.Source(7, "Privater Quellname", "calendar-" + "c".repeat(64));
    private static final AndroidCalendarImportRecord.Row ROW = new AndroidCalendarImportRecord.Row(
            "9", "Termin \"Test\" & ü", "2026-03-29", "2026-03-30", true, "UTC", "");

    private static void birthdayConflictRequiresTwoDatesAndOneField() throws Exception {
        var date = new JSONObject().put("field", "birthday").put("android", "2000-02-29").put("office", "--02-29");
        var selected = new JSONObject().put("rows", new JSONArray().put(new JSONObject().put("id", "11")));
        var row = new JSONObject().put("id", "11").put("state", "birthday-conflict")
                .put("to_office", new JSONArray()).put("to_android", new JSONArray())
                .put("conflicts", new JSONArray().put(date));
        var comparison = new JSONObject().put("rows", new JSONArray().put(row));
        assertEquals("birthday-conflict", AndroidDeviceComparison.parse(comparison, selected.toString(), true)
                .get("11").state());
        date.put("office", "");
        assertThrows(JSONException.class, () -> AndroidDeviceComparison.parse(comparison, selected.toString(), true));
        var answer = new JSONObject().put("review", TOKEN).put("fields", new JSONArray().put("birthday"))
                .put("birthday", "--02-29");
        assertEquals("--02-29", AndroidDeviceImportClient.parseBirthdayConflictImport(answer).officeBirthday());
        answer.put("fields", new JSONArray().put("name"));
        assertThrows(JSONException.class, () -> AndroidDeviceImportClient.parseBirthdayConflictImport(answer));
    }

    private static void boundedRecurrenceIsNeverFlattened() throws Exception {
        long first = AndroidCalendarImportRecord.parseUtc("2027-06-02", true);
        var provider = new AndroidCalendarImportRecord.ProviderEvent(11, "Series", first, null, 1,
                "UTC", null, "", true, false);
        assertEquals(null, AndroidCalendarImportRecord.project(provider));
        var projected = AndroidCalendarImportSeries.project(provider, "COUNT=4;FREQ=WEEKLY", "P1D", "20270616T000000Z");
        assertEquals("2027-06-03", projected.end());
        assertEquals(List.of("2027-06-16"), projected.series().exdates());
        var page = new AndroidCalendarImportProvider.Page(List.of(projected), 0, 11, false);
        var row = new JSONObject(AndroidDeviceImportClient.batch(ENROLLMENT, SOURCE, "default", page).json())
                .getJSONArray("rows").getJSONObject(0);
        assertEquals("FREQ=WEEKLY;INTERVAL=1;COUNT=4", row.getJSONObject("series").getString("rrule"));
        assertEquals("2027-06-16", row.getJSONObject("series").getJSONArray("exdates").getString(0));
        assertEquals(null, AndroidCalendarImportSeries.project(provider, "FREQ=WEEKLY;COUNT=4;BYDAY=WE", "P1D", null));
        assertEquals(null, AndroidCalendarImportSeries.project(provider, "FREQ=WEEKLY;COUNT=4", "PT10H", null));
        assertEquals(null, AndroidCalendarImportSeries.project(provider, "FREQ=WEEKLY;COUNT=4", "P1D", "20270617"));
        assertEquals(null, AndroidCalendarImportSeries.project(provider, "FREQ=WEEKLY;COUNT=4", "P1D", "20270616,20270616"));
        var timed = new AndroidCalendarImportRecord.ProviderEvent(12, "UTC timed", first + 3600000, null,
                0, "UTC", "UTC", "", true, false);
        var daily = AndroidCalendarImportSeries.project(timed, "FREQ=DAILY;COUNT=2", "P3600S", "20270603T010000Z");
        assertEquals("2027-06-02T02:00:00Z", daily.end());
        assertEquals(List.of("2027-06-03T01:00:00Z"), daily.series().exdates());
    }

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

    private static void comparisonBindsRowsAndLabelsBothValues() throws Exception {
        String batch = "{\"rows\":[{\"id\":\"11\"},{\"id\":\"12\"}]}";
        var conflict = new JSONObject().put("field", "birthday").put("android", "--02-29").put("office", "");
        var directions = new JSONObject().put("id", "12").put("state", "merge")
                .put("to_office", new JSONArray().put("phones")).put("to_android", new JSONArray().put("name"))
                .put("conflicts", new JSONArray());
        var review = new JSONObject().put("id", "11").put("state", "review")
                .put("to_office", new JSONArray()).put("to_android", new JSONArray())
                .put("conflicts", new JSONArray().put(conflict));
        var payload = new JSONObject().put("rows", new JSONArray().put(directions).put(review));
        var parsed = AndroidDeviceComparison.parse(payload, batch, true);
        StringBuilder text = new StringBuilder();
        AndroidDeviceComparison.append(text, parsed.get("11"), false);
        assertEquals("\n  ! Unterschiedliche Werte\n  Geburtstag:\n    Android: --02-29\n    SimpleOffice: (leer)",
                text.toString());
        text.setLength(0);
        AndroidDeviceComparison.append(text, parsed.get("12"), false);
        assertEquals("\n  In Android geändert: Telefonnummern\n  In SimpleOffice geändert: Anzeigename", text.toString());
        assertThrows(JSONException.class, () -> AndroidDeviceComparison.parse(payload, batch, false));
        review.put("id", "12");
        assertThrows(JSONException.class, () -> AndroidDeviceComparison.parse(payload, batch, true));
        review.put("id", "99");
        assertThrows(JSONException.class, () -> AndroidDeviceComparison.parse(payload, batch, true));
        review.put("id", "11");
        conflict.put("office", 13);
        assertThrows(JSONException.class, () -> AndroidDeviceComparison.parse(payload, batch, true));
        conflict.put("office", "\u202e1984-05-01");
        assertEquals(" 1984-05-01", AndroidDeviceComparison.parse(payload, batch, true)
                .get("11").conflicts().get(0).office());
        review.put("to_android", new JSONArray().put("emails"));
        assertThrows(JSONException.class, () -> AndroidDeviceComparison.parse(payload, batch, true));
    }

    private static void contactEditApprovalAndReceiptBindExplicitFields() throws Exception {
        List<String> expected = List.of("birthday", "name");
        JSONArray fields = new JSONArray().put("birthday").put("name");
        JSONObject response = new JSONObject().put("review", TOKEN).put("fields", fields);
        var approval = AndroidDeviceImportClient.parseEdit(response, expected, true);
        assertEquals(expected, approval.fields());
        JSONObject receipt = new JSONObject().put("updated", 1).put("fields", fields);
        AndroidDeviceImportClient.verifyEditReceipt(receipt, approval);
        var fixture = new AndroidContactImportRecord.Row("11", "Testname", "", "", List.of(), List.of(), "");
        StringBuilder text = new StringBuilder();
        AndroidDeviceComparison.appendContactApproval(text, fixture, approval.fields(), false);
        assertEquals("\nGeburtstag: (leer)\nAnzeigename: Testname", text.toString());
        assertThrows(JSONException.class, () -> AndroidDeviceImportClient.parseEdit(response, List.of("name"), true));
        receipt.put("updated", "1");
        assertThrows(JSONException.class, () -> AndroidDeviceImportClient.verifyEditReceipt(receipt, approval));
        // The contact flow now offers separately confirmed additive phones and emails.
        // This verifies the wire contract only, not a provider write or a general overwrite.
        List<String> details = List.of("phones", "emails");
        response.put("fields", new JSONArray(details));
        var additions = AndroidDeviceImportClient.parseEdit(response, details, true);
        assertEquals(details, additions.fields());
        AndroidDeviceImportClient.verifyEditReceipt(
                new JSONObject().put("updated", 1).put("fields", new JSONArray(details)), additions);
        assertThrows(JSONException.class, () -> AndroidDeviceImportClient.parseEdit(response, List.of("phones"), true));
        assertThrows(JSONException.class, () -> AndroidDeviceImportClient.parseEdit(response, details, false));
        assertThrows(JSONException.class, () -> AndroidDeviceImportClient.verifyEditReceipt(
                new JSONObject().put("updated", 1).put("fields", new JSONArray().put("phones")), additions));
        response.put("fields", new JSONArray().put("account_name"));
        assertThrows(JSONException.class,
                () -> AndroidDeviceImportClient.parseEdit(response, List.of("account_name"), true));
        response.put("fields", new JSONArray().put("name").put("name"));
        assertThrows(JSONException.class, () -> AndroidDeviceImportClient.parseEdit(response, List.of("name", "name"), true));
    }

    private static void reverseContactAdditionsApprovalIsExact() throws Exception {
        var values = new JSONObject().put("phone", "555-9876").put("email", "new@example.test");
        var wire = new JSONObject().put("review", TOKEN).put("additions", values);
        var fields = List.of("emails", "phones");
        var confirmed = AndroidDeviceImportClient.parseContactAdditions(wire, fields);
        assertEquals("555-9876", confirmed.phone());
        assertEquals("new@example.test", confirmed.email());
        var row = new AndroidContactImportRecord.Row("11", "Fixture", "", "", List.of("555-1234"),
                List.of("old@example.test"), "--02-29");
        var projected = AndroidLocalContactAdditions.after(row, confirmed.phone(), confirmed.email());
        assertEquals(List.of("555-1234", "555-9876"), projected.phones());
        assertEquals(List.of("new@example.test", "old@example.test"), projected.emails());
        assertEquals(row.birthday(), projected.birthday());
        assertThrows(JSONException.class,
                () -> AndroidDeviceImportClient.parseContactAdditions(wire, List.of("phones")));
        assertThrows(JSONException.class,
                () -> AndroidDeviceImportClient.parseContactAdditions(wire, List.of("emails", "phones", "birthday")));
        assertThrows(JSONException.class,
                () -> AndroidDeviceImportClient.parseContactAdditions(wire, List.of("phones", "phones")));
        values.put("phone", "555-9876\n");
        assertThrows(JSONException.class, () -> AndroidDeviceImportClient.parseContactAdditions(wire, fields));
    }

    private static void calendarEditApprovalPreservesDateAndScope() throws Exception {
        List<String> expected = List.of("end", "start");
        JSONArray fields = new JSONArray().put("end").put("start");
        JSONObject response = new JSONObject().put("review", TOKEN).put("fields", fields);
        var approval = AndroidDeviceImportClient.parseEdit(response, expected, false);
        assertEquals(false, approval.contacts());
        AndroidDeviceImportClient.verifyEditReceipt(new JSONObject().put("updated", 1).put("fields", fields), approval);
        StringBuilder text = new StringBuilder();
        AndroidDeviceComparison.appendCalendarApproval(text, ROW, approval.fields(), false);
        assertEquals("\nEnde: 2026-03-30\nBeginn: 2026-03-29", text.toString());
        assertThrows(JSONException.class, () -> AndroidDeviceImportClient.parseEdit(response, expected, true));
    }

    private static void birthdayExportReviewRejectsEmptyOrInvalidDate() throws Exception {
        var offered = new JSONObject().put("review", TOKEN).put("birthday", "--02-29");
        var review = AndroidDeviceImportClient.parseBirthdayApproval(offered);
        assertEquals(TOKEN, review.token());
        assertEquals("--02-29", review.birthday());
        assertEquals(AndroidContactImportProvider.scope(null, null, null), AndroidLocalBirthdayWriter.LOCAL_SCOPE);
        for (String invalid : List.of("", "--02-30", "1900-02-29", "--8-09", "2027-01-01\n")) {
            offered.put("birthday", invalid);
            assertThrows(JSONException.class, () -> AndroidDeviceImportClient.parseBirthdayApproval(offered));
        }
        offered.put("birthday", "2000-02-29").put("review", "invalid");
        assertThrows(JSONException.class, () -> AndroidDeviceImportClient.parseBirthdayApproval(offered));
    }

    private static void calendarExportReviewOnlyAcceptsSelectedText() throws Exception {
        var changes = new JSONObject().put("title", "Reviewed local appointment").put("location", "");
        var offered = new JSONObject().put("review", TOKEN).put("changes", changes);
        var approval = AndroidDeviceImportClient.parseCalendarExport(offered, List.of("title", "location"));
        StringBuilder text = new StringBuilder();
        AndroidDeviceComparison.appendCalendarExport(text, ROW, approval.changes(), false);
        assertEquals("\n\nTitel:\nAndroid: Termin \"Test\" & ü\nSimpleOffice: Reviewed local appointment"
                + "\n\nOrt:\nAndroid: (leer)\nSimpleOffice: (leer)", text.toString());
        assertThrows(JSONException.class, () -> AndroidDeviceImportClient.parseCalendarExport(offered, List.of("title")));
        assertThrows(JSONException.class, () -> AndroidDeviceImportClient.parseCalendarExport(offered, List.of("title", "title")));
        changes.put("title", "");
        assertThrows(JSONException.class, () -> AndroidDeviceImportClient.parseCalendarExport(offered, List.of("title", "location")));
        changes.remove("title");
        changes.put("timezone", "UTC");
        assertThrows(JSONException.class, () -> AndroidDeviceImportClient.parseCalendarExport(offered, List.of("timezone", "location")));
        changes.remove("timezone");
        changes.put("start", "2026-02-29");
        assertThrows(JSONException.class, () -> AndroidDeviceImportClient.parseCalendarExport(offered, List.of("start", "location")));
        changes.put("start", "2026-10-25T01:30:00Z");
        assertEquals("2026-10-25T01:30:00Z",
                AndroidDeviceImportClient.parseCalendarExport(offered, List.of("start", "location")).changes().get("start"));
    }

    private static void mixedCalendarWireChoosesSeparateApprovedDirections() throws Exception {
        String batch = "{\"rows\":[{\"id\":\"9\"}]}";
        var row = new JSONObject().put("id", "9").put("state", "merge")
                .put("to_office", new JSONArray().put("title"))
                .put("to_android", new JSONArray().put("start").put("end"))
                .put("conflicts", new JSONArray());
        var response = new JSONObject().put("rows", new JSONArray().put(row));
        var both = AndroidDeviceComparison.parse(response, batch, false).get("9");
        assertEquals(true, AndroidDeviceComparison.canUpdateMixedCalendar(both));
        assertEquals(false, AndroidDeviceComparison.canUpdate(both, false));
        var approval = new JSONObject().put("review", TOKEN).put("fields", new JSONArray().put("title"));
        assertEquals(List.of("title"), AndroidDeviceImportClient.parseEdit(approval, List.of("title"), false).fields());
        row.put("to_office", new JSONArray()).put("state", "export");
        var officeOnly = AndroidDeviceComparison.parse(response, batch, false).get("9");
        assertEquals(false, AndroidDeviceComparison.canUpdateMixedCalendar(officeOnly));
        assertEquals(List.of("start", "end"), officeOnly.toAndroid());
    }

    private static void confirmationOfEqualStateCannotCarryEdits() throws Exception {
        String batch = "{\"rows\":[{\"id\":\"11\"}]}";
        var row = new JSONObject().put("id", "11").put("state", "confirm-common")
                .put("to_office", new JSONArray()).put("to_android", new JSONArray()).put("conflicts", new JSONArray());
        var payload = new JSONObject().put("rows", new JSONArray().put(row));
        var parsed = AndroidDeviceComparison.parse(payload, batch, false).get("11");
        StringBuilder text = new StringBuilder();
        AndroidDeviceComparison.append(text, parsed, false);
        assertEquals("\n  Gleiche Werte; Abgleichstand bestätigen", text.toString());
        assertFalse(AndroidDeviceComparison.canUpdate(parsed, false));
        row.put("to_android", new JSONArray().put("title"));
        assertThrows(JSONException.class, () -> AndroidDeviceComparison.parse(payload, batch, false));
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
