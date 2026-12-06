package de.simpleoffice4me.android;

import android.content.ContentProviderOperation;
import android.content.ContentResolver;
import android.os.CancellationSignal;
import android.provider.ContactsContract;
import android.provider.ContactsContract.CommonDataKinds.Email;
import android.provider.ContactsContract.CommonDataKinds.Phone;
import android.provider.ContactsContract.Data;
import android.provider.ContactsContract.RawContacts;

import java.util.ArrayList;
import java.util.List;
import java.util.function.BooleanSupplier;
import java.util.regex.Pattern;

/** Insertion only: one explicitly reviewed number/address each, on one local raw contact. */
final class AndroidLocalContactAdditions {
    private static final Pattern ID = Pattern.compile("[1-9][0-9]{0,18}");
    private static final String LOCAL = RawContacts._ID + "=? AND " + RawContacts.DELETED + "=0 AND "
            + RawContacts.ACCOUNT_TYPE + " IS NULL AND " + RawContacts.ACCOUNT_NAME + " IS NULL AND "
            + RawContacts.DATA_SET + " IS NULL AND " + RawContacts.RAW_CONTACT_IS_READ_ONLY + "=0";

    private AndroidLocalContactAdditions() {}

    static boolean canOffer(String scope, AndroidDeviceComparison.Row row) {
        return AndroidLocalBirthdayWriter.LOCAL_SCOPE.equals(scope) && row != null && "export".equals(row.state())
                && !row.toAndroid().isEmpty()
                && row.toAndroid().stream().allMatch(field -> "phones".equals(field) || "emails".equals(field));
    }

    static AndroidContactImportRecord.Row after(AndroidContactImportRecord.Row previous, String phone, String email) {
        if (previous == null || !ID.matcher(previous.id()).matches() || phone == null || email == null
                || (phone.isEmpty() && email.isEmpty()))
            throw new IllegalArgumentException("Invalid Android contact additions");
        var phones = appended(previous.phones(), phone);
        var emails = appended(previous.emails(), email);
        var projection = AndroidContactImportRecord.project(Long.parseLong(previous.id()),
                List.of(new AndroidContactImportRecord.Name(previous.name(), previous.firstName(), previous.lastName())),
                phones, emails, previous.birthday().isEmpty() ? List.of() : List.of(previous.birthday()));
        var intended = new AndroidContactImportRecord.Row(previous.id(), previous.name(), previous.firstName(),
                previous.lastName(), phones, emails, previous.birthday());
        if (!intended.equals(projection.row())) throw new IllegalArgumentException("Invalid new contact value");
        return intended;
    }

    private static List<String> appended(List<String> previous, String value) {
        if (value.isEmpty()) return previous;
        if (previous.contains(value)) throw new IllegalArgumentException("The contact value already exists");
        if (value.codePoints().anyMatch(cp -> Character.isISOControl(cp)
                || Character.getType(cp) == Character.FORMAT || Character.getType(cp) == Character.LINE_SEPARATOR
                || Character.getType(cp) == Character.PARAGRAPH_SEPARATOR))
            throw new IllegalArgumentException("This contact value cannot be safely reviewed");
        var result = new ArrayList<>(previous);
        result.add(value);
        result.sort(null);
        return List.copyOf(result);
    }

    static void write(ContentResolver resolver, String scope, AndroidContactImportRecord.Row previous,
                      String phone, String email, CancellationSignal signal, BooleanSupplier current) throws Exception {
        if (!AndroidLocalBirthdayWriter.LOCAL_SCOPE.equals(scope))
            throw new IllegalArgumentException("Only a local Android contact can be changed");
        after(previous, phone, email);
        check(signal, current);
        String id = previous.id();
        String version = version(resolver, id, signal);
        int additions = (phone.isEmpty() ? 0 : 1) + (email.isEmpty() ? 0 : 1);
        if (!previous.equals(new AndroidContactImportProvider(resolver).readForAddition(
                Long.parseLong(id), additions, signal)))
            throw new IllegalStateException("Android contact changed since review");
        var writes = new ArrayList<ContentProviderOperation>();
        writes.add(ContentProviderOperation.newAssertQuery(RawContacts.CONTENT_URI)
                .withSelection(LOCAL + " AND " + RawContacts.VERSION + "=?", new String[]{id, version})
                .withExpectedCount(1).build());
        if (!phone.isEmpty()) add(writes, id, Phone.CONTENT_ITEM_TYPE, Phone.TYPE_OTHER, phone);
        if (!email.isEmpty()) add(writes, id, Email.CONTENT_ITEM_TYPE, Email.TYPE_OTHER, email);
        check(signal, current);
        resolver.applyBatch(ContactsContract.AUTHORITY, writes);
    }

    private static void add(ArrayList<ContentProviderOperation> writes, String id, String mime, int type, String value) {
        writes.add(ContentProviderOperation.newAssertQuery(Data.CONTENT_URI)
                .withSelection(Data.RAW_CONTACT_ID + "=? AND " + Data.MIMETYPE + "=? AND " + Data.DATA1 + "=?",
                        new String[]{id, mime, value}).withExpectedCount(0).build());
        writes.add(ContentProviderOperation.newInsert(Data.CONTENT_URI)
                .withValue(Data.RAW_CONTACT_ID, Long.parseLong(id)).withValue(Data.MIMETYPE, mime)
                .withValue(Data.DATA1, value).withValue(Data.DATA2, type).build());
    }

    private static String version(ContentResolver resolver, String id, CancellationSignal signal) {
        try (var cursor = resolver.query(RawContacts.CONTENT_URI, new String[]{RawContacts.VERSION},
                LOCAL, new String[]{id}, null, signal)) {
            if (cursor == null || !cursor.moveToFirst() || cursor.isNull(0))
                throw new IllegalStateException("Local contact is no longer writable");
            String version = cursor.getString(0);
            if (cursor.moveToNext()) throw new IllegalStateException("Ambiguous Android contact");
            return version;
        }
    }

    private static void check(CancellationSignal signal, BooleanSupplier current) {
        signal.throwIfCanceled();
        if (!current.getAsBoolean()) throw new SecurityException("Android contact approval is no longer current");
    }
}
