package de.simpleoffice4me.android;

import android.content.ContentProviderOperation;
import android.content.ContentResolver;
import android.database.Cursor;
import android.os.CancellationSignal;
import android.provider.ContactsContract;
import android.provider.ContactsContract.CommonDataKinds.Event;
import android.provider.ContactsContract.Data;
import android.provider.ContactsContract.RawContacts;

import java.util.ArrayList;
import java.util.function.BooleanSupplier;
import java.util.regex.Pattern;

/** Updates only an exact, existing birthday on an account-free local Android raw contact. */
final class AndroidLocalBirthdayWriter {
    static final String LOCAL_SCOPE = AndroidContactImportProvider.scope(null, null, null);
    private static final Pattern ID = Pattern.compile("[1-9][0-9]{0,18}");
    private static final String LOCAL_RAW = RawContacts._ID + "=? AND " + RawContacts.DELETED + "=0 AND "
            + RawContacts.ACCOUNT_TYPE + " IS NULL AND " + RawContacts.ACCOUNT_NAME + " IS NULL AND "
            + RawContacts.DATA_SET + " IS NULL AND " + RawContacts.RAW_CONTACT_IS_READ_ONLY + "=0";
    private static final String BIRTHDAY = Data.RAW_CONTACT_ID + "=? AND " + Data.MIMETYPE + "=? AND " + Event.TYPE + "=?";
    private static final String EXACT_BIRTHDAY = Data._ID + "=? AND " + BIRTHDAY + " AND " +
            Event.START_DATE + "=? AND " + Data.DATA_VERSION + "=?";

    private AndroidLocalBirthdayWriter() {}

    static void replace(ContentResolver resolver, String scope, String rawId, String previous, String next,
                        CancellationSignal signal, BooleanSupplier current) throws Exception {
        if (!LOCAL_SCOPE.equals(scope) || rawId == null || !ID.matcher(rawId).matches()
                || previous == null || next == null || previous.equals(next)
                || !previous.equals(AndroidManagedContactsBirthdays.validate(previous))
                || !next.equals(AndroidManagedContactsBirthdays.validate(next))
                || previous.isEmpty() || next.isEmpty())
            throw new IllegalArgumentException("Invalid Android birthday change");
        check(signal, current);
        String[] raw = {rawId};
        String version;
        try (Cursor cursor = resolver.query(RawContacts.CONTENT_URI, new String[]{RawContacts.VERSION},
                LOCAL_RAW, raw, null, signal)) {
            if (cursor == null || !cursor.moveToFirst() || cursor.isNull(0))
                throw new IllegalStateException("Local contact is no longer writable");
            version = cursor.getString(0);
            if (cursor.moveToNext()) throw new IllegalStateException("Ambiguous Android contact");
        }
        String id;
        String dataVersion;
        String[] birth = {rawId, Event.CONTENT_ITEM_TYPE, Integer.toString(Event.TYPE_BIRTHDAY)};
        try (Cursor cursor = resolver.query(Data.CONTENT_URI, new String[]{Data._ID, Event.START_DATE, Data.DATA_VERSION},
                BIRTHDAY, birth, null, signal)) {
            if (cursor == null || !cursor.moveToFirst() || !previous.equals(cursor.getString(1))
                    || cursor.isNull(2))
                throw new IllegalStateException("Android birthday has changed");
            id = cursor.getString(0);
            dataVersion = cursor.getString(2);
            if (cursor.moveToNext()) throw new IllegalStateException("Multiple Android birthday rows");
        }
        ArrayList<ContentProviderOperation> writes = new ArrayList<>();
        writes.add(ContentProviderOperation.newAssertQuery(RawContacts.CONTENT_URI)
                .withSelection(LOCAL_RAW + " AND " + RawContacts.VERSION + "=?", new String[]{rawId, version})
                .withExpectedCount(1).build());
        writes.add(ContentProviderOperation.newAssertQuery(Data.CONTENT_URI)
                .withSelection(BIRTHDAY, birth).withExpectedCount(1).build());
        // The public projection does not expose IS_READ_ONLY. Ordinary provider updates enforce it;
        // a rejected row updates zero rows and expectedCount fails the whole transaction.
        writes.add(ContentProviderOperation.newUpdate(Data.CONTENT_URI)
                .withSelection(EXACT_BIRTHDAY, new String[]{id, birth[0], birth[1], birth[2], previous, dataVersion})
                .withValue(Event.START_DATE, next).withExpectedCount(1).build());
        check(signal, current);
        resolver.applyBatch(ContactsContract.AUTHORITY, writes);
    }

    private static void check(CancellationSignal signal, BooleanSupplier current) {
        signal.throwIfCanceled();
        if (!current.getAsBoolean()) throw new SecurityException("Android contact approval is no longer current");
    }
}
