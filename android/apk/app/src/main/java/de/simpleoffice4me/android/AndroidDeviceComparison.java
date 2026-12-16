package de.simpleoffice4me.android;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

/** Read-only, bounded result for the exact rows already selected in the native dialog. */
final class AndroidDeviceComparison {
    private static final Set<String> CONTACT_FIELDS = fields("name", "first_name", "last_name",
            "phones", "emails", "birthday");
    private static final Set<String> CONTACT_UPDATE_FIELDS = fields("name", "first_name", "last_name",
            "birthday", "phones", "emails");
    private static final Set<String> MIXED_CALENDAR_IMPORT_FIELDS = fields("title", "location");
    private static final Set<String> MIXED_CALENDAR_EXPORT_FIELDS = fields("title", "location", "start", "end");
    private static final Set<String> CALENDAR_FIELDS = fields("title", "start", "end", "all_day", "timezone", "location");

    record Conflict(String field, String android, String office) {}
    record Row(String state, List<String> toOffice, List<String> toAndroid, List<Conflict> conflicts) {}

    private AndroidDeviceComparison() {}

    private static Set<String> fields(String... names) {
        return Collections.unmodifiableSet(new HashSet<>(Arrays.asList(names)));
    }

    static Map<String, Row> parse(JSONObject response, String batch, boolean contacts) throws JSONException {
        Set<String> fields = contacts ? CONTACT_FIELDS : CALENDAR_FIELDS;
        JSONArray selected = new JSONObject(batch).getJSONArray("rows");
        JSONArray returned = response.getJSONArray("rows");
        if (returned.length() != selected.length() || returned.length() < 1 || returned.length() > 25)
            throw bad();
        Set<String> expected = new HashSet<>();
        for (int i = 0; i < selected.length(); i++) expected.add(selected.getJSONObject(i).getString("id"));
        Map<String, Row> result = new HashMap<>();
        for (int i = 0; i < returned.length(); i++) {
            JSONObject item = returned.getJSONObject(i);
            Object id = item.get("id"), status = item.get("state");
            if (!(id instanceof String key) || !expected.remove(key) || !(status instanceof String state))
                throw bad();
            result.put(key, parseRow(item, state, fields));
        }
        return Collections.unmodifiableMap(result);
    }

    private static Row parseRow(JSONObject item, String state, Set<String> fields) throws JSONException {
        if (state.equals("unlinked") || state.equals("archived") || state.equals("unavailable")) {
            if (item.length() != 2) throw bad();
            return new Row(state, Collections.emptyList(), Collections.emptyList(), Collections.emptyList());
        }
        Set<String> seen = new HashSet<>();
        List<String> toOffice = directions(item.getJSONArray("to_office"), fields, seen);
        List<String> toAndroid = directions(item.getJSONArray("to_android"), fields, seen);
        JSONArray entries = item.getJSONArray("conflicts");
        if (entries.length() > fields.size()) throw bad();
        List<Conflict> conflicts = new ArrayList<>();
        for (int i = 0; i < entries.length(); i++) {
            JSONObject entry = entries.getJSONObject(i);
            String field = field(entry.get("field"), fields, seen);
            conflicts.add(new Conflict(field, value(field, entry.get("android")), value(field, entry.get("office"))));
        }
        boolean direction = !toOffice.isEmpty() || !toAndroid.isEmpty();
        String implied = !conflicts.isEmpty() ? "review" : !direction ? "in-sync"
                : toOffice.isEmpty() ? "export" : toAndroid.isEmpty() ? "import" : "merge";
        boolean common = "confirm-common".equals(state) && "in-sync".equals(implied);
        boolean birthday = "birthday-conflict".equals(state) && fields == CONTACT_FIELDS
                && conflicts.size() == 1 && "birthday".equals(conflicts.get(0).field())
                && !conflicts.get(0).android().isEmpty() && !conflicts.get(0).office().isEmpty();
        if ((!implied.equals(state) && !common && !birthday) || (direction && !conflicts.isEmpty()) || item.length() != 5) throw bad();
        return new Row(state, toOffice, toAndroid, Collections.unmodifiableList(conflicts));
    }

    private static List<String> directions(JSONArray array, Set<String> fields, Set<String> seen) throws JSONException {
        if (array.length() > fields.size()) throw bad();
        List<String> result = new ArrayList<>();
        for (int i = 0; i < array.length(); i++) result.add(field(array.get(i), fields, seen));
        return Collections.unmodifiableList(result);
    }

    private static String field(Object raw, Set<String> fields, Set<String> seen) throws JSONException {
        if (!(raw instanceof String name) || !fields.contains(name) || !seen.add(name)) throw bad();
        return name;
    }

    private static String value(String field, Object raw) throws JSONException {
        if ("all_day".equals(field)) {
            if (!(raw instanceof Boolean value)) throw bad();
            return value ? "true" : "false";
        }
        if ("emails".equals(field) || "phones".equals(field)) {
            if (!(raw instanceof JSONArray array) || array.length() > 8) throw bad();
            List<String> values = new ArrayList<>();
            for (int i = 0; i < array.length(); i++) values.add(plain(array.get(i)));
            return String.join(" · ", values);
        }
        return plain(raw);
    }

    private static String plain(Object raw) throws JSONException {
        if (!(raw instanceof String text) || text.length() > 640) throw bad();
        return clean(text);
    }

    private static String clean(String text) {
        StringBuilder plain = new StringBuilder(text.length());
        text.codePoints().forEach(cp -> plain.appendCodePoint(Character.isISOControl(cp)
                || Character.getType(cp) == Character.FORMAT || Character.getType(cp) == Character.LINE_SEPARATOR
                || Character.getType(cp) == Character.PARAGRAPH_SEPARATOR ? ' ' : cp));
        return plain.toString();
    }

    private static JSONException bad() {
        return new JSONException("Invalid Android comparison");
    }

    static void append(StringBuilder text, Row row, boolean en) {
        if (row == null) return;
        String note = switch (row.state) {
            case "in-sync" -> en ? "Same on both sides" : "Auf beiden Seiten gleich";
            case "confirm-common" -> en ? "Same values; confirm the common state" : "Gleiche Werte; Abgleichstand bestätigen";
            case "archived" -> en ? "Archived in SimpleOffice" : "In SimpleOffice archiviert";
            case "unavailable" -> en ? "Comparison unavailable" : "Vergleich nicht möglich";
            case "review", "birthday-conflict" -> en ? "! Conflicting values" : "! Unterschiedliche Werte";
            default -> "";
        };
        if (!note.isEmpty()) text.append("\n  ").append(note);
        appendFields(text, row.toOffice, en ? "Changed on Android: " : "In Android geändert: ", en);
        appendFields(text, row.toAndroid, en ? "Changed in SimpleOffice: " : "In SimpleOffice geändert: ", en);
        for (Conflict conflict : row.conflicts) {
            text.append("\n  ").append(label(conflict.field, en)).append(":\n    Android: ")
                    .append(display(conflict.field, conflict.android, en)).append("\n    SimpleOffice: ")
                    .append(display(conflict.field, conflict.office, en));
        }
    }

    private static void appendFields(StringBuilder text, List<String> fields, String heading, boolean en) {
        if (fields.isEmpty()) return;
        List<String> labels = new ArrayList<>();
        for (String field : fields) labels.add(label(field, en));
        text.append("\n  ").append(heading).append(String.join(", ", labels));
    }

    private static String display(String field, String value, boolean en) {
        if (value.isBlank()) return en ? "(empty)" : "(leer)";
        if (!"all_day".equals(field)) return value;
        return en ? ("true".equals(value) ? "Yes" : "No") : ("true".equals(value) ? "Ja" : "Nein");
    }

    static boolean canUpdate(Row row, boolean contacts) {
        return row != null && "import".equals(row.state) && !row.toOffice.isEmpty()
                && (contacts ? CONTACT_UPDATE_FIELDS : CALENDAR_FIELDS).containsAll(row.toOffice);
    }

    static boolean canUpdateMixedCalendar(Row row) {
        return row != null && "merge".equals(row.state) && !row.toOffice.isEmpty() && !row.toAndroid.isEmpty() && row.conflicts.isEmpty()
                && Collections.disjoint(row.toOffice, row.toAndroid)
                && MIXED_CALENDAR_IMPORT_FIELDS.containsAll(row.toOffice)
                && MIXED_CALENDAR_EXPORT_FIELDS.containsAll(row.toAndroid);
    }

    static List<String> updateFields(JSONArray values, boolean contacts) throws JSONException {
        List<String> fields = directions(values, contacts ? CONTACT_UPDATE_FIELDS : CALENDAR_FIELDS, new HashSet<>());
        if (fields.isEmpty()) throw bad();
        return fields;
    }

    static void appendContactApproval(StringBuilder text, AndroidContactImportRecord.Row row, List<String> fields,
                                      boolean en) {
        if (fields.contains("phones") || fields.contains("emails")) {
            text.append(en ? "\nExisting phone and email values will be kept."
                    : "\nVorhandene Telefonnummern und E-Mail-Adressen bleiben erhalten.");
        }
        for (String field : fields) {
            String value = switch (field) {
                case "name" -> row.name().isEmpty() ? (row.firstName() + " " + row.lastName()).trim() : row.name();
                case "first_name" -> row.firstName();
                case "last_name" -> row.lastName();
                case "birthday" -> row.birthday();
                case "phones" -> String.join(" · ", row.phones());
                case "emails" -> String.join(" · ", row.emails());
                default -> throw new IllegalArgumentException("Invalid Android contact update field");
            };
            text.append("\n").append(label(field, en)).append(": ").append(
                    display(field, clean(value), en));
        }
    }

    static void appendCalendarApproval(StringBuilder text, AndroidCalendarImportRecord.Row row, List<String> fields,
                                       boolean en) {
        for (String field : fields) {
            String value = switch (field) {
                case "title" -> row.title();
                case "start" -> row.start();
                case "end" -> row.end();
                case "all_day" -> Boolean.toString(row.allDay());
                case "timezone" -> row.timezone();
                case "location" -> row.location();
                default -> throw new IllegalArgumentException("Invalid Android appointment update field");
            };
            text.append("\n").append(label(field, en)).append(": ").append(display(field, clean(value), en));
        }
    }

    static void appendCalendarExport(StringBuilder text, AndroidCalendarImportRecord.Row row,
                                     Map<String, String> changes, boolean en) {
        for (var field : changes.entrySet()) {
            String name = field.getKey();
            String old = switch (name) {
                case "title" -> row.title();
                case "location" -> row.location();
                case "start" -> row.start();
                case "end" -> row.end();
                default -> throw new IllegalArgumentException("Invalid export field");
            };
            boolean time = "start".equals(name) || "end".equals(name);
            String suffix = time && !row.allDay() ? " (UTC)" : "end".equals(name) && row.allDay()
                    ? (en ? " (exclusive)" : " (exklusiv)") : "";
            text.append("\n\n").append(label(name, en)).append(suffix).append(":\nAndroid: ")
                    .append(display(name, clean(old), en)).append("\nSimpleOffice: ")
                    .append(display(name, clean(field.getValue()), en));
        }
    }

    private static String label(String field, boolean en) {
        return switch (field) {
            case "name" -> en ? "Display name" : "Anzeigename";
            case "first_name" -> en ? "First name" : "Vorname";
            case "last_name" -> en ? "Last name" : "Nachname";
            case "phones" -> en ? "Phone numbers" : "Telefonnummern";
            case "emails" -> en ? "Email addresses" : "E-Mail-Adressen";
            case "birthday" -> en ? "Birthday" : "Geburtstag";
            case "title" -> en ? "Title" : "Titel";
            case "start" -> en ? "Start" : "Beginn";
            case "end" -> en ? "End" : "Ende";
            case "all_day" -> en ? "All-day event" : "Ganztägig";
            case "timezone" -> en ? "Time zone" : "Zeitzone";
            case "location" -> en ? "Location" : "Ort";
            default -> throw new IllegalArgumentException("Invalid Android comparison field");
        };
    }
}
