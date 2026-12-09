package de.simpleoffice4me.android;

import android.content.ContentResolver;
import android.content.ContentValues;
import android.content.Context;
import android.content.pm.PackageManager;
import android.database.Cursor;
import android.provider.ContactsContract.CommonDataKinds.Event;
import android.provider.ContactsContract.Data;

/** Independent provider writer/readback for the already-seeded, account-free emulator contact. */
final class AndroidContactRoundtripEdit {
    private static final String PREFERENCES = "android-contact-roundtrip-fixture";
    static final String DEVICE_BIRTHDAY = "--03-10";

    private AndroidContactRoundtripEdit() {}

    static void remember(Context context, String identity) {
        long rawId = Long.parseLong(identity);
        require(rawId > 0 && context.getSharedPreferences(PREFERENCES, Context.MODE_PRIVATE)
                .edit().putLong("raw-contact-id", rawId).commit(), "Could not record the synthetic contact");
    }

    static void check(Context context, String identity) {
        long expectedId = context.getSharedPreferences(PREFERENCES, Context.MODE_PRIVATE)
                .getLong("raw-contact-id", 0);
        require(expectedId > 0 && Long.toString(expectedId).equals(identity),
                "Synthetic raw contact was replaced");
    }

    static void changeBirthday(Context context, String identity, String previous) {
        check(context, identity);
        require(context.checkSelfPermission(android.Manifest.permission.WRITE_CONTACTS)
                == PackageManager.PERMISSION_GRANTED, "The fixture cannot grant itself write access");
        ContentResolver resolver = context.getContentResolver();
        String where = Data.RAW_CONTACT_ID + "=? AND " + Data.MIMETYPE + "=? AND " + Event.TYPE + "=?";
        String[] matches = {identity, Event.CONTENT_ITEM_TYPE, Integer.toString(Event.TYPE_BIRTHDAY)};
        long birthdayId;
        try (Cursor rows = resolver.query(Data.CONTENT_URI, new String[]{Data._ID, Event.START_DATE},
                where, matches, null)) {
            require(rows != null && rows.moveToFirst() && previous.equals(rows.getString(1)),
                    "The original synthetic birthday is missing or changed");
            birthdayId = rows.getLong(0);
            require(birthdayId > 0 && !rows.moveToNext(), "Expected one existing synthetic birthday");
        }

        ContentValues edit = new ContentValues();
        edit.put(Event.START_DATE, DEVICE_BIRTHDAY);
        int affected = resolver.update(Data.CONTENT_URI, edit,
                where + " AND " + Data._ID + "=? AND " + Event.START_DATE + "=?",
                new String[]{identity, Event.CONTENT_ITEM_TYPE, Integer.toString(Event.TYPE_BIRTHDAY),
                        Long.toString(birthdayId), previous});
        require(affected == 1, "The synthetic edit must update only the recorded birthday row");
        try (Cursor rows = resolver.query(Data.CONTENT_URI, new String[]{Data._ID, Event.START_DATE},
                where, matches, null)) {
            require(rows != null && rows.moveToFirst() && birthdayId == rows.getLong(0)
                    && DEVICE_BIRTHDAY.equals(rows.getString(1)) && !rows.moveToNext(),
                    "The yearless birthday edit did not preserve the provider row");
        }
    }

    private static void require(boolean condition, String reason) {
        if (!condition) throw new AssertionError(reason);
    }
}
