package de.simpleoffice4me.android;

import java.io.File;
import java.io.FileOutputStream;
import java.io.FileInputStream;
import java.io.OutputStream;
import java.io.IOException;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.UUID;
import java.util.HashSet;
import java.util.Set;
import java.util.logging.Logger;

/** One bounded, private acoustic-save spool, never a user-selected path. */
final class AndroidAcousticStaging {
    static final int CHUNK = 16 * 1024;
    static final int MAX_BYTES = 100 * 1024 * 1024;
    private static final Logger LOG = Logger.getLogger(AndroidAcousticStaging.class.getName());
    private static final Set<File> LIVE = new HashSet<>();
    private final File cache;
    private Entry entry;
    private FileOutputStream output;
    private MessageDigest digest;
    private int written;
    private boolean ready, claimed;

    AndroidAcousticStaging(File cache) {
        this.cache = cache;
        synchronized (LIVE) {
            cleanOrphans();
        }
    }

    static String filename(String mime) {
        if (mime == null) return "";
        return switch (mime) {
            case "image/jpeg" -> "foto.jpg";
            case "image/png" -> "bild.png";
            case "image/webp" -> "bild.webp";
            case "audio/mpeg" -> "audio.mp3";
            case "audio/ogg" -> "audio.ogg";
            default -> "";
        };
    }

    synchronized String begin(String mime, int size, String hash) {
        if (entry != null || filename(mime).isEmpty() || size <= CHUNK || size > MAX_BYTES
                || hash == null || !hash.matches("[0-9a-f]{64}")) return "";
        File file = null;
        try {
            digest = MessageDigest.getInstance("SHA-256");
            synchronized (LIVE) {
                // Activities may overlap during recreation; bound staging process-wide.
                if (!LIVE.isEmpty() || !cleanOrphans()) return "";
                // Recheck space after orphan cleanup, not before it.
                if (cache.getUsableSpace() < size) return "";
                file = File.createTempFile("acoustic-save-", ".part", cache);
                LIVE.add(file);
            }
            output = new FileOutputStream(file);
            entry = new Entry(UUID.randomUUID().toString(), mime, size, hash, file);
            written = 0;
            ready = claimed = false;
            return entry.id;
        } catch (IOException | NoSuchAlgorithmException | SecurityException error) {
            if (file != null) remove(file);
            return "";
        }
    }

    synchronized boolean append(String id, int offset, byte[] bytes) {
        if (!matches(id) || ready || claimed) return false;
        if (offset != written || bytes == null || bytes.length != Math.min(CHUNK, entry.size - written)
                || bytes.length == 0 || (written == 0 && !signature(entry.mime, bytes))) {
            release(id);
            return false;
        }
        try {
            output.write(bytes);
            digest.update(bytes);
            written += bytes.length;
            return true;
        } catch (IOException | SecurityException error) {
            release(id);
            return false;
        }
    }

    synchronized boolean complete(String id) {
        if (!matches(id) || ready || claimed) return false;
        if (written != entry.size || !hex(digest.digest()).equals(entry.hash)) {
            release(id);
            return false;
        }
        try {
            output.close();
            output = null;
            if (entry.file.length() != entry.size) { release(id); return false; }
            ready = true;
            return true;
        } catch (IOException error) {
            release(id);
            return false;
        }
    }

    synchronized Entry claim(String id) {
        if (!matches(id) || !ready || claimed) return null;
        claimed = true;
        return entry;
    }

    synchronized void cancel(String id) {
        if (matches(id) && !claimed) release(id);
    }

    synchronized void cancelUnclaimed() {
        if (entry != null && !claimed) release(entry.id);
    }

    synchronized void close() {
        if (entry != null) release(entry.id);
    }

    // Called with LIVE held; never delete another Activity's active spool.
    private boolean cleanOrphans() {
        try {
            File[] leftovers = cache.listFiles((dir, name) -> name.startsWith("acoustic-save-") && name.endsWith(".part"));
            if (leftovers == null) {
                LOG.warning("Acoustic temporary storage could not be inspected.");
                return false;
            }
            boolean clean = true;
            for (File file : leftovers) {
                if (!LIVE.contains(file) && !remove(file)) clean = false;
            }
            return clean;
        } catch (SecurityException error) {
            LOG.warning("Acoustic temporary storage could not be inspected.");
            return false;
        }
    }

    private static boolean remove(File file) {
        synchronized (LIVE) {
            LIVE.remove(file);
            try {
                if (file.delete()) return true;
                // A failed deletion is not proof of absence. Recheck on the next reservation.
            } catch (SecurityException error) {
                LOG.warning("Acoustic temporary file access denied.");
                return false;
            }
            LOG.warning("Acoustic temporary file could not be removed.");
            return false;
        }
    }

    synchronized void release(String id) {
        if (!matches(id)) return;
        try {
            if (output != null) output.close();
        } catch (IOException error) {
            LOG.warning("Acoustic temporary file could not be closed.");
        } finally {
            output = null;
            remove(entry.file);
            entry = null;
            digest = null;
            ready = claimed = false;
            written = 0;
        }
    }

    private boolean matches(String id) {
        return entry != null && entry.id.equals(id);
    }

    private static String hex(byte[] bytes) {
        StringBuilder text = new StringBuilder(bytes.length * 2);
        for (byte b : bytes) {
            text.append(Character.forDigit((b & 255) >>> 4, 16));
            text.append(Character.forDigit(b & 15, 16));
        }
        return text.toString();
    }

    private static boolean signature(String mime, byte[] bytes) {
        return switch (mime) {
            case "image/jpeg" -> magic(bytes, 0, 255, 216, 255);
            case "image/png" -> magic(bytes, 0, 137, 80, 78, 71, 13, 10, 26, 10);
            case "image/webp" -> magic(bytes, 0, 82, 73, 70, 70) && magic(bytes, 8, 87, 69, 66, 80);
            case "audio/ogg" -> magic(bytes, 0, 79, 103, 103, 83);
            case "audio/mpeg" -> magic(bytes, 0, 73, 68, 51) || (bytes.length > 3 && (bytes[0] & 255) == 255
                    && (bytes[1] & 224) == 224 && (bytes[1] & 24) != 8 && (bytes[1] & 6) == 2);
            default -> false;
        };
    }

    private static boolean magic(byte[] bytes, int offset, int... magic) {
        if (bytes.length < offset + magic.length) return false;
        for (int i = 0; i < magic.length; i++) if ((bytes[offset + i] & 255) != magic[i]) return false;
        return true;
    }

    static final class Entry {
        final String id, mime, hash;
        final int size;
        final File file;

        @FunctionalInterface
        interface Destination {
            OutputStream open() throws IOException;
        }

        void copyTo(OutputStream destination) throws IOException {
            copyTo(() -> destination, false);
        }

        void saveTo(Destination opener) throws IOException {
            copyTo(opener, true);
        }

        private void copyTo(Destination opener, boolean closeDestination) throws IOException {
            try {
                MessageDigest sha = MessageDigest.getInstance("SHA-256");
                try (FileInputStream input = new FileInputStream(file)) {
                    if (input.getChannel().size() != size) throw new IOException("acoustic size mismatch");
                    byte[] bytes = new byte[CHUNK];
                    // Verify the private spool before opening a potentially truncating provider.
                    verifyBeforeCopy(input, sha, bytes);
                    OutputStream destination = opener.open();
                    if (destination == null) throw new IOException("destination is not writable");
                    try (OutputStream owned = closeDestination ? destination : null) {
                        int total = 0;
                        for (int n; (n = input.read(bytes)) != -1;) {
                            if (Thread.currentThread().isInterrupted() || n > size - total) throw new IOException("invalid acoustic stream");
                            sha.update(bytes, 0, n);
                            destination.write(bytes, 0, n);
                            total += n;
                        }
                        if (total != size || !hex(sha.digest()).equals(hash)) throw new IOException("acoustic digest mismatch");
                        if (Thread.currentThread().isInterrupted()) throw new IOException("acoustic copy interrupted");
                        destination.flush();
                        if (Thread.currentThread().isInterrupted()) throw new IOException("acoustic copy interrupted");
                    }
                    if (Thread.currentThread().isInterrupted()) throw new IOException("acoustic copy interrupted");
                }
            } catch (NoSuchAlgorithmException error) {
                throw new IOException("SHA-256 unavailable", error);
            }
        }

        private void verifyBeforeCopy(FileInputStream input, MessageDigest sha, byte[] bytes) throws IOException {
            int total = 0;
            for (int n; (n = input.read(bytes)) != -1;) {
                if (Thread.currentThread().isInterrupted() || n > size - total) throw new IOException("invalid acoustic stream");
                sha.update(bytes, 0, n);
                total += n;
            }
            if (total != size || !hex(sha.digest()).equals(hash)) throw new IOException("acoustic digest mismatch");
            if (Thread.currentThread().isInterrupted()) throw new IOException("acoustic copy interrupted");
            input.getChannel().position(0);
        }

        Entry(String id, String mime, int size, String hash, File file) {
            this.id = id;
            this.mime = mime;
            this.size = size;
            this.hash = hash;
            this.file = file;
        }
    }
}
