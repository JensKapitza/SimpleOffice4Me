// SPDX-License-Identifier: GPL-3.0-or-later
package de.simpleoffice4me.ggufsmoke;

import android.app.Activity;
import android.app.ActivityManager;
import android.app.Instrumentation;
import android.content.Context;
import android.content.pm.PackageManager;
import android.os.Build;
import android.os.Bundle;
import android.os.Process;
import android.os.ParcelFileDescriptor;
import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.security.MessageDigest;
import java.util.Locale;

public final class GgufAcceptance extends Instrumentation {
    private static final long FIXTURE_MAX = 16L * 1024 * 1024;
    private String expected;
    static native byte[] nativeInfer(int descriptor, long expectedBytes, long availableBytes,
                                     long reserveBytes, byte[] prompt);

    private static void verifyRejectedHeader(Context context, GgufIsolatedClient client, long available, long reserve) throws Exception {
        File malformed = File.createTempFile("gguf-invalid-", ".gguf", context.getNoBackupFilesDir());
        try {
            byte[] header = new byte[64];
            header[0] = 'G';
            header[1] = 'G';
            header[2] = 'U';
            header[3] = 'F';
            header[4] = 3;
            // Impossible zero tensor count despite matching descriptor length.
            try (FileOutputStream stream = new FileOutputStream(malformed)) {
                stream.write(header);
            }
            try (ParcelFileDescriptor descriptor = ParcelFileDescriptor.open(malformed, ParcelFileDescriptor.MODE_READ_ONLY)) {
                if (descriptor.getStatSize() != header.length
                        || client.infer(descriptor, header.length, available, reserve) != null) {
                    throw new IllegalStateException("Invalid GGUF header accepted");
                }
            }
        } finally {
            if (!malformed.delete()) throw new IllegalStateException("Fixture cleanup failed");
        }
    }

    private static void verifyDeadClient(GgufIsolatedClient client, long count, long available, long reserve)
            throws Exception {
        try {
            client.infer(null, count, available, reserve);
        } catch (IllegalStateException expected) {
            return;
        }
        throw new IllegalStateException("Dead session accepted another request");
    }

    private static void verifyFreshClient(Context context, File fixture, long count, long available,
                                          long reserve, String expected) throws Exception {
        try (GgufIsolatedClient fresh = new GgufIsolatedClient(context);
             ParcelFileDescriptor descriptor = ParcelFileDescriptor.open(fixture, ParcelFileDescriptor.MODE_READ_ONLY)) {
            String recovered = fresh.infer(descriptor, count, available, reserve);
            if (!expected.equals(recovered) || descriptor.getStatSize() != count) {
                throw new IllegalStateException("Fresh isolated worker did not reproduce the result");
            }
        }
    }

    @Override public void onCreate(Bundle arguments) {
        super.onCreate(arguments);
        expected = arguments == null ? null : arguments.getString("fixture_sha256");
        start();
    }

    @Override public void onStart() {
        Bundle report = new Bundle();
        File fixture = null;
        try {
            Context context = getTargetContext();
            if (Build.VERSION.SDK_INT < 28 || !Process.is64Bit() || expected == null || !expected.matches("[0-9a-f]{64}") ||
                    context.getPackageManager().checkPermission(android.Manifest.permission.INTERNET, context.getPackageName())
                            != PackageManager.PERMISSION_DENIED) {
                throw new IllegalStateException("Fixture acceptance requirements not met");
            }
            fixture = File.createTempFile("gguf-test-", ".gguf", context.getNoBackupFilesDir());
            MessageDigest digest = MessageDigest.getInstance("SHA-256");
            long count = 0;
            try (InputStream source = context.getAssets().open("fixture.gguf");
                 FileOutputStream destination = new FileOutputStream(fixture)) {
                byte[] buffer = new byte[65536];
                int chunk;
                while ((chunk = source.read(buffer)) != -1) {
                    count += chunk;
                    if (count > FIXTURE_MAX) throw new IllegalStateException("Fixture too large");
                    digest.update(buffer, 0, chunk);
                    destination.write(buffer, 0, chunk);
                }
                destination.getFD().sync();
            }
            StringBuilder hash = new StringBuilder();
            for (byte value : digest.digest()) hash.append(String.format(Locale.ROOT, "%02x", value & 0xff));
            if (count == 0 || !expected.equals(hash.toString())) throw new IllegalStateException("Fixture hash mismatch");
            ActivityManager manager = context.getSystemService(ActivityManager.class);
            if (manager == null) throw new IllegalStateException("RAM status unavailable");
            ActivityManager.MemoryInfo memory = new ActivityManager.MemoryInfo();
            manager.getMemoryInfo(memory);
            if (memory.lowMemory || memory.availMem <= 0 || memory.threshold < 0) {
                throw new IllegalStateException("Insufficient available RAM");
            }
            long reserve = Math.max(memory.threshold, 256L * 1024 * 1024);
            String actual;
            try (GgufIsolatedClient client = new GgufIsolatedClient(context)) {
                verifyRejectedHeader(context, client, memory.availMem, reserve);
                try (ParcelFileDescriptor descriptor = ParcelFileDescriptor.open(fixture, ParcelFileDescriptor.MODE_READ_ONLY)) {
                    if (descriptor.getStatSize() != count || client.infer(null, count, memory.availMem, reserve) != null
                            || client.infer(descriptor, count - 1, memory.availMem, reserve) != null) {
                        throw new IllegalStateException("Invalid model descriptor accepted");
                    }
                    if (client.infer(descriptor, count, reserve, reserve) != null
                            || client.infer(descriptor, count, -1, reserve) != null) {
                        throw new IllegalStateException("Insufficient RAM budget accepted");
                    }
                    actual = client.infer(descriptor, count, memory.availMem, reserve);
                    if (descriptor.getStatSize() != count) throw new IllegalStateException("Caller descriptor closed");
                }
                if (actual == null || !actual.matches("tokens=[0-9]+(?:,[0-9]+){0,7};hex=(?:[0-9a-f]{2}){1,1024}")) {
                    throw new IllegalStateException("No generated tokens");
                }
                // Real isolated process death after successful native inference, not a mock exception.
                client.verifyProcessDeath();
                verifyDeadClient(client, count, memory.availMem, reserve);
            }
            verifyFreshClient(context, fixture, count, memory.availMem, reserve, actual);
            report.putString("gguf_tokens", actual);
            report.putString("gguf_model_sha256", hash.toString());
            report.putString("stream", "GGUF_NATIVE_OFFLINE_ACCEPTANCE_OK");
            finish(Activity.RESULT_OK, report);
        } catch (Exception | LinkageError failure) {
            report.putString("stream", "GGUF native acceptance failed");
            finish(Activity.RESULT_CANCELED, report);
        } finally {
            if (fixture != null) fixture.delete();
        }
    }
}
