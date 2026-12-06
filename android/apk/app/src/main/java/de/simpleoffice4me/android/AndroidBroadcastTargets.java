package de.simpleoffice4me.android;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.DataInputStream;
import java.io.DataOutputStream;
import java.io.IOException;
import java.net.InetAddress;
import java.security.GeneralSecurityException;
import java.security.cert.X509Certificate;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Objects;

/** Receiver address/identity selected locally on the sending device. Never stores audio or active state. */
final class AndroidBroadcastTargets {
    static final int PORT = 5443;
    static final int MAX_TARGETS = 8;
    static final int MAX_BYTES = 150_000;
    private static final int MAGIC = 0x534F5401;
    private final String owner;
    private final AndroidBroadcastPairingStore.Disk disk;
    private final AndroidBroadcastEnrollment.ReviewedAuthority authority;

    record Destination(String label, InetAddress address, String certificateName, String pin) {}
    private record Entry(String label, String address, String pin, byte[] certificate) {}
    private record Checked(Entry entry, Destination destination) {}

    AndroidBroadcastTargets(String owner, AndroidBroadcastPairingStore.Disk disk,
                            AndroidBroadcastEnrollment.ReviewedAuthority authority) {
        if (owner == null || !owner.matches("[a-f0-9]{64}")) throw new IllegalArgumentException("Invalid local owner");
        this.owner = owner;
        this.disk = Objects.requireNonNull(disk);
        this.authority = Objects.requireNonNull(authority);
    }

    synchronized List<Destination> list(String current) throws IOException, GeneralSecurityException {
        requireOwner(current);
        var verified = new ArrayList<Destination>();
        for (var item : read()) verified.add(check(item).destination());
        return Collections.unmodifiableList(verified);
    }

    synchronized void add(String current, String caption, String ip, byte[] certificate, String pin)
            throws IOException, GeneralSecurityException {
        requireOwner(current);
        var candidate = check(new Entry(caption, ip, pin, certificate == null ? null : certificate.clone()));
        var entries = read();
        // Reconfirming the same certificate may move a receiver to its new DHCP
        // address. A different certificate cannot silently replace a saved route.
        for (Entry entry : entries) {
            if (entry.address().equals(candidate.entry().address()) && !entry.pin().equals(candidate.entry().pin())) {
                throw new IOException("Remove the old paired address first");
            }
        }
        entries.removeIf(entry -> entry.pin().equals(candidate.entry().pin()));
        if (entries.size() >= MAX_TARGETS) throw new IOException("Too many paired audio destinations");
        entries.add(candidate.entry());
        save(entries);
    }

    synchronized void remove(String current, String pin) throws IOException, GeneralSecurityException {
        requireOwner(current);
        var entries = read();
        if (entries.removeIf(entry -> entry.pin().equals(pin))) save(entries);
    }

    private Checked check(Entry item) throws IOException, GeneralSecurityException {
        var addresses = AndroidBroadcastSetup.privateAddresses(item.address());
        if (addresses.size() != 1 || !addresses.get(0).getHostAddress().equals(item.address())) {
            throw new IOException("Enter one private numeric receiver IPv4 address");
        }
        var x509 = AndroidBroadcastEnrollment.confirmReceiver(item.certificate(), item.pin(), authority);
        String hostname = exactCertificateName(x509, addresses.get(0));
        String pin = AndroidBroadcastStream.certificatePin(x509);
        String name = AndroidBroadcastEnrollment.label(item.label());
        var verified = new Entry(name, item.address(), pin, item.certificate());
        return new Checked(verified, new Destination(name, addresses.get(0), hostname, pin));
    }

    private static String exactCertificateName(X509Certificate certificate, InetAddress address)
            throws GeneralSecurityException {
        var names = certificate.getSubjectAlternativeNames();
        if (names != null) {
            String firstName = null;
            for (var pair : names) {
                if (pair.size() != 2 || !(pair.get(1) instanceof String)) continue;
                String value = ((String) pair.get(1)).toLowerCase(Locale.ROOT);
                if (Integer.valueOf(7).equals(pair.get(0)) && address.getHostAddress().equals(value)) return value;
                if (firstName == null && Integer.valueOf(2).equals(pair.get(0))
                        && value.length() <= 253 && value.matches("[a-z][a-z0-9-]{0,62}(?:\\.[a-z0-9][a-z0-9-]{0,62})*")) {
                    firstName = value;
                }
            }
            if (firstName != null) return firstName;
        }
        throw new GeneralSecurityException("Receiver requires an exact DNS name or matching IP in its certificate");
    }

    private void requireOwner(String current) throws IOException {
        if (!owner.equals(current)) throw new IOException("The current user does not own these audio destinations");
    }

    private ArrayList<Entry> read() throws IOException, GeneralSecurityException {
        var entries = new ArrayList<Entry>();
        byte[] source = disk.read();
        if (source == null) return entries;
        if (source.length > MAX_BYTES) throw new IOException("Too many destination bytes");
        try (var input = new DataInputStream(new ByteArrayInputStream(source))) {
            if (input.readInt() != MAGIC || !owner.equals(input.readUTF()) || !authority.fingerprint().equals(input.readUTF())) {
                throw new IOException("Wrong audio destination scope");
            }
            int count = input.readInt();
            if (count < 0 || count > MAX_TARGETS) throw new IOException("Invalid audio destination count");
            var seen = new HashSet<String>();
            var pins = new HashSet<String>();
            for (int i = 0; i < count; i++) {
                String label = input.readUTF(), address = input.readUTF(), pin = input.readUTF();
                int length = input.readInt();
                if (length < 1 || length > AndroidBroadcastEnrollment.MAX_CERT_BYTES) throw new IOException("Invalid certificate size");
                byte[] cert = new byte[length];
                input.readFully(cert);
                if (!seen.add(address) || !pins.add(pin)) throw new IOException("Duplicate paired destination");
                entries.add(check(new Entry(label, address, pin, cert)).entry());
            }
            if (input.read() != -1) throw new IOException("Unexpected trailing destination bytes");
        }
        return entries;
    }

    private void save(List<Entry> entries) throws IOException {
        var bytes = new ByteArrayOutputStream();
        try (var out = new DataOutputStream(bytes)) {
            out.writeInt(MAGIC);
            out.writeUTF(owner);
            out.writeUTF(authority.fingerprint());
            out.writeInt(entries.size());
            for (var entry : entries) {
                out.writeUTF(entry.label());
                out.writeUTF(entry.address());
                out.writeUTF(entry.pin());
                out.writeInt(entry.certificate().length);
                out.write(entry.certificate());
            }
        }
        if (bytes.size() > MAX_BYTES) throw new IOException("Too many audio destination bytes");
        disk.replace(bytes.toByteArray());
    }
}
