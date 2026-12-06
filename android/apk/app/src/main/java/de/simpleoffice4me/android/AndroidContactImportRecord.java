package de.simpleoffice4me.android;

import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.TreeSet;
import java.util.regex.Pattern;

/** Only contact fields represented by the local import review contract. */
final class AndroidContactImportRecord {
    private static final Pattern BIRTHDAY = Pattern.compile("(?:--|[0-9]{4}-)[0-9]{2}-[0-9]{2}");
    private static final int MAX_VALUES = 8;

    record Name(String display, String given, String family) {}
    record Row(String id, String name, String firstName, String lastName,
               List<String> phones, List<String> emails, String birthday) {}
    record Projection(Row row, boolean birthdayConflict) {}

    private AndroidContactImportRecord() {}

    static Projection project(long id, List<Name> names, List<String> phones, List<String> emails,
                              List<String> birthdays) {
        if (id <= 0) return new Projection(null, false);
        Name chosen = null;
        for (Name candidate : names) {
            Name clean = new Name(text(candidate.display(), 250), text(candidate.given(), 120), text(candidate.family(), 120));
            if (clean.display() == null || clean.given() == null || clean.family() == null) return new Projection(null, false);
            if (clean.display().isEmpty() && clean.given().isEmpty() && clean.family().isEmpty()) continue;
            if (chosen != null && !chosen.equals(clean)) return new Projection(null, false);
            chosen = clean;
        }
        if (chosen == null) return new Projection(null, false);
        List<String> tel = values(phones, 256);
        List<String> mail = values(emails, 320);
        List<String> dates = values(birthdays, 10);
        if (dates != null && dates.size() > 1) return new Projection(null, true);
        if (tel == null || mail == null || dates == null || (!dates.isEmpty() && !validBirthday(dates.get(0))))
            return new Projection(null, false);
        return new Projection(new Row(Long.toString(id), chosen.display(), chosen.given(),
                chosen.family(), tel, mail, dates.isEmpty() ? "" : dates.get(0)), false);
    }

    private static List<String> values(List<String> supplied, int maxLength) {
        TreeSet<String> unique = new TreeSet<>();
        for (String value : supplied) {
            String safe = text(value, maxLength);
            if (safe == null) return null;
            if (!safe.isEmpty()) unique.add(safe);
            if (unique.size() > MAX_VALUES) return null;
        }
        return Collections.unmodifiableList(new ArrayList<>(unique));
    }

    private static String text(String raw, int limit) {
        if (raw == null) return "";
        // Reject controls rather than silently dropping a character from a phone or address.
        for (int i = 0; i < raw.length(); ) {
            int cp = raw.codePointAt(i);
            if (cp < 32 || cp == 127 || (cp >= 0xD800 && cp <= 0xDFFF)) return null;
            i += Character.charCount(cp);
        }
        int first = 0, last = raw.length();
        while (first < last && space(raw.codePointAt(first))) first += Character.charCount(raw.codePointAt(first));
        while (first < last && space(raw.codePointBefore(last))) last -= Character.charCount(raw.codePointBefore(last));
        if (raw.codePointCount(first, last) > limit) return null;
        return raw.substring(first, last);
    }

    private static boolean space(int cp) {
        return Character.isWhitespace(cp) || Character.isSpaceChar(cp) || cp == 0x85;
    }

    private static boolean validBirthday(String text) {
        if (!BIRTHDAY.matcher(text).matches()) return false;
        int year = text.startsWith("--") ? 2000 : Integer.parseInt(text.substring(0, 4));
        int month = Integer.parseInt(text.substring(text.length() - 5, text.length() - 3));
        int day = Integer.parseInt(text.substring(text.length() - 2));
        if (year < 1 || month < 1 || month > 12 || day < 1) return false;
        boolean leap = year % 4 == 0 && (year % 100 != 0 || year % 400 == 0);
        int ceiling = switch (month) {
            case 2 -> leap ? 29 : 28;
            case 4, 6, 9, 11 -> 30;
            default -> 31;
        };
        return day <= ceiling;
    }
}
