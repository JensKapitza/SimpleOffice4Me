package de.simpleoffice4me.android;

import java.util.List;
import java.util.Map;

/** Text shown before asking Android for write permission. */
final class AndroidManagedSyncPreview {
    private AndroidManagedSyncPreview() {}

    static String calendarScope(List<AndroidManagedCalendarSelection.Item> selected, Map<String, Integer> counts) {
        int total = counts.values().stream().mapToInt(Integer::intValue).sum();
        StringBuilder scope = new StringBuilder().append(total).append(" Termine/Serienausnahmen in den Kalendern:");
        int accounted = 0;
        for (var calendar : selected) {
            int count = counts.getOrDefault(calendar.id(), 0);
            accounted += count;
            scope.append("\n• ").append(calendar.name()).append(": ").append(count);
            if (count == 0) scope.append(" (keine Übertragung)");
        }
        if (total != accounted) throw new IllegalArgumentException("Calendar preview includes unselected rows");
        return scope.toString();
    }
}
