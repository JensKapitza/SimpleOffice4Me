package de.simpleoffice4me.android;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.net.HttpURLConnection;
import java.net.Proxy;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

/** Fixed loopback review/commit protocol. Call only on an authorized foreground worker. */
final class AndroidDeviceImportClient {
    private static final int MAX_REQUEST_BYTES = 48_000;
    private static final int MAX_RESPONSE_BYTES = 4096;
    private static final int MAX_TARGETS = 100;
    private static final int MAX_TARGET_RESPONSE_BYTES = 192_000;
    private static final int MAX_COMPARE_RESPONSE_BYTES = 2_000_000;
    private static final String TARGETS_PATH = "import-targets/calendar";
    private enum Kind {
        CALENDAR("import-review/calendar", "import-commit/calendar", "compare/calendar", "calendar"),
        CONTACTS("import-review/contacts", "import-commit/contacts", "compare/contacts", "contact");

        final String reviewPath;
        final String commitPath;

        final String comparePath;
        final String editPrefix;

        Kind(String reviewPath, String commitPath, String comparePath, String editPrefix) {
            this.reviewPath = reviewPath;
            this.commitPath = commitPath;
            this.comparePath = comparePath;
            this.editPrefix = editPrefix;
        }
    }

    record Target(String id, String label) {}
    record Review(String token, String target, int fresh, int linked) {}
    record Receipt(int created, int unchanged) {}
    record EditApproval(String token, List<String> fields, boolean contacts) {}
    record BirthdayApproval(String token, String birthday) {}
    record ContactAdditionsApproval(String token, Map<String, String> additions) {
        String phone() { return additions.getOrDefault("phone", ""); }
        String email() { return additions.getOrDefault("email", ""); }
    }
    record BirthdayImportApproval(EditApproval edit, String officeBirthday) {}
    record CalendarExportApproval(String token, Map<String, String> changes) {}
    record Batch(String json, int count, Kind kind) {}

    static final class Rejected extends IOException {
        final int status;

        Rejected(int status) {
            super("Device import was refused");
            this.status = status;
        }
    }

    private AndroidDeviceImportClient() {}

    static Batch batch(String enrollment, AndroidCalendarImportProvider.Source source, String destination,
                       AndroidCalendarImportProvider.Page page) throws JSONException, IOException {
        if (enrollment == null || !enrollment.matches("[0-9a-f]{64}") || source == null
                || source.scope() == null || !source.scope().matches("calendar-[0-9a-f]{64}")
                || destination == null || !destination.matches("[a-z0-9][a-z0-9-]{0,62}") || page == null
                || page.rows().isEmpty() || page.rows().size() > AndroidCalendarImportProvider.MAX_ROWS)
            throw new IllegalArgumentException("Invalid calendar import selection");
        JSONArray rows = new JSONArray();
        Set<String> seen = new HashSet<>();
        for (AndroidCalendarImportRecord.Row row : page.rows()) {
            if (!seen.add(row.id())) throw new IllegalArgumentException("Duplicate calendar event");
            JSONObject item = new JSONObject().put("id", row.id()).put("title", row.title()).put("start", row.start())
                    .put("end", row.end()).put("all_day", row.allDay()).put("timezone", row.timezone())
                    .put("location", row.location());
            if (row.series() != null) item.put("series", new JSONObject().put("rrule", row.series().rrule())
                    .put("exdates", new JSONArray(row.series().exdates())));
            rows.put(item);
        }
        return encode(enrollment, source.scope(), destination, rows, Kind.CALENDAR);
    }

    static Batch contacts(String enrollment, AndroidContactImportProvider.Source source,
                          AndroidContactImportProvider.Page page) throws JSONException, IOException {
        if (enrollment == null || !enrollment.matches("[0-9a-f]{64}") || source == null || page == null
                || page.rows().isEmpty() || page.rows().size() > AndroidContactImportProvider.PAGE_SIZE)
            throw new IllegalArgumentException("Invalid Android contact import selection");
        return contactRows(enrollment, source.scope(), page.rows());
    }

    static Batch contactRows(String enrollment, String scope, List<AndroidContactImportRecord.Row> records)
            throws JSONException, IOException {
        if (enrollment == null || !enrollment.matches("[0-9a-f]{64}")
                || scope == null || !scope.matches("contacts-[0-9a-f]{64}") || records.isEmpty()
                || records.size() > AndroidContactImportProvider.PAGE_SIZE)
            throw new IllegalArgumentException("Invalid Android contact import selection");
        JSONArray rows = new JSONArray();
        Set<String> seen = new HashSet<>();
        for (AndroidContactImportRecord.Row row : records) {
            if (!seen.add(row.id())) throw new IllegalArgumentException("Duplicate Android contact");
            rows.put(new JSONObject().put("id", row.id()).put("name", row.name())
                    .put("first_name", row.firstName()).put("last_name", row.lastName())
                    .put("phones", new JSONArray(row.phones())).put("emails", new JSONArray(row.emails()))
                    .put("birthday", row.birthday()));
        }
        return encode(enrollment, scope, "personal", rows, Kind.CONTACTS);
    }

    private static Batch encode(String enrollment, String scope, String target, JSONArray rows, Kind kind)
            throws JSONException, IOException {
        String body = new JSONObject().put("enrollment", enrollment).put("android_scope", scope)
                .put("office_scope", target).put("rows", rows).toString();
        // Keep space for the commit wrapper and the token so previewed data can be confirmed.
        if (body.getBytes(StandardCharsets.UTF_8).length > MAX_REQUEST_BYTES - 128)
            throw new IOException("Device import exceeds the request limit");
        return new Batch(body, rows.length(), kind);
    }

    static List<Target> targets(String cookie, String csrf, String userAgent) throws IOException, JSONException {
        return parseTargets(post(TARGETS_PATH, "", cookie, csrf, userAgent));
    }

    static List<Target> parseTargets(JSONObject value) throws JSONException {
        JSONArray array = value.getJSONArray("calendars");
        if (array.length() < 1 || array.length() > MAX_TARGETS) throw new JSONException("Invalid calendar destinations");
        List<Target> result = new ArrayList<>(array.length());
        Set<String> seen = new HashSet<>();
        for (int i = 0; i < array.length(); i++) {
            JSONObject item = array.getJSONObject(i);
            Object id = item.get("id"), label = item.get("label");
            if (!(id instanceof String key) || !key.matches("[a-z0-9][a-z0-9-]{0,62}") || !seen.add(key)
                    || !(label instanceof String name) || name.trim().isEmpty() || name.length() > 320)
                throw new JSONException("Invalid calendar destination");
            result.add(new Target(key, name));
        }
        return Collections.unmodifiableList(result);
    }

    static Review review(Batch batch, String cookie, String csrf, String userAgent) throws IOException, JSONException {
        return parseReview(post(batch.kind().reviewPath, batch.json(), cookie, csrf, userAgent), batch.count());
    }

    static Map<String, AndroidDeviceComparison.Row> compare(Batch batch, String cookie, String csrf, String userAgent)
            throws IOException, JSONException {
        return AndroidDeviceComparison.parse(post(batch.kind().comparePath, batch.json(), cookie, csrf, userAgent),
                batch.json(), batch.kind() == Kind.CONTACTS);
    }

    static EditApproval reviewEdit(Batch batch, List<String> expected, String cookie, String csrf, String userAgent)
            throws IOException, JSONException {
        requireSingleRecord(batch);
        return parseEdit(post(batch.kind().editPrefix + "-update-review", batch.json(), cookie, csrf, userAgent),
                expected, batch.kind() == Kind.CONTACTS);
    }

    static EditApproval parseEdit(JSONObject value, List<String> expected, boolean contacts) throws JSONException {
        Object token = value.get("review");
        List<String> fields = AndroidDeviceComparison.updateFields(value.getJSONArray("fields"), contacts);
        if (!(token instanceof String approval) || !validToken(approval) || !expected.equals(fields))
            throw new JSONException("Invalid Android edit review");
        return new EditApproval(approval, fields, contacts);
    }

    static void commitEdit(Batch batch, EditApproval review, String cookie, String csrf, String userAgent)
            throws IOException, JSONException {
        requireSingleRecord(batch);
        if (review.contacts() != (batch.kind() == Kind.CONTACTS))
            throw new IllegalArgumentException("Invalid Android edit source");
        String payload = new JSONObject().put("review", review.token()).put("batch", new JSONObject(batch.json()))
                .toString();
        verifyEditReceipt(post(batch.kind().editPrefix + "-update-commit", payload, cookie, csrf, userAgent), review);
    }

    static void verifyEditReceipt(JSONObject value, EditApproval review) throws JSONException {
        if (count(value, "updated", 1) != 1
                || !review.fields().equals(AndroidDeviceComparison.updateFields(value.getJSONArray("fields"), review.contacts())))
            throw new JSONException("Invalid Android edit receipt");
    }

    static BirthdayApproval reviewBirthday(Batch batch, boolean conflict, String cookie, String csrf, String userAgent)
            throws IOException, JSONException {
        requireLocalContact(batch);
        return parseBirthdayApproval(post(birthdayPath(conflict, "review"), batch.json(), cookie, csrf, userAgent));
    }

    static BirthdayApproval parseBirthdayApproval(JSONObject json) throws JSONException {
        Object token = json.get("review");
        if (!(token instanceof String approval) || !validToken(approval))
            throw new JSONException("Invalid Android birthday approval");
        return new BirthdayApproval(approval, parseBirthday(json));
    }

    static String parseBirthday(JSONObject json) throws JSONException {
        Object value = json.get("birthday");
        if (!(value instanceof String text) || text.isEmpty()) throw new JSONException("Invalid Android birthday value");
        try {
            return AndroidManagedContactsBirthdays.validate(text);
        } catch (IllegalArgumentException invalid) {
            throw new JSONException("Invalid Android birthday value");
        }
    }

    static void authorizeBirthday(Batch batch, BirthdayApproval approval, boolean conflict, String cookie, String csrf, String userAgent)
            throws IOException, JSONException {
        var request = birthdayRequest(batch, approval);
        var answer = post(birthdayPath(conflict, "authorize"), request.toString(), cookie, csrf, userAgent);
        if (!approval.birthday().equals(parseBirthday(answer))) throw new JSONException("Birthday review changed");
    }

    static void acknowledgeBirthday(Batch original, BirthdayApproval approval, Batch observed, boolean conflict,
                                    String cookie, String csrf, String userAgent) throws IOException, JSONException {
        requireLocalContact(observed);
        var request = birthdayRequest(original, approval);
        var observedRow = new JSONObject(observed.json()).getJSONArray("rows").getJSONObject(0);
        request.put("observed", observedRow);
        var answer = post(birthdayPath(conflict, "acknowledge"), request.toString(), cookie, csrf, userAgent);
        if (count(answer, "acknowledged", 1) != 1) throw new JSONException("Birthday update was not acknowledged");
    }

    private static String birthdayPath(boolean conflict, String step) {
        return (conflict ? "contact-birthday-conflict-export/" : "contact-birthday-export/") + step;
    }

    static BirthdayImportApproval reviewBirthdayConflictImport(Batch batch, String cookie, String csrf, String userAgent)
            throws IOException, JSONException {
        requireSingleRecord(batch);
        if (batch.kind() != Kind.CONTACTS) throw new IllegalArgumentException("Invalid Android contact source");
        return parseBirthdayConflictImport(post("contact-birthday-conflict-import/review", batch.json(),
                cookie, csrf, userAgent));
    }

    static BirthdayImportApproval parseBirthdayConflictImport(JSONObject answer) throws JSONException {
        return new BirthdayImportApproval(parseEdit(answer, List.of("birthday"), true), parseBirthday(answer));
    }

    static void commitBirthdayConflictImport(Batch batch, BirthdayImportApproval approval,
                                             String cookie, String csrf, String userAgent)
            throws IOException, JSONException {
        requireSingleRecord(batch);
        if (batch.kind() != Kind.CONTACTS) throw new IllegalArgumentException("Invalid Android contact source");
        String payload = new JSONObject().put("review", approval.edit().token())
                .put("batch", new JSONObject(batch.json())).toString();
        verifyEditReceipt(post("contact-birthday-conflict-import/commit", payload, cookie, csrf, userAgent),
                          approval.edit());
    }

    private static JSONObject birthdayRequest(Batch batch, BirthdayApproval approval) throws JSONException {
        requireLocalContact(batch);
        if (approval == null || !validToken(approval.token())) throw new IllegalArgumentException("Invalid approval");
        return new JSONObject().put("review", approval.token()).put("batch", new JSONObject(batch.json()));
    }

    private static void requireLocalContact(Batch batch) throws JSONException {
        requireSingleRecord(batch);
        if (batch.kind() != Kind.CONTACTS || !AndroidLocalBirthdayWriter.LOCAL_SCOPE.equals(
                new JSONObject(batch.json()).getString("android_scope")))
            throw new IllegalArgumentException("Not a local Android contact");
    }

    static ContactAdditionsApproval reviewContactAdditions(Batch batch, List<String> expected, String cookie,
                                                             String csrf, String userAgent) throws IOException, JSONException {
        requireLocalContact(batch);
        return parseContactAdditions(post("contact-details-export/review", batch.json(), cookie, csrf, userAgent), expected);
    }

    static ContactAdditionsApproval parseContactAdditions(JSONObject answer, List<String> expected) throws JSONException {
        Object token = answer.get("review");
        if (!(token instanceof String approval) || !validToken(approval) || answer.length() != 2)
            throw new JSONException("Invalid Android contact additions approval");
        var keys = new HashSet<String>();
        for (String field : expected) {
            String key = switch (field) {
                case "phones" -> "phone";
                case "emails" -> "email";
                default -> throw new JSONException("Unexpected contact addition field");
            };
            if (!keys.add(key)) throw new JSONException("Duplicate contact addition field");
        }
        return new ContactAdditionsApproval(approval, additionValues(answer, keys));
    }

    private static Map<String, String> additionValues(JSONObject answer, Set<String> keys) throws JSONException {
        var changes = answer.getJSONObject("additions");
        if (changes.length() != keys.size() || keys.isEmpty() || keys.size() > 2)
            throw new JSONException("Invalid Android contact addition fields");
        var result = new LinkedHashMap<String, String>();
        for (String key : keys) {
            int max = "phone".equals(key) ? 256 : "email".equals(key) ? 320 : 0;
            if (!(changes.get(key) instanceof String value) || value.isBlank()
                    || value.codePointCount(0, value.length()) > max || value.codePoints().anyMatch(cp ->
                            Character.isISOControl(cp) || Character.getType(cp) == Character.FORMAT
                            || Character.getType(cp) == Character.LINE_SEPARATOR
                            || Character.getType(cp) == Character.PARAGRAPH_SEPARATOR))
                throw new JSONException("Invalid Android contact addition value");
            result.put(key, value);
        }
        return Collections.unmodifiableMap(result);
    }

    static void authorizeContactAdditions(Batch batch, ContactAdditionsApproval approval, String cookie,
                                          String csrf, String userAgent) throws IOException, JSONException {
        var request = additionsRequest(batch, approval);
        var answer = post("contact-details-export/authorize", request.toString(), cookie, csrf, userAgent);
        if (answer.length() != 1 || !approval.additions().equals(additionValues(answer, approval.additions().keySet())))
            throw new JSONException("Android contact addition approval changed");
    }

    static void acknowledgeContactAdditions(Batch batch, ContactAdditionsApproval approval, Batch observed,
                                            String cookie, String csrf, String userAgent) throws IOException, JSONException {
        requireLocalContact(observed);
        var request = additionsRequest(batch, approval);
        request.put("observed", new JSONObject(observed.json()).getJSONArray("rows").getJSONObject(0));
        var answer = post("contact-details-export/acknowledge", request.toString(), cookie, csrf, userAgent);
        if (answer.length() != 1 || count(answer, "acknowledged", 1) != 1)
            throw new JSONException("Android contact additions were not acknowledged");
    }

    private static JSONObject additionsRequest(Batch batch, ContactAdditionsApproval approval) throws JSONException {
        requireLocalContact(batch);
        if (approval == null || !validToken(approval.token())) throw new IllegalArgumentException("Invalid approval");
        return new JSONObject().put("review", approval.token()).put("batch", new JSONObject(batch.json()));
    }

    static CalendarExportApproval reviewCalendarExport(Batch batch, List<String> expected, String cookie, String csrf,
                                                       String userAgent) throws IOException, JSONException {
        requireCalendarRecord(batch);
        var answer = post("calendar-local-export/review", batch.json(), cookie, csrf, userAgent);
        return parseCalendarExport(answer, expected);
    }

    static CalendarExportApproval parseCalendarExport(JSONObject json, List<String> expected) throws JSONException {
        Object token = json.get("review");
        if (!(token instanceof String approval) || !validToken(approval))
            throw new JSONException("Invalid Android appointment approval");
        return new CalendarExportApproval(approval, calendarExportFields(json, expected));
    }

    private static Map<String, String> calendarExportFields(JSONObject json, List<String> expected) throws JSONException {
        JSONObject changes = json.getJSONObject("changes");
        if (expected.isEmpty() || changes.length() != expected.size() || expected.size() > 4
                || new HashSet<>(expected).size() != expected.size()) throw new JSONException("Invalid calendar export fields");
        Map<String, String> fields = new LinkedHashMap<>();
        for (String field : expected) {
            Object value = changes.get(field);
            if (!(value instanceof String text) || !calendarExportField(field)
                    || ("title".equals(field) && text.isEmpty()) || !AndroidCalendarImportRecord.validText(text, 250))
                throw new JSONException("Invalid calendar export value");
            if ("start".equals(field) || "end".equals(field)) {
                try { AndroidCalendarImportRecord.parseUtc(text, text.length() == 10); }
                catch (IllegalArgumentException invalid) { throw new JSONException("Invalid Android appointment time"); }
            }
            fields.put(field, text);
        }
        return Collections.unmodifiableMap(fields);
    }

    static boolean calendarExportField(String field) {
        return "title".equals(field) || "location".equals(field) || "start".equals(field) || "end".equals(field);
    }

    static void authorizeCalendarExport(Batch batch, CalendarExportApproval approval, String cookie, String csrf,
                                        String userAgent) throws IOException, JSONException {
        var request = calendarExportRequest(batch, approval);
        var answer = post("calendar-local-export/authorize", request.toString(), cookie, csrf, userAgent);
        List<String> expected = new ArrayList<>(approval.changes().keySet());
        if (!approval.changes().equals(calendarExportFields(answer, expected)))
            throw new JSONException("Calendar review changed");
    }

    static void acknowledgeCalendarExport(Batch original, CalendarExportApproval approval, Batch observed,
                                           String cookie, String csrf, String userAgent) throws IOException, JSONException {
        requireCalendarRecord(observed);
        var request = calendarExportRequest(original, approval);
        request.put("observed", new JSONObject(observed.json()).getJSONArray("rows").getJSONObject(0));
        var answer = post("calendar-local-export/acknowledge", request.toString(), cookie, csrf, userAgent);
        if (count(answer, "acknowledged", 1) != 1) throw new JSONException("Calendar change was not acknowledged");
    }

    private static JSONObject calendarExportRequest(Batch batch, CalendarExportApproval approval) throws JSONException {
        requireCalendarRecord(batch);
        if (approval == null || !validToken(approval.token())) throw new IllegalArgumentException("Invalid approval");
        return new JSONObject().put("review", approval.token()).put("batch", new JSONObject(batch.json()));
    }

    private static void requireCalendarRecord(Batch batch) {
        requireSingleRecord(batch);
        if (batch.kind() != Kind.CALENDAR) throw new IllegalArgumentException("Not a local Android appointment");
    }

    static String reviewCommon(Batch batch, String cookie, String csrf, String userAgent) throws IOException, JSONException {
        requireSingleRecord(batch);
        JSONObject answer = post(batch.kind().editPrefix + "-common/review", batch.json(), cookie, csrf, userAgent);
        Object value = answer.get("review");
        if (!(value instanceof String approval) || !validToken(approval)) throw new JSONException("Invalid common state approval");
        return approval;
    }

    static void confirmCommon(Batch batch, String approval, String cookie, String csrf, String userAgent)
            throws IOException, JSONException {
        requireSingleRecord(batch);
        if (!validToken(approval)) throw new IllegalArgumentException("Invalid common state approval");
        var request = new JSONObject().put("review", approval).put("batch", new JSONObject(batch.json()));
        var answer = post(batch.kind().editPrefix + "-common/commit", request.toString(), cookie, csrf, userAgent);
        if (count(answer, "acknowledged", 1) != 1) throw new JSONException("Common state was not acknowledged");
    }

    private static void requireSingleRecord(Batch batch) {
        if (batch.count() != 1) throw new IllegalArgumentException("Select one Android record");
    }

    static Receipt commit(Batch unchanged, Review review, String cookie, String csrf, String userAgent)
            throws IOException, JSONException {
        if (review == null || !validToken(review.token()) || review.fresh() <= 0
                || review.fresh() + review.linked() != unchanged.count())
            throw new IllegalArgumentException("No valid device import approval");
        String payload = new JSONObject().put("review", review.token()).put("batch", new JSONObject(unchanged.json()))
                .toString();
        return parseReceipt(post(unchanged.kind().commitPath, payload, cookie, csrf, userAgent), review, unchanged.count());
    }

    static Review parseReview(JSONObject value, int expected) throws JSONException {
        String token = value.getString("review");
        String target = value.getString("target");
        int fresh = count(value, "new", expected);
        int linked = count(value, "linked", expected);
        if (!validToken(token) || target.length() > 320 || target.trim().isEmpty() || fresh + linked != expected)
            throw new JSONException("Invalid calendar review result");
        return new Review(token, target, fresh, linked);
    }

    static Receipt parseReceipt(JSONObject value, Review review, int expected) throws JSONException {
        int created = count(value, "created", expected);
        int unchanged = count(value, "unchanged", expected);
        if (created != review.fresh() || unchanged != review.linked() || created + unchanged != expected)
            throw new JSONException("Invalid calendar commit result");
        return new Receipt(created, unchanged);
    }

    private static boolean validToken(String token) {
        return token != null && token.matches("[1-9][0-9]{0,14}\\.[a-f0-9]{64}");
    }

    private static int count(JSONObject json, String name, int maximum) throws JSONException {
        Object field = json.get(name);
        if (!(field instanceof Integer) || (int) field < 0 || (int) field > maximum)
            throw new JSONException("Invalid calendar result count");
        return (int) field;
    }

    private static JSONObject post(String path, String json, String cookie, String csrf, String userAgent)
            throws IOException, JSONException {
        if (cookie == null || cookie.isEmpty() || !AndroidDeviceSourcePreview.isCsrf(csrf)
                || userAgent == null || userAgent.isEmpty()) throw new IllegalArgumentException("Missing local session");
        byte[] body = json.getBytes(StandardCharsets.UTF_8);
        if (body.length > MAX_REQUEST_BYTES) throw new IOException("Device import request is too large");
        HttpURLConnection connection = (HttpURLConnection) new URL(AndroidDeviceSourcePreview.PAGE + path)
                .openConnection(Proxy.NO_PROXY);
        try {
            connection.setInstanceFollowRedirects(false);
            connection.setUseCaches(false);
            connection.setRequestMethod("POST");
            connection.setConnectTimeout(2000);
            connection.setReadTimeout(3000);
            connection.setRequestProperty("Cookie", cookie);
            connection.setRequestProperty("X-CSRF-Token", csrf);
            connection.setRequestProperty("User-Agent", userAgent);
            connection.setRequestProperty("Content-Type", "application/json");
            connection.setRequestProperty("Accept", "application/json");
            connection.setDoOutput(true);
            connection.setFixedLengthStreamingMode(body.length);
            try (var write = connection.getOutputStream()) {
                write.write(body);
            }
            int status = connection.getResponseCode();
            if (status != 200) throw new Rejected(status);
            String contentType = connection.getContentType();
            if (contentType == null || !contentType.split(";", 2)[0].trim().equalsIgnoreCase("application/json"))
                throw new IOException("Unexpected device import response type");
            try (var read = connection.getInputStream(); var output = new ByteArrayOutputStream()) {
                int maxResponse = TARGETS_PATH.equals(path) ? MAX_TARGET_RESPONSE_BYTES
                        : path.startsWith("compare/") ? MAX_COMPARE_RESPONSE_BYTES : MAX_RESPONSE_BYTES;
                byte[] buffer = new byte[512];
                for (int n; (n = read.read(buffer)) != -1; ) {
                    if (output.size() + n > maxResponse) throw new IOException("Device import response is too large");
                    output.write(buffer, 0, n);
                }
                return new JSONObject(new String(output.toByteArray(), StandardCharsets.UTF_8));
            }
        } finally {
            connection.disconnect();
        }
    }
}
