package de.simpleoffice4me.android;

import android.content.Context;
import android.util.AtomicFile;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileNotFoundException;
import java.io.FileOutputStream;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.UUID;

/** App-private, non-backed-up storage. Instantiate once per service/owner; no external file paths. */
final class AndroidBroadcastPrivateFile implements AndroidBroadcastPairingStore.Disk, AndroidBroadcastRecipientPolicy.Store {
    private final AtomicFile file;

    private final int limit;

    static AndroidBroadcastPrivateFile pairing(Context context, String verifiedOwner) {
        return new AndroidBroadcastPrivateFile(context, verifiedOwner, "live-audio-pairing-",
                AndroidBroadcastPairingStore.MAX_BYTES);
    }

    static AndroidBroadcastPrivateFile targets(Context context, String verifiedOwner) {
        return new AndroidBroadcastPrivateFile(context, verifiedOwner, "live-audio-targets-",
                AndroidBroadcastTargets.MAX_BYTES);
    }

    static AndroidBroadcastPrivateFile recipient(Context context, String verifiedOwner) {
        return new AndroidBroadcastPrivateFile(context, verifiedOwner, "live-audio-recipient-",
                AndroidBroadcastRecipientPolicy.MAX_STORE_BYTES);
    }

    private AndroidBroadcastPrivateFile(Context context, String verifiedOwner, String prefix, int limit) {
        String name = UUID.nameUUIDFromBytes(sha256(verifiedOwner)).toString();
        file = new AtomicFile(new File(context.getNoBackupFilesDir(), prefix + name));
        this.limit = limit;
    }

    private static byte[] sha256(String owner) {
        try {
            return MessageDigest.getInstance("SHA-256").digest(owner.getBytes(StandardCharsets.UTF_8));
        } catch (NoSuchAlgorithmException unavailable) {
            throw new IllegalStateException("SHA-256 unavailable", unavailable);
        }
    }

    @Override public byte[] read() throws IOException {
        try (var source = file.openRead(); var output = new ByteArrayOutputStream()) {
            byte[] slab = new byte[2048];
            int count;
            while ((count = source.read(slab)) >= 0) {
                if (count == 0 || output.size() + count > limit) {
                    throw new IOException("Private Android audio profile too large");
                }
                output.write(slab, 0, count);
            }
            return output.toByteArray();
        } catch (FileNotFoundException missingOrUnreadable) {
            if (file.getBaseFile().exists()) throw missingOrUnreadable;
            return null;
        }
    }

    @Override public void replace(byte[] payload) throws IOException {
        if (payload == null || payload.length > limit) throw new IOException("Private Android audio profile too large");
        FileOutputStream out = file.startWrite();
        try {
            out.write(payload);
            out.getFD().sync();
        } catch (IOException | RuntimeException failure) {
            file.failWrite(out);
            throw failure;
        }
        file.finishWrite(out);
        if (!java.util.Arrays.equals(payload, read())) throw new IOException("Private Android audio profile not verified");
    }
}
