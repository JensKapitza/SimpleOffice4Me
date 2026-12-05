package de.simpleoffice4me.android;

import android.Manifest;
import android.content.Context;
import android.content.pm.PackageManager;
import android.os.SystemClock;
import java.net.InetAddress;
import java.security.KeyStore;
import java.security.PrivateKey;
import java.security.cert.CertificateFactory;
import java.security.cert.X509Certificate;
import java.util.Arrays;
import java.util.Collections;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ScheduledThreadPoolExecutor;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import javax.net.ssl.SSLContext;

/** Only runs inside the existing disposable Android instrumentation. No microphone or external targets. */
final class AndroidProtectedAudioAcceptance {
    private static final String ASSETS = "broadcast-acceptance/";
    private static final char[] SYNTHETIC = "synthetic-fixture-only".toCharArray();
    private static final String OWNER = "e".repeat(64);

    private record Identity(PrivateKey key, X509Certificate[] chain) {}
    private record Material(SSLContext tls, String pin) {}

    private AndroidProtectedAudioAcceptance() {}

    static void verify(Context target, Context fixtures) throws Exception {
        require(target.checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED,
                "Protected audio fixture must not have microphone permission");
        X509Certificate authority;
        try (var data = fixtures.getAssets().open(ASSETS + "authority.pem")) {
            authority = (X509Certificate) CertificateFactory.getInstance("X.509").generateCertificate(data);
        }
        var receive = material(fixtures, "receiver", authority, AndroidBroadcastTls.Role.RECEIVER);
        var send = material(fixtures, "sender", authority, AndroidBroadcastTls.Role.SENDER);
        var allowedPolicy = policy();
        var deniedPolicy = policy();
        allowedPolicy.changeGrant(OWNER, send.pin(), true);
        require(allowedPolicy.activate(OWNER, Collections.singleton(send.pin())), "Synthetic allowlist not armed");
        require(deniedPolicy.activate(OWNER, Collections.emptySet()), "Synthetic deny-list not armed");
        var loop = InetAddress.getByAddress(new byte[]{127, 0, 0, 1});
        var pcm = new CountDownLatch(1);
        var decoderOpened = new CountDownLatch(1);
        var deniedChecked = new CountDownLatch(1);
        var unexpectedOpen = new AtomicInteger();
        var listenerFailure = new AtomicInteger();
        var denied = new AndroidBroadcastStream.Policy() {
            @Override public boolean permits(String pin) {
                if (send.pin().equals(pin)) deniedChecked.countDown();
                return deniedPolicy.permits(pin);
            }
            @Override public boolean claimStream(String pin, java.util.UUID id, long expiry) {
                return deniedPolicy.claimStream(pin, id, expiry);
            }
            @Override public boolean forwardIfAllowed(String pin, Runnable task) {
                return deniedPolicy.forwardIfAllowed(pin, task);
            }
        };
        var timer = new ScheduledThreadPoolExecutor(2);
        try (var allowed = AndroidBroadcastListener.start(receive.tls(), loop, 0, allowedPolicy,
                     (active, stop) -> {
                         var device = AndroidBroadcastPlayback.open(target, active, stop, pcm::countDown);
                         decoderOpened.countDown();
                         return device;
                     }, listenerFailure::incrementAndGet);
             var blocked = AndroidBroadcastListener.start(receive.tls(), loop, 0, denied,
                     (active, stop) -> {
                         unexpectedOpen.incrementAndGet();
                         throw new java.io.IOException("No authorization for this fixture");
                     }, listenerFailure::incrementAndGet);
             var sender = new AndroidBroadcastFanout(Arrays.asList(
                     destination(loop, allowed, receive, send), destination(loop, blocked, receive, send)), timer)) {
            var samples = AndroidAudioRtpAcceptance.tonePayloads();
            require(sender.offer(samples[0]), "No protected transport accepted its initial frame");
            // Do not fill the short live queue while the AVD opens TLS and its codec.
            require(decoderOpened.await(4, TimeUnit.SECONDS), "Authorized Android decoder did not open over TLS");
            for (int i = 1; i < 80; i++) {
                require(sender.offer(samples[i % samples.length]), "No protected transport accepted a test frame");
                SystemClock.sleep(20);
                if (pcm.getCount() == 0 && deniedChecked.getCount() == 0) break;
            }
            require(pcm.await(4, TimeUnit.SECONDS), "Authorized Android AudioTrack never accepted decoded PCM");
            require(deniedChecked.await(4, TimeUnit.SECONDS), "Unapproved receiver was not exercised");
            require(unexpectedOpen.get() == 0, "Unapproved receiver opened a playback device");
            require(listenerFailure.get() == 0, "An Android TLS receiver stopped unexpectedly");
        } finally {
            allowedPolicy.close();
            deniedPolicy.close();
            timer.shutdown();
        }
    }

    private static Material material(Context fixtures, String name, X509Certificate authority,
                                     AndroidBroadcastTls.Role role) throws Exception {
        var store = KeyStore.getInstance("PKCS12");
        try (var data = fixtures.getAssets().open(ASSETS + name + ".p12")) { store.load(data, SYNTHETIC); }
        String alias = store.aliases().nextElement();
        var chain = Arrays.stream(store.getCertificateChain(alias)).map(X509Certificate.class::cast)
                .toArray(X509Certificate[]::new);
        var key = (PrivateKey) store.getKey(alias, SYNTHETIC);
        return new Material(AndroidBroadcastTls.selectedIdentity(key, chain, authority,
                AndroidBroadcastStream.certificatePin(authority), role),
                AndroidBroadcastStream.certificatePin(chain[0]));
    }

    private static AndroidBroadcastFanout.Target destination(InetAddress loop, AndroidBroadcastListener server,
                                                            Material receive, Material send) {
        return new AndroidBroadcastFanout.Target(loop, server.port(), "localhost", receive.pin(), send.tls());
    }

    private static AndroidBroadcastRecipientPolicy policy() throws Exception {
        return new AndroidBroadcastRecipientPolicy(OWNER, new AndroidBroadcastRecipientPolicy.Store() {
            private byte[] content;
            @Override public byte[] read() { return content; }
            @Override public void replace(byte[] payload) { content = payload.clone(); }
        }, System::currentTimeMillis);
    }

    private static void require(boolean valid, String failure) {
        if (!valid) throw new AssertionError(failure);
    }
}
