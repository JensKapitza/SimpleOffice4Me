package de.simpleoffice4me.android;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.DataInputStream;
import java.io.DataOutputStream;
import java.io.IOException;
import java.security.GeneralSecurityException;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Objects;
import java.util.UUID;
import java.util.regex.Pattern;

/** Stores reviewed public identities only. Runtime microphone/receiver state is never persisted here. */
final class AndroidBroadcastPairingStore {
    private static final int MAGIC = 0x534F4101;
    private static final int MAX_SENDERS = 32;
    static final int MAX_BYTES = 640_000;
    private static final Pattern OWNER = Pattern.compile("[0-9a-f]{64}");

    interface Disk {
        byte[] read() throws IOException;
        void replace(byte[] payload) throws IOException;
    }
    record Snapshot(AndroidBroadcastEnrollment.ReviewedAuthority authority,
                    List<AndroidBroadcastEnrollment.Sender> senders) {
        Snapshot { senders = java.util.Collections.unmodifiableList(new ArrayList<>(senders)); }
    }

    private record Entry(UUID person, String label, String pin, byte[] certificate) {}
    private record FileData(String authorityPin, byte[] authority, List<Entry> entries) {}
    private final String owner;
    private final Disk disk;

    AndroidBroadcastPairingStore(String verifiedOwner, Disk disk) {
        if (verifiedOwner == null || !OWNER.matcher(verifiedOwner).matches()) {
            throw new IllegalArgumentException("Invalid audio pairing owner");
        }
        owner = verifiedOwner;
        this.disk = Objects.requireNonNull(disk);
    }

    synchronized Snapshot read(String verifiedOwner) throws IOException, GeneralSecurityException {
        requireOwner(verifiedOwner);
        FileData data = load();
        if (data == null) return new Snapshot(null, java.util.Collections.emptyList());
        return snapshot(data);
    }

    /** Caller verifies this came from the local chooser and separate fingerprint confirmation. */
    synchronized Snapshot installFirstAuthority(String verifiedOwner, byte[] ca, String pin)
            throws IOException, GeneralSecurityException {
        requireOwner(verifiedOwner);
        if (load() != null) throw new IOException("An existing local audio trust root would be replaced");
        byte[] input = ca == null ? null : ca.clone();
        var reviewed = AndroidBroadcastEnrollment.confirmAuthority(input, pin);
        var data = new FileData(reviewed.fingerprint(), input, java.util.Collections.emptyList());
        store(data);
        return new Snapshot(reviewed, java.util.Collections.emptyList());
    }

    /** No authorization changes or listener startup result from adding a verified public identity. */
    synchronized Snapshot addSender(String verifiedOwner, UUID person, String label, byte[] cert, String pin)
            throws IOException, GeneralSecurityException {
        requireOwner(verifiedOwner);
        FileData existing = load();
        if (existing == null) throw new IOException("No reviewed audio trust root");
        Snapshot before = snapshot(existing);
        byte[] copy = cert == null ? null : cert.clone();
        var candidate = AndroidBroadcastEnrollment.confirmSender(person, label,
                java.util.Collections.singletonList(copy), pin, before.authority());
        for (Entry entry : existing.entries()) {
            if (entry.pin().equals(candidate.certificatePin())) {
                if (entry.person().equals(candidate.personId()) && entry.label().equals(candidate.localLabel())) return before;
                throw new IOException("A certificate cannot identify another person");
            }
            if (entry.person().equals(candidate.personId()) && !entry.label().equals(candidate.localLabel())) {
                throw new IOException("A local person already has another label");
            }
        }
        if (existing.entries().size() == MAX_SENDERS) throw new IOException("Too many reviewed audio senders");
        var entries = new ArrayList<>(existing.entries());
        entries.add(new Entry(candidate.personId(), candidate.localLabel(), candidate.certificatePin(), copy));
        var after = new FileData(existing.authorityPin(), existing.authority(), entries);
        store(after);
        var accepted = new ArrayList<>(before.senders());
        accepted.add(candidate);
        return new Snapshot(before.authority(), accepted);
    }

    private void requireOwner(String verifiedOwner) throws IOException {
        if (!owner.equals(verifiedOwner)) throw new IOException("The current user does not own this audio setup");
    }

    private static Snapshot snapshot(FileData data) throws GeneralSecurityException, IOException {
        var ca = AndroidBroadcastEnrollment.confirmAuthority(data.authority(), data.authorityPin());
        var senders = new ArrayList<AndroidBroadcastEnrollment.Sender>();
        var pins = new HashSet<String>();
        for (Entry entry : data.entries()) {
            var sender = AndroidBroadcastEnrollment.confirmSender(entry.person(), entry.label(),
                    java.util.Collections.singletonList(entry.certificate()), entry.pin(), ca);
            if (!pins.add(sender.certificatePin())) throw new IOException("Duplicate public audio identity");
            senders.add(sender);
        }
        return new Snapshot(ca, senders);
    }

    private FileData load() throws IOException {
        byte[] bytes = disk.read();
        if (bytes == null) return null;
        if (bytes.length > MAX_BYTES) throw new IOException("Audio pairing profile too large");
        try (var in = new DataInputStream(new ByteArrayInputStream(bytes))) {
            if (in.readInt() != MAGIC || !owner.equals(in.readUTF())) throw new IOException("Wrong audio pairing profile");
            String caPin = in.readUTF();
            byte[] ca = blob(in);
            int size = in.readInt();
            if (size < 0 || size > MAX_SENDERS) throw new IOException("Invalid number of paired senders");
            var entries = new ArrayList<Entry>(size);
            for (int i = 0; i < size; i++) {
                entries.add(new Entry(new UUID(in.readLong(), in.readLong()), in.readUTF(), in.readUTF(), blob(in)));
            }
            if (in.read() != -1) throw new IOException("Trailing data in audio pairing profile");
            return new FileData(caPin, ca, entries);
        }
    }

    private static byte[] blob(DataInputStream in) throws IOException {
        int size = in.readInt();
        if (size <= 0 || size > AndroidBroadcastEnrollment.MAX_CERT_BYTES) throw new IOException("Invalid public certificate");
        byte[] bytes = new byte[size];
        in.readFully(bytes);
        return bytes;
    }

    private void store(FileData accepted) throws IOException {
        var buffer = new ByteArrayOutputStream();
        try (var out = new DataOutputStream(buffer)) {
            out.writeInt(MAGIC);
            out.writeUTF(owner);
            out.writeUTF(accepted.authorityPin());
            writeBlob(out, accepted.authority());
            out.writeInt(accepted.entries().size());
            for (Entry entry : accepted.entries()) {
                out.writeLong(entry.person().getMostSignificantBits());
                out.writeLong(entry.person().getLeastSignificantBits());
                out.writeUTF(entry.label());
                out.writeUTF(entry.pin());
                writeBlob(out, entry.certificate());
            }
        }
        if (buffer.size() > MAX_BYTES) throw new IOException("Audio pairing profile too large");
        disk.replace(buffer.toByteArray());
    }

    private static void writeBlob(DataOutputStream out, byte[] data) throws IOException {
        out.writeInt(data.length);
        out.write(data);
    }
}
