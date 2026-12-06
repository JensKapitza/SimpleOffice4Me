package de.simpleoffice4me.android;

import java.io.ByteArrayInputStream;
import java.io.IOException;
import java.security.GeneralSecurityException;
import java.security.cert.CertificateFactory;
import java.security.cert.X509Certificate;
import org.junit.Test;
import static org.junit.Assert.*;

public class AndroidBroadcastTargetsTest {
    private static final String OWNER = "1".repeat(64);

    private static byte[] cert(String name) throws IOException {
        try (var stream = AndroidBroadcastTargetsTest.class.getResourceAsStream("/broadcast-public/" + name + ".pem")) {
            if (stream == null) throw new IOException("Missing public test certificate");
            return stream.readAllBytes();
        }
    }

    private static String pin(byte[] certificate) throws GeneralSecurityException {
        return AndroidBroadcastStream.certificatePin((X509Certificate) CertificateFactory.getInstance("X.509")
                .generateCertificate(new ByteArrayInputStream(certificate)));
    }

    private static final class Memory implements AndroidBroadcastPairingStore.Disk {
        private byte[] bytes;
        @Override public byte[] read() { return bytes; }
        @Override public void replace(byte[] payload) { bytes = payload.clone(); }
    }

    private static AndroidBroadcastTargets targets(Memory disk) throws Exception {
        byte[] ca = cert("authority");
        return new AndroidBroadcastTargets(OWNER, disk, AndroidBroadcastEnrollment.confirmAuthority(ca, pin(ca)));
    }

    @Test public void reviewedReceiversStaySeparateAndSameCertificateCanMove() throws Exception {
        var disk = new Memory();
        var store = targets(disk);
        byte[] one = cert("floor-one"), two = cert("floor-two");
        store.add(OWNER, "Etage eins", "192.168.10.11", one, pin(one));
        store.add(OWNER, "Etage zwei", "192.168.10.12", two, pin(two));
        var fresh = targets(disk).list(OWNER);
        assertEquals(2, fresh.size());
        assertEquals("floor-one.test", fresh.get(0).certificateName());
        assertEquals(pin(two), fresh.get(1).pin());

        assertThrows(IOException.class, () -> store.add(OWNER, "Fremder", "192.168.10.11", two, pin(two)));
        store.add(OWNER, "Etage eins umgezogen", "192.168.10.21", one, pin(one));
        assertEquals("192.168.10.21", store.list(OWNER).get(1).address().getHostAddress());
        store.remove(OWNER, pin(one));
        assertEquals(1, targets(disk).list(OWNER).size());
    }

    @Test public void UntrustedIdentityAddressAndAccountDoNotWrite() throws Exception {
        var disk = new Memory();
        var store = targets(disk);
        byte[] one = cert("floor-one"), sender = cert("sender");
        assertThrows(GeneralSecurityException.class, () -> store.add(OWNER, "Sender", "10.0.0.3", sender, pin(sender)));
        assertThrows(GeneralSecurityException.class, () -> store.add(OWNER, "Wrong pin", "10.0.0.3", one, pin(sender)));
        for (String invalid : new String[]{"127.0.0.1", "198.51.100.1", "10.0.0.4,10.0.0.5", "floor-one.test"}) {
            assertThrows(IOException.class, () -> store.add(OWNER, "Not private", invalid, one, pin(one)));
        }
        assertThrows(IOException.class, () -> store.add("2".repeat(64), "Other account", "10.0.0.3", one, pin(one)));
        assertNull(disk.read());
    }
}
