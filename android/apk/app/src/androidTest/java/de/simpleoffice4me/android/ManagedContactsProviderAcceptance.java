package de.simpleoffice4me.android;

import android.accounts.Account;
import android.accounts.AccountManager;
import android.app.Activity;
import android.app.Instrumentation;
import android.content.ContentResolver;
import android.content.ContentUris;
import android.content.ContentValues;
import android.content.Context;
import android.content.OperationApplicationException;
import android.database.Cursor;
import android.net.Uri;
import android.os.Build;
import android.os.CancellationSignal;
import android.os.OperationCanceledException;
import android.os.Bundle;
import android.provider.ContactsContract;
import android.provider.ContactsContract.Contacts;
import android.provider.ContactsContract.RawContacts;
import android.provider.ContactsContract.Settings;
import android.provider.ContactsContract.Data;
import android.provider.ContactsContract.CommonDataKinds.StructuredName;
import android.provider.ContactsContract.CommonDataKinds.Email;
import android.provider.ContactsContract.CommonDataKinds.Event;
import android.provider.ContactsContract.CommonDataKinds.Phone;

import java.io.IOException;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.atomic.AtomicInteger;

import org.json.JSONArray;
import org.json.JSONObject;

/** Runs only in a disposable Android emulator, against its real ContactsProvider. */
public final class ManagedContactsProviderAcceptance extends Instrumentation {
    private static final String PRINCIPAL =
            "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
    private static final String SOURCE = "so4me-provider-acceptance";
    private static final String LOCAL_NAME = "Local Fixture Outside SimpleOffice";

    private static final String ROUNDTRIP_CONTACT = "SimpleOffice Acceptance Contact 721";
    private static final String ROUNDTRIP_INITIAL_BIRTHDAY = "--02-29";
    private static final String ROUNDTRIP_EXPORTED_BIRTHDAY = "--08-09";

    private String contactRoundtripStage;
    private String calendarRoundtripStage;
    private String calendarRoundtripDate;
    private boolean sftpAcceptance;
    private boolean peerClockAcceptance;
    private boolean verifyAudio;
    private boolean verifyProtectedAudio;
    private boolean verifySaf;
    private boolean ffmpegAcceptance;
    private boolean bootstrapInsetsAcceptance;

    @Override public void onCreate(Bundle arguments) {
        super.onCreate(arguments);
        if (arguments == null || !"yes".equals(arguments.getString("disposable"))
                || !("ranchu".equals(Build.HARDWARE) || "goldfish".equals(Build.HARDWARE))) {
            finish(Activity.RESULT_CANCELED, report("Refused: fresh disposable Android emulator required"));
            return;
        }
        contactRoundtripStage = arguments.getString("contact_roundtrip_stage");
        calendarRoundtripStage = arguments.getString("calendar_roundtrip_stage");
        calendarRoundtripDate = arguments.getString("calendar_roundtrip_date");
        sftpAcceptance = "yes".equals(arguments.getString("sftp"));
        peerClockAcceptance = "yes".equals(arguments.getString("peer_clock"));
        verifyAudio = "yes".equals(arguments.getString("audio_rtp"));
        verifyProtectedAudio = "yes".equals(arguments.getString("audio_protected"));
        verifySaf = "yes".equals(arguments.getString("saf"));
        ffmpegAcceptance = "yes".equals(arguments.getString("ffmpeg"));
        bootstrapInsetsAcceptance = "yes".equals(arguments.getString("bootstrap_insets"));
        start();
    }

    @Override public void onStart() {
        Bundle result = new Bundle();
        try {
            if (bootstrapInsetsAcceptance) {
                AndroidBootstrapInsetsAcceptance.verify(this, result);
                result.putString("simpleoffice_android_bootstrap_insets", "pass");
                finish(Activity.RESULT_OK, result);
                return;
            }
            if (ffmpegAcceptance) {
                AndroidFfmpegAcceptance.verify(getTargetContext(), result);
                result.putString("simpleoffice_ffmpeg_apk", "pass");
                finish(Activity.RESULT_OK, result);
                return;
            }
            if (calendarRoundtripStage != null) {
                AndroidCalendarRoundtripFixture.run(getTargetContext(), getUiAutomation(),
                        calendarRoundtripStage, calendarRoundtripDate);
                result.putString("simpleoffice_calendar_roundtrip_fixture", "pass");
                finish(Activity.RESULT_OK, result);
                return;
            }
            if (contactRoundtripStage != null) {
                verifyContactRoundtripFixture(getTargetContext(), contactRoundtripStage);
                result.putString("simpleoffice_contacts_roundtrip_fixture", "pass");
                finish(Activity.RESULT_OK, result);
                return;
            }
            if (peerClockAcceptance) {
                AndroidPeerClockAcceptance.verify(this, result);
                result.putString("simpleoffice_peer_clock_apk", "pass");
                finish(Activity.RESULT_OK, result);
                return;
            }
            if (sftpAcceptance) {
                AndroidSftpAcceptance.verify(this);
                result.putString("simpleoffice_sftp_apk", "pass");
                finish(Activity.RESULT_OK, result);
                return;
            }
            long unrelatedId = verify(getTargetContext());
            result.putString("simpleoffice_contacts_provider", "pass");
            result.putString("simpleoffice_contacts_bulk_resume", "pass");
            result.putString("simpleoffice_contacts_birthday_clear", "pass");
            verifyContactImport(getTargetContext().getContentResolver(), unrelatedId);
            verifyLocalBirthdayWrite(getTargetContext().getContentResolver(), unrelatedId);
            verifyReadOnlyBirthday(getTargetContext().getContentResolver());
            verifyLocalContactAdditions(getTargetContext().getContentResolver(), unrelatedId);
            result.putString("simpleoffice_contacts_local_additions", "pass");
            result.putString("simpleoffice_contacts_import_provider", "pass");
            AndroidPhotoCaptureAcceptance.verify(getTargetContext());
            result.putString("simpleoffice_photo_provider", "pass");
            ManagedCalendarProviderAcceptance.verify(getTargetContext(), getUiAutomation());
            result.putString("simpleoffice_calendar_provider", "pass");
            result.putString("simpleoffice_calendar_import_provider", "pass");
            AndroidCalendarImportClientAcceptance.verify();
            result.putString("simpleoffice_calendar_import_protocol", "pass");
            if (verifySaf) {
                FolderImportSafAcceptance.verify(getTargetContext());
                result.putString("simpleoffice_folder_saf_timestamps", "pass");
                FolderStagedSafContractAcceptance.verify();
                result.putString("simpleoffice_android_staged_folder_contract", "pass");
            }
            if (verifyAudio) {
                AndroidAudioRtpAcceptance.verify(getTargetContext());
                result.putString("simpleoffice_audio_rtp_restart", "pass");
            }
            if (verifyProtectedAudio) {
                AndroidProtectedAudioAcceptance.verify(getTargetContext(), getContext());
                result.putString("simpleoffice_audio_protected_policy_pcm", "pass");
            }
            finish(Activity.RESULT_OK, result);
        } catch (Exception | AssertionError failure) {
            if (bootstrapInsetsAcceptance) {
                result.putString("simpleoffice_android_bootstrap_insets", "failed");
                result.putString("failure_type", failure.getClass().getSimpleName());
                if (failure instanceof AssertionError) {
                    result.putString("bootstrap_diagnostic", failure.getMessage());
                }
                finish(Activity.RESULT_CANCELED, result);
                return;
            }
            if (ffmpegAcceptance) {
                result.putString("simpleoffice_ffmpeg_apk", "failed");
                result.putString("failure_type", failure.getClass().getSimpleName());
                finish(Activity.RESULT_CANCELED, result);
                return;
            }
            if (peerClockAcceptance) {
                result.putString("simpleoffice_peer_clock_apk", "failed");
                result.putString("failure_type", failure.getClass().getSimpleName());
                finish(Activity.RESULT_CANCELED, result);
                return;
            }
            if (calendarRoundtripStage != null) {
                result.putString("simpleoffice_calendar_roundtrip_diagnostic", calendarFixtureDiagnostic(failure));
                finish(Activity.RESULT_CANCELED, result);
                return;
            }
            String stage = sftpAcceptance ? "SFTP" : result.containsKey("simpleoffice_photo_provider") ? "calendar"
                    : result.containsKey("simpleoffice_contacts_import_provider") ? "photo" : "contacts";
            if ((verifyAudio || verifyProtectedAudio) && result.containsKey("simpleoffice_calendar_import_protocol")) {
                result.putAll(report("Android audio acceptance failed: " + describe(failure)));
            } else {
                result.putAll(report("Android " + stage + " provider acceptance failed: " + describe(failure)));
            }
            finish(Activity.RESULT_CANCELED, result);
        } finally {
            AndroidManagedSyncAccount.clear();
        }
    }

    private static String calendarFixtureDiagnostic(Throwable failure) {
        // Only code locations are exposed. A platform exception can contain calendar data.
        for (StackTraceElement frame : failure.getStackTrace()) {
            if (!frame.getClassName().equals(AndroidCalendarRoundtripFixture.class.getName())
                    || "require".equals(frame.getMethodName())) continue;
            if (frame.getMethodName().matches("[A-Za-z0-9_]+") && frame.getLineNumber() > 0) {
                return failure.getClass().getSimpleName() + ":" + frame.getMethodName() + ":" + frame.getLineNumber();
            }
        }
        return "CalendarFixtureFailure";
    }

    private static String describe(Throwable failure) {
        // Never dump provider arguments, account identifiers, or arbitrary exception text.
        if (failure instanceof AssertionError) return failure.getMessage();
        StringBuilder reason = new StringBuilder(failure.getClass().getSimpleName());
        if (failure.getMessage() != null) {
            java.util.regex.Matcher count = java.util.regex.Pattern
                    .compile("Expected [0-9]+ rows but actual [0-9]+")
                    .matcher(failure.getMessage());
            if (count.find()) reason.append(": ").append(count.group());
        }
        int frames = 0;
        for (StackTraceElement frame : failure.getStackTrace()) {
            if (!frame.getClassName().startsWith("de.simpleoffice4me.android.")) continue;
            reason.append(" | ").append(frame.getFileName()).append(':').append(frame.getLineNumber())
                    .append(' ').append(frame.getMethodName());
            if (++frames == 4) break;
        }
        return reason.toString();
    }

    private long verify(Context context) throws Exception {
        AndroidManagedSyncAccount.bind(PRINCIPAL);
        require(sync(context, "Office Fixture Before", false) == 0,
                "Expected contacts permission to be denied before grant");
        require(AccountManager.get(context).getAccountsByType(AndroidManagedSyncAccount.TYPE).length == 0,
                "Test requires an unused SimpleOffice account");
        grantContacts(context);
        ContentResolver resolver = context.getContentResolver();
        try (Cursor rows = resolver.query(RawContacts.CONTENT_URI, new String[]{RawContacts._ID},
                RawContacts.DELETED + "=0", null, null)) {
            require(rows != null && !rows.moveToFirst(), "The Android contact store is not empty");
        }
        long localId = localContact(resolver);
        try {
            require(sync(context, "Office Fixture Before", true) == 1, "First sync did not export one contact");
        } catch (OperationApplicationException failure) {
            throw new AssertionError("First contact export failed: " + failure.getClass().getSimpleName()
                    + " | visibility fixture: " + visibilityState(context));
        }
        Account account = AndroidManagedSyncAccount.require(context);
        long rawId = managedContact(resolver, account, "Office Fixture Before");
        require(localId != rawId, "Unrelated local contact was adopted");
        for (int repeat = 0; repeat < 2; repeat++) {
            require(sync(context, "Office Fixture After", true) == 1, "Resync did not report one contact");
            require(rawId == managedContact(resolver, account, "Office Fixture After"),
                    "Resync did not preserve the existing raw contact");
            require(LOCAL_NAME.equals(displayName(resolver, localId)), "Unrelated local contact changed");
        }
        verifyBulkResume(context, resolver, account, localId);
        verifyBirthdayClear(context, resolver, account, rawId, localId);
        verifyPendingContact(context, resolver, account, localId);
        return localId;
    }

    private static void verifyContactImport(ContentResolver resolver, long unrelatedId) {
        long importId = localContact(resolver);
        long conflict = localContact(resolver);
        contactDetail(resolver, importId, Phone.CONTENT_ITEM_TYPE, "5551234", Phone.TYPE_HOME);
        contactDetail(resolver, importId, Phone.CONTENT_ITEM_TYPE, "5551235", Phone.TYPE_WORK);
        contactDetail(resolver, importId, Email.CONTENT_ITEM_TYPE, "one@example.test", Email.TYPE_HOME);
        contactDetail(resolver, importId, Email.CONTENT_ITEM_TYPE, "two@example.test", Email.TYPE_WORK);
        contactDetail(resolver, importId, Event.CONTENT_ITEM_TYPE, "--02-29", Event.TYPE_BIRTHDAY);
        contactDetail(resolver, conflict, Event.CONTENT_ITEM_TYPE, "1980-03-16", Event.TYPE_BIRTHDAY);
        contactDetail(resolver, conflict, Event.CONTENT_ITEM_TYPE, "1981-03-16", Event.TYPE_BIRTHDAY);

        var provider = new AndroidContactImportProvider(resolver);
        var signal = new CancellationSignal();
        var sources = provider.sources(signal);
        require(sources.size() == 1, "Import exposed a managed contacts account or missed the local source");
        var source = sources.get(0);
        var page = provider.read(source, 0, signal);
        require(page.rows().size() == 2 && page.skipped() == 1 && page.birthdayConflicts() == 1 && !page.more(),
                "Import did not retain two valid records and skip the birthday conflict");
        var unrelated = page.rows().get(0);
        var imported = page.rows().get(1);
        require(unrelated.id().equals(Long.toString(unrelatedId)) && imported.id().equals(Long.toString(importId))
                        && unrelated.name().equals(imported.name()),
                "Equal display names were collapsed or the wrong Android contact was read");
        require(List.of("5551234", "5551235").equals(imported.phones())
                        && List.of("one@example.test", "two@example.test").equals(imported.emails())
                        && "--02-29".equals(imported.birthday()),
                "Contact import lost provider fields or assigned a year to a yearless birthday");
        require(page.equals(provider.read(source, 0, signal))
                        && "1980-03-16".equals(providerBirthday(resolver, unrelatedId)),
                "Repeated import preview edited the Android source");
        signal.cancel();
        try {
            provider.read(source, 0, signal);
            throw new AssertionError("Cancelled contacts import read continued");
        } catch (OperationCanceledException ignored) {
            // Expected: nothing is returned from the canceled provider read.
        }
    }

    private static void contactDetail(ContentResolver resolver, long id, String mime, String value, int type) {
        ContentValues detail = new ContentValues();
        detail.put(Data.RAW_CONTACT_ID, id);
        detail.put(Data.MIMETYPE, mime);
        detail.put(Data.DATA1, value);
        detail.put(Data.DATA2, type);
        require(resolver.insert(Data.CONTENT_URI, detail) != null, "Could not seed a synthetic contact import field");
    }

    private static void verifyBirthdayClear(Context context, ContentResolver resolver, Account account,
            long managedId, long localId) throws Exception {
        ContentValues unrelated = new ContentValues();
        unrelated.put(Data.RAW_CONTACT_ID, localId);
        unrelated.put(Data.MIMETYPE, Event.CONTENT_ITEM_TYPE);
        unrelated.put(Event.TYPE, Event.TYPE_BIRTHDAY);
        unrelated.put(Event.START_DATE, "1980-03-16");
        require(resolver.insert(Data.CONTENT_URI, unrelated) != null, "Could not seed the unrelated birthday");

        for (String birthday : new String[]{"--02-29", "2000-02-29", "", ""}) {
            JSONArray snapshot = new JSONArray().put(new JSONObject().put("id", SOURCE)
                    .put("name", "Office Fixture After").put("birthday", birthday));
            require(AndroidManagedContacts.sync(context, AndroidManagedContacts.prepare(snapshot), () -> true) == 1,
                    "Birthday export did not report its contact");
            require(managedContact(resolver, account, "Office Fixture After") == managedId,
                    "Birthday export changed the managed raw ID");
            require(java.util.Objects.equals(birthday.isEmpty() ? null : birthday,
                            providerBirthday(resolver, managedId)),
                    "Android birthday was not preserved or explicitly cleared");
            require("1980-03-16".equals(providerBirthday(resolver, localId)),
                    "Managed export changed the unrelated birthday");
        }
    }

    private static void verifyPendingContact(Context context, ContentResolver resolver, Account account, long localId)
            throws Exception {
        String source = "provider-test-pending-contact";
        JSONArray original = new JSONArray().put(new JSONObject().put("id", source)
                .put("name", "Pending Fixture").put("birthday", "--04-15"));
        require(AndroidManagedContacts.sync(context, AndroidManagedContacts.prepare(original), () -> true) == 1,
                "Could not seed managed contact for pending change");
        Uri sync = RawContacts.CONTENT_URI.buildUpon()
                .appendQueryParameter(ContactsContract.CALLER_IS_SYNCADAPTER, "true")
                .appendQueryParameter(RawContacts.ACCOUNT_NAME, account.name)
                .appendQueryParameter(RawContacts.ACCOUNT_TYPE, account.type).build();
        String selection = RawContacts.SOURCE_ID + "=? AND " + RawContacts.ACCOUNT_NAME + "=? AND "
                + RawContacts.ACCOUNT_TYPE + "=?";
        String[] scope = {source, account.name, account.type};
        long rawId;
        try (Cursor rows = resolver.query(sync, new String[]{RawContacts._ID}, selection, scope, null)) {
            require(rows != null && rows.moveToFirst(), "Managed pending fixture is missing");
            rawId = rows.getLong(0);
            require(!rows.moveToNext(), "Managed pending fixture is duplicated");
        }
        ContentValues update = new ContentValues();
        update.put(RawContacts.DIRTY, 1);
        require(resolver.update(sync, update, selection, scope) == 1, "Could not mark managed contact dirty");
        var replacement = AndroidManagedContacts.prepare(new JSONArray().put(new JSONObject().put("id", source)
                .put("name", "Office would overwrite").put("birthday", "")));
        try {
            AndroidManagedContacts.sync(context, replacement, () -> true);
            throw new AssertionError("Export accepted dirty contact");
        } catch (AndroidManagedContacts.PendingDeviceChanges expected) {
            require("Pending Fixture".equals(displayName(resolver, rawId)), "Export overwrote dirty contact name");
            require("--04-15".equals(providerBirthday(resolver, rawId)), "Export cleared dirty contact birthday");
        }
        try (Cursor rows = resolver.query(sync, new String[]{RawContacts.DIRTY}, selection, scope, null)) {
            require(rows != null && rows.moveToFirst() && rows.getInt(0) == 1 && !rows.moveToNext(),
                    "Export reset pending contact change");
        }
        require(LOCAL_NAME.equals(displayName(resolver, localId)), "Pending contact check modified unrelated account");
    }

    private static void verifyLocalBirthdayWrite(ContentResolver resolver, long localId) throws Exception {
        String scope = AndroidLocalBirthdayWriter.LOCAL_SCOPE;
        String rawId = Long.toString(localId);
        String oldDate = "1980-03-16";
        String newDate = "--08-09";
        try {
            AndroidLocalBirthdayWriter.replace(resolver, AndroidContactImportProvider.scope("fixture", "foreign", null),
                    rawId, oldDate, newDate, new CancellationSignal(), () -> true);
            throw new AssertionError("Android accepted a foreign contact scope");
        } catch (IllegalArgumentException expected) {
            require(oldDate.equals(providerBirthday(resolver, localId)), "Foreign proposal mutated local data");
        }
        try {
            AndroidLocalBirthdayWriter.replace(resolver, scope, rawId, oldDate, newDate,
                    new CancellationSignal(), () -> false);
            throw new AssertionError("Android accepted a revoked approval");
        } catch (SecurityException expected) {
            require(oldDate.equals(providerBirthday(resolver, localId)), "Revoked approval mutated local data");
        }
        AndroidLocalBirthdayWriter.replace(resolver, scope, rawId, oldDate, newDate, new CancellationSignal(), () -> true);
        require(newDate.equals(providerBirthday(resolver, localId)), "Android provider did not retain a yearless birthday");
        try {
            AndroidLocalBirthdayWriter.replace(resolver, scope, rawId, oldDate, "--03-10",
                    new CancellationSignal(), () -> true);
            throw new AssertionError("Android accepted a stale birthday approval");
        } catch (IllegalStateException expected) {
            require(newDate.equals(providerBirthday(resolver, localId)), "Stale approval overwrote the new birthday");
        }
        require(LOCAL_NAME.equals(displayName(resolver, localId)), "Birthday update changed the contact name");
    }

    private static void verifyReadOnlyBirthday(ContentResolver resolver) throws Exception {
        long rawId = localContact(resolver);
        ContentValues birth = new ContentValues();
        birth.put(Data.RAW_CONTACT_ID, rawId);
        birth.put(Data.MIMETYPE, Event.CONTENT_ITEM_TYPE);
        birth.put(Event.TYPE, Event.TYPE_BIRTHDAY);
        birth.put(Event.START_DATE, "--03-10");
        birth.put(Data.IS_READ_ONLY, 1);
        require(resolver.insert(Data.CONTENT_URI, birth) != null, "Could not create read-only birthday");
        try {
            AndroidLocalBirthdayWriter.replace(resolver, AndroidLocalBirthdayWriter.LOCAL_SCOPE,
                    Long.toString(rawId), "--03-10", "--04-15", new CancellationSignal(), () -> true);
            throw new AssertionError("Android accepted a read-only birthday update");
        } catch (OperationApplicationException expected) {
            require("--03-10".equals(providerBirthday(resolver, rawId)), "Read-only birthday was modified");
        }
    }

    private static void verifyLocalContactAdditions(ContentResolver resolver, long otherId) throws Exception {
        long id = localContact(resolver);
        contactDetail(resolver, id, Phone.CONTENT_ITEM_TYPE, "5551234", Phone.TYPE_HOME);
        String scope = AndroidLocalBirthdayWriter.LOCAL_SCOPE;
        var provider = new AndroidContactImportProvider(resolver);
        var original = provider.readForAddition(id, 2, new CancellationSignal());
        var neighbor = provider.readForAddition(otherId, 1, new CancellationSignal());
        var intended = AndroidLocalContactAdditions.after(original, "5551235", "new@example.test");
        try {
            AndroidLocalContactAdditions.write(resolver, scope, original, "5551235", "new@example.test",
                    new CancellationSignal(), () -> false);
            throw new AssertionError("Android accepted revoked approval for a contact addition");
        } catch (SecurityException expected) {
            require(original.equals(provider.readForAddition(id, 2, new CancellationSignal())), "Revoked request wrote data");
        }
        try {
            AndroidLocalContactAdditions.write(resolver, AndroidContactImportProvider.scope("fixture", "foreign", null),
                    original, "5551235", "new@example.test", new CancellationSignal(), () -> true);
            throw new AssertionError("Android accepted a foreign account scope");
        } catch (IllegalArgumentException expected) {
            require(original.equals(provider.readForAddition(id, 2, new CancellationSignal())), "Foreign scope wrote data");
        }
        AndroidLocalContactAdditions.write(resolver, scope, original, "5551235", "new@example.test",
                new CancellationSignal(), () -> true);
        require(intended.equals(provider.readForAddition(id, 1, new CancellationSignal())), "Provider did not preserve the exact contact");
        try {
            AndroidLocalContactAdditions.write(resolver, scope, original, "5551235", "new@example.test",
                    new CancellationSignal(), () -> true);
            throw new AssertionError("Android accepted a repeated or stale contact addition");
        } catch (IllegalStateException expected) {
            require(intended.equals(provider.readForAddition(id, 1, new CancellationSignal())), "Stale request modified the contact");
        }
        require(neighbor.equals(provider.readForAddition(otherId, 1, new CancellationSignal())), "Addition modified a separate same-name contact");
        try (Cursor rows = resolver.query(Data.CONTENT_URI, new String[]{Phone.TYPE},
                Data.RAW_CONTACT_ID + "=? AND " + Data.MIMETYPE + "=? AND " + Phone.NUMBER + "=?",
                new String[]{Long.toString(id), Phone.CONTENT_ITEM_TYPE, "5551234"}, null)) {
            require(rows != null && rows.moveToFirst() && rows.getInt(0) == Phone.TYPE_HOME && !rows.moveToNext(),
                    "Addition changed the label of an existing phone number");
        }
    }

    private static String providerBirthday(ContentResolver resolver, long rawId) {
        try (Cursor rows = resolver.query(Data.CONTENT_URI, new String[]{Event.START_DATE},
                Data.RAW_CONTACT_ID + "=? AND " + Data.MIMETYPE + "=? AND " + Event.TYPE + "=?",
                new String[]{Long.toString(rawId), Event.CONTENT_ITEM_TYPE, Integer.toString(Event.TYPE_BIRTHDAY)},
                null)) {
            require(rows != null, "Could not read test birthday from Android");
            if (!rows.moveToFirst()) return null;
            String birthday = rows.getString(0);
            require(birthday != null && !birthday.isEmpty(), "Android retained an empty birthday row");
            require(!rows.moveToNext(), "The test contact has duplicate birthdays");
            return birthday;
        }
    }

    private static void verifyBulkResume(Context context, ContentResolver resolver, Account account, long localId)
            throws Exception {
        final int total = 131;
        JSONArray input = new JSONArray();
        for (int i = 0; i < total; i++) {
            input.put(new JSONObject().put("id", "bulk-" + i).put("name", "Synthetic Bulk Contact " + i));
        }
        var snapshot = AndroidManagedContacts.prepare(input);
        AtomicInteger authorizedChecks = new AtomicInteger();
        boolean interrupted = false;
        try {
            AndroidManagedContacts.sync(context, snapshot, () -> authorizedChecks.incrementAndGet() <= 34);
        } catch (IOException canceled) {
            interrupted = "Contact sync cancelled".equals(canceled.getMessage());
        }
        require(interrupted, "Expected an authorized bulk write to stop when its scope expired");
        Map<String, BulkRow> partial = bulkRows(resolver, account);
        require(!partial.isEmpty() && partial.size() < total, "Cancellation did not leave an incomplete safe prefix");
        require(!partial.containsKey("bulk-130"), "Canceled bulk job continued writing to the final record");
        require(LOCAL_NAME.equals(displayName(resolver, localId)), "Canceled bulk job changed the unrelated local contact");

        require(AndroidManagedContacts.sync(context, snapshot, () -> true) == total,
                "Bulk retry did not account for the complete snapshot");
        Map<String, BulkRow> complete = bulkRows(resolver, account);
        require(complete.size() == total, "Bulk retry missed or duplicated contacts");
        for (int i = 0; i < total; i++) {
            require(complete.containsKey("bulk-" + i), "Bulk retry missed a source identifier");
        }
        for (var entry : partial.entrySet()) {
            require(entry.getValue().equals(complete.get(entry.getKey())), "Retry changed an already correct contact");
        }
        require("Synthetic Bulk Contact 130".equals(displayName(resolver, complete.get("bulk-130").id())),
                "Final bulk contact is not published by Android");
        require(AndroidManagedContacts.sync(context, snapshot, () -> true) == total,
                "Repeated bulk sync did not account for all contacts");
        require(complete.equals(bulkRows(resolver, account)), "Repeated bulk sync changed Android rows or versions");
        require(LOCAL_NAME.equals(displayName(resolver, localId)), "Bulk sync changed the unrelated local contact");
    }

    private record BulkRow(long id, int version) {}

    private static Map<String, BulkRow> bulkRows(ContentResolver resolver, Account account) {
        Map<String, BulkRow> result = new HashMap<>();
        String scope = RawContacts.ACCOUNT_NAME + "=? AND " + RawContacts.ACCOUNT_TYPE + "=? AND "
                + RawContacts.SOURCE_ID + " LIKE ? AND " + RawContacts.DELETED + "=0";
        try (Cursor rows = resolver.query(RawContacts.CONTENT_URI,
                new String[]{RawContacts.SOURCE_ID, RawContacts._ID, RawContacts.VERSION},
                scope, new String[]{account.name, account.type, "bulk-%"}, null)) {
            require(rows != null, "Android bulk contact query did not return a cursor");
            while (rows.moveToNext()) {
                BulkRow prior = result.put(rows.getString(0), new BulkRow(rows.getLong(1), rows.getInt(2)));
                require(prior == null, "Multiple Android raw contacts share a bulk source ID");
            }
        }
        return result;
    }

    private static int sync(Context context, String name, boolean allowed) throws Exception {
        JSONArray input = new JSONArray().put(new JSONObject().put("id", SOURCE).put("name", name));
        try {
            return AndroidManagedContacts.sync(context, AndroidManagedContacts.prepare(input), () -> true);
        } catch (SecurityException denied) {
            if (allowed) throw denied;
            return 0;
        }
    }

    private static Bundle report(String message) {
        Bundle values = new Bundle();
        values.putString("stream", "\n" + message + "\n");
        return values;
    }

    private static void require(boolean condition, String message) {
        if (!condition) throw new AssertionError(message);
    }

    private void grantContacts(Context context) {
        // These permissions are granted only to the instrumented test app on the disposable emulator.
        getUiAutomation().grantRuntimePermission(context.getPackageName(), android.Manifest.permission.READ_CONTACTS);
        getUiAutomation().grantRuntimePermission(context.getPackageName(), android.Manifest.permission.WRITE_CONTACTS);
    }

    private void verifyContactRoundtripFixture(Context context, String stage) {
        require("seed".equals(stage) || "verify-exported".equals(stage)
                || "mutate-android".equals(stage) || "verify-android-edited".equals(stage),
                "Unknown disposable contact fixture stage");
        if ("seed".equals(stage)) grantContacts(context);
        else require(context.checkSelfPermission(android.Manifest.permission.READ_CONTACTS)
                == android.content.pm.PackageManager.PERMISSION_GRANTED,
                "The ordinary flow must already hold its approved Android read access");
        var resolver = context.getContentResolver();
        try (Cursor rows = resolver.query(RawContacts.CONTENT_URI, new String[]{RawContacts._ID},
                RawContacts.DELETED + "=0", null, null)) {
            require(rows != null && rows.getCount() == ("seed".equals(stage) ? 0 : 1),
                    "Disposable contact fixture saw an unexpected provider row count");
        }
        if ("seed".equals(stage)) {
            long id = localContact(resolver, ROUNDTRIP_CONTACT);
            contactDetail(resolver, id, Event.CONTENT_ITEM_TYPE, ROUNDTRIP_INITIAL_BIRTHDAY, Event.TYPE_BIRTHDAY);
        }
        var signal = new CancellationSignal();
        var provider = new AndroidContactImportProvider(resolver, context.getApplicationContext());
        var sources = provider.sources(signal);
        require(sources.size() == 1
                        && sources.get(0).kind() == AndroidContactImportProvider.SourceKind.DEVICE_ACCOUNT_FREE,
                "Disposable contact fixture is not the only account-free source");
        var page = provider.read(sources.get(0), 0, signal);
        require(page.rows().size() == 1 && page.skipped() == 0 && !page.more(),
                "Disposable contact fixture is not the only readable row");
        var row = page.rows().get(0);
        String expectedBirthday = switch (stage) {
            case "seed" -> ROUNDTRIP_INITIAL_BIRTHDAY;
            case "verify-android-edited" -> AndroidContactRoundtripEdit.DEVICE_BIRTHDAY;
            default -> ROUNDTRIP_EXPORTED_BIRTHDAY;
        };
        require(ROUNDTRIP_CONTACT.equals(row.name()) && expectedBirthday.equals(row.birthday()),
                "Disposable contact fixture changed unexpectedly");
        if ("seed".equals(stage)) {
            AndroidContactRoundtripEdit.remember(context, row.id());
        } else {
            AndroidContactRoundtripEdit.check(context, row.id());
        }
        if ("mutate-android".equals(stage)) {
            AndroidContactRoundtripEdit.changeBirthday(context, row.id(), ROUNDTRIP_EXPORTED_BIRTHDAY);
            var after = provider.read(sources.get(0), 0, signal);
            require(after.rows().size() == 1 && after.skipped() == 0 && !after.more(),
                    "The synthetic change altered a different Android contact");
            var changed = after.rows().get(0);
            require(row.id().equals(changed.id()) && row.name().equals(changed.name())
                            && row.phones().equals(changed.phones()) && row.emails().equals(changed.emails())
                            && AndroidContactRoundtripEdit.DEVICE_BIRTHDAY.equals(changed.birthday()),
                    "Only the birthday of the already-linked synthetic contact should change");
        }
    }

    private static long localContact(ContentResolver resolver) {
        return localContact(resolver, LOCAL_NAME);
    }

    private static long localContact(ContentResolver resolver, String displayName) {
        ContentValues raw = new ContentValues();
        raw.putNull(RawContacts.ACCOUNT_NAME);
        raw.putNull(RawContacts.ACCOUNT_TYPE);
        Uri created = resolver.insert(RawContacts.CONTENT_URI, raw);
        require(created != null, "Local contact could not be created");
        long id = ContentUris.parseId(created);
        ContentValues name = new ContentValues();
        name.put(Data.RAW_CONTACT_ID, id);
        name.put(Data.MIMETYPE, StructuredName.CONTENT_ITEM_TYPE);
        name.put(StructuredName.DISPLAY_NAME, displayName);
        require(resolver.insert(Data.CONTENT_URI, name) != null, "Local contact fixture has no name");
        return id;
    }

    private static String visibilityState(Context context) {
        // Failure-only diagnostics on the disposable emulator. Never include account or contact data.
        try {
            Account[] accounts = AccountManager.get(context).getAccountsByType(AndroidManagedSyncAccount.TYPE);
            if (accounts.length != 1) return accounts.length == 0 ? "account-absent" : "account-ambiguous";
            try (Cursor rows = context.getContentResolver().query(Settings.CONTENT_URI,
                    new String[]{Settings.UNGROUPED_VISIBLE},
                    Settings.ACCOUNT_NAME + "=? AND " + Settings.ACCOUNT_TYPE + "=? AND "
                            + Settings.DATA_SET + " IS NULL",
                    new String[]{accounts[0].name, accounts[0].type}, null)) {
                if (rows == null) return "provider-unavailable";
                if (!rows.moveToFirst()) return "settings-absent";
                boolean visible = rows.getInt(0) == 1;
                if (rows.moveToNext()) return "settings-ambiguous";
                return visible ? "visible" : "hidden";
            }
        } catch (RuntimeException ignored) {
            return "diagnostic-unavailable";
        }
    }

    private static long managedContact(ContentResolver resolver, Account account, String name) {
        String scope = RawContacts.ACCOUNT_NAME + "=? AND " + RawContacts.ACCOUNT_TYPE + "=? AND "
                + RawContacts.SOURCE_ID + "=? AND " + RawContacts.DELETED + "=0";
        try (Cursor rows = resolver.query(RawContacts.CONTENT_URI, new String[]{RawContacts._ID},
                scope, new String[]{account.name, account.type, SOURCE}, null)) {
            require(rows != null && rows.moveToFirst(), "Provider does not contain the managed contact");
            long rawId = rows.getLong(0);
            require(!rows.moveToNext(), "Resync duplicated the managed contact");
            require(name.equals(displayName(resolver, rawId, true)), "Android contact name was not exported");
            return rawId;
        }
    }

    private static String displayName(ContentResolver resolver, long rawId) {
        return displayName(resolver, rawId, false);
    }

    private static String displayName(ContentResolver resolver, long rawId, boolean requireVisible) {
        try (Cursor raw = resolver.query(ContentUris.withAppendedId(RawContacts.CONTENT_URI, rawId),
                new String[]{RawContacts.CONTACT_ID}, null, null, null)) {
            require(raw != null && raw.moveToFirst() && !raw.isNull(0), "Raw contact was not aggregated");
            Uri contact = ContentUris.withAppendedId(Contacts.CONTENT_URI, raw.getLong(0));
            try (Cursor row = resolver.query(contact,
                    new String[]{Contacts.DISPLAY_NAME_PRIMARY, Contacts.IN_VISIBLE_GROUP}, null, null, null)) {
                require(row != null && row.moveToFirst(), "Published Android contact was not found");
                require(!requireVisible || row.getInt(1) == 1, "Managed contact is hidden from the Android address book");
                return row.getString(0);
            }
        }
    }
}
