package de.simpleoffice4me.android;

import android.app.Activity;
import android.app.AlertDialog;
import android.os.Handler;
import android.os.Looper;
import android.widget.Button;
import android.widget.CheckBox;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import java.net.InetAddress;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Set;
import java.util.UUID;
import java.util.function.BooleanSupplier;
import javax.net.ssl.SSLContext;

/** Native recipient consent screen. No sender, WebView script or incoming media can change the checks. */
final class AndroidBroadcastReceiverScreen {
    private static final int MAX_ROWS = 32;
    private static final long CONFIRM_MILLIS = 90_000;
    interface OwnerLookup { AndroidBroadcastOwnerClient.Owner current() throws java.io.IOException; }
    interface Worker { void run(Runnable task); }
    record Prepared(AndroidBroadcastOwnerClient.Owner owner, SSLContext tls, InetAddress bind, int port,
                    List<AndroidBroadcastEnrollment.Sender> pairedSenders, String reviewedCaPin,
                    AndroidBroadcastRuntimeLease lease) {
        Prepared { pairedSenders = java.util.Collections.unmodifiableList(new ArrayList<>(pairedSenders)); }
    }

    private AndroidBroadcastReceiverScreen() {}

    static void show(Activity screen, Prepared verified, OwnerLookup session, Worker worker,
                     BooleanSupplier sameAudioPage) {
        if (Looper.getMainLooper() != Looper.myLooper() || screen.isFinishing() || screen.isDestroyed()
                || !screen.hasWindowFocus() || !sameAudioPage.getAsBoolean()) return;
        if (AndroidBroadcastReceiveService.activeLocally()) {
            new AlertDialog.Builder(screen).setTitle("Live-Audio: Empfang aktiv")
                    .setMessage("Stoppe den Empfang, bevor du diese Liste neu bestätigst.")
                    .setPositiveButton("Empfang stoppen", (dialog, button) -> AndroidBroadcastReceiveService.stopLocally(screen))
                    .setNegativeButton("Schließen", null).show();
            return;
        }
        final Handler main = new Handler(Looper.getMainLooper());
        final List<Person> people;
        try {
            people = grouped(verified.pairedSenders(), verified.reviewedCaPin());
        } catch (IllegalArgumentException notEnrolled) {
            new AlertDialog.Builder(screen).setTitle("Live-Audio: Empfang")
                    .setMessage("Kopple zuerst gültige Absender mit dieser Anlage.")
                    .setPositiveButton("Schließen", null).show();
            return;
        }
        var body = new LinearLayout(screen);
        body.setOrientation(LinearLayout.VERTICAL);
        int inset = (int) (24 * screen.getResources().getDisplayMetrics().density);
        body.setPadding(inset, inset / 2, inset, inset / 2);
        var note = new TextView(screen);
        note.setText("Wähle die Personen, die auf diesem Gerät automatisch hörbar sein dürfen. "
                + "Der Empfang ist aus, bis du ihn startest. Eine Android-Meldung zeigt den laufenden Empfang an.");
        body.addView(note);
        var checked = new ArrayList<CheckBox>();
        for (Person person : people) {
            var box = new CheckBox(screen);
            box.setText(person.display());
            box.setChecked(false);
            checked.add(box);
            body.addView(box);
        }
        var scroll = new ScrollView(screen);
        scroll.addView(body);
        var selection = new AlertDialog.Builder(screen).setTitle("Live-Audio: Empfang freigeben")
                .setView(scroll).setPositiveButton("Empfang starten", null)
                .setNeutralButton("Empfang stoppen", (dialog, button) -> AndroidBroadcastReceiveService.stopLocally(screen))
                .setNegativeButton("Abbrechen", null).create();
        long startedAt = android.os.SystemClock.elapsedRealtime();
        selection.show();
        Button start = selection.getButton(AlertDialog.BUTTON_POSITIVE);
        start.setEnabled(false);
        for (CheckBox item : checked) item.setOnCheckedChangeListener((box, allowed) ->
                start.setEnabled(checked.stream().anyMatch(CheckBox::isChecked)));
        var dialogActive = new java.util.concurrent.atomic.AtomicBoolean(true);
        selection.setOnDismissListener(ignored -> {
            dialogActive.set(false);
            start.setOnClickListener(null);
        });
        start.setOnClickListener(ignored -> {
            Set<String> reviewed = new HashSet<>();
            for (int i = 0; i < checked.size(); i++) {
                if (checked.get(i).isChecked()) reviewed.addAll(people.get(i).pins());
            }
            if (reviewed.isEmpty()) return;
            start.setEnabled(false);
            for (CheckBox box : checked) box.setEnabled(false);
            worker.run(() -> {
                if (!dialogActive.get()) return;
                AndroidBroadcastReceiveService.Setup approved = prepare(verified, session,
                        reviewed, () -> dialogActive.get() && sameAudioPage.getAsBoolean()
                                && android.os.SystemClock.elapsedRealtime() - startedAt < CONFIRM_MILLIS,
                        screen);
                main.post(() -> {
                    if (approved == null) {
                        if (selection.isShowing()) note.setText("Die Freigabe ist nicht mehr gültig. Schließe das Fenster und öffne es erneut.");
                        return;
                    }
                    if (!selection.isShowing() || !sameAudioPage.getAsBoolean() || screen.isFinishing()) {
                        approved.policy().close();
                        return;
                    }
                    // Restore activity focus after closing the dialog, then use the short-lived native service ticket.
                    selection.dismiss();
                    main.postDelayed(() -> afterFocus(screen, approved, sameAudioPage, startedAt), 200);
                });
            });
        });
    }

    private static AndroidBroadcastReceiveService.Setup prepare(Prepared verified, OwnerLookup session,
            Set<String> reviewed, BooleanSupplier current, Activity screen) {
        AndroidBroadcastRecipientPolicy policy = null;
        try {
            if (!current.getAsBoolean() || AndroidBroadcastReceiveService.activeLocally()
                    || !verified.owner().matches(session.current())) return null;
            policy = new AndroidBroadcastRecipientPolicy(verified.owner().id(),
                    AndroidBroadcastPrivateFile.recipient(screen.getApplicationContext(), verified.owner().id()),
                    System::currentTimeMillis);
            if (!current.getAsBoolean() || AndroidBroadcastReceiveService.activeLocally()
                    || !verified.owner().matches(session.current())) {
                policy.close();
                return null;
            }
            policy.replaceReviewedGrants(verified.owner().id(), reviewed);
            return new AndroidBroadcastReceiveService.Setup(verified.tls(), verified.bind(), verified.port(),
                    policy, verified.owner().id(), reviewed, verified.lease());
        } catch (java.io.IOException | RuntimeException unavailable) {
            if (policy != null) policy.close();
            return null;
        }
    }

    private static void afterFocus(Activity screen, AndroidBroadcastReceiveService.Setup approved,
                                   BooleanSupplier samePage, long dialogStarted) {
        if (screen.isDestroyed() || screen.isFinishing() || !samePage.getAsBoolean()
                || android.os.SystemClock.elapsedRealtime() - dialogStarted >= CONFIRM_MILLIS) {
            approved.policy().close();
            approved.lease().close();
            return;
        }
        if (!AndroidBroadcastReceiveService.startConfirmed(screen, approved)) {
            approved.policy().close();
            approved.lease().close();
            new AlertDialog.Builder(screen).setTitle("Empfang nicht gestartet")
                    .setMessage("Die App muss im Vordergrund sein und Android-Meldungen anzeigen dürfen.")
                    .setPositiveButton("Schließen", null).show();
        }
    }

    record Person(UUID id, String display, Set<String> pins) {}
    static List<Person> grouped(List<AndroidBroadcastEnrollment.Sender> known, String caPin) {
        if (known.isEmpty() || known.size() > MAX_ROWS || caPin == null || !caPin.matches("[0-9a-f]{64}")) {
            throw new IllegalArgumentException("Invalid locally enrolled senders");
        }
        var people = new LinkedHashMap<UUID, AndroidBroadcastEnrollment.Sender>();
        var pins = new LinkedHashMap<UUID, Set<String>>();
        var seen = new HashSet<String>();
        for (var entry : known) {
            if (entry == null || entry.personId() == null || !caPin.equals(entry.authorityPin())
                    || entry.localLabel() == null || entry.localLabel().trim().isEmpty()
                    || entry.certificatePin() == null || !entry.certificatePin().matches("[0-9a-f]{64}")
                    || !seen.add(entry.certificatePin())) throw new IllegalArgumentException("Ambiguous enrolled sender");
            var first = people.putIfAbsent(entry.personId(), entry);
            if (first != null && !first.localLabel().equals(entry.localLabel())) {
                throw new IllegalArgumentException("Conflicting local person labels");
            }
            pins.computeIfAbsent(entry.personId(), key -> new HashSet<>()).add(entry.certificatePin());
        }
        return people.values().stream().map(entry -> new Person(entry.personId(),
                entry.localLabel() + " · " + entry.certificatePin().substring(0, 8),
                java.util.Collections.unmodifiableSet(new HashSet<>(pins.get(entry.personId())))))
                .collect(java.util.stream.Collectors.toList());
    }
}
