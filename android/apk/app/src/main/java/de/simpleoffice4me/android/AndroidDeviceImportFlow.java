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
import java.util.ArrayList;
import java.util.Collections;
import java.util.Date;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.TimeZone;
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.RejectedExecutionException;
import java.util.concurrent.ThreadPoolExecutor;
import java.util.concurrent.TimeUnit;
import java.util.function.BooleanSupplier;
import java.util.function.Consumer;
import java.util.function.IntConsumer;

/** Native-only flow; Android values, user selections and approval tokens never enter the WebView. */
final class AndroidDeviceImportFlow {
    private static final long DAY_MS = 86_400_000L;
    private final Activity activity;
    private final SharedPreferences preferences;
    private final AndroidCalendarImportProvider provider;
    private final AndroidContactImportProvider contacts;
    private final Handler main = new Handler(Looper.getMainLooper());
    private final ThreadPoolExecutor worker = new ThreadPoolExecutor(1, 1, 0, TimeUnit.MILLISECONDS,
            new ArrayBlockingQueue<>(1));
    private volatile Journey active;
    private AlertDialog dialog;
    private volatile CancellationSignal pending;

    record Session(AndroidDeviceSourcePreview.Source source, String cookie, String csrf, String userAgent,
                   boolean en, BooleanSupplier current, Runnable release, Runnable requestSourceWrite) {}
    private record Journey(Session session) {}
    private record Options(List<AndroidCalendarImportProvider.Source> sources, List<AndroidDeviceImportClient.Target> targets) {}
    private record Selection(AndroidCalendarImportProvider.Source source, AndroidDeviceImportClient.Target target,
                             long start, long end, long after) {}
    private record Confirmation(AndroidCalendarImportProvider.Page page, AndroidDeviceImportClient.Batch batch,
                                Reviewed reviewed, String enrollment, boolean localOwner) {}
    private record ContactSelection(AndroidContactImportProvider.Source source, long after) {}
    private record ContactConfirmation(AndroidContactImportProvider.Page page, AndroidDeviceImportClient.Batch batch,
                                       Reviewed reviewed, String enrollment) {}

    private record DeviceEdit<T>(T row, String enrollment, AndroidDeviceImportClient.Batch batch,
                                 AndroidDeviceImportClient.EditApproval approval) {}

    private record BirthdayEdit(AndroidContactImportRecord.Row row, String enrollment,
                                AndroidDeviceImportClient.Batch batch, AndroidDeviceImportClient.BirthdayApproval approval, boolean conflict) {}
    private record ContactAdditionsEdit(AndroidContactImportRecord.Row row, String enrollment,
            AndroidDeviceImportClient.Batch batch, AndroidDeviceImportClient.ContactAdditionsApproval approval) {}

    private record BirthdayConflictEdit(AndroidContactImportRecord.Row row, String enrollment,
            AndroidDeviceImportClient.Batch batch, AndroidDeviceImportClient.BirthdayImportApproval approval) {}

    private record CalendarExportEdit(AndroidCalendarImportRecord.Row row, String enrollment,
                                       AndroidDeviceImportClient.Batch batch,
                                       AndroidDeviceImportClient.CalendarExportApproval approval) {}

    private static final class AndroidWriteUnconfirmed extends IOException {
        AndroidWriteUnconfirmed(Exception cause) { super("Android write has no verified receipt", cause); }
    }

    private record Reviewed(AndroidDeviceImportClient.Review importReview,
                            Map<String, AndroidDeviceComparison.Row> comparison) {}

    private interface Load<T> {
        T run(CancellationSignal signal) throws Exception;
    }

    AndroidDeviceImportFlow(Activity activity, SharedPreferences preferences) {
        this.activity = activity;
        this.preferences = preferences;
        provider = new AndroidCalendarImportProvider(activity.getContentResolver());
        contacts = new AndroidContactImportProvider(activity.getContentResolver(), activity.getApplicationContext());
    }

    void open(Session session) {
        closeFlow();
        Journey journey = new Journey(session);
        active = journey;
        if (session.source == AndroidDeviceSourcePreview.Source.CONTACTS) {
            load(journey, false, signal -> {
                checkWorker(journey, signal);
                return contacts.sources(signal);
            }, sources -> contactPicker(journey, sources));
            return;
        }
        load(journey, false, signal -> {
            checkWorker(journey, signal);
            var targets = AndroidDeviceImportClient.targets(session.cookie, session.csrf, session.userAgent);
            checkWorker(journey, signal);
            return new Options(provider.sources(signal), targets);
        }, options -> sourcePicker(journey, options));
    }

    private void contactPicker(Journey journey, List<AndroidContactImportProvider.Source> sources) {
        if (sources.isEmpty()) {
            finish(journey, msg(journey, "No Android contact account can be imported.",
                    "Kein Android-Kontaktkonto kann importiert werden."));
            return;
        }
        String[] labels = new String[sources.size()];
        for (int i = 0; i < labels.length; i++) {
            var source = sources.get(i);
            String category = switch (source.kind()) {
                case DEVICE_ACCOUNT_FREE, DEVICE_PLATFORM_LOCAL -> msg(journey, "On device", "Auf dem Gerät");
                case EXTERNAL_ACCOUNT -> msg(journey, "Android account", "Android-Konto");
            };
            labels[i] = category + " · " + source.label() + " · #" +
                    source.scope().substring("contacts-".length(), "contacts-".length() + 6);
        }
        choose(journey, msg(journey, "Choose an Android contact account", "Android-Kontaktkonto auswählen"),
                labels, index -> contactPreview(journey, new ContactSelection(sources.get(index), 0)));
    }

    private void contactPreview(Journey journey, ContactSelection selection) {
        Session s = journey.session;
        load(journey, false, signal -> {
            checkWorker(journey, signal);
            var page = contacts.read(selection.source, selection.after, signal);
            String enrollment = enrollment(s.source);
            if (page.rows().isEmpty()) return new ContactConfirmation(page, null, null, enrollment);
            var batch = AndroidDeviceImportClient.contacts(enrollment, selection.source, page);
            checkWorker(journey, signal);
            return new ContactConfirmation(page, batch, review(journey, signal, batch), enrollment);
        }, result -> showContactPreview(journey, selection, result));
    }

    private void showContactPreview(Journey journey, ContactSelection selection, ContactConfirmation result) {
        var page = result.page;
        var review = result.reviewed == null ? null : result.reviewed.importReview;
        var text = new StringBuilder(selection.source.label()).append("\n→ ")
                .append(msg(journey, "Your SimpleOffice address book", "Dein SimpleOffice-Adressbuch"))
                .append("\n\n").append(msg(journey, "Import creates new contacts only. Android data stays unchanged.",
                        "Nur neue Kontakte werden beim Import angelegt. Android-Daten bleiben unverändert."))
                .append("\n").append(msg(journey, "Imports names, phone numbers, emails and one unambiguous birthday only. No addresses, photos, notes or organisations.",
                        "Importiert nur Namen, Telefonnummern, E-Mail-Adressen und einen eindeutigen Geburtstag. Keine Adressen, Fotos, Notizen oder Organisationen."))
                .append("\n").append(msg(journey, "Confirm contact updates or resolve a birthday conflict under Review updates.",
                        "Kontaktdaten bestätigen oder einen Geburtstagskonflikt lösen: Änderungen prüfen."))
                .append("\n").append(msg(journey, "Skipped: ", "Übersprungen: ")).append(page.skipped())
                .append(" · ").append(msg(journey, "Conflicting birthdays: ", "Widersprüchliche Geburtstage: "))
                .append(page.birthdayConflicts());
        if (selection.source.kind() == AndroidContactImportProvider.SourceKind.DEVICE_PLATFORM_LOCAL) {
            text.append("\n\n").append(msg(journey, "Android stores this address book locally. Returning edits to this device account is not supported yet.",
                    "Android speichert dieses Adressbuch auf dem Gerät. Änderungen können noch nicht in dieses Gerätekonto zurückgeschrieben werden."));
        }
        if (review != null) {
            text.append("\n").append(msg(journey, "New: ", "Neu: ")).append(review.fresh())
                    .append(" · ").append(msg(journey, "Already linked: ", "Bereits verknüpft: ")).append(review.linked());
            for (var row : page.rows()) {
                text.append("\n").append(contactLabel(journey, row));
                AndroidDeviceComparison.append(text, result.reviewed.comparison.get(row.id()), journey.session.en);
            }
        }
        if (page.more()) text.append("\n\n").append(msg(journey, "More contacts remain.", "Es gibt weitere Kontakte."));
        var preview = builder(journey).setTitle(msg(journey, "Review contact import", "Kontaktimport prüfen"))
                .setMessage(text.toString());
        if (page.more()) {
            preview.setPositiveButton(msg(journey, "Import options", "Importoptionen"),
                    (ignored, which) -> contactImportOptions(journey, selection, result));
        } else if (review != null && review.fresh() > 0) {
            preview.setPositiveButton(msg(journey, "Import new contacts", "Neue Kontakte übernehmen"),
                    (ignored, which) -> commitContacts(journey, selection, result));
        }
        List<AndroidContactImportRecord.Row> eligible = new ArrayList<>();
        List<AndroidContactImportRecord.Row> onAndroid = new ArrayList<>();
        List<AndroidContactImportRecord.Row> common = new ArrayList<>();
        List<AndroidContactImportRecord.Row> conflicts = new ArrayList<>();
        if (result.reviewed != null) {
            for (var row : page.rows()) {
                var comparison = result.reviewed.comparison.get(row.id());
                if (AndroidDeviceComparison.canUpdate(comparison, true)) eligible.add(row);
                if (canExportBirthday(selection, row, comparison) || AndroidLocalContactAdditions.canOffer(selection.source.scope(), comparison))
                    onAndroid.add(row);
                if (needsCommon(comparison)) common.add(row);
                if (comparison != null && "birthday-conflict".equals(comparison.state())) conflicts.add(row);
            }
        }
        if (!eligible.isEmpty() || !onAndroid.isEmpty() || !common.isEmpty() || !conflicts.isEmpty()) preview.setNeutralButton(
                msg(journey, "Review updates", "Änderungen prüfen"),
                (ignored, which) -> chooseDirection(journey,
                        eligible.isEmpty() ? null : () -> chooseContactUpdate(journey, selection, result, eligible),
                        onAndroid.isEmpty() ? null : () -> chooseLocalContactWrite(journey, selection, result, onAndroid),
                        common.isEmpty() ? null : () -> chooseCommonContact(journey, selection, result, common),
                        conflicts.isEmpty() ? null : () -> chooseBirthdayConflict(journey, selection, result, conflicts)));
        show(journey, preview);
    }

    private static boolean canExportBirthday(ContactSelection selection, AndroidContactImportRecord.Row row,
                                             AndroidDeviceComparison.Row comparison) {
        return AndroidLocalBirthdayWriter.LOCAL_SCOPE.equals(selection.source.scope()) && !row.birthday().isEmpty()
                && comparison != null && "export".equals(comparison.state())
                && Collections.singletonList("birthday").equals(comparison.toAndroid());
    }

    private static boolean needsCommon(AndroidDeviceComparison.Row row) {
        return row != null && "confirm-common".equals(row.state());
    }

    private void chooseDirection(Journey journey, Runnable office, Runnable android, Runnable common) {
        chooseDirection(journey, office, android, common, null);
    }

    private void chooseDirection(Journey journey, Runnable office, Runnable android, Runnable common, Runnable conflict) {
        List<Runnable> actions = new ArrayList<>();
        List<String> labels = new ArrayList<>();
        if (office != null) { labels.add("Android → SimpleOffice"); actions.add(office); }
        if (android != null) { labels.add("SimpleOffice → Android"); actions.add(android); }
        if (common != null) {
            labels.add(msg(journey, "Confirm common state", "Abgleichstand bestätigen"));
            actions.add(common);
        }
        if (conflict != null) {
            labels.add(msg(journey, "Resolve birthday conflict", "Geburtstagskonflikt lösen"));
            actions.add(conflict);
        }
        if (actions.size() == 1) actions.get(0).run();
        else if (!actions.isEmpty()) choose(journey, msg(journey, "Choose an action", "Aktion auswählen"),
                labels.toArray(new String[0]), index -> actions.get(index).run());
    }

    private void chooseCommonContact(Journey journey, ContactSelection selection, ContactConfirmation page,
                                     List<AndroidContactImportRecord.Row> rows) {
        String[] names = new String[rows.size()];
        for (int i = 0; i < names.length; i++) names[i] = contactLabel(journey, rows.get(i));
        choose(journey, msg(journey, "Choose one linked contact", "Einen verknüpften Kontakt auswählen"),
                names, index -> {
            var row = rows.get(index);
            reviewCommon(journey, contactLabel(journey, row),
                    signal -> contactEditBatch(journey, signal, selection, row, page.enrollment),
                    () -> contactPreview(journey, selection));
        });
    }

    private void reviewCommon(Journey journey, String label, Load<AndroidDeviceImportClient.Batch> currentBatch,
                              Runnable refresh) {
        Session s = journey.session;
        load(journey, false, signal -> {
            var batch = currentBatch.run(signal);
            var approval = AndroidDeviceImportClient.reviewCommon(batch, s.cookie, s.csrf, s.userAgent);
            checkWorker(journey, signal);
            return new CommonApproval(batch, approval);
        }, review -> show(journey, builder(journey)
                .setTitle(msg(journey, "Confirm common state", "Abgleichstand bestätigen"))
                .setMessage(label + "\n\n" + msg(journey,
                        "Both sides match. Save this as the comparison basis; neither record's values change.",
                        "Beide Seiten stimmen überein. Bestätige diesen Stand für spätere Vergleiche. Die Werte ändern sich nicht."))
                .setPositiveButton(msg(journey, "Confirm state", "Stand bestätigen"), (ignored, which) ->
                        commitCommon(journey, currentBatch, review, refresh))));
    }

    private record CommonApproval(AndroidDeviceImportClient.Batch batch, String token) {}

    private void commitCommon(Journey journey, Load<AndroidDeviceImportClient.Batch> currentBatch,
                              CommonApproval review, Runnable refresh) {
        Session s = journey.session;
        load(journey, true, signal -> {
            var batch = currentBatch.run(signal);
            if (!batch.equals(review.batch)) throw new AndroidDeviceImportClient.Rejected(409);
            checkWorker(journey, signal);
            AndroidDeviceImportClient.confirmCommon(batch, review.token, s.cookie, s.csrf, s.userAgent);
            return true;
        }, accepted -> refresh.run());
    }

    private void chooseBirthdayConflict(Journey journey, ContactSelection selection, ContactConfirmation page,
                                        List<AndroidContactImportRecord.Row> rows) {
        String[] names = new String[rows.size()];
        for (int i = 0; i < names.length; i++) names[i] = contactLabel(journey, rows.get(i));
        choose(journey, msg(journey, "Choose one linked contact", "Einen verknüpften Kontakt auswählen"),
                names, index -> {
            var row = rows.get(index);
            var expectedOffice = page.reviewed.comparison.get(row.id()).conflicts().get(0).office();
            Session s = journey.session;
            load(journey, false, signal -> {
                var batch = contactEditBatch(journey, signal, selection, row, page.enrollment);
                var approval = AndroidDeviceImportClient.reviewBirthdayConflictImport(batch, s.cookie, s.csrf, s.userAgent);
                if (!expectedOffice.equals(approval.officeBirthday()) || row.birthday().equals(approval.officeBirthday()))
                    throw new AndroidDeviceImportClient.Rejected(409);
                checkWorker(journey, signal);
                return new BirthdayConflictEdit(row, page.enrollment, batch, approval);
            }, edit -> showBirthdayConflict(journey, selection, edit));
        });
    }

    private void showBirthdayConflict(Journey journey, ContactSelection selection, BirthdayConflictEdit edit) {
        String text = contactLabel(journey, edit.row) + "\n\n"
                + msg(journey, "Birthday on Android: ", "Geburtstag auf Android: ") + edit.row.birthday() + "\n"
                + msg(journey, "Birthday in SimpleOffice: ", "Geburtstag in SimpleOffice: ") + edit.approval.officeBirthday();
        var dialog = builder(journey).setTitle(msg(journey, "Resolve birthday conflict", "Geburtstagskonflikt lösen"))
                .setMessage(text)
                .setPositiveButton(msg(journey, "Use Android date", "Android-Datum übernehmen"),
                        (ignored, which) -> commitBirthdayConflict(journey, selection, edit));
        if (AndroidLocalBirthdayWriter.LOCAL_SCOPE.equals(selection.source.scope())) {
            dialog.setNeutralButton(msg(journey, "Use SimpleOffice date", "SimpleOffice-Datum übernehmen"),
                    (ignored, which) -> reviewBirthdayConflictExport(journey, selection, edit));
        }
        show(journey, dialog);
    }

    private void commitBirthdayConflict(Journey journey, ContactSelection selection, BirthdayConflictEdit edit) {
        Session s = journey.session;
        load(journey, true, signal -> {
            var batch = contactEditBatch(journey, signal, selection, edit.row, edit.enrollment);
            if (!batch.equals(edit.batch)) throw new AndroidDeviceImportClient.Rejected(409);
            checkWorker(journey, signal);
            AndroidDeviceImportClient.commitBirthdayConflictImport(batch, edit.approval, s.cookie, s.csrf, s.userAgent);
            return true;
        }, accepted -> contactPreview(journey, selection));
    }

    private void reviewBirthdayConflictExport(Journey journey, ContactSelection selection, BirthdayConflictEdit edit) {
        Session s = journey.session;
        load(journey, false, signal -> {
            var batch = contactEditBatch(journey, signal, selection, edit.row, edit.enrollment);
            if (!batch.equals(edit.batch)) throw new AndroidDeviceImportClient.Rejected(409);
            var approval = AndroidDeviceImportClient.reviewBirthday(batch, true, s.cookie, s.csrf, s.userAgent);
            if (!edit.approval.officeBirthday().equals(approval.birthday())) throw new AndroidDeviceImportClient.Rejected(409);
            checkWorker(journey, signal);
            return new BirthdayEdit(edit.row, edit.enrollment, batch, approval, true);
        }, approved -> showBirthdayEdit(journey, selection, approved));
    }

    private void chooseLocalContactWrite(Journey journey, ContactSelection selection, ContactConfirmation page,
                                List<AndroidContactImportRecord.Row> rows) {
        String[] names = new String[rows.size()];
        for (int i = 0; i < names.length; i++) names[i] = contactLabel(journey, rows.get(i));
        choose(journey, msg(journey, "Select a local device contact", "Lokalen Gerätekontakt auswählen"),
                names, index -> {
            var row = rows.get(index);
            var comparison = page.reviewed.comparison.get(row.id());
            if (AndroidLocalContactAdditions.canOffer(selection.source.scope(), comparison)) {
                reviewContactAdditions(journey, selection, row, page.enrollment, comparison.toAndroid());
                return;
            }
            Session s = journey.session;
            load(journey, false, signal -> {
                var batch = contactEditBatch(journey, signal, selection, row, page.enrollment);
                var approval = AndroidDeviceImportClient.reviewBirthday(batch, false, s.cookie, s.csrf, s.userAgent);
                checkWorker(journey, signal);
                if (row.birthday().equals(approval.birthday())) throw new AndroidDeviceImportClient.Rejected(409);
                return new BirthdayEdit(row, page.enrollment, batch, approval, false);
            }, edit -> showBirthdayEdit(journey, selection, edit));
        });
    }

    private void reviewContactAdditions(Journey journey, ContactSelection selection, AndroidContactImportRecord.Row row,
                                        String enrollment, List<String> fields) {
        Session s = journey.session;
        load(journey, false, signal -> {
            var batch = contactEditBatch(journey, signal, selection, row, enrollment);
            var approval = AndroidDeviceImportClient.reviewContactAdditions(batch, fields, s.cookie, s.csrf, s.userAgent);
            AndroidLocalContactAdditions.after(row, approval.phone(), approval.email());
            checkWorker(journey, signal);
            return new ContactAdditionsEdit(row, enrollment, batch, approval);
        }, edit -> showContactAdditions(journey, selection, edit));
    }

    private void showContactAdditions(Journey journey, ContactSelection selection, ContactAdditionsEdit edit) {
        String text = contactLabel(journey, edit.row) + "\n\n";
        if (!edit.approval.phone().isEmpty()) text += msg(journey, "Add phone: ", "Telefonnummer ergänzen: ") + edit.approval.phone() + "\n";
        if (!edit.approval.email().isEmpty()) text += msg(journey, "Add email: ", "E-Mail-Adresse ergänzen: ") + edit.approval.email() + "\n";
        localContactWriteDialog(journey, msg(journey, "Add contact details on Android", "Kontaktdaten auf Android ergänzen"),
                text + msg(journey, "Existing details stay unchanged.", "Vorhandene Angaben bleiben unverändert."),
                () -> commitContactAdditions(journey, selection, edit));
    }

    private void commitContactAdditions(Journey journey, ContactSelection selection, ContactAdditionsEdit edit) {
        Session s = journey.session;
        load(journey, true, signal -> {
            var batch = contactEditBatch(journey, signal, selection, edit.row, edit.enrollment);
            if (!batch.equals(edit.batch) || !deviceWriteCurrent(journey, signal))
                throw new AndroidDeviceImportClient.Rejected(409);
            AndroidDeviceImportClient.authorizeContactAdditions(batch, edit.approval, s.cookie, s.csrf, s.userAgent);
            if (!contactEditBatch(journey, signal, selection, edit.row, edit.enrollment).equals(batch)
                    || !deviceWriteCurrent(journey, signal)) throw new AndroidDeviceImportClient.Rejected(409);
            try {
                var intended = AndroidLocalContactAdditions.after(edit.row, edit.approval.phone(), edit.approval.email());
                AndroidLocalContactAdditions.write(activity.getContentResolver(), selection.source.scope(), edit.row,
                        edit.approval.phone(), edit.approval.email(), signal, () -> deviceWriteCurrent(journey, signal));
                var observed = contactEditBatch(journey, signal, selection, intended, edit.enrollment);
                if (!deviceWriteCurrent(journey, signal)) throw new SecurityException("Android approval changed");
                AndroidDeviceImportClient.acknowledgeContactAdditions(batch, edit.approval, observed,
                        s.cookie, s.csrf, s.userAgent);
            } catch (Exception uncertain) {
                throw new AndroidWriteUnconfirmed(uncertain);
            }
            return true;
        }, accepted -> show(journey, builder(journey)
                .setTitle(msg(journey, "Contact details added", "Kontaktdaten ergänzt"))
                .setMessage(msg(journey, "The confirmed details were added to this Android contact.",
                        "Die bestätigten Angaben wurden in diesem Android-Kontakt ergänzt."))
                .setPositiveButton(msg(journey, "Compare again", "Erneut vergleichen"),
                        (ignored, which) -> contactPreview(journey, selection))));
    }

    private void showBirthdayEdit(Journey journey, ContactSelection selection, BirthdayEdit edit) {
        String text = contactLabel(journey, edit.row) + "\n\n"
                + msg(journey, "Birthday on Android: ", "Geburtstag auf Android: ") + edit.row.birthday() + "\n"
                + msg(journey, "Birthday in SimpleOffice: ", "Geburtstag in SimpleOffice: ") + edit.approval.birthday() + "\n\n"
                + msg(journey, "Only this existing local birthday will change.", "Nur dieser bestehende lokale Geburtstag wird geändert.");
        localContactWriteDialog(journey, msg(journey, "Update birthday on Android", "Geburtstag auf Android ändern"),
                text, () -> commitBirthday(journey, selection, edit));
    }

    private void localContactWriteDialog(Journey journey, String title, String text, Runnable commit) {
        boolean granted = activity.checkSelfPermission(Manifest.permission.WRITE_CONTACTS) == PackageManager.PERMISSION_GRANTED;
        if (!granted) text += "\n" + msg(journey, "Allow write access and then select the contact again.",
                "Erlaube den Schreibzugriff und wähle den Kontakt danach erneut aus.");
        show(journey, builder(journey).setTitle(title).setMessage(text)
                .setPositiveButton(granted ? msg(journey, "Apply to Android", "Auf Android übernehmen")
                        : msg(journey, "Allow write access", "Schreibzugriff erlauben"), (ignored, which) -> {
                    if (!current(journey)) return;
                    if (granted) commit.run();
                    else journey.session.requestSourceWrite.run();
                }));
    }

    private boolean deviceWriteCurrent(Journey journey, CancellationSignal signal) {
        var source = journey.session.source;
        return active == journey && pending == signal && !signal.isCanceled()
                && activity.checkSelfPermission(source.permission) == PackageManager.PERMISSION_GRANTED
                && activity.checkSelfPermission(source.writePermission()) == PackageManager.PERMISSION_GRANTED
                && journey.session.cookie.equals(CookieManager.getInstance().getCookie(AndroidDeviceSourcePreview.PAGE));
    }

    private void commitBirthday(Journey journey, ContactSelection selection, BirthdayEdit edit) {
        Session s = journey.session;
        load(journey, true, signal -> {
            var batch = contactEditBatch(journey, signal, selection, edit.row, edit.enrollment);
            if (!batch.equals(edit.batch) || !deviceWriteCurrent(journey, signal))
                throw new AndroidDeviceImportClient.Rejected(409);
            AndroidDeviceImportClient.authorizeBirthday(batch, edit.approval, edit.conflict, s.cookie, s.csrf, s.userAgent);
            if (!contactEditBatch(journey, signal, selection, edit.row, edit.enrollment).equals(batch)
                    || !deviceWriteCurrent(journey, signal)) throw new AndroidDeviceImportClient.Rejected(409);
            try {
                AndroidLocalBirthdayWriter.replace(activity.getContentResolver(), selection.source.scope(), edit.row.id(),
                        edit.row.birthday(), edit.approval.birthday(), signal, () -> deviceWriteCurrent(journey, signal));
                var exact = new AndroidContactImportRecord.Row(edit.row.id(), edit.row.name(), edit.row.firstName(),
                        edit.row.lastName(), edit.row.phones(), edit.row.emails(), edit.approval.birthday());
                var observed = contactEditBatch(journey, signal, selection, exact, edit.enrollment);
                if (!deviceWriteCurrent(journey, signal)) throw new SecurityException("Android approval changed");
                AndroidDeviceImportClient.acknowledgeBirthday(batch, edit.approval, observed, edit.conflict, s.cookie, s.csrf, s.userAgent);
            } catch (Exception uncertain) {
                throw new AndroidWriteUnconfirmed(uncertain);
            }
            return true;
        }, accepted -> show(journey, builder(journey).setTitle(msg(journey, "Birthday updated", "Geburtstag aktualisiert"))
                .setMessage(msg(journey, "The birthday now matches on Android and in SimpleOffice.",
                        "Auf Android und in SimpleOffice steht jetzt derselbe Geburtstag."))
                .setPositiveButton(msg(journey, "Show contacts again", "Kontakte erneut anzeigen"),
                        (ignored, which) -> contactPreview(journey, selection))));
    }

    private void chooseContactUpdate(Journey journey, ContactSelection selection, ContactConfirmation page,
                                     List<AndroidContactImportRecord.Row> eligible) {
        String[] names = new String[eligible.size()];
        for (int i = 0; i < names.length; i++) names[i] = contactLabel(journey, eligible.get(i));
        choose(journey, msg(journey, "Choose one linked contact", "Einen verknüpften Kontakt auswählen"),
                names, index -> {
            var row = eligible.get(index);
            var expected = page.reviewed.comparison.get(row.id()).toOffice();
            Session s = journey.session;
            load(journey, false, signal -> {
                var batch = contactEditBatch(journey, signal, selection, row, page.enrollment);
                var approval = AndroidDeviceImportClient.reviewEdit(batch, expected, s.cookie, s.csrf, s.userAgent);
                checkWorker(journey, signal);
                return new DeviceEdit<>(row, page.enrollment, batch, approval);
            }, edit -> showContactEdit(journey, selection, edit));
        });
    }

    private AndroidDeviceImportClient.Batch contactEditBatch(Journey journey, CancellationSignal signal,
                ContactSelection selection, AndroidContactImportRecord.Row previous, String enrollment) throws Exception {
        checkWorker(journey, signal);
        var page = contacts.read(selection.source, selection.after, signal);
        if (!page.rows().contains(previous)) throw new AndroidDeviceImportClient.Rejected(409);
        checkWorker(journey, signal);
        return AndroidDeviceImportClient.contactRows(enrollment, selection.source.scope(), Collections.singletonList(previous));
    }

    private void showContactEdit(Journey journey, ContactSelection selection, DeviceEdit<AndroidContactImportRecord.Row> edit) {
        StringBuilder text = new StringBuilder(contactLabel(journey, edit.row)).append("\n\n").append(msg(journey,
                "Only the listed fields in your linked SimpleOffice contact will change. Android data stays unchanged.",
                "Nur die angezeigten Felder im verknüpften SimpleOffice-Kontakt ändern sich. Android-Daten bleiben unverändert."));
        AndroidDeviceComparison.appendContactApproval(text, edit.row, edit.approval.fields(), journey.session.en);
        show(journey, builder(journey).setTitle(msg(journey, "Confirm Android changes", "Android-Änderungen bestätigen"))
                .setMessage(text.toString()).setPositiveButton(msg(journey, "Apply to SimpleOffice", "In SimpleOffice übernehmen"),
                        (ignored, which) -> commitContactEdit(journey, selection, edit)));
    }

    private void commitContactEdit(Journey journey, ContactSelection selection, DeviceEdit<AndroidContactImportRecord.Row> edit) {
        Session s = journey.session;
        load(journey, true, signal -> {
            var current = contactEditBatch(journey, signal, selection, edit.row, edit.enrollment);
            if (!current.equals(edit.batch)) throw new AndroidDeviceImportClient.Rejected(409);
            AndroidDeviceImportClient.commitEdit(current, edit.approval, s.cookie, s.csrf, s.userAgent);
            return true;
        }, accepted -> show(journey, builder(journey).setTitle(msg(journey, "Contact updated", "Kontakt aktualisiert"))
                .setMessage(msg(journey, "The selected changes are saved in SimpleOffice.",
                        "Die ausgewählten Änderungen wurden in SimpleOffice gespeichert."))
                .setPositiveButton(msg(journey, "Show contacts again", "Kontakte erneut anzeigen"),
                        (ignored, which) -> contactPreview(journey, selection))));
    }

    private String contactLabel(Journey journey, AndroidContactImportRecord.Row row) {
        String name = row.name().isEmpty() ? (row.firstName() + " " + row.lastName()).trim() : row.name();
        return AndroidDeviceSourcePreview.safeText(name, msg(journey, "Contact", "Kontakt")) + " · #" + row.id();
    }

    private void contactImportOptions(Journey journey, ContactSelection selection, ContactConfirmation result) {
        boolean fresh = result.reviewed != null && result.reviewed.importReview.fresh() > 0;
        String bulk = msg(journey, "Import new contacts in this window", "Neue Kontakte in diesem Fenster übernehmen");
        String next = msg(journey, "Next page", "Nächste Seite");
        String[] options = fresh
                ? new String[]{bulk, msg(journey, "Import only this page", "Nur diese Seite übernehmen"),
                        msg(journey, "Skip this page", "Diese Seite überspringen")}
                : new String[]{bulk, next};
        choose(journey, msg(journey,
                        "Only new contacts from this account, up to 10,000 records in each window. Later pages are reviewed by the server, not shown individually.",
                        "Nur neue Kontakte dieses Kontos, bis zu 10.000 Datensätze je Fenster. Weitere Seiten werden serverseitig geprüft, nicht einzeln angezeigt."),
                options, index -> {
                    if (index == 0) commitBulkContacts(journey, selection, result, result.enrollment,
                            AndroidContactBulkImport.Progress.start(selection.after));
                    else if (index == 1 && fresh) commitContacts(journey, selection, result);
                    else contactPreview(journey, new ContactSelection(selection.source, result.page.after()));
                });
    }

    private static AndroidContactBulkImport.Page<AndroidContactImportProvider.Page> bulkPage(
            AndroidContactImportProvider.Page page) {
        return new AndroidContactBulkImport.Page<>(page, page.after(), page.more(), page.rows().size(),
                page.skipped(), page.birthdayConflicts());
    }

    private String bulkProgress(Journey journey, AndroidContactBulkImport.Progress progress) {
        return msg(journey, "Created: ", "Übernommen: ") + progress.created()
                + " · " + msg(journey, "Already linked: ", "Bereits verknüpft: ") + progress.unchanged()
                + " · " + msg(journey, "Skipped: ", "Übersprungen: ") + progress.skipped()
                + " (" + msg(journey, "Conflicting birthdays: ", "Widersprüchliche Geburtstage: ")
                + progress.conflicts() + ")";
    }

    private void commitBulkContacts(Journey journey, ContactSelection selection, ContactConfirmation approved,
                                    String enrollment, AndroidContactBulkImport.Progress progress) {
        Session s = journey.session;
        load(journey, true, bulkProgress(journey, progress) + "\n\n", signal ->
                AndroidContactBulkImport.next(progress, approved == null ? null : bulkPage(approved.page),
                        after -> {
                            checkWorker(journey, signal);
                            if (!enrollment.equals(enrollment(s.source)))
                                throw new SecurityException("Android contact enrollment changed");
                            return bulkPage(contacts.read(selection.source, after, signal));
                        }, page -> {
                            var batch = AndroidDeviceImportClient.contacts(enrollment, selection.source, page.value());
                            checkWorker(journey, signal);
                            var approval = approved == null
                                    ? AndroidDeviceImportClient.review(batch, s.cookie, s.csrf, s.userAgent)
                                    : approved.reviewed.importReview;
                            if (approved != null && !batch.equals(approved.batch))
                                throw new AndroidDeviceImportClient.Rejected(409);
                            checkWorker(journey, signal);
                            if (!enrollment.equals(enrollment(s.source))
                                    || !page.value().equals(contacts.read(selection.source, progress.after(), signal)))
                                throw new AndroidDeviceImportClient.Rejected(409);
                            checkWorker(journey, signal);
                            if (!enrollment.equals(enrollment(s.source)))
                                throw new SecurityException("Android contact enrollment changed");
                            if (approval.fresh() == 0)
                                return new AndroidContactBulkImport.Receipt(0, approval.linked());
                            var receipt = AndroidDeviceImportClient.commit(batch, approval, s.cookie, s.csrf, s.userAgent);
                            return new AndroidContactBulkImport.Receipt(receipt.created(), receipt.unchanged());
                        }), step -> {
                    if (step.needsNextWindow()) {
                        show(journey, builder(journey).setTitle(msg(journey, "Contact import window complete", "Kontaktimportfenster beendet"))
                                .setMessage(bulkProgress(journey, step.progress()) + "\n\n" + msg(journey,
                                        "More contacts remain. Review the next window before continuing.",
                                        "Weitere Kontakte sind vorhanden. Prüfe das nächste Fenster vor dem Fortsetzen."))
                                .setPositiveButton(msg(journey, "Review next window", "Nächstes Fenster prüfen"),
                                        (ignored, which) -> contactPreview(journey, new ContactSelection(selection.source, step.progress().after()))));
                    } else if (step.more()) {
                        commitBulkContacts(journey, selection, null, enrollment, step.progress());
                    } else {
                        show(journey, builder(journey).setTitle(msg(journey, "Contact import complete", "Kontaktimport abgeschlossen"))
                                .setMessage(bulkProgress(journey, step.progress())));
                    }
                });
    }

    private void commitContacts(Journey journey, ContactSelection selection, ContactConfirmation approved) {
        Session s = journey.session;
        load(journey, true, signal -> {
            checkWorker(journey, signal);
            var fresh = contacts.read(selection.source, selection.after, signal);
            if (!fresh.equals(approved.page)) return null;
            var unchanged = AndroidDeviceImportClient.contacts(approved.enrollment, selection.source, fresh);
            if (!unchanged.equals(approved.batch)) return null;
            checkWorker(journey, signal);
            return AndroidDeviceImportClient.commit(unchanged, approved.reviewed.importReview, s.cookie, s.csrf, s.userAgent);
        }, receipt -> {
            if (receipt == null) {
                finish(journey, msg(journey, "The Android contacts changed. Open a new preview.",
                        "Die Android-Kontakte haben sich geändert. Öffne eine neue Vorschau."));
                return;
            }
            var completed = builder(journey).setTitle(msg(journey, "Contact import complete", "Kontaktimport abgeschlossen"))
                    .setMessage(msg(journey, "Created: ", "Übernommen: ") + receipt.created());
            if (approved.page.more()) completed.setPositiveButton(msg(journey, "Next page", "Nächste Seite"),
                    (ignored, which) -> contactPreview(journey, new ContactSelection(selection.source, approved.page.after())));
            show(journey, completed);
        });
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
                             AndroidDeviceImportClient.Target target) {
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
            if (page.rows().isEmpty()) return new Confirmation(page, null, null, "", false);
            String enrollment = enrollment(s.source);
            var batch = AndroidDeviceImportClient.batch(enrollment, selection.source, selection.target.id(), page);
            checkWorker(journey, signal);
            var reviewed = review(journey, signal, batch);
            boolean localOwner = reviewed.comparison.values().stream().anyMatch(AndroidDeviceImportFlow::canExportCalendar)
                    && AndroidLocalAppointmentWriter.isLocalOwner(activity.getContentResolver(), selection.source, signal);
            checkWorker(journey, signal);
            return new Confirmation(page, batch, reviewed, enrollment, localOwner);
        }, confirmation -> showPreview(journey, selection, confirmation));
    }

    private AndroidCalendarImportProvider.Page readPage(Journey journey, Selection selection, CancellationSignal signal) {
        checkWorker(journey, signal);
        return provider.read(selection.source, selection.after, selection.start, selection.end, signal);
    }

    private void showPreview(Journey journey, Selection selection, Confirmation result) {
        var page = result.page;
        var review = result.reviewed == null ? null : result.reviewed.importReview;
        StringBuilder text = new StringBuilder(selection.source.label()).append("\n→ ")
                .append(selection.target.label()).append("\n")
                .append(day(selection.start)).append(" – ").append(day(selection.end - DAY_MS)).append(" UTC\n\n")
                .append(msg(journey, "Only new events are copied. Linked events and Android data stay unchanged.",
                        "Nur neue Termine werden kopiert. Bereits verknüpfte Termine und Android-Daten bleiben unverändert."))
                .append("\n")
                .append(msg(journey,
                        "If you already import this calendar through another route (for example Google), use just one route. Otherwise the same event may appear twice.",
                        "Wenn du diesen Kalender bereits auf einem anderen Weg importierst (z. B. direkt aus Google), nutze nur einen Importweg. Sonst können Termine doppelt erscheinen."))
                .append("\n")
                .append(msg(journey, "You can review changes to linked single appointments separately.",
                        "Änderungen an verknüpften Einzelterminen kannst du separat prüfen."))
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
                        .append(calendarLabel(journey, row));
                AndroidDeviceComparison.append(text, result.reviewed.comparison.get(row.id()), journey.session.en);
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
        List<AndroidCalendarImportRecord.Row> eligible = new ArrayList<>();
        List<AndroidCalendarImportRecord.Row> onAndroid = new ArrayList<>();
        List<AndroidCalendarImportRecord.Row> common = new ArrayList<>();
        if (result.reviewed != null) {
            for (var row : page.rows()) {
                var comparison = result.reviewed.comparison.get(row.id());
                if (AndroidDeviceComparison.canUpdate(comparison, false)
                        || (result.localOwner && !row.allDay() && row.series() == null
                            && AndroidDeviceComparison.canUpdateMixedCalendar(comparison))) eligible.add(row);
                if (result.localOwner && canExportCalendar(comparison)) onAndroid.add(row);
                if (needsCommon(comparison)) common.add(row);
            }
        }
        if (!eligible.isEmpty() || !onAndroid.isEmpty() || !common.isEmpty()) dialog.setNeutralButton(
                msg(journey, "Review updates", "Änderungen prüfen"),
                (ignored, which) -> chooseDirection(journey,
                        eligible.isEmpty() ? null : () -> chooseCalendarEdit(journey, selection, result, eligible),
                        onAndroid.isEmpty() ? null : () -> chooseCalendarExport(journey, selection, result, onAndroid),
                        common.isEmpty() ? null : () -> chooseCommonCalendar(journey, selection, result, common)));
        show(journey, dialog);
    }

    private static boolean canExportCalendar(AndroidDeviceComparison.Row row) {
        return row != null && "export".equals(row.state()) && !row.toAndroid().isEmpty()
                && row.toAndroid().stream().allMatch(AndroidDeviceImportClient::calendarExportField);
    }

    private void chooseCommonCalendar(Journey journey, Selection selection, Confirmation page,
                                      List<AndroidCalendarImportRecord.Row> rows) {
        String[] names = new String[rows.size()];
        for (int i = 0; i < names.length; i++) names[i] = rows.get(i).start() + " · " + calendarLabel(journey, rows.get(i));
        choose(journey, msg(journey, "Choose one linked appointment", "Einen verknüpften Termin auswählen"),
                names, index -> {
            var row = rows.get(index);
            reviewCommon(journey, calendarLabel(journey, row),
                    signal -> calendarEditBatch(journey, signal, selection, row, page.enrollment),
                    () -> preview(journey, selection));
        });
    }

    private void chooseCalendarExport(Journey journey, Selection selection, Confirmation page,
                                       List<AndroidCalendarImportRecord.Row> eligible) {
        String[] names = new String[eligible.size()];
        for (int i = 0; i < names.length; i++) {
            var row = eligible.get(i);
            names[i] = row.start() + " · " + calendarLabel(journey, row);
        }
        choose(journey, msg(journey, "Choose a local appointment", "Lokalen Android-Termin auswählen"), names, index -> {
            var row = eligible.get(index);
            var expected = page.reviewed.comparison.get(row.id()).toAndroid();
            Session s = journey.session;
            load(journey, false, signal -> {
                var batch = calendarEditBatch(journey, signal, selection, row, page.enrollment);
                if (!AndroidLocalAppointmentWriter.isLocalOwner(activity.getContentResolver(), selection.source, signal))
                    throw new SecurityException("Android calendar is not locally owned");
                var approval = AndroidDeviceImportClient.reviewCalendarExport(batch, expected, s.cookie, s.csrf, s.userAgent);
                checkWorker(journey, signal);
                return new CalendarExportEdit(row, page.enrollment, batch, approval);
            }, edit -> showCalendarExport(journey, selection, edit));
        });
    }

    private void showCalendarExport(Journey journey, Selection selection, CalendarExportEdit edit) {
        boolean granted = activity.checkSelfPermission(Manifest.permission.WRITE_CALENDAR) == PackageManager.PERMISSION_GRANTED;
        StringBuilder text = new StringBuilder(calendarLabel(journey, edit.row)).append("\n→ ")
                .append(selection.source.label()).append("\n\n").append(msg(journey,
                        "Only the displayed fields will change in this local Android appointment.",
                        "Nur die angezeigten Felder ändern sich in diesem lokalen Android-Termin."));
        AndroidDeviceComparison.appendCalendarExport(text, edit.row, edit.approval.changes(), journey.session.en);
        if (!granted) text.append("\n\n").append(msg(journey, "Allow write access and then select the appointment again.",
                "Erlaube den Schreibzugriff und wähle den Termin danach erneut aus."));
        show(journey, builder(journey).setTitle(msg(journey, "Update local Android appointment", "Lokalen Android-Termin ändern"))
                .setMessage(text.toString()).setPositiveButton(granted ? msg(journey, "Apply to Android", "Auf Android übernehmen")
                                : msg(journey, "Allow write access", "Schreibzugriff erlauben"), (ignored, which) -> {
                    if (!current(journey)) return;
                    if (granted) commitCalendarExport(journey, selection, edit);
                    else journey.session.requestSourceWrite.run();
                }));
    }

    private void commitCalendarExport(Journey journey, Selection selection, CalendarExportEdit edit) {
        Session s = journey.session;
        load(journey, true, signal -> {
            var batch = calendarEditBatch(journey, signal, selection, edit.row, edit.enrollment);
            if (!batch.equals(edit.batch) || !deviceWriteCurrent(journey, signal))
                throw new AndroidDeviceImportClient.Rejected(409);
            AndroidDeviceImportClient.authorizeCalendarExport(batch, edit.approval, s.cookie, s.csrf, s.userAgent);
            if (!calendarEditBatch(journey, signal, selection, edit.row, edit.enrollment).equals(batch)
                    || !deviceWriteCurrent(journey, signal)) throw new AndroidDeviceImportClient.Rejected(409);
            try {
                var changes = edit.approval.changes();
                AndroidLocalAppointmentWriter.replace(activity.getContentResolver(), selection.source, edit.row,
                        changes, signal, () -> deviceWriteCurrent(journey, signal));
                var exact = new AndroidCalendarImportRecord.Row(edit.row.id(), changes.getOrDefault("title", edit.row.title()),
                        changes.getOrDefault("start", edit.row.start()), changes.getOrDefault("end", edit.row.end()),
                        edit.row.allDay(), edit.row.timezone(),
                        changes.getOrDefault("location", edit.row.location()));
                var observed = calendarEditBatch(journey, signal, selection, exact, edit.enrollment);
                if (!deviceWriteCurrent(journey, signal)) throw new SecurityException("Android approval changed");
                AndroidDeviceImportClient.acknowledgeCalendarExport(batch, edit.approval, observed,
                        s.cookie, s.csrf, s.userAgent);
            } catch (Exception uncertain) {
                throw new AndroidWriteUnconfirmed(uncertain);
            }
            return true;
        }, accepted -> show(journey, builder(journey).setTitle(msg(journey, "Appointment updated", "Termin aktualisiert"))
                .setMessage(msg(journey, "The confirmed fields now match on Android and in SimpleOffice.",
                        "Die bestätigten Angaben stimmen jetzt auf Android und in SimpleOffice überein."))
                .setPositiveButton(msg(journey, "Show appointments again", "Termine erneut anzeigen"),
                        (ignored, which) -> preview(journey, selection))));
    }

    private void chooseCalendarEdit(Journey journey, Selection selection, Confirmation page,
                                    List<AndroidCalendarImportRecord.Row> eligible) {
        String[] names = new String[eligible.size()];
        for (int i = 0; i < names.length; i++) {
            var row = eligible.get(i);
            names[i] = row.start() + " · " + calendarLabel(journey, row);
        }
        choose(journey, msg(journey, "Choose one linked appointment", "Einen verknüpften Termin auswählen"),
                names, index -> {
            var row = eligible.get(index);
            var comparison = page.reviewed.comparison.get(row.id());
            var expected = comparison.toOffice();
            boolean mixed = AndroidDeviceComparison.canUpdateMixedCalendar(comparison);
            Session s = journey.session;
            load(journey, false, signal -> {
                var batch = calendarEditBatch(journey, signal, selection, row, page.enrollment);
                var approval = AndroidDeviceImportClient.reviewEdit(batch, expected, s.cookie, s.csrf, s.userAgent);
                checkWorker(journey, signal);
                return new DeviceEdit<>(row, page.enrollment, batch, approval);
            }, edit -> showCalendarEdit(journey, selection, edit, mixed));
        });
    }

    private AndroidDeviceImportClient.Batch calendarEditBatch(Journey journey, CancellationSignal signal,
                Selection selection, AndroidCalendarImportRecord.Row previous, String enrollment) throws Exception {
        checkWorker(journey, signal);
        var row = provider.readOne(selection.source, previous.id(), signal);
        if (!row.equals(previous)) throw new AndroidDeviceImportClient.Rejected(409);
        checkWorker(journey, signal);
        return AndroidDeviceImportClient.batch(enrollment, selection.source, selection.target.id(),
                new AndroidCalendarImportProvider.Page(Collections.singletonList(row), 0, 0, false));
    }

    private void showCalendarEdit(Journey journey, Selection selection, DeviceEdit<AndroidCalendarImportRecord.Row> edit,
                                  boolean mixed) {
        StringBuilder text = new StringBuilder(calendarLabel(journey, edit.row)).append("\n→ ")
                .append(selection.target.label()).append("\n\n").append(msg(journey,
                        "Only these fields in the linked SimpleOffice appointment will change. Android is not modified.",
                        "Nur diese Felder im verknüpften SimpleOffice-Termin ändern sich. Android bleibt unverändert."));
        AndroidDeviceComparison.appendCalendarApproval(text, edit.row, edit.approval.fields(), journey.session.en);
        if (mixed) text.append("\n\n").append(msg(journey,
                "After saving, reopen the preview to review the SimpleOffice changes for Android separately.",
                "Öffne nach dem Speichern die Vorschau erneut, um die SimpleOffice-Änderungen für Android getrennt zu prüfen."));
        show(journey, builder(journey).setTitle(msg(journey, "Confirm Android changes", "Android-Änderungen bestätigen"))
                .setMessage(text.toString()).setPositiveButton(msg(journey, "Apply to SimpleOffice", "In SimpleOffice übernehmen"),
                        (ignored, which) -> commitCalendarEdit(journey, selection, edit)));
    }

    private void commitCalendarEdit(Journey journey, Selection selection, DeviceEdit<AndroidCalendarImportRecord.Row> edit) {
        Session s = journey.session;
        load(journey, true, signal -> {
            var newer = calendarEditBatch(journey, signal, selection, edit.row, edit.enrollment);
            if (!newer.equals(edit.batch)) throw new AndroidDeviceImportClient.Rejected(409);
            AndroidDeviceImportClient.commitEdit(newer, edit.approval, s.cookie, s.csrf, s.userAgent);
            return true;
        }, accepted -> show(journey, builder(journey).setTitle(msg(journey, "Appointment updated", "Termin aktualisiert"))
                .setMessage(msg(journey, "The selected changes are saved in SimpleOffice.",
                        "Die ausgewählten Änderungen wurden in SimpleOffice gespeichert."))
                .setPositiveButton(msg(journey, "Show appointments again", "Termine erneut anzeigen"),
                        (ignored, which) -> preview(journey, selection))));
    }

    private String calendarLabel(Journey journey, AndroidCalendarImportRecord.Row row) {
        String name = AndroidDeviceSourcePreview.safeText(row.title(), msg(journey, "Appointment", "Termin"))
                + " · #" + row.id();
        if (row.series() == null) return name;
        var series = row.series();
        return name + " · " + msg(journey, "Series: ", "Serie: ") + (series.count() - series.exdates().size())
                + msg(journey, " appointments", " Termine") + " · "
                + msg(journey, "excluded: ", "ausgelassen: ") + series.exdates().size();
    }

    private void commit(Journey journey, Selection selection, Confirmation approved) {
        Session s = journey.session;
        load(journey, true, signal -> {
            var fresh = readPage(journey, selection, signal);
            if (!fresh.equals(approved.page)) return null;
            var unchanged = AndroidDeviceImportClient.batch(approved.enrollment, selection.source,
                    selection.target.id(), fresh);
            if (!unchanged.equals(approved.batch)) return null;
            checkWorker(journey, signal);
            return AndroidDeviceImportClient.commit(unchanged, approved.reviewed.importReview, s.cookie, s.csrf, s.userAgent);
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

    private Reviewed review(Journey journey, CancellationSignal signal, AndroidDeviceImportClient.Batch batch)
            throws Exception {
        Session s = journey.session;
        checkWorker(journey, signal);
        var review = AndroidDeviceImportClient.review(batch, s.cookie, s.csrf, s.userAgent);
        if (review.linked() == 0) return new Reviewed(review, Collections.emptyMap());
        checkWorker(journey, signal);
        var comparison = AndroidDeviceImportClient.compare(batch, s.cookie, s.csrf, s.userAgent);
        long linked = comparison.values().stream().filter(row -> !"unlinked".equals(row.state())).count();
        if (linked != review.linked()) throw new AndroidDeviceImportClient.Rejected(409);
        checkWorker(journey, signal);
        return new Reviewed(review, comparison);
    }

    private void checkWorker(Journey journey, CancellationSignal signal) {
        requirePending(journey, signal);
        if (activity.checkSelfPermission(journey.session.source.permission) != PackageManager.PERMISSION_GRANTED
                || !journey.session.cookie.equals(CookieManager.getInstance().getCookie(AndroidDeviceSourcePreview.PAGE)))
            throw new SecurityException("Calendar authorization changed");
        requirePending(journey, signal);
    }

    private void requirePending(Journey journey, CancellationSignal signal) {
        signal.throwIfCanceled();
        if (active != journey || pending != signal) throw new SecurityException("Calendar preview was cancelled");
    }

    private <T> void load(Journey journey, boolean commit, Load<T> task, Consumer<T> done) {
        load(journey, commit, "", task, done);
    }

    private <T> void load(Journey journey, boolean commit, String progress, Load<T> task, Consumer<T> done) {
        if (!current(journey)) return;
        CancellationSignal signal = new CancellationSignal();
        pending = signal;
        show(journey, builder(journey).setTitle(title(journey)).setMessage(progress +
                (commit ? msg(journey, "Checking again. An already submitted change may finish if you leave.",
                        "Die Daten werden erneut geprüft. Eine bereits gestartete Änderung kann beim Verlassen fertig werden.")
                        : msg(journey, "Loading data …", "Daten werden geladen …"))));
        main.postDelayed(() -> {
            if (pending == signal && current(journey)) finish(journey, progress + errorText(journey, commit, null));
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
                        finish(journey, progress + errorText(journey, commit, failure));
                    });
                }
            });
        } catch (RejectedExecutionException busy) {
            finish(journey, progress + errorText(journey, commit, busy));
        }
    }

    private String errorText(Journey journey, boolean commit, Exception failure) {
        if (failure instanceof AndroidWriteUnconfirmed) return msg(journey,
                "Android may have saved the change. Check a fresh comparison before retrying.",
                "Android hat die Änderung möglicherweise gespeichert. Öffne vor einem neuen Versuch den Vergleich erneut.");
        if (failure instanceof AndroidDeviceImportClient.Rejected rejected) {
            if (rejected.status == 409) return msg(journey, "This preview is no longer valid. Open a new one.",
                    "Diese Vorschau ist nicht mehr gültig. Öffne eine neue.");
            if (rejected.status == 413) return msg(journey, "This selection is too large to import.",
                    "Diese Auswahl ist zu groß für den Import.");
        }
        if (!commit && (failure instanceof SecurityException
                || failure instanceof AndroidDeviceImportClient.Rejected r && r.status == 403))
            return msg(journey, "Device access is no longer available.", "Der Gerätezugriff ist nicht mehr verfügbar.");
        return commit ? msg(journey, "Change not confirmed. Check the destination before trying again.",
                "Änderung nicht bestätigt. Prüfe das Ziel, bevor du es erneut versuchst.")
                : msg(journey, "Could not load the import preview.", "Die Importvorschau konnte nicht geladen werden.");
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
        show(journey, builder(journey).setTitle(title(journey)).setMessage(text));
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

    private static String title(Journey journey) {
        return journey.session.source == AndroidDeviceSourcePreview.Source.CONTACTS
                ? msg(journey, "Contact import", "Kontaktimport") : msg(journey, "Calendar import", "Kalenderimport");
    }

    private synchronized String enrollment(AndroidDeviceSourcePreview.Source source) throws IOException {
        String key = source.key + "_import_enrollment";
        String known = preferences.getString(key, null);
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
        if (!preferences.edit().putString(key, created).commit())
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
