package de.simpleoffice4me.android;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.os.CancellationSignal;
import android.os.Handler;
import android.os.Looper;
import android.view.WindowManager;
import android.webkit.CookieManager;

import java.io.IOException;
import java.security.SecureRandom;
import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.List;
import java.util.Locale;
import java.util.TimeZone;
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.RejectedExecutionException;
import java.util.concurrent.ThreadPoolExecutor;
import java.util.concurrent.TimeUnit;
import java.util.function.BooleanSupplier;
import java.util.function.Consumer;
import java.util.function.IntConsumer;

/** Native-only flow; Android values, user selections and approval tokens never enter the WebView. */
final class AndroidCalendarImportFlow {
    private static final long DAY_MS = 86_400_000L;
    private static final String ENROLLMENT = "calendar_import_enrollment";
    private final Activity activity;
    private final SharedPreferences preferences;
    private final AndroidCalendarImportProvider provider;
    private final Handler main = new Handler(Looper.getMainLooper());
    private final ThreadPoolExecutor worker = new ThreadPoolExecutor(1, 1, 0, TimeUnit.MILLISECONDS,
            new ArrayBlockingQueue<>(1));
    private volatile Journey active;
    private AlertDialog dialog;
    private volatile CancellationSignal pending;

    record Session(String cookie, String csrf, String userAgent, boolean en, BooleanSupplier current, Runnable release) {}
    private record Journey(Session session) {}
    private record Options(List<AndroidCalendarImportProvider.Source> sources, List<AndroidCalendarImportClient.Target> targets) {}
    private record Selection(AndroidCalendarImportProvider.Source source, AndroidCalendarImportClient.Target target,
                             long start, long end, long after) {}
    private record Confirmation(AndroidCalendarImportProvider.Page page, AndroidCalendarImportClient.Batch batch,
                                AndroidCalendarImportClient.Review review, String enrollment) {}

    private interface Load<T> {
        T run(CancellationSignal signal) throws Exception;
    }

    AndroidCalendarImportFlow(Activity activity, SharedPreferences preferences) {
        this.activity = activity;
        this.preferences = preferences;
        provider = new AndroidCalendarImportProvider(activity.getContentResolver());
    }

    void open(Session session) {
        closeFlow();
        Journey journey = new Journey(session);
        active = journey;
        load(journey, false, signal -> {
            checkWorker(journey, signal);
            var targets = AndroidCalendarImportClient.targets(session.cookie, session.csrf, session.userAgent);
            checkWorker(journey, signal);
            return new Options(provider.sources(signal), targets);
        }, options -> sourcePicker(journey, options));
    }

    private void sourcePicker(Journey journey, Options options) {
        if (options.sources.isEmpty()) {
            finish(journey, msg(journey, "No visible Android calendar can be imported.",
                    "Kein sichtbarer Android-Kalender kann importiert werden."));
            return;
        }
        String[] labels = new String[options.sources.size()];
        for (int i = 0; i < labels.length; i++) {
            var source = options.sources.get(i);
            labels[i] = source.label() + " · #" + source.id();
        }
        choose(journey, msg(journey, "Choose an Android calendar", "Android-Kalender auswählen"), labels, index -> {
            var source = options.sources.get(index);
            var targets = options.targets;
            String[] names = new String[targets.size()];
            for (int i = 0; i < names.length; i++) names[i] = targets.get(i).label();
            choose(journey, msg(journey, "Choose your SimpleOffice calendar", "Eigenen SimpleOffice-Kalender auswählen"),
                    names, target -> rangePicker(journey, source, targets.get(target)));
        });
    }

    private void rangePicker(Journey journey, AndroidCalendarImportProvider.Source source,
                             AndroidCalendarImportClient.Target target) {
        long today = System.currentTimeMillis() / DAY_MS * DAY_MS;
        choose(journey, msg(journey, "Event starts within (UTC)", "Termin beginnt im Zeitraum (UTC)"),
                new String[]{msg(journey, "Next 30 days", "Nächste 30 Tage"),
                        msg(journey, "Last 30 days through today", "Letzte 30 Tage bis einschließlich heute"),
                        msg(journey, "One year from today", "Ein Jahr ab heute")}, index -> {
            long start = index == 1 ? today - 30 * DAY_MS : today;
            long end = today + (index == 1 ? DAY_MS : (index == 2 ? 365 : 30) * DAY_MS);
            preview(journey, new Selection(source, target, start, end, 0));
        });
    }

    private void preview(Journey journey, Selection selection) {
        Session s = journey.session;
        load(journey, false, signal -> {
            var page = readPage(journey, selection, signal);
            if (page.rows().isEmpty()) return new Confirmation(page, null, null, "");
            String enrollment = enrollment();
            var batch = AndroidCalendarImportClient.batch(enrollment, selection.source, selection.target.id(), page);
            checkWorker(journey, signal);
            var review = AndroidCalendarImportClient.review(batch, s.cookie, s.csrf, s.userAgent);
            return new Confirmation(page, batch, review, enrollment);
        }, confirmation -> showPreview(journey, selection, confirmation));
    }

    private AndroidCalendarImportProvider.Page readPage(Journey journey, Selection selection, CancellationSignal signal) {
        checkWorker(journey, signal);
        return provider.read(selection.source, selection.after, selection.start, selection.end, signal);
    }

    private void showPreview(Journey journey, Selection selection, Confirmation result) {
        var page = result.page;
        var review = result.review;
        StringBuilder text = new StringBuilder(selection.source.label()).append("\n→ ")
                .append(selection.target.label()).append("\n")
                .append(day(selection.start)).append(" – ").append(day(selection.end - DAY_MS)).append(" UTC\n\n")
                .append(msg(journey, "Only new events are copied. Linked events and Android data stay unchanged.",
                        "Nur neue Termine werden kopiert. Bereits verknüpfte Termine und Android-Daten bleiben unverändert."))
                .append("\n")
                .append(msg(journey, "No invitations, notes or reminders are copied.",
                        "Einladungen, Notizen und Erinnerungen werden nicht kopiert."))
                .append("\n")
                .append(msg(journey, "Unsupported or cancelled rows skipped: ", "Nicht unterstützte oder abgesagte Einträge übersprungen: "))
                .append(page.skipped());
        if (review != null) {
            text.append("\n").append(msg(journey, "New: ", "Neu: ")).append(review.fresh())
                    .append(" · ").append(msg(journey, "Already linked: ", "Bereits verknüpft: ")).append(review.linked());
            for (var row : page.rows()) {
                text.append("\n").append(row.start()).append(" · ")
                        .append(AndroidDeviceSourcePreview.safeText(row.title(), "Termin"));
            }
        }
        if (page.more()) text.append("\n\n").append(msg(journey, "More rows remain in this range.",
                "In diesem Zeitraum gibt es weitere Einträge."));
        var dialog = builder(journey).setTitle(msg(journey, "Review calendar import", "Kalenderimport prüfen"))
                .setMessage(text.toString());
        if (review != null && review.fresh() > 0) {
            dialog.setPositiveButton(msg(journey, "Import new events", "Neue Termine übernehmen"),
                    (ignored, which) -> commit(journey, selection, result));
        } else if (page.more()) {
            dialog.setPositiveButton(msg(journey, "Next page", "Nächste Seite"),
                    (ignored, which) -> next(journey, selection, page.after()));
        }
        show(journey, dialog);
    }

    private void commit(Journey journey, Selection selection, Confirmation approved) {
        Session s = journey.session;
        load(journey, true, signal -> {
            var fresh = readPage(journey, selection, signal);
            if (!fresh.equals(approved.page)) return null;
            var unchanged = AndroidCalendarImportClient.batch(approved.enrollment, selection.source,
                    selection.target.id(), fresh);
            if (!unchanged.equals(approved.batch)) return null;
            checkWorker(journey, signal);
            return AndroidCalendarImportClient.commit(unchanged, approved.review, s.cookie, s.csrf, s.userAgent);
        }, receipt -> {
            if (receipt == null) {
                finish(journey, msg(journey, "The Android data changed. Open a new preview.",
                        "Die Android-Daten haben sich geändert. Öffne eine neue Vorschau."));
                return;
            }
            var completed = builder(journey).setTitle(msg(journey, "Calendar import complete", "Kalenderimport abgeschlossen"))
                    .setMessage(msg(journey, "Created: ", "Übernommen: ") + receipt.created());
            if (approved.page.more()) completed.setPositiveButton(msg(journey, "Next page", "Nächste Seite"),
                    (ignored, which) -> next(journey, selection, approved.page.after()));
            show(journey, completed);
        });
    }

    private void next(Journey journey, Selection from, long after) {
        preview(journey, new Selection(from.source, from.target, from.start, from.end, after));
    }

    private void checkWorker(Journey journey, CancellationSignal signal) {
        requirePending(journey, signal);
        if (activity.checkSelfPermission(Manifest.permission.READ_CALENDAR) != PackageManager.PERMISSION_GRANTED
                || !journey.session.cookie.equals(CookieManager.getInstance().getCookie(AndroidDeviceSourcePreview.PAGE)))
            throw new SecurityException("Calendar authorization changed");
        requirePending(journey, signal);
    }

    private void requirePending(Journey journey, CancellationSignal signal) {
        signal.throwIfCanceled();
        if (active != journey || pending != signal) throw new SecurityException("Calendar preview was cancelled");
    }

    private <T> void load(Journey journey, boolean commit, Load<T> task, Consumer<T> done) {
        if (!current(journey)) return;
        CancellationSignal signal = new CancellationSignal();
        pending = signal;
        show(journey, builder(journey).setTitle(msg(journey, "Calendar import", "Kalenderimport")).setMessage(
                commit ? msg(journey, "Checking the data again. A submitted import may finish if you leave.",
                        "Die Daten werden erneut geprüft. Ein bereits gesendeter Import kann beim Verlassen noch fertig werden.")
                        : msg(journey, "Loading calendar data …", "Kalenderdaten werden geladen …")));
        main.postDelayed(() -> {
            if (pending == signal && current(journey)) finish(journey, errorText(journey, commit, null));
        }, 12_000);
        try {
            worker.execute(() -> {
                try {
                    T value = task.run(signal);
                    main.post(() -> {
                        if (pending != signal || !current(journey)) return;
                        pending = null;
                        done.accept(value);
                    });
                } catch (Exception failure) {
                    main.post(() -> {
                        if (pending != signal || !current(journey)) return;
                        pending = null;
                        finish(journey, errorText(journey, commit, failure));
                    });
                }
            });
        } catch (RejectedExecutionException busy) {
            finish(journey, errorText(journey, commit, busy));
        }
    }

    private String errorText(Journey journey, boolean commit, Exception failure) {
        if (failure instanceof AndroidCalendarImportClient.Rejected rejected) {
            if (rejected.status == 409) return msg(journey, "This preview is no longer valid. Open a new one.",
                    "Diese Vorschau ist nicht mehr gültig. Öffne eine neue.");
            if (rejected.status == 413) return msg(journey, "This selection is too large to import.",
                    "Diese Auswahl ist zu groß für den Import.");
        }
        if (!commit && (failure instanceof SecurityException
                || failure instanceof AndroidCalendarImportClient.Rejected r && r.status == 403))
            return msg(journey, "Calendar access is no longer available.", "Der Kalenderzugriff ist nicht mehr verfügbar.");
        return commit ? msg(journey, "Import not confirmed. Check the target calendar before trying again.",
                "Import nicht bestätigt. Prüfe den Zielkalender, bevor du es erneut versuchst.")
                : msg(journey, "Could not load a calendar preview.", "Die Kalendervorschau konnte nicht geladen werden.");
    }

    private boolean current(Journey journey) {
        if (active != journey) return false;
        if (journey.session.current.getAsBoolean()) return true;
        closeFlow();
        return false;
    }

    private AlertDialog.Builder builder(Journey journey) {
        return new AlertDialog.Builder(activity)
                .setNegativeButton(msg(journey, "Close", "Schließen"), (ignored, which) -> closeFlow());
    }

    private void choose(Journey journey, String title, String[] choices, IntConsumer pick) {
        show(journey, builder(journey).setTitle(title).setItems(choices, (ignored, index) -> {
            if (current(journey)) pick.accept(index);
        }));
    }

    private void finish(Journey journey, String text) {
        cancelPending();
        show(journey, builder(journey).setTitle(msg(journey, "Calendar import", "Kalenderimport")).setMessage(text));
    }

    private void show(Journey journey, AlertDialog.Builder builder) {
        if (!current(journey)) return;
        if (dialog != null) dialog.dismiss();
        AlertDialog owned = builder.create();
        owned.setOnCancelListener(ignored -> { if (dialog == owned) closeFlow(); });
        if (owned.getWindow() != null) owned.getWindow().addFlags(WindowManager.LayoutParams.FLAG_SECURE);
        dialog = owned;
        owned.show();
    }

    private static String day(long value) {
        var format = new SimpleDateFormat("yyyy-MM-dd", Locale.ROOT);
        format.setTimeZone(TimeZone.getTimeZone("UTC"));
        return format.format(new Date(value));
    }

    private static String msg(Journey journey, String english, String german) {
        return journey.session.en ? english : german;
    }

    private synchronized String enrollment() throws IOException {
        String known = preferences.getString(ENROLLMENT, null);
        if (known != null) {
            if (!known.matches("[a-f0-9]{64}")) throw new IOException("Invalid calendar enrollment");
            return known;
        }
        byte[] bytes = new byte[32];
        new SecureRandom().nextBytes(bytes);
        StringBuilder id = new StringBuilder(64);
        for (byte value : bytes) {
            id.append(Character.forDigit((value & 0xFF) >>> 4, 16));
            id.append(Character.forDigit(value & 0xF, 16));
        }
        String created = id.toString();
        if (!preferences.edit().putString(ENROLLMENT, created).commit())
            throw new IOException("Could not save calendar enrollment");
        return created;
    }

    private void cancelPending() {
        CancellationSignal old = pending;
        pending = null;
        if (old != null) new Thread(old::cancel, "calendar-import-cancel").start();
    }

    void closeFlow() {
        Journey journey = active;
        active = null;
        cancelPending();
        if (dialog != null) dialog.dismiss();
        dialog = null;
        if (journey != null) journey.session.release.run();
    }

    void shutdown() {
        closeFlow();
        worker.shutdownNow();
    }
}
