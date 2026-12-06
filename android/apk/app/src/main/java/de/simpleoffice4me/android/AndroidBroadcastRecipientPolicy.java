package de.simpleoffice4me.android;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.DataInputStream;
import java.io.DataOutputStream;
import java.io.IOException;
import java.util.HashMap;
import java.util.HashSet;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.function.LongSupplier;
import java.util.regex.Pattern;

/** Receiver-owned authorization and short replay history, scoped to one verified local owner. */
final class AndroidBroadcastRecipientPolicy implements AndroidBroadcastStream.Policy {
    private static final int MAGIC = 0x534F5001;
    private static final int MAX_GRANTS = 64;
    private static final int MAX_REPLAY_IDS = 256;
    private static final long REPLAY_RETENTION_MS = 62_000;
    static final int MAX_STORE_BYTES = 32_768;
    private static final Pattern PIN = Pattern.compile("[0-9a-f]{64}");
    private static final Pattern OWNER = Pattern.compile("[A-Za-z0-9_:@.-]{1,160}");

    interface Store {
        byte[] read() throws IOException;
        void replace(byte[] payload) throws IOException;
    }
    private record Replay(String pin, UUID id) {}
    private final String owner;
    private final Store disk;
    private final LongSupplier time;
    private final Set<String> approved = new HashSet<>();
    private final Map<Replay, Long> replay = new HashMap<>();
    private boolean closed;
    private boolean activated;

    AndroidBroadcastRecipientPolicy(String verifiedOwner, Store disk, LongSupplier time) throws IOException {
        if (verifiedOwner == null || !OWNER.matcher(verifiedOwner).matches()) {
            throw new IllegalArgumentException("Invalid local owner");
        }
        owner = verifiedOwner;
        this.disk = disk;
        this.time = time;
        byte[] bytes = disk.read();
        if (bytes != null) load(bytes);
    }

    /** The visible receiver owner must confirm the complete set of grants for this start. */
    synchronized boolean activate(String verifiedOwner, Set<String> reviewedPins) {
        if (closed || activated || !owner.equals(verifiedOwner) || !approved.equals(reviewedPins)) return false;
        activated = true;
        return true;
    }

    /** Caller passes only pins from the local pairing UI, not from an incoming stream or shared peer role. */
    synchronized void changeGrant(String verifiedOwner, String pin, boolean enabled) throws IOException {
        if (!owner.equals(verifiedOwner) || closed) throw new IOException("Recipient no longer authorized");
        if (!validPin(pin)) throw new IllegalArgumentException("Invalid paired sender");
        if (enabled == approved.contains(pin)) return;
        if (enabled && approved.size() >= MAX_GRANTS) throw new IOException("Too many approved senders");
        if (enabled) approved.add(pin);
        else approved.remove(pin);
        persist();
    }

    synchronized void replaceReviewedGrants(String verifiedOwner, Set<String> pins) throws IOException {
        if (!owner.equals(verifiedOwner) || closed || activated) {
            throw new IOException("Recipient choices require a fresh locally reviewed session");
        }
        Set<String> selected = java.util.Collections.unmodifiableSet(new java.util.HashSet<>(pins));
        if (selected.isEmpty() || selected.size() > MAX_GRANTS || !selected.stream().allMatch(
                AndroidBroadcastRecipientPolicy::validPin)) {
            throw new IllegalArgumentException("Invalid reviewed recipient set");
        }
        if (!approved.equals(selected)) {
            approved.clear();
            approved.addAll(selected);
            persist();
        }
    }

    @Override public synchronized boolean permits(String pin) {
        return !closed && activated && approved.contains(pin);
    }

    @Override public synchronized boolean claimStream(String pin, UUID id, long expiresAtMillis) {
        long now = time.getAsLong();
        if (!permits(pin) || id == null || expiresAtMillis < now || expiresAtMillis - now > 1500) return false;
        replay.values().removeIf(until -> until < now);
        Replay key = new Replay(pin, id);
        if (replay.containsKey(key) || replay.size() >= MAX_REPLAY_IDS) return false;
        replay.put(key, now + REPLAY_RETENTION_MS);
        try {
            persist();
            return true;
        } catch (IOException failed) {
            return false; // persist closed all grants; never play a stream that could not be claimed.
        }
    }

    @Override public synchronized boolean forwardIfAllowed(String pin, Runnable handoff) {
        if (!permits(pin)) return false;
        handoff.run();
        return true;
    }

    synchronized void close() {
        closed = true;
        activated = false;
        approved.clear();
        replay.clear();
    }

    private void persist() throws IOException {
        try {
            var bytes = new ByteArrayOutputStream();
            try (var out = new DataOutputStream(bytes)) {
                out.writeInt(MAGIC);
                out.writeUTF(owner);
                out.writeInt(approved.size());
                for (String pin : approved) out.writeUTF(pin);
                out.writeInt(replay.size());
                for (var entry : replay.entrySet()) {
                    out.writeUTF(entry.getKey().pin());
                    out.writeLong(entry.getKey().id().getMostSignificantBits());
                    out.writeLong(entry.getKey().id().getLeastSignificantBits());
                    out.writeLong(entry.getValue());
                }
            }
            disk.replace(bytes.toByteArray());
        } catch (RuntimeException | IOException failure) {
            close();
            throw new IOException("Audio recipient storage unavailable; playback disabled", failure);
        }
    }

    private void load(byte[] bytes) throws IOException {
        if (bytes.length > MAX_STORE_BYTES) throw new IOException("Audio recipient store too large");
        try (var in = new DataInputStream(new ByteArrayInputStream(bytes))) {
            if (in.readInt() != MAGIC || !owner.equals(in.readUTF())) throw new IOException("Wrong audio recipient store");
            int grants = bounded(in.readInt(), MAX_GRANTS);
            for (int i = 0; i < grants; i++) {
                String pin = readPin(in);
                if (!approved.add(pin)) throw new IOException("Duplicate audio recipient grant");
            }
            int claims = bounded(in.readInt(), MAX_REPLAY_IDS);
            Set<Replay> seen = new HashSet<>();
            long now = time.getAsLong();
            for (int i = 0; i < claims; i++) {
                Replay key = new Replay(readPin(in), new UUID(in.readLong(), in.readLong()));
                long until = in.readLong();
                if (!seen.add(key)) throw new IOException("Duplicate audio replay claim");
                if (until >= now) replay.put(key, until);
            }
            if (in.read() != -1) throw new IOException("Unexpected audio recipient data");
        }
    }

    private static int bounded(int count, int max) throws IOException {
        if (count < 0 || count > max) throw new IOException("Invalid audio recipient record count");
        return count;
    }

    private static String readPin(DataInputStream in) throws IOException {
        String pin = in.readUTF();
        if (!validPin(pin)) throw new IOException("Invalid audio recipient pin");
        return pin;
    }

    private static boolean validPin(String pin) { return pin != null && PIN.matcher(pin).matches(); }
}
