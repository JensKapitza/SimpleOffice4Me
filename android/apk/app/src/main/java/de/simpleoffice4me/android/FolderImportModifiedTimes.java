package de.simpleoffice4me.android;

import java.util.List;
import java.util.StringJoiner;

/** Optional SAF timestamps, using the existing folder-import server contract. */
final class FolderImportModifiedTimes {
    private FolderImportModifiedTimes() {}

    static Long normalize(Long value) {
        return value != null && value >= -62_135_596_800_000L
                && value <= 253_402_300_799_999L ? value : null;
    }

    static String manifest(List<Long> values) {
        StringJoiner json = new StringJoiner(",", "[", "]");
        for (Long value : values) {
            Long normalized = normalize(value);
            json.add(normalized == null ? "null" : normalized.toString());
        }
        return json.toString();
    }
}
