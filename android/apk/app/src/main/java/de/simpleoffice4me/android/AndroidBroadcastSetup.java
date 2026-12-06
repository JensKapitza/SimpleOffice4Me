package de.simpleoffice4me.android;

import android.app.Activity;
import android.app.AlertDialog;
import android.app.NotificationManager;
import android.content.Intent;
import android.os.Build;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
import android.security.KeyChain;
import android.webkit.CookieManager;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.TextView;
import java.io.IOException;
import java.net.InetAddress;
import java.util.ArrayList;
import java.util.List;
import java.util.UUID;
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.ThreadPoolExecutor;
import java.util.concurrent.TimeUnit;
import java.util.function.BooleanSupplier;
import java.util.function.Consumer;

/** Native-only certificate enrollment and receive consent; no alias, pin or output policy enters the WebView. */
final class AndroidBroadcastSetup {
    static final int PICK_CERT = 14751;
    static final int NOTIFICATION_PERMISSION = 14752;
    static final int MICROPHONE_PERMISSION = 14753;
    private static final String LOCAL = "http://127.0.0.1:8765/";
    private static final ThreadPoolExecutor WORK = new ThreadPoolExecutor(1, 1, 0, TimeUnit.SECONDS,
            new ArrayBlockingQueue<>(8));
    private final Activity screen;
    private final BooleanSupplier page;
    private final BooleanSupplier foreground;
    private final String csrf;
    private final long expires = SystemClock.elapsedRealtime() + 180_000;
    private final Handler main = new Handler(Looper.getMainLooper());
    private volatile boolean closed;
    private AlertDialog dialog;
    private Consumer<Intent> selection;
    private Runnable pendingUi;
    private AndroidBroadcastOwnerClient.Owner owner;
    private AndroidBroadcastPairingStore store;
    private boolean busy;
    private AndroidBroadcastTalk activeTalk;
    private AlertDialog talkWindow;
    private long talkEpoch;

    AndroidBroadcastSetup(Activity activity, BooleanSupplier currentPage, BooleanSupplier foreground, String csrf) {
        this.screen = activity;
        this.page = currentPage;
        this.foreground = foreground;
        this.csrf = csrf;
    }

    private boolean valid() {
        return !closed && page.getAsBoolean() && SystemClock.elapsedRealtime() < expires;
    }

    private static String cookie() { return CookieManager.getInstance().getCookie(LOCAL); }

    private AndroidBroadcastOwnerClient.Owner lookup() throws IOException {
        return AndroidBroadcastOwnerGate.PROCESS.confirm(this::valid, AndroidBroadcastSetup::cookie, csrf);
    }

    private void verify() throws IOException {
        if (owner == null || !owner.matches(lookup())) throw new IOException("Session changed");
    }

    void open() {
        submit(() -> {
            var confirmed = lookup();
            var pairing = new AndroidBroadcastPairingStore(confirmed.id(),
                    AndroidBroadcastPrivateFile.pairing(screen.getApplicationContext(), confirmed.id()));
            var snapshot = pairing.read(confirmed.id());
            return () -> {
                owner = confirmed;
                store = pairing;
                menu(snapshot);
            };
        });
    }

    void cancel() {
        closed = true;
        selection = null;
        pendingUi = null;
        if (dialog != null) dialog.dismiss();
        pauseTransmission();
    }

    void pauseTransmission() {
        talkEpoch++;
        if (activeTalk != null) activeTalk.close();
        activeTalk = null;
        AlertDialog old = talkWindow;
        talkWindow = null;
        if (old != null && old.isShowing()) old.dismiss();
    }

    interface Task { Runnable run() throws Exception; }
    private void submit(Task task) {
        if (!valid() || busy) return;
        busy = true;
        try {
            WORK.execute(() -> {
                Runnable result = null;
                if (valid()) {
                    try {
                        result = task.run();
                    } catch (Exception unavailable) {
                        result = () -> notice("Freigabe nicht möglich. Sitzung, Zertifikat und Fingerabdruck prüfen.");
                    }
                }
                Runnable action = result;
                main.post(() -> {
                    busy = false;
                    if (action != null) whenResumed(action);
                });
            });
        } catch (java.util.concurrent.RejectedExecutionException busyNow) {
            busy = false;
            notice("Die vorige Prüfung läuft noch.");
        }
    }

    private void menu(AndroidBroadcastPairingStore.Snapshot snapshot) {
        if (!valid()) return;
        var menu = new AlertDialog.Builder(screen).setTitle("Geschütztes Live-Audio")
                .setNegativeButton("Schließen", null);
        if (AndroidBroadcastReceiveService.activeLocally()) {
            menu.setMessage("Empfang aktiv. Die Android-Meldung zeigt ihn an. Zum Ändern der Freigaben erst stoppen.")
                    .setPositiveButton("Empfang stoppen", (d, w) -> AndroidBroadcastReceiveService.stopLocally(screen));
        } else if (snapshot.authority() == null) {
            menu.setMessage("Der Empfang ist aus. Wähle das öffentliche Zertifikat deiner Audio-Anlage. "
                            + "Den vollständigen SHA-256-Fingerabdruck separat am bekannten Gerät abgleichen.")
                    .setPositiveButton("Zertifikat auswählen", (d, w) -> pick(PairingKind.AUTHORITY, snapshot));
        } else {
            var options = new ArrayList<String>();
            var actions = new ArrayList<Runnable>();
            options.add("Absender-Zertifikat hinzufügen");
            actions.add(() -> pick(PairingKind.SENDER, snapshot));
            if (!snapshot.senders().isEmpty()) {
                options.add("Personen auswählen und Empfang starten");
                actions.add(() -> chooseAddress(snapshot));
            }
            options.add("Ziele fürs Senden verwalten");
            actions.add(() -> openDestinations(snapshot));
            options.add("Gekoppeltes Empfangsgerät entfernen");
            actions.add(() -> chooseRemoval(snapshot));
            menu.setItems(options.toArray(new String[0]), (d, which) -> actions.get(which).run());
        }
        show(menu);
    }

    private enum PairingKind { AUTHORITY, SENDER, RECEIVER }

    private AndroidBroadcastTargets targets(AndroidBroadcastPairingStore.Snapshot snapshot) {
        return new AndroidBroadcastTargets(owner.id(),
                AndroidBroadcastPrivateFile.targets(screen.getApplicationContext(), owner.id()), snapshot.authority());
    }

    private void pick(PairingKind kind, AndroidBroadcastPairingStore.Snapshot snapshot) {
        if (!valid() || selection != null || busy) return;
        selection = data -> {
            if (data.getData() == null || !valid()) return;
            readPin(kind, snapshot, data.getData());
        };
        try {
            screen.startActivityForResult(AndroidBroadcastPublicDocument.picker(), PICK_CERT);
        } catch (RuntimeException unavailable) {
            selection = null;
            notice("Dateiauswahl ist auf diesem Gerät nicht verfügbar.");
        }
    }

    void onCertificateResult(int code, Intent data) {
        var pending = selection;
        selection = null;
        if (valid() && pending != null && code == Activity.RESULT_OK && data != null) pending.accept(data);
    }

    private void readPin(PairingKind kind, AndroidBroadcastPairingStore.Snapshot snapshot, android.net.Uri uri) {
        var field = new EditText(screen);
        field.setHint("Vollständiger SHA-256-Fingerabdruck");
        field.setSingleLine(true);
        var label = new EditText(screen);
        label.setSingleLine(true);
        label.setHint(kind == PairingKind.RECEIVER ? "Name des Empfangsgeräts" : "Name der Person");
        var address = new EditText(screen);
        address.setHint("Private IPv4-Adresse des Empfangsgeräts");
        address.setSingleLine(true);
        var pane = new LinearLayout(screen);
        pane.setOrientation(LinearLayout.VERTICAL);
        int padding = (int) (24 * screen.getResources().getDisplayMetrics().density);
        pane.setPadding(padding, 0, padding, 0);
        var hint = new TextView(screen);
        hint.setText("Nicht aus der gewählten Datei abschreiben. Den Fingerabdruck vom bekannten Gerät vergleichen.");
        pane.addView(hint);
        if (kind != PairingKind.AUTHORITY) pane.addView(label);
        if (kind == PairingKind.RECEIVER) pane.addView(address);
        pane.addView(field);
        show(new AlertDialog.Builder(screen).setTitle(kind == PairingKind.AUTHORITY ? "Anlage bestätigen"
                        : kind == PairingKind.SENDER ? "Person koppeln" : "Empfangsgerät koppeln")
                .setView(pane).setNegativeButton("Abbrechen", null).setPositiveButton("Prüfen und speichern", (d, w) -> {
                    String pin = field.getText().toString();
                    String person = label.getText().toString();
                    String ip = address.getText().toString().trim();
                    submit(() -> {
                        verify();
                        var bytes = AndroidBroadcastPublicDocument.read(screen.getContentResolver(), uri);
                        verify();
                        if (kind == PairingKind.RECEIVER) {
                            var destinations = targets(snapshot);
                            destinations.add(owner.id(), person, ip, bytes, pin);
                            var choices = destinations.list(owner.id());
                            return () -> destinationsMenu(snapshot, choices);
                        }
                        var updated = kind == PairingKind.AUTHORITY ? store.installFirstAuthority(owner.id(), bytes, pin)
                                : store.addSender(owner.id(), UUID.randomUUID(), person, bytes, pin);
                        return () -> menu(updated);
                    });
                }));
    }

    private void chooseAddress(AndroidBroadcastPairingStore.Snapshot snapshot) {
        if (!valid()) return;
        var items = privateAddresses(AndroidLanNetwork.localIpv4Addresses());
        if (items.isEmpty()) {
            notice("Keine private lokale IPv4-Adresse. Verbinde dieses Gerät zuerst mit dem vorgesehenen WLAN.");
            return;
        }
        var labels = items.stream().map(a -> a.getHostAddress() + ":" + AndroidBroadcastTargets.PORT).toArray(String[]::new);
        show(new AlertDialog.Builder(screen).setTitle("Adresse dieses Empfängers")
                .setItems(labels, (d, which) -> chooseIdentity(snapshot, items.get(which)))
                .setNegativeButton("Abbrechen", null));
    }

    static List<InetAddress> privateAddresses(String assigned) {
        var addresses = new ArrayList<InetAddress>();
        if (assigned == null) return java.util.Collections.emptyList();
        for (String value : assigned.split(",", 32)) {
            if (!value.matches("[0-9]{1,3}(?:\\.[0-9]{1,3}){3}")) continue;
            try {
                String[] parts = value.split("\\.");
                byte[] raw = new byte[4];
                for (int i = 0; i < 4; i++) {
                    int n = Integer.parseInt(parts[i]);
                    if (n > 255) throw new IllegalArgumentException("Invalid address");
                    raw[i] = (byte) n;
                }
                var address = InetAddress.getByAddress(raw);
                if (address.isSiteLocalAddress() && !addresses.contains(address)) addresses.add(address);
            } catch (IOException | IllegalArgumentException invalid) { /* skip */ }
        }
        return java.util.Collections.unmodifiableList(addresses);
    }

    private void chooseIdentity(AndroidBroadcastPairingStore.Snapshot snapshot, InetAddress address) {
        if (!valid() || busy) return;
        var manager = screen.getSystemService(NotificationManager.class);
        if (manager == null || !manager.areNotificationsEnabled()) {
            if (Build.VERSION.SDK_INT >= 33 && screen.checkSelfPermission(android.Manifest.permission.POST_NOTIFICATIONS)
                    != android.content.pm.PackageManager.PERMISSION_GRANTED) {
                try {
                    screen.requestPermissions(new String[]{android.Manifest.permission.POST_NOTIFICATIONS},
                            NOTIFICATION_PERMISSION);
                } catch (RuntimeException unavailable) {
                    notice("Erlaube Android-Meldungen, damit du den Empfang sehen und stoppen kannst.");
                }
            } else {
                notice("Erlaube Android-Meldungen, damit du den Empfang sehen und stoppen kannst.");
            }
            return;
        }
        try {
            KeyChain.choosePrivateKeyAlias(screen, alias -> main.post(() -> {
                if (!valid() || alias == null) return;
                submit(() -> {
                    verify();
                    var authority = snapshot.authority();
                    var tls = AndroidBroadcastKeyChain.open(screen.getApplicationContext(), alias,
                            authority.certificate(), authority.fingerprint(), AndroidBroadcastTls.Role.RECEIVER);
                    verify();
                    if (!privateAddresses(AndroidLanNetwork.localIpv4Addresses()).contains(address)) {
                        throw new IOException("Local audio address changed");
                    }
                    var lease = runtimeLease();
                    var prepared = new AndroidBroadcastReceiverScreen.Prepared(owner, tls, address, AndroidBroadcastTargets.PORT,
                            snapshot.senders(), authority.fingerprint(), lease);
                    return () -> whenResumed(() -> AndroidBroadcastReceiverScreen.show(screen, prepared, this::lookup,
                            task -> WORK.execute(task), this::valid));
                });
            }), new String[]{"EC", "RSA"}, null, null, -1, null);
        } catch (RuntimeException unavailable) {
            notice("Android konnte die lokale Empfängeridentität nicht öffnen.");
        }
    }

    private AndroidBroadcastRuntimeLease runtimeLease() {
        var gate = AndroidBroadcastOwnerGate.PROCESS;
        var runtime = gate.lifetime();
        String currentCsrf = csrf;
        return new AndroidBroadcastRuntimeLease(owner, runtime,
                () -> gate.confirm(runtime, AndroidBroadcastSetup::cookie, currentCsrf), SystemClock::elapsedRealtime);
    }

    private void openDestinations(AndroidBroadcastPairingStore.Snapshot snapshot) {
        submit(() -> {
            verify();
            var choices = targets(snapshot).list(owner.id());
            return () -> destinationsMenu(snapshot, choices);
        });
    }

    private void destinationsMenu(AndroidBroadcastPairingStore.Snapshot snapshot,
                                  List<AndroidBroadcastTargets.Destination> choices) {
        var labels = choices.stream().map(t -> t.label() + " · " + t.address().getHostAddress()
                + " · " + t.pin().substring(0, 8)).toArray(String[]::new);
        boolean[] selected = new boolean[choices.size()];
        var options = new AlertDialog.Builder(screen).setTitle("Empfangsgeräte fürs Senden")
                .setMultiChoiceItems(labels, selected, (d, which, checked) -> selected[which] = checked)
                .setNeutralButton("Gerät hinzufügen", (d, which) -> pick(PairingKind.RECEIVER, snapshot))
                .setPositiveButton("Senden vorbereiten", (d, which) -> {
                    var requested = new ArrayList<AndroidBroadcastTargets.Destination>();
                    for (int i = 0; i < selected.length; i++) if (selected[i]) requested.add(choices.get(i));
                    if (requested.isEmpty()) notice("Wähle mindestens ein gekoppeltes Gerät.");
                    else prepareSender(snapshot, requested);
                }).setNegativeButton("Schließen", null);
        show(options);
    }

    private void chooseRemoval(AndroidBroadcastPairingStore.Snapshot snapshot) {
        submit(() -> {
            verify();
            var choices = targets(snapshot).list(owner.id());
            return () -> {
                if (choices.isEmpty()) {
                    notice("Es sind keine Ziele gespeichert.");
                    return;
                }
                var labels = choices.stream().map(t -> t.label() + " · " + t.address().getHostAddress())
                        .toArray(String[]::new);
                show(new AlertDialog.Builder(screen).setTitle("Welches Ziel entfernen?")
                        .setItems(labels, (d, index) -> confirmRemoval(snapshot, choices.get(index)))
                        .setNegativeButton("Abbrechen", null));
            };
        });
    }

    private void confirmRemoval(AndroidBroadcastPairingStore.Snapshot snapshot,
                                AndroidBroadcastTargets.Destination choice) {
        show(new AlertDialog.Builder(screen).setTitle("Empfangsgerät entfernen?")
                .setMessage(choice.label() + " wird auf diesem Gerät nicht mehr zum Senden angeboten.")
                .setNegativeButton("Abbrechen", null).setPositiveButton("Entfernen", (d, w) -> submit(() -> {
                    verify();
                    targets(snapshot).remove(owner.id(), choice.pin());
                    return () -> menu(snapshot);
                })));
    }

    private void prepareSender(AndroidBroadcastPairingStore.Snapshot snapshot,
                               List<AndroidBroadcastTargets.Destination> requested) {
        if (screen.checkSelfPermission(android.Manifest.permission.RECORD_AUDIO)
                != android.content.pm.PackageManager.PERMISSION_GRANTED) {
            try {
                screen.requestPermissions(new String[]{android.Manifest.permission.RECORD_AUDIO}, MICROPHONE_PERMISSION);
            } catch (RuntimeException unavailable) {
                notice("Ohne die Android-Mikrofonfreigabe wird nichts gesendet.");
            }
            return;
        }
        try {
            KeyChain.choosePrivateKeyAlias(screen, alias -> main.post(() -> {
                if (alias == null || !valid()) return;
                submit(() -> {
                    verify();
                    var authority = snapshot.authority();
                    var current = targets(snapshot).list(owner.id());
                    if (!current.containsAll(requested)) throw new IOException("Paired destinations changed");
                    var tls = AndroidBroadcastKeyChain.open(screen.getApplicationContext(), alias,
                            authority.certificate(), authority.fingerprint(), AndroidBroadcastTls.Role.SENDER);
                    verify();
                    var destinations = new ArrayList<AndroidBroadcastFanout.Target>();
                    for (var item : requested) {
                        destinations.add(new AndroidBroadcastFanout.Target(item.address(), AndroidBroadcastTargets.PORT,
                                item.certificateName(), item.pin(), tls));
                    }
                    return () -> talkDialog(destinations, requested);
                });
            }), new String[]{"EC", "RSA"}, null, null, -1, null);
        } catch (RuntimeException unavailable) {
            notice("Android konnte die lokale Absenderidentität nicht öffnen.");
        }
    }

    private void talkDialog(List<AndroidBroadcastFanout.Target> destinations,
                            List<AndroidBroadcastTargets.Destination> requested) {
        if (!valid()) return;
        var status = new TextView(screen);
        int inset = (int) (24 * screen.getResources().getDisplayMetrics().density);
        status.setPadding(inset, inset, inset, inset);
        String names = requested.stream().map(AndroidBroadcastTargets.Destination::label)
                .collect(java.util.stream.Collectors.joining(", "));
        status.setText("Ziele: " + names + ". Mikrofon ist aus. Android beendet die Sendung spätestens nach 60 Sekunden.");
        if (dialog != null) dialog.dismiss();
        var talk = new AlertDialog.Builder(screen).setTitle("Geschützt sprechen")
                .setView(status).setPositiveButton("Jetzt sprechen", null)
                .setNegativeButton("Schließen", null).create();
        talk.setOnDismissListener(ignored -> pauseTransmission());
        dialog = talk;
        talkWindow = talk;
        talk.show();
        var button = talk.getButton(AlertDialog.BUTTON_POSITIVE);
        button.setOnClickListener(v -> {
            if (!valid() || !talk.isShowing()) return;
            if (activeTalk != null) {
                pauseTransmission();
                return;
            }
            if (screen.checkSelfPermission(android.Manifest.permission.RECORD_AUDIO)
                    != android.content.pm.PackageManager.PERMISSION_GRANTED) {
                status.setText("Android-Mikrofonfreigabe fehlt. Nichts gesendet.");
                return;
            }
            long session = ++talkEpoch;
            var capture = new AndroidBroadcastTalk(runtimeLease(), destinations,
                    () -> valid() && foreground.getAsBoolean() && !screen.isFinishing() && !screen.isDestroyed()
                            && screen.checkSelfPermission(android.Manifest.permission.RECORD_AUDIO)
                            == android.content.pm.PackageManager.PERMISSION_GRANTED,
                    state -> main.post(() -> {
                        if (session != talkEpoch || !talk.isShowing() || !valid()) return;
                        status.setText(state.message());
                        if (state.finished()) {
                            activeTalk = null;
                            button.setText("Jetzt sprechen");
                        }
                    }));
            if (!capture.start()) {
                capture.close();
                status.setText("Eine vorige Sendung läuft noch aus.");
                return;
            }
            activeTalk = capture;
            status.setText("Lokale Freigabe wird noch einmal geprüft …");
            button.setText("Senden stoppen");
        });
    }

    void onMicrophonePermission() {
        if (valid()) notice("Mikrofon bleibt aus. Wähle die Ziele erneut, wenn du senden möchtest.");
    }

    void onNotificationPermission() {
        if (valid()) notice("Wenn Meldungen erlaubt sind, den Empfänger erneut auswählen.");
    }

    private void notice(String message) {
        show(new AlertDialog.Builder(screen).setTitle("Geschützter Live-Audio-Empfang")
                .setMessage(message).setPositiveButton("Schließen", null));
    }

    private void whenResumed(Runnable action) {
        if (!valid() || screen.isFinishing() || screen.isDestroyed()) return;
        if (foreground.getAsBoolean() && screen.hasWindowFocus()) action.run();
        else pendingUi = action;
    }

    void foregroundReturned() {
        if (pendingUi == null || !foreground.getAsBoolean() || !screen.hasWindowFocus()) return;
        var action = pendingUi;
        pendingUi = null;
        whenResumed(action);
    }

    private void show(AlertDialog.Builder content) {
        whenResumed(() -> {
            if (dialog != null) dialog.dismiss();
            dialog = content.show();
        });
    }
}
