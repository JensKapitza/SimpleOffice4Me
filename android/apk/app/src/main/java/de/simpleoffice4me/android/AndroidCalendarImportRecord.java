package de.simpleoffice4me.android;

import java.text.ParsePosition;
import java.text.SimpleDateFormat;
import java.util.Arrays;
import java.util.Collections;
import java.util.Date;
import java.util.GregorianCalendar;
import java.util.HashSet;
import java.util.Locale;
import java.util.Set;
import java.util.TimeZone;

/** Lossless projection of supported Android rows into the calendar review contract. */
final class AndroidCalendarImportRecord {
    private static final long DAY_MS = 86_400_000L;
    private static final Set<String> TIMEZONES = Collections.unmodifiableSet(
            new HashSet<>(Arrays.asList(TimeZone.getAvailableIDs())));

    record ProviderEvent(long id, String title, Long begin, Long end, int allDay,
                         String zone, String endZone, String location, boolean recurrence,
                         boolean deletedOrCancelled) {}

    record Row(String id, String title, String start, String end, boolean allDay,
               String timezone, String location, AndroidCalendarImportSeries.Rule series) {
        Row(String id, String title, String start, String end, boolean allDay, String timezone, String location) {
            this(id, title, start, end, allDay, timezone, location, null);
        }
    }

    private AndroidCalendarImportRecord() {}

    /** Unrepresentable rows are reported as skipped, never imported as a different event. */
    static Row project(ProviderEvent event) {
        if (event.id <= 0 || event.recurrence || event.deletedOrCancelled
                || event.begin == null || event.end == null || event.end <= event.begin
                || (event.allDay != 0 && event.allDay != 1)) return null;
        String title = event.title;
        String place = event.location == null ? "" : event.location;
        if (!validText(title, 250) || title.isEmpty() || !validText(place, 250)) return null;
        boolean allDay = event.allDay == 1;
        String zone = event.zone;
        if (!validText(zone, 80) || !TIMEZONES.contains(zone)
                || (event.endZone != null && !event.endZone.isEmpty() && !zone.equals(event.endZone))
                || (allDay && !"UTC".equals(zone))) return null;
        long quantum = allDay ? DAY_MS : 1000;
        if (event.begin % quantum != 0 || event.end % quantum != 0) return null;
        String start = renderUtc(event.begin, allDay);
        String end = renderUtc(event.end, allDay);
        if (start == null || end == null) return null;
        return new Row(Long.toString(event.id), title, start, end, allDay, zone, place);
    }

    static String renderUtc(long time, boolean allDay) {
        SimpleDateFormat format = utcFormat(allDay);
        GregorianCalendar calendar = (GregorianCalendar) format.getCalendar();
        calendar.setTimeInMillis(time);
        if (calendar.get(GregorianCalendar.ERA) != GregorianCalendar.AD
                || calendar.get(GregorianCalendar.YEAR) > 9999) return null;
        return format.format(new Date(time));
    }

    static long parseUtc(String value, boolean allDay) {
        if (value == null || value.length() != (allDay ? 10 : 20))
            throw new IllegalArgumentException("Invalid Android appointment time");
        SimpleDateFormat format = utcFormat(allDay);
        ParsePosition position = new ParsePosition(0);
        Date parsed = format.parse(value, position);
        if (parsed == null || position.getIndex() != value.length() || !value.equals(renderUtc(parsed.getTime(), allDay)))
            throw new IllegalArgumentException("Invalid Android appointment time");
        return parsed.getTime();
    }

    private static SimpleDateFormat utcFormat(boolean allDay) {
        GregorianCalendar calendar = new GregorianCalendar(TimeZone.getTimeZone("UTC"), Locale.ROOT);
        calendar.setGregorianChange(new Date(Long.MIN_VALUE));
        SimpleDateFormat format = new SimpleDateFormat(allDay ? "yyyy-MM-dd" : "yyyy-MM-dd'T'HH:mm:ss'Z'", Locale.ROOT);
        format.setCalendar(calendar);
        format.setLenient(false);
        return format;
    }

    static boolean validText(String text, int limit) {
        if (text == null || text.codePointCount(0, text.length()) > limit) return false;
        if (!text.isEmpty() && (isSpace(text.codePointAt(0)) || isSpace(text.codePointBefore(text.length()))))
            return false;
        for (int i = 0; i < text.length(); ) {
            int cp = text.codePointAt(i);
            if (cp < 32 || cp == 127 || (cp >= 0xD800 && cp <= 0xDFFF)) return false;
            i += Character.charCount(cp);
        }
        return true;
    }

    private static boolean isSpace(int cp) {
        return Character.isWhitespace(cp) || Character.isSpaceChar(cp) || cp == 0x85;
    }
}
