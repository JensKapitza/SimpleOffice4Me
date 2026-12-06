package de.simpleoffice4me.android;

import java.util.ArrayList;
import java.util.Collections;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.regex.Pattern;

/** Only the deliberately supported finite UTC series can become an import row. */
final class AndroidCalendarImportSeries {
    private static final long DAY_MS = 86_400_000L;
    private static final Pattern DAYS = Pattern.compile("P([1-9][0-9]{0,2})D");
    private static final Pattern SECONDS = Pattern.compile("P([1-9][0-9]{0,7})S");
    private static final Pattern CLOCK = Pattern.compile("PT(?:([0-9]{1,3})H)?(?:([0-9]{1,4})M)?(?:([0-9]{1,7})S)?");
    private static final Pattern DATE = Pattern.compile("[0-9]{8}(?:T000000Z)?");
    private static final Pattern TIME = Pattern.compile("[0-9]{8}T[0-9]{6}Z");

    record Rule(String rrule, List<String> exdates, int count) {}

    private AndroidCalendarImportSeries() {}

    static AndroidCalendarImportRecord.Row project(AndroidCalendarImportRecord.ProviderEvent event,
                                                   String rule, String duration, String excluded) {
        try {
            if (!event.recurrence() || event.deletedOrCancelled() || event.begin() == null
                    || !"UTC".equals(event.zone()) || rule == null || rule.length() > 80) return null;
            boolean allDay = event.allDay() == 1;
            long length = durationMs(duration, allDay);
            long end = Math.addExact(event.begin(), length);
            if (event.end() != null && event.end() != end) return null;
            var parsed = parseRule(rule, event.begin(), end, excluded, allDay);
            var base = AndroidCalendarImportRecord.project(new AndroidCalendarImportRecord.ProviderEvent(
                    event.id(), event.title(), event.begin(), end, event.allDay(), event.zone(), event.endZone(),
                    event.location(), false, false));
            return base == null ? null : new AndroidCalendarImportRecord.Row(base.id(), base.title(), base.start(),
                    base.end(), base.allDay(), base.timezone(), base.location(), parsed);
        } catch (IllegalArgumentException | ArithmeticException invalid) {
            return null;
        }
    }

    private static Rule parseRule(String rule, long start, long end, String excluded, boolean allDay) {
        Map<String, String> parts = new HashMap<>();
        for (String part : rule.split(";", -1)) {
            String[] split = part.split("=", -1);
            if (split.length != 2 || !Set.of("FREQ", "INTERVAL", "COUNT").contains(split[0])
                    || parts.put(split[0], split[1]) != null) throw new IllegalArgumentException("Invalid Android series rule");
        }
        String freq = parts.getOrDefault("FREQ", "");
        String interval = parts.getOrDefault("INTERVAL", "1");
        String countValue = parts.getOrDefault("COUNT", "");
        if ((!freq.equals("DAILY") && !freq.equals("WEEKLY")) || !interval.matches("[1-4]")
                || !countValue.matches("[1-9][0-9]?")) throw new IllegalArgumentException("Unsupported Android series rule");
        int count = Integer.parseInt(countValue);
        long step = DAY_MS * (freq.equals("WEEKLY") ? 7 : 1) * Integer.parseInt(interval);
        if (count < 2 || count > 52 || end - start > step
                || AndroidCalendarImportRecord.renderUtc(Math.addExact(end, step * (count - 1)), allDay) == null)
            throw new IllegalArgumentException("Unsupported Android series range");
        return new Rule("FREQ=" + freq + ";INTERVAL=" + interval + ";COUNT=" + count,
                exclusions(excluded, start, step, count, allDay), count);
    }

    private static List<String> exclusions(String raw, long start, long step, int count, boolean allDay) {
        if (raw == null || raw.isEmpty()) return Collections.emptyList();
        if (raw.length() > 860) throw new IllegalArgumentException("Too many Android series exclusions");
        Set<String> seen = new HashSet<>();
        for (String value : raw.split(",", -1)) {
            if (!(allDay ? DATE : TIME).matcher(value).matches())
                throw new IllegalArgumentException("Invalid Android series exclusion date");
            String iso = value.substring(0, 4) + "-" + value.substring(4, 6) + "-" + value.substring(6, 8);
            if (!allDay) iso += "T" + value.substring(9, 11) + ":" + value.substring(11, 13)
                    + ":" + value.substring(13, 15) + "Z";
            long difference = Math.subtractExact(AndroidCalendarImportRecord.parseUtc(iso, allDay), start);
            if (difference < 0 || difference % step != 0 || difference / step >= count || !seen.add(iso)
                    || seen.size() >= count) throw new IllegalArgumentException("Invalid Android series exclusion");
        }
        List<String> result = new ArrayList<>(seen);
        Collections.sort(result);
        return Collections.unmodifiableList(result);
    }

    private static long durationMs(String duration, boolean allDay) {
        if (duration == null || duration.length() > 25) throw new IllegalArgumentException("Missing Android duration");
        var days = DAYS.matcher(duration);
        var seconds = SECONDS.matcher(duration);
        var clock = CLOCK.matcher(duration);
        long total;
        if (days.matches()) total = Integer.parseInt(days.group(1)) * 86400L;
        else if (seconds.matches()) total = Integer.parseInt(seconds.group(1));
        else if (clock.matches()) total = number(clock.group(1)) * 3600L + number(clock.group(2)) * 60L + number(clock.group(3));
        else throw new IllegalArgumentException("Unsupported Android duration");
        if (total <= 0 || (allDay && total % 86400 != 0)) throw new IllegalArgumentException("Invalid Android duration");
        return total * 1000;
    }

    private static int number(String value) { return value == null ? 0 : Integer.parseInt(value); }
}
