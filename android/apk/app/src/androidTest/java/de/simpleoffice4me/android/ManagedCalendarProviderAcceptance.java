package de.simpleoffice4me.android;

import android.Manifest;
import android.accounts.Account;
import android.app.AppOpsManager;
import android.app.UiAutomation;
import android.content.ContentResolver;
import android.content.ContentUris;
import android.content.ContentValues;
import android.content.Context;
import android.content.pm.PackageManager;
import android.database.Cursor;
import android.net.Uri;
import android.os.CancellationSignal;
import android.os.OperationCanceledException;
import android.os.SystemClock;
import android.provider.CalendarContract;
import android.provider.CalendarContract.Calendars;
import android.provider.CalendarContract.Events;
import android.provider.CalendarContract.Instances;

import java.time.Instant;
import java.util.ArrayList;
import java.util.List;

import org.json.JSONArray;
import org.json.JSONObject;

/** Verifies the platform-expanded occurrences, not just stored event columns. */
final class ManagedCalendarProviderAcceptance {
    private static final String ZONE = "Europe/Berlin";
    private static final String SERIES = "provider-test-series";
    private static final String BIRTHDAYS = "provider-test-birthdays";
    private static final String LOCAL_NAME = "Unrelated local calendar";
    private static final String LOCAL_TITLE = "Unrelated local event";
    private record Occurrence(long begin, long eventId, String title) {}
    private record LocalFixture(long calendarId, long eventId) {}
    private static final String LOCAL_START = "2027-03-21T10:00:00Z";
    private static final String LOCAL_END = "2027-03-21T11:00:00Z";
    private static final long FIXTURE_VISIBLE_TIMEOUT_MS = 8_000L;

    private ManagedCalendarProviderAcceptance() {}

    // Android synchronizes runtime grants to AppOps asynchronously. A soft
    // write denial can return calendar URI /0 without inserting a row.
    // Wait for the real permission to become effective; never change AppOps
    // or retry a provider insert. This helper is for the disposable APK test.
    @SuppressWarnings("deprecation") // test APK can also run below API 29
    private static String awaitCalendarPermission(Context context) {
        AppOpsManager ops = context.getSystemService(AppOpsManager.class);
        require(ops != null, "Calendar AppOps service unavailable");
        long deadline = SystemClock.elapsedRealtime() + 5000;
        int uid = context.getApplicationInfo().uid;
        String state;
        do {
            boolean readGranted = context.checkSelfPermission(Manifest.permission.READ_CALENDAR)
                    == PackageManager.PERMISSION_GRANTED;
            boolean writeGranted = context.checkSelfPermission(Manifest.permission.WRITE_CALENDAR)
                    == PackageManager.PERMISSION_GRANTED;
            int readMode = ops.checkOpNoThrow(AppOpsManager.OPSTR_READ_CALENDAR, uid, context.getPackageName());
            int writeMode = ops.checkOpNoThrow(AppOpsManager.OPSTR_WRITE_CALENDAR, uid, context.getPackageName());
            state = "read-granted=" + readGranted + ", write-granted=" + writeGranted
                    + ", read-op=" + readMode + ", write-op=" + writeMode;
            if (readGranted && writeGranted && readMode == AppOpsManager.MODE_ALLOWED
                    && writeMode == AppOpsManager.MODE_ALLOWED) return state;
            SystemClock.sleep(100);
        } while (SystemClock.elapsedRealtime() < deadline);
        throw new AssertionError("Calendar runtime access did not converge | " + state);
    }

    static void verify(Context context, UiAutomation shell) throws Exception {
        shell.grantRuntimePermission(context.getPackageName(), Manifest.permission.READ_CALENDAR);
        shell.grantRuntimePermission(context.getPackageName(), Manifest.permission.WRITE_CALENDAR);
        String access = awaitCalendarPermission(context);
        ContentResolver resolver = context.getContentResolver();
        try (Cursor rows = resolver.query(Calendars.CONTENT_URI, new String[]{Calendars._ID}, null, null, null)) {
            require(rows != null && !rows.moveToFirst(), "Android calendar store is not empty");
        }
        LocalFixture local;
        try {
            local = createUnrelatedEvent(resolver);
        } catch (AssertionError fixtureFailure) {
            // Fixed flags only; no provider rows, names or IDs.
            throw new AssertionError(fixtureFailure.getMessage() + " | before-insert " + access, fixtureFailure);
        }
        verifyLocalFixture(resolver, local, "before sync");
        Account account = AndroidManagedSyncAccount.require(context);

        JSONObject master = row("master", SERIES, "Weekly series", "2027-03-18T09:00:00Z",
                "2027-03-18T10:00:00Z").put("rrule", "FREQ=WEEKLY;COUNT=4");
        JSONObject moved = row("move", SERIES, "Weekly series", "2027-03-26T10:30:00Z",
                "2027-03-26T11:30:00Z").put("original_id", "master")
                .put("original_start_ms", ms("2027-03-25T09:00:00Z"));
        JSONObject cancelled = row("cancel", SERIES, "Weekly series", "2027-04-01T08:00:00Z",
                "2027-04-01T09:00:00Z").put("original_id", "master")
                .put("original_start_ms", ms("2027-04-01T08:00:00Z")).put("cancelled", true);
        JSONObject birthday = row("leap-birthday", BIRTHDAYS, "Birthday: Leap Fixture",
                "2000-02-29T00:00:00Z", "2000-03-01T00:00:00Z").put("all_day", true)
                .put("calendar_timezone", "UTC").put("rrule", "FREQ=YEARLY");

        List<List<AndroidManagedCalendarRows.Event>> pages = AndroidManagedCalendarRows.prepare(List.of(
                new JSONArray().put(master).put(birthday), new JSONArray().put(moved).put(cancelled)));
        List<Occurrence> previous = null;
        List<Occurrence> previousBirthday = null;
        for (int repetition = 0; repetition < 2; repetition++) {
            for (List<AndroidManagedCalendarRows.Event> page : pages) {
                require(AndroidManagedCalendar.sync(context, page) == 2, "Calendar page did not export");
            }
            long seriesId = calendarId(resolver, account, SERIES);
            long birthdaysId = calendarId(resolver, account, BIRTHDAYS);
            List<Occurrence> weekly = instances(resolver, seriesId, "2027-03-17T00:00:00Z", "2027-04-10T00:00:00Z");
            checkStarts(weekly, "2027-03-18T09:00:00Z", "2027-03-26T10:30:00Z", "2027-04-08T08:00:00Z");
            require(instances(resolver, birthdaysId, "2027-01-01T00:00:00Z", "2028-01-01T00:00:00Z")
                    .isEmpty(), "Yearless leap birthday appeared in a non-leap year");
            List<Occurrence> leap = instances(resolver, birthdaysId, "2028-02-28T00:00:00Z", "2028-03-02T00:00:00Z");
            checkStarts(leap, "2028-02-29T00:00:00Z");
            require(previous == null || previous.equals(weekly), "Series provider IDs changed on resync");
            require(previousBirthday == null || previousBirthday.equals(leap), "Birthday provider ID changed on resync");
            previous = weekly;
            previousBirthday = leap;
            verifyLocalFixture(resolver, local, "after sync " + (repetition + 1));
        }
        verifyBirthdaySourceIdentity(context, resolver, account, local);
        verifyDistinctCalendarLabels(context, resolver, account, local);
        verifyPendingDeviceEditsAndDeletions(context, resolver, account, local);
        verifyImportRead(resolver, local);
        verifyLocalAppointmentWrite(resolver, local);
        verifyReviewedSeries(resolver, local);
    }

    private static void verifyImportRead(ContentResolver resolver, LocalFixture local) {
        AndroidCalendarImportProvider importer = new AndroidCalendarImportProvider(resolver);
        CancellationSignal signal = new CancellationSignal();
        List<AndroidCalendarImportProvider.Source> visible = importer.sources(signal);
        require(visible.size() == 1 && visible.get(0).id() == local.calendarId(),
                "The Android import source picker exposed a managed calendar or missed the local calendar");
        var selected = visible.get(0);
        verifyLocalFixture(resolver, local, "before import reads");
        long allDay = importFixture(resolver, local.calendarId(), "DST all day", "2027-03-28T00:00:00Z",
                "2027-03-29T00:00:00Z", true, false);
        importFixture(resolver, local.calendarId(), "Do not flatten", "2027-03-28T12:00:00Z", null, false, true);
        for (int i = 0; i < 25; i++) {
            importFixture(resolver, local.calendarId(), LOCAL_TITLE, "2027-03-29T12:30:00Z",
                    "2027-03-29T13:30:00Z", false, false);
        }
        long start = ms("2027-03-20T00:00:00Z"), end = ms("2027-03-30T00:00:00Z");
        var first = importer.read(selected, 0, start, end, signal);
        require(first.rows().size() == 25 && first.more() && first.skipped() == 1,
                "Import first page or series exclusion is wrong");
        var timed = first.rows().get(0);
        require(timed.id().equals(Long.toString(local.eventId())) && timed.start().equals(LOCAL_START)
                && timed.end().equals(LOCAL_END) && !timed.allDay(), "Timed event changed during import projection");
        var wholeDay = first.rows().get(1);
        require(wholeDay.id().equals(Long.toString(allDay)) && wholeDay.allDay()
                && wholeDay.start().equals("2027-03-28") && wholeDay.end().equals("2027-03-29"),
                "Import did not retain the UTC exclusive all-day boundary across DST");
        var remaining = importer.read(selected, first.after(), start, end, signal);
        require(remaining.rows().size() == 2 && !remaining.more() && remaining.skipped() == 0,
                "Import pagination lost or duplicated rows");
        require(!remaining.rows().get(0).id().equals(remaining.rows().get(1).id())
                        && remaining.rows().get(1).title().equals(timed.title()),
                "Equal device event titles lost provider identity");
        require(first.equals(importer.read(selected, 0, start, end, signal)),
                "Import preview changed source rows or identities");
        signal.cancel();
        try {
            importer.read(selected, 0, start, end, signal);
            throw new AssertionError("Cancelled Android provider read continued");
        } catch (OperationCanceledException expected) {
            // Expected: no Android provider rows leave the cancelled read.
        }
        verifyLocalFixture(resolver, local, "after import reads");
    }

    private static void verifyLocalAppointmentWrite(ContentResolver resolver, LocalFixture fixture) throws Exception {
        CancellationSignal signal = new CancellationSignal();
        var provider = new AndroidCalendarImportProvider(resolver);
        var source = provider.sources(signal).stream().filter(s -> s.id() == fixture.calendarId()).findFirst().orElseThrow();
        long from = ms("2027-03-20T00:00:00Z");
        long to = ms("2027-03-22T00:00:00Z");
        var expected = provider.read(source, 0, from, to, signal).rows().get(0);
        require(expected.id().equals(Long.toString(fixture.eventId())), "Local export has wrong fixture");
        require(AndroidLocalAppointmentWriter.isLocalOwner(resolver, source, signal), "Local calendar was not recognized");
        var unrelatedScope = new AndroidCalendarImportProvider.Source(source.id(), source.label(),
                AndroidCalendarImportProvider.scope(source.id(), "third-party", LOCAL_NAME, LOCAL_NAME));
        try {
            AndroidLocalAppointmentWriter.replace(resolver, unrelatedScope, expected,
                    java.util.Map.of("title", "Unapproved change"), signal, () -> true);
            throw new AssertionError("Mismatching Android calendar identity was accepted");
        } catch (SecurityException wanted) {
            require(expected.equals(provider.read(source, 0, from, to, signal).rows().get(0)),
                    "Denied export still mutated the appointment");
        }
        try {
            AndroidLocalAppointmentWriter.replace(resolver, source, expected,
                    java.util.Map.of("title", "Unapproved change"), signal, () -> false);
            throw new AssertionError("Revoked calendar permission was accepted");
        } catch (SecurityException wanted) {
            require(expected.equals(provider.read(source, 0, from, to, signal).rows().get(0)),
                    "Revoked export still mutated the appointment");
        }
        AndroidLocalAppointmentWriter.replace(resolver, source, expected,
                java.util.Map.of("title", "Reviewed local appointment", "location", "Reviewed room"),
                signal, () -> true);
        var actual = provider.read(source, 0, from, to, signal).rows().get(0);
        require(actual.equals(new AndroidCalendarImportRecord.Row(expected.id(), "Reviewed local appointment",
                        expected.start(), expected.end(), expected.allDay(), expected.timezone(), "Reviewed room")),
                "Provider did not preserve the old event identity/time or exact accepted fields");
        try {
            AndroidLocalAppointmentWriter.replace(resolver, source, expected,
                    java.util.Map.of("title", "Late change"), signal, () -> true);
            throw new AssertionError("Stale calendar export overwrote a newer appointment");
        } catch (IllegalStateException wanted) {
            require(actual.equals(provider.read(source, 0, from, to, signal).rows().get(0)),
                    "Stale export changed provider values");
        }
        // The reused provider ID remains discoverable even when the new time
        // puts that event outside the already-reviewed listing period.
        String movedStart = "2027-10-31T01:30:00Z", movedEnd = "2027-10-31T02:30:00Z";
        AndroidLocalAppointmentWriter.replace(resolver, source, actual,
                java.util.Map.of("start", movedStart, "end", movedEnd), signal, () -> true);
        require(provider.read(source, 0, from, to, signal).rows().isEmpty(), "Rescheduled event remained in the old range");
        var moved = provider.readOne(source, actual.id(), signal);
        require(moved.start().equals(movedStart) && moved.end().equals(movedEnd)
                && moved.timezone().equals(actual.timezone()) && moved.title().equals(actual.title())
                && moved.location().equals(actual.location()), "Calendar provider changed unexpected appointment values");
        long allDay = importFixture(resolver, source.id(), "Local all-day fixture",
                "2027-03-28T00:00:00Z", "2027-03-29T00:00:00Z", true, false);
        var date = provider.readOne(source, Long.toString(allDay), signal);
        AndroidLocalAppointmentWriter.replace(resolver, source, date,
                java.util.Map.of("start", "2027-03-29", "end", "2027-03-30"), signal, () -> true);
        var movedDate = provider.readOne(source, date.id(), signal);
        require(movedDate.start().equals("2027-03-29") && movedDate.end().equals("2027-03-30")
                && movedDate.allDay() && "UTC".equals(movedDate.timezone()), "Provider shifted a date-only value");
    }

    private static void verifyReviewedSeries(ContentResolver resolver, LocalFixture fixture) throws Exception {
        var signal = new CancellationSignal();
        var importer = new AndroidCalendarImportProvider(resolver);
        var source = importer.sources(signal).stream().filter(s -> s.id() == fixture.calendarId()).findFirst().orElseThrow();
        long from = ms("2027-06-02T00:00:00Z");
        long to = ms("2027-06-03T00:00:00Z");
        long original = from + 7 * 86_400_000L;
        var master = new ContentValues();
        master.put(Events.CALENDAR_ID, fixture.calendarId());
        master.put(Events.TITLE, "Finite series fixture");
        master.put(Events.DTSTART, from);
        master.put(Events.ALL_DAY, 1);
        master.put(Events.EVENT_TIMEZONE, "UTC");
        master.put(Events.STATUS, Events.STATUS_CONFIRMED);
        master.put(Events.RRULE, "FREQ=WEEKLY;COUNT=4");
        master.put(Events.DURATION, "P1D");
        master.put(Events.EXDATE, "20270616");
        Uri saved = resolver.insert(Events.CONTENT_URI, master);
        require(saved != null, "Could not seed a local series with an omitted day");
        long seriesId = ContentUris.parseId(saved);
        var reviewed = importer.read(source, 0, from, to, signal);
        require(reviewed.rows().size() == 1 && reviewed.skipped() == 0, "Local series was not available");
        var series = reviewed.rows().get(0);
        require(series.id().equals(Long.toString(seriesId)) && series.allDay()
                && series.end().equals("2027-06-03") && series.series().count() == 4
                && series.series().exdates().equals(List.of("2027-06-16")), "Series details were lost");
        var moved = new ContentValues();
        moved.put(Events.CALENDAR_ID, fixture.calendarId());
        moved.put(Events.TITLE, "Occurrence moved outside the preview window");
        moved.put(Events.EVENT_TIMEZONE, "UTC");
        moved.put(Events.ALL_DAY, 1);
        moved.put(Events.ORIGINAL_ALL_DAY, 1);
        moved.put(Events.DTSTART, original + 86_400_000L);
        moved.put(Events.DTEND, original + 2 * 86_400_000L);
        moved.put(Events.ORIGINAL_ID, seriesId);
        moved.put(Events.ORIGINAL_INSTANCE_TIME, original);
        moved.put(Events.STATUS, Events.STATUS_CONFIRMED);
        require(resolver.insert(localFixtureScope(Events.CONTENT_URI), moved) != null,
                "Could not seed a moved individual occurrence");
        var fresh = importer.read(source, 0, from, to, signal);
        require(fresh.rows().isEmpty() && fresh.skipped() == 1,
                "An out-of-window exception was lost when re-reading approval");
    }

    private static long importFixture(ContentResolver resolver, long id, String title, String start,
                                      String end, boolean allDay, boolean recurring) {
        ContentValues row = new ContentValues();
        row.put(Events.CALENDAR_ID, id);
        row.put(Events.TITLE, title);
        row.put(Events.DTSTART, ms(start));
        row.put(Events.EVENT_TIMEZONE, allDay ? "UTC" : ZONE);
        row.put(Events.ALL_DAY, allDay ? 1 : 0);
        row.put(Events.STATUS, Events.STATUS_CONFIRMED);
        if (recurring) {
            row.put(Events.RRULE, "FREQ=WEEKLY;COUNT=2");
            row.put(Events.DURATION, "PT3600S");
        } else {
            row.put(Events.DTEND, ms(end));
        }
        Uri inserted = resolver.insert(Events.CONTENT_URI, row);
        require(inserted != null && ContentUris.parseId(inserted) > 0, "Could not seed the calendar import fixture");
        return ContentUris.parseId(inserted);
    }

    private static void verifyDistinctCalendarLabels(Context context, ContentResolver resolver,
            Account account, LocalFixture local) throws Exception {
        JSONObject first = row("same-entry", "work-1", "Same event", LOCAL_START, LOCAL_END)
                .put("calendar_name", "work-1 · Work");
        JSONObject second = row("same-entry", "work-2", "Same event", LOCAL_START, LOCAL_END)
                .put("calendar_name", "work-2 · Work");
        var both = AndroidManagedCalendarRows.prepare(List.of(new JSONArray().put(first).put(second)));
        require(AndroidManagedCalendar.sync(context, both.get(0)) == 2, "Same-name calendar export failed");
        long firstId = calendarId(resolver, account, "work-1");
        long secondId = calendarId(resolver, account, "work-2");
        require(firstId != secondId, "Same-name calendars shared an Android row");
        checkCalendarLabel(resolver, firstId, "SimpleOffice · work-1 · Work");
        checkCalendarLabel(resolver, secondId, "SimpleOffice · work-2 · Work");
        var repeated = AndroidManagedCalendarRows.prepare(List.of(new JSONArray().put(second)));
        require(AndroidManagedCalendar.sync(context, repeated.get(0)) == 1, "Single-calendar re-export failed");
        require(firstId == calendarId(resolver, account, "work-1")
                        && secondId == calendarId(resolver, account, "work-2"),
                "Single-calendar re-export changed the provider identities");
        checkCalendarLabel(resolver, firstId, "SimpleOffice · work-1 · Work");
        checkCalendarLabel(resolver, secondId, "SimpleOffice · work-2 · Work");
        checkStarts(instances(resolver, firstId, "2027-03-21T00:00:00Z", "2027-03-22T00:00:00Z"), LOCAL_START);
        checkStarts(instances(resolver, secondId, "2027-03-21T00:00:00Z", "2027-03-22T00:00:00Z"), LOCAL_START);
        verifyLocalFixture(resolver, local, "after same-name calendar export");
    }

    private static void verifyPendingDeviceEditsAndDeletions(Context context, ContentResolver resolver,
            Account account, LocalFixture local) throws Exception {
        String calendar = "provider-test-pending";
        JSONObject first = row("edit", calendar, "Old office title", LOCAL_START, LOCAL_END);
        var original = AndroidManagedCalendarRows.prepare(List.of(new JSONArray().put(first))).get(0);
        require(AndroidManagedCalendar.sync(context, original) == 1, "Managed event not seeded");
        long id = calendarId(resolver, account, calendar);
        long event = birthdayEventId(resolver, account, id, calendar, "edit");
        Uri sync = Events.CONTENT_URI.buildUpon()
                .appendQueryParameter(CalendarContract.CALLER_IS_SYNCADAPTER, "true")
                .appendQueryParameter(Calendars.ACCOUNT_NAME, account.name)
                .appendQueryParameter(Calendars.ACCOUNT_TYPE, account.type).build();
        var changed = new ContentValues();
        changed.put(Events.TITLE, "Android local edit");
        changed.put(Events.DIRTY, 1);
        require(resolver.update(sync, changed, Events._ID + "=?", new String[]{Long.toString(event)}) == 1,
                "Could not seed managed Android edit");
        JSONObject extra = row("independent", calendar, "Should not be inserted", LOCAL_START, LOCAL_END);
        var rejected = AndroidManagedCalendarRows.prepare(List.of(new JSONArray().put(extra).put(first))).get(0);
        expectPendingCalendarChange(context, rejected);
        requirePendingProviderEvent(resolver, sync, event, 0);
        expectSingleEventInCalendar(resolver, sync, id);
        changed.put(Events.DELETED, 1);
        require(resolver.update(sync, changed, Events._ID + "=?", new String[]{Long.toString(event)}) == 1,
                "Could not seed managed Android tombstone");
        expectPendingCalendarChange(context, rejected);
        requirePendingProviderEvent(resolver, sync, event, 1);
        expectSingleEventInCalendar(resolver, sync, id);
        verifyLocalFixture(resolver, local, "after pending managed changes");
    }

    private static void expectPendingCalendarChange(Context context, List<AndroidManagedCalendarRows.Event> page)
            throws Exception {
        try {
            AndroidManagedCalendar.sync(context, page);
            throw new AssertionError("Export accepted a provider-side calendar change");
        } catch (AndroidManagedCalendar.PendingDeviceChanges expected) {
            // Expected: the entire page remains untouched.
        }
    }

    private static void requirePendingProviderEvent(ContentResolver resolver, Uri uri, long id, int deleted) {
        try (Cursor rows = resolver.query(uri, new String[]{Events.TITLE, Events.DIRTY, Events.DELETED},
                Events._ID + "=?", new String[]{Long.toString(id)}, null)) {
            require(rows != null && rows.moveToFirst() && "Android local edit".equals(rows.getString(0))
                    && rows.getInt(1) == 1 && rows.getInt(2) == deleted && !rows.moveToNext(),
                    "Export overwrote or resurrected a provider-side event");
        }
    }

    private static void expectSingleEventInCalendar(ContentResolver resolver, Uri uri, long id) {
        try (Cursor rows = resolver.query(uri, new String[]{Events._ID},
                Events.CALENDAR_ID + "=?", new String[]{Long.toString(id)}, null)) {
            require(rows != null && rows.getCount() == 1, "A rejected export partially inserted its page");
        }
    }

    private static void checkCalendarLabel(ContentResolver resolver, long id, String expected) {
        try (Cursor row = resolver.query(ContentUris.withAppendedId(Calendars.CONTENT_URI, id),
                new String[]{Calendars.CALENDAR_DISPLAY_NAME}, null, null, null)) {
            require(row != null && row.moveToFirst() && expected.equals(row.getString(0))
                    && !row.moveToNext(), "Android provider label did not match the preview source");
        }
    }

    private static void verifyBirthdaySourceIdentity(Context context, ContentResolver resolver,
            Account account, LocalFixture local) throws Exception {
        String calendar = "provider-test-birthday-identity";
        String start = "2028-04-14T00:00:00Z";
        String end = "2028-04-15T00:00:00Z";
        String title = "Birthday: Same Display Name";
        JSONObject first = row("birthday-source-first", calendar, title, start, end)
                .put("all_day", true).put("calendar_timezone", "UTC").put("rrule", "FREQ=YEARLY");
        JSONObject second = row("birthday-source-second", calendar, title, start, end)
                .put("all_day", true).put("calendar_timezone", "UTC").put("rrule", "FREQ=YEARLY");
        require(AndroidManagedCalendar.sync(context, AndroidManagedCalendarRows.prepare(
                List.of(new JSONArray().put(first).put(second))).get(0)) == 2,
                "Distinct birthday sources were not exported");
        long id = calendarId(resolver, account, calendar);
        List<Occurrence> before = instances(resolver, id, "2028-04-01T00:00:00Z", "2028-05-01T00:00:00Z");
        checkStarts(before, start, start);
        long firstId = birthdayEventId(resolver, account, id, calendar, "birthday-source-first");
        long secondId = birthdayEventId(resolver, account, id, calendar, "birthday-source-second");
        require(firstId != secondId
                        && before.stream().anyMatch(row -> row.eventId() == firstId)
                        && before.stream().anyMatch(row -> row.eventId() == secondId),
                "Matching names and dates collapsed distinct birthday sources");
        first.put("start_ms", ms("2028-04-15T00:00:00Z")).put("end_ms", ms("2028-04-16T00:00:00Z"));
        require(AndroidManagedCalendar.sync(context, AndroidManagedCalendarRows.prepare(
                List.of(new JSONArray().put(first))).get(0)) == 1, "Birthday correction failed");
        List<Occurrence> after = instances(resolver, id, "2028-04-01T00:00:00Z", "2028-05-01T00:00:00Z");
        checkStarts(after, start, "2028-04-15T00:00:00Z");
        require(after.get(0).eventId() == secondId && after.get(1).eventId() == firstId,
                "Date correction changed the wrong source or replaced an existing event ID");
        verifyLocalFixture(resolver, local, "after birthday correction");
    }

    private static long birthdayEventId(ContentResolver resolver, Account account, long calendarId,
            String calendar, String source) {
        String key = AndroidManagedCalendarRows.providerEventId(account.name, calendar, source);
        try (Cursor rows = resolver.query(Events.CONTENT_URI, new String[]{Events._ID},
                Events.CALENDAR_ID + "=? AND " + Events._SYNC_ID + "=? AND " + Events.DELETED + "=0",
                new String[]{Long.toString(calendarId), key}, null)) {
            require(rows != null && rows.moveToFirst(), "Birthday source is missing from Android");
            long id = rows.getLong(0);
            require(!rows.moveToNext(), "Birthday source is duplicated in Android");
            return id;
        }
    }

    private static JSONObject row(String id, String calendar, String title, String start, String end)
            throws Exception {
        return new JSONObject().put("id", id).put("calendar_id", calendar).put("calendar_name", calendar)
                .put("calendar_timezone", ZONE).put("timezone", ZONE).put("title", title)
                .put("start_ms", ms(start)).put("end_ms", ms(end));
    }

    private static long calendarId(ContentResolver resolver, Account account, String source) {
        String selector = Calendars.ACCOUNT_NAME + "=? AND " + Calendars.ACCOUNT_TYPE + "=? AND " + Calendars._SYNC_ID + "=?";
        try (Cursor row = resolver.query(Calendars.CONTENT_URI, new String[]{Calendars._ID, Calendars.VISIBLE},
                selector, new String[]{account.name, account.type, source}, null)) {
            require(row != null && row.moveToFirst(), "Managed calendar did not appear");
            long id = row.getLong(0);
            require(row.getInt(1) == 1 && !row.moveToNext(), "Managed calendar is hidden or duplicated");
            return id;
        }
    }

    private static List<Occurrence> instances(ContentResolver resolver, long calendar, String start, String end) {
        Uri.Builder range = Instances.CONTENT_URI.buildUpon();
        ContentUris.appendId(range, ms(start));
        ContentUris.appendId(range, ms(end));
        ArrayList<Occurrence> results = new ArrayList<>();
        try (Cursor rows = resolver.query(range.build(), new String[]{Instances.BEGIN, Instances.EVENT_ID, Events.TITLE},
                Events.CALENDAR_ID + "=?", new String[]{Long.toString(calendar)}, Instances.BEGIN + " ASC")) {
            require(rows != null, "Could not query expanded Android calendar instances");
            while (rows.moveToNext()) results.add(new Occurrence(rows.getLong(0), rows.getLong(1), rows.getString(2)));
        }
        return results;
    }

    private static void checkStarts(List<Occurrence> actual, String... expected) {
        require(actual.size() == expected.length, "Wrong visible occurrence count: " + actual.size());
        for (int index = 0; index < expected.length; index++) {
            require(actual.get(index).begin() == ms(expected[index]), "Wrong visible start at occurrence " + index);
        }
    }

    private static List<Occurrence> localOccurrences(ContentResolver resolver, LocalFixture fixture) {
        return instances(resolver, fixture.calendarId(), "2027-03-21T00:00:00Z", "2027-03-22T00:00:00Z");
    }

    private static boolean localCalendarVisible(ContentResolver resolver, long calendarId, String phase) {
        String selector = Calendars._ID + "=? AND " + Calendars.ACCOUNT_NAME + "=? AND "
                + Calendars.ACCOUNT_TYPE + "=?";
        try (Cursor calendar = resolver.query(Calendars.CONTENT_URI,
                new String[]{Calendars.ACCOUNT_NAME, Calendars.ACCOUNT_TYPE, Calendars.VISIBLE},
                selector, new String[]{Long.toString(calendarId), LOCAL_NAME,
                        CalendarContract.ACCOUNT_TYPE_LOCAL}, null)) {
            require(calendar != null, "Unrelated local calendar could not be queried " + phase);
            if (!calendar.moveToFirst()) return false;
            require(LOCAL_NAME.equals(calendar.getString(0))
                            && CalendarContract.ACCOUNT_TYPE_LOCAL.equals(calendar.getString(1)),
                    "Unrelated local calendar ownership changed " + phase);
            boolean visible = calendar.getInt(2) == 1;
            require(!calendar.moveToNext(), "Unrelated local calendar row was duplicated " + phase);
            return visible;
        }
    }

    private record LocalCalendarProbe(long id, boolean visible, boolean syncEnabled) {
        boolean usable() {
            return id > 0 && visible && syncEnabled;
        }

        String state() {
            // Fixed flags only; don't expose provider rows or identifiers.
            return "row-present=" + (id > 0) + ", visible=" + visible + ", sync-enabled=" + syncEnabled;
        }
    }

    private static LocalCalendarProbe readLocalCalendarFixture(ContentResolver resolver, String name) {
        try (Cursor rows = resolver.query(Calendars.CONTENT_URI,
                new String[]{Calendars._ID, Calendars.VISIBLE, Calendars.SYNC_EVENTS},
                Calendars.ACCOUNT_NAME + "=? AND " + Calendars.ACCOUNT_TYPE + "=? AND " + Calendars.NAME + "=?",
                new String[]{name, CalendarContract.ACCOUNT_TYPE_LOCAL, name}, null)) {
            require(rows != null, "Independent LOCAL fixture query failed");
            if (!rows.moveToFirst()) return new LocalCalendarProbe(0, false, false);
            LocalCalendarProbe probe = new LocalCalendarProbe(rows.getLong(0),
                    rows.getInt(1) == 1, rows.getInt(2) == 1);
            require(probe.id() > 0 && !rows.moveToNext(), "Invalid or duplicate independent LOCAL calendar");
            return probe;
        }
    }

    static long awaitLocalCalendarFixture(ContentResolver resolver, long returnedId, String name) {
        // The returned URI can report zero; use the actual unique provider row,
        // never a guessed ID, missing-row fallback, or a repeated insert.
        long deadline = SystemClock.elapsedRealtime() + FIXTURE_VISIBLE_TIMEOUT_MS;
        boolean everPresent = false;
        LocalCalendarProbe probe;
        do {
            probe = readLocalCalendarFixture(resolver, name);
            everPresent |= probe.id() > 0;
            if (probe.usable()) {
                require(returnedId == 0 || returnedId == probe.id(),
                        "LOCAL calendar insert did not match persisted identity");
                return probe.id();
            }
            SystemClock.sleep(200);
        } while (SystemClock.elapsedRealtime() < deadline);
        throw new AssertionError("Calendar: Independent LOCAL calendar was not persisted and visible before sync"
                + " | insert-returned-id=" + (returnedId > 0) + ", ever-present=" + everPresent + ", "
                + probe.state());
    }

    private static void verifyLocalFixture(ContentResolver resolver, LocalFixture fixture, String phase) {
        // Prove independently that the unrelated native rows exist and were not changed.
        // Waiting for the Instances view never substitutes for matching those rows.
        require(localCalendarVisible(resolver, fixture.calendarId(), phase),
                "Unrelated local calendar is missing or hidden " + phase);
        try (Cursor event = resolver.query(ContentUris.withAppendedId(Events.CONTENT_URI, fixture.eventId()),
                new String[]{Events.CALENDAR_ID, Events.TITLE, Events.DTSTART, Events.DTEND, Events.DELETED},
                null, null, null)) {
            require(event != null && event.moveToFirst() && event.getLong(0) == fixture.calendarId()
                            && LOCAL_TITLE.equals(event.getString(1)) && event.getLong(2) == ms(LOCAL_START)
                            && event.getLong(3) == ms(LOCAL_END) && event.getInt(4) == 0 && !event.moveToNext(),
                    "Unrelated local event row changed or is missing " + phase);
        }
        List<Occurrence> observed = localOccurrences(resolver, fixture);
        long deadline = SystemClock.elapsedRealtime() + FIXTURE_VISIBLE_TIMEOUT_MS;
        while (observed.isEmpty() && SystemClock.elapsedRealtime() < deadline) {
            SystemClock.sleep(200);
            observed = localOccurrences(resolver, fixture);
        }
        require(!observed.isEmpty(), "Unrelated local row exists but its instance is still not visible " + phase);
        require(observed.equals(List.of(new Occurrence(ms(LOCAL_START), fixture.eventId(), LOCAL_TITLE))),
                "Unrelated local calendar occurrence changed " + phase + " (rows=" + observed.size() + ")");
    }

    private static Uri localFixtureScope(Uri endpoint) {
        return endpoint.buildUpon()
                .appendQueryParameter(CalendarContract.CALLER_IS_SYNCADAPTER, "true")
                .appendQueryParameter(Calendars.ACCOUNT_NAME, LOCAL_NAME)
                .appendQueryParameter(Calendars.ACCOUNT_TYPE, CalendarContract.ACCOUNT_TYPE_LOCAL).build();
    }

    private static LocalFixture createUnrelatedEvent(ContentResolver resolver) {
        ContentValues calendar = new ContentValues();
        calendar.put(Calendars.ACCOUNT_NAME, LOCAL_NAME);
        calendar.put(Calendars.ACCOUNT_TYPE, CalendarContract.ACCOUNT_TYPE_LOCAL);
        calendar.put(Calendars.NAME, LOCAL_NAME);
        calendar.put(Calendars.CALENDAR_DISPLAY_NAME, LOCAL_NAME);
        // CalendarContract requires an explicit color for calendar inserts.
        calendar.put(Calendars.CALENDAR_COLOR, 0xff475569);
        calendar.put(Calendars.CALENDAR_TIME_ZONE, "UTC");
        calendar.put(Calendars.OWNER_ACCOUNT, LOCAL_NAME);
        calendar.put(Calendars.CALENDAR_ACCESS_LEVEL, Calendars.CAL_ACCESS_OWNER);
        calendar.put(Calendars.VISIBLE, 1);
        // The CalendarProvider expands only calendars with SYNC_EVENTS enabled.
        // Set this at creation: no follow-up calendar UPDATE or remote account is needed.
        calendar.put(Calendars.SYNC_EVENTS, 1);
        Uri calendarUri = resolver.insert(localFixtureScope(Calendars.CONTENT_URI), calendar);
        require(calendarUri != null, "Android refused to insert the independent LOCAL test calendar");
        long returnedId = ContentUris.parseId(calendarUri);
        require(returnedId >= 0, "Android returned an invalid LOCAL calendar URI");
        long calendarId = awaitLocalCalendarFixture(resolver, returnedId, LOCAL_NAME);

        ContentValues event = new ContentValues();
        event.put(Events.CALENDAR_ID, calendarId);
        event.put(Events.TITLE, LOCAL_TITLE);
        event.put(Events.DTSTART, ms(LOCAL_START));
        event.put(Events.DTEND, ms(LOCAL_END));
        event.put(Events.EVENT_TIMEZONE, "UTC");
        event.put(Events.ALL_DAY, 0);
        event.put(Events.STATUS, Events.STATUS_CONFIRMED);
        Uri eventUri = resolver.insert(Events.CONTENT_URI, event);
        require(eventUri != null, "Android refused the independent LOCAL test event");
        long eventId = ContentUris.parseId(eventUri);
        require(eventId > 0, "Android returned an invalid LOCAL test event ID: " + eventId);
        return new LocalFixture(calendarId, eventId);
    }

    private static long ms(String timestamp) { return Instant.parse(timestamp).toEpochMilli(); }

    private static void require(boolean condition, String failure) {
        if (!condition) throw new AssertionError("Calendar: " + failure);
    }
}
