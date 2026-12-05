package de.simpleoffice4me.android;

import android.content.ContentResolver;
import android.content.Context;
import android.database.Cursor;
import android.os.Build;
import android.os.CancellationSignal;
import android.provider.ContactsContract.CommonDataKinds.Email;
import android.provider.ContactsContract.CommonDataKinds.Event;
import android.provider.ContactsContract.CommonDataKinds.Phone;
import android.provider.ContactsContract.CommonDataKinds.StructuredName;
import android.provider.ContactsContract.Data;
import android.provider.ContactsContract.RawContacts;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.ArrayList;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/** Bounded, read-only view of one explicit Android contact account, never the merged global address book. */
final class AndroidContactImportProvider {
    static final int PAGE_SIZE = 25;
    private static final int MAX_SOURCES = 100;
    private static final int MAX_SOURCE_SCAN = 10_000;
    private static final int MAX_DATA_ROWS_PER_CONTACT = 48;
    private static final String[] RAW = {RawContacts._ID, RawContacts.ACCOUNT_TYPE, RawContacts.ACCOUNT_NAME,
            RawContacts.DATA_SET, RawContacts.DELETED};
    private static final String[] DETAILS = {Data.RAW_CONTACT_ID, Data.MIMETYPE, Data.DATA1, Data.DATA2, Data.DATA3};

    private record Account(String type, String name, String dataSet) {}
    enum SourceKind { DEVICE_ACCOUNT_FREE, DEVICE_PLATFORM_LOCAL, EXTERNAL_ACCOUNT }

    static SourceKind sourceKind(String type, String name, String dataSet, String platformType, String platformName) {
        if (dataSet != null) return SourceKind.EXTERNAL_ACCOUNT;
        if (type == null && name == null) return SourceKind.DEVICE_ACCOUNT_FREE;
        // An OEM's device-only account is identified by the exact Android
        // value pair, not a guessed suffix, a label, or contacts aggregation.
        if (platformType != null && !platformType.isBlank() && platformName != null && !platformName.isBlank()
                && platformType.equals(type) && platformName.equals(name)
                && !AndroidManagedSyncAccount.TYPE.equals(type)) return SourceKind.DEVICE_PLATFORM_LOCAL;
        return SourceKind.EXTERNAL_ACCOUNT;
    }

    static final class Source {
        private final Account account;
        private final String scope;
        private final String label;
        private final SourceKind kind;

        private Source(Account account, String platformType, String platformName) {
            this.account = account;
            this.scope = AndroidContactImportProvider.scope(account.type, account.name, account.dataSet);
            this.label = sourceLabel(account);
            this.kind = sourceKind(account.type, account.name, account.dataSet, platformType, platformName);
        }

        String scope() { return scope; }
        String label() { return label; }
        SourceKind kind() { return kind; }
    }
    record Page(List<AndroidContactImportRecord.Row> rows, int skipped, int birthdayConflicts, long after, boolean more) {}
    private record RawPage(List<Long> ids, boolean more) {}

    private static final class Fields {
        final List<AndroidContactImportRecord.Name> names = new ArrayList<>();
        final List<String> phones = new ArrayList<>();
        final List<String> emails = new ArrayList<>();
        final List<String> birthdays = new ArrayList<>();
        int scanned;
    }

    private final ContentResolver resolver;
    private final Context context;

    AndroidContactImportProvider(ContentResolver resolver) {
        this(resolver, null);
    }

    AndroidContactImportProvider(ContentResolver resolver, Context context) {
        this.resolver = resolver;
        this.context = context;
    }

    List<Source> sources(CancellationSignal signal) {
        return Collections.unmodifiableList(new ArrayList<>(accounts(signal).values()));
    }

    Page read(Source selected, long after, CancellationSignal signal) {
        if (selected == null || after < 0) throw new IllegalArgumentException("Invalid Android contact selection");
        signal.throwIfCanceled();
        Account account = selected.account;
        RawPage first = rawPage(account, after, signal);
        Map<Long, Fields> fields = new LinkedHashMap<>();
        for (long id : first.ids) fields.put(id, new Fields());
        if (!fields.isEmpty()) readDetails(fields, signal);
        if (!first.equals(rawPage(account, after, signal))) throw new IllegalStateException("Android contacts changed");
        List<AndroidContactImportRecord.Row> rows = new ArrayList<>();
        int skipped = 0;
        int conflicts = 0;
        for (var entry : fields.entrySet()) {
            Fields item = entry.getValue();
            AndroidContactImportRecord.Projection clean = item.scanned > MAX_DATA_ROWS_PER_CONTACT
                    ? new AndroidContactImportRecord.Projection(null, false)
                    : AndroidContactImportRecord.project(entry.getKey(), item.names, item.phones, item.emails, item.birthdays);
            if (clean.row() == null) {
                skipped++;
                if (clean.birthdayConflict()) conflicts++;
            } else rows.add(clean.row());
        }
        signal.throwIfCanceled();
        return new Page(Collections.unmodifiableList(rows), skipped, conflicts,
                first.ids.isEmpty() ? after : first.ids.get(first.ids.size() - 1), first.more);
    }

    AndroidContactImportRecord.Row readForAddition(long id, int additions, CancellationSignal signal) {
        if (id <= 0 || additions < 1 || additions > 2) throw new IllegalArgumentException("Invalid contact edit");
        var fields = new Fields();
        readDetails(Map.of(id, fields), signal);
        if (fields.scanned > MAX_DATA_ROWS_PER_CONTACT - additions)
            throw new IllegalStateException("Local contact has too many detail rows");
        return AndroidContactImportRecord.project(id, fields.names, fields.phones, fields.emails, fields.birthdays).row();
    }

    private Map<Account, Source> accounts(CancellationSignal signal) {
        Map<Account, Source> found = new LinkedHashMap<>();
        boolean hasPlatformLocal = context != null && Build.VERSION.SDK_INT >= Build.VERSION_CODES.R;
        String platformType = hasPlatformLocal ? RawContacts.getLocalAccountType(context) : null;
        String platformName = hasPlatformLocal ? RawContacts.getLocalAccountName(context) : null;
        String where = RawContacts.DELETED + "=? AND (" + RawContacts.ACCOUNT_TYPE
                + " IS NULL OR " + RawContacts.ACCOUNT_TYPE + "!=?)";
        try (Cursor cursor = resolver.query(RawContacts.CONTENT_URI, RAW, where,
                new String[]{"0", AndroidManagedSyncAccount.TYPE}, RawContacts._ID + " ASC", signal)) {
            requireCursor(cursor);
            int scanned = 0;
            while (cursor.moveToNext()) {
                signal.throwIfCanceled();
                if (++scanned > MAX_SOURCE_SCAN) throw new IllegalStateException("Too many Android contacts to enumerate safely");
                Account account = account(cursor);
                if (account == null) throw new IllegalStateException("Invalid Android contact account");
                found.computeIfAbsent(account, key -> new Source(key, platformType, platformName));
                if (found.size() > MAX_SOURCES) throw new IllegalStateException("Too many Android contact accounts");
            }
        }
        return found;
    }

    private RawPage rawPage(Account selected, long after, CancellationSignal signal) {
        List<String> args = new ArrayList<>();
        StringBuilder where = new StringBuilder(RawContacts.DELETED).append("=? AND ").append(RawContacts._ID).append(">?");
        args.add("0");
        args.add(Long.toString(after));
        match(where, args, RawContacts.ACCOUNT_TYPE, selected.type);
        match(where, args, RawContacts.ACCOUNT_NAME, selected.name);
        match(where, args, RawContacts.DATA_SET, selected.dataSet);
        List<Long> ids = new ArrayList<>(PAGE_SIZE);
        long previous = after;
        boolean more = false;
        try (Cursor cursor = resolver.query(RawContacts.CONTENT_URI, RAW, where.toString(),
                args.toArray(new String[0]), RawContacts._ID + " ASC", signal)) {
            requireCursor(cursor);
            while (cursor.moveToNext()) {
                signal.throwIfCanceled();
                long id = cursor.getLong(0);
                if (id <= previous || !selected.equals(account(cursor)))
                    throw new IllegalStateException("Android contact selection changed");
                if (ids.size() == PAGE_SIZE) { more = true; break; }
                ids.add(id);
                previous = id;
            }
        }
        return new RawPage(ids, more);
    }

    private void readDetails(Map<Long, Fields> fields, CancellationSignal signal) {
        String placeholders = String.join(",", Collections.nCopies(fields.size(), "?"));
        String where = Data.RAW_CONTACT_ID + " IN (" + placeholders + ") AND " + Data.MIMETYPE + " IN (?,?,?,?)";
        List<String> args = new ArrayList<>();
        for (long id : fields.keySet()) args.add(Long.toString(id));
        Collections.addAll(args, StructuredName.CONTENT_ITEM_TYPE, Phone.CONTENT_ITEM_TYPE,
                Email.CONTENT_ITEM_TYPE, Event.CONTENT_ITEM_TYPE);
        try (Cursor cursor = resolver.query(Data.CONTENT_URI, DETAILS, where, args.toArray(new String[0]),
                Data.RAW_CONTACT_ID + " ASC", signal)) {
            requireCursor(cursor);
            int total = 0;
            while (cursor.moveToNext()) {
                signal.throwIfCanceled();
                Fields item = fields.get(cursor.getLong(0));
                if (item == null || ++total > PAGE_SIZE * MAX_DATA_ROWS_PER_CONTACT)
                    throw new IllegalStateException("Android contacts contain too many detail rows");
                if (++item.scanned > MAX_DATA_ROWS_PER_CONTACT) continue;
                String value = cursor.getString(2);
                switch (cursor.getString(1)) {
                    case StructuredName.CONTENT_ITEM_TYPE -> item.names.add(
                            new AndroidContactImportRecord.Name(value, cursor.getString(3), cursor.getString(4)));
                    case Phone.CONTENT_ITEM_TYPE -> item.phones.add(value);
                    case Email.CONTENT_ITEM_TYPE -> item.emails.add(value);
                    case Event.CONTENT_ITEM_TYPE -> { if (cursor.getInt(3) == Event.TYPE_BIRTHDAY) item.birthdays.add(value); }
                    default -> throw new IllegalStateException("Unexpected Android contact row");
                }
            }
        }
    }

    private static Account account(Cursor cursor) {
        String type = cursor.getString(1);
        String name = cursor.getString(2);
        String dataSet = cursor.getString(3);
        if (cursor.getInt(4) != 0 || AndroidManagedSyncAccount.TYPE.equals(type)
                || (type == null) != (name == null)) return null;
        return new Account(type, name, dataSet);
    }

    private static void match(StringBuilder where, List<String> args, String column, String value) {
        where.append(" AND ").append(column);
        if (value == null) where.append(" IS NULL");
        else { where.append("=?"); args.add(value); }
    }

    private static String sourceLabel(Account account) {
        String name = AndroidDeviceSourcePreview.safeText(account.name, "Android-Gerätekontakte");
        if (account.type == null) return name;
        String suffix = AndroidDeviceSourcePreview.safeText(account.type, "Android");
        if (account.dataSet != null) suffix += "/" + AndroidDeviceSourcePreview.safeText(account.dataSet, "Datensatz");
        return name + " · " + suffix;
    }

    static String scope(String type, String name, String dataSet) {
        try {
            MessageDigest hash = MessageDigest.getInstance("SHA-256");
            for (String value : new String[]{"android-contacts-v1", type, name, dataSet}) {
                if (value == null) { hash.update((byte) 0); continue; }
                if (value.length() > 1024) throw new IllegalArgumentException("Invalid contact account identifier");
                byte[] bytes = value.getBytes(StandardCharsets.UTF_8);
                hash.update((byte) 1);
                hash.update((byte) (bytes.length >>> 8));
                hash.update((byte) bytes.length);
                hash.update(bytes);
            }
            StringBuilder result = new StringBuilder("contacts-");
            for (byte b : hash.digest()) {
                result.append(Character.forDigit((b & 0xFF) >>> 4, 16));
                result.append(Character.forDigit(b & 0xF, 16));
            }
            return result.toString();
        } catch (NoSuchAlgorithmException unavailable) {
            throw new IllegalStateException("SHA-256 unavailable", unavailable);
        }
    }

    private static void requireCursor(Cursor cursor) {
        if (cursor == null) throw new IllegalStateException("Android Contacts Provider unavailable");
    }
}
