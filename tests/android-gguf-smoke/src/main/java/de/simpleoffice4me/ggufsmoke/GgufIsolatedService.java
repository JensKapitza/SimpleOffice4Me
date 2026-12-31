// SPDX-License-Identifier: GPL-3.0-or-later
package de.simpleoffice4me.ggufsmoke;

import android.app.Service;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.os.Bundle;
import android.os.Handler;
import android.os.HandlerThread;
import android.os.IBinder;
import android.os.Message;
import android.os.Messenger;
import android.os.ParcelFileDescriptor;
import android.os.Process;
import android.system.ErrnoException;
import android.system.Os;
import android.system.OsConstants;
import android.os.RemoteException;
import java.io.IOException;
import java.nio.charset.CharacterCodingException;
import de.simpleoffice4me.android.gguf.GgufTextCodec;
import de.simpleoffice4me.android.gguf.GgufNativeInference;

/** Test APK only: one serial native engine entry in an OS-isolated process. */
public final class GgufIsolatedService extends Service {
    static final int INFER = 1;
    static final int TERMINATE = 2;
    private HandlerThread worker;
    private Messenger endpoint;

    @Override public void onCreate() {
        super.onCreate();
        worker = new HandlerThread("gguf-acceptance");
        worker.start();
        endpoint = new Messenger(new Handler(worker.getLooper(), this::handle));
    }

    @Override public IBinder onBind(Intent intent) {
        return endpoint.getBinder();
    }

    @Override public void onDestroy() {
        worker.quitSafely();
        super.onDestroy();
    }

    private static void verifyNativeText(byte[] text, byte[] receipt) throws CharacterCodingException {
        if (text == null && receipt == null) return;
        if (text == null || receipt == null) throw new IllegalStateException("Native result mismatch");
        StringBuilder hex = new StringBuilder();
        for (byte value : text) {
            hex.append(Character.forDigit((value & 0xff) >>> 4, 16));
            hex.append(Character.forDigit(value & 15, 16));
        }
        if (!GgufTextCodec.decodeOutput(receipt).endsWith(";hex=" + hex)) {
            throw new IllegalStateException("Native text differs from fixture receipt");
        }
    }

    private boolean handle(Message request) {
        boolean isolated = request.sendingUid >= 0 && request.sendingUid != Process.myUid()
                && checkSelfPermission(android.Manifest.permission.INTERNET) == PackageManager.PERMISSION_DENIED;
        if (request.what == TERMINATE) {
            // This destructive probe exists solely in the disposable fixture APK.
            if (isolated) Process.killProcess(Process.myPid());
            return true;
        }
        if (request.what != INFER) return false;
        Bundle result = new Bundle();
        result.putInt("uid", Process.myUid());
        result.putInt("pid", Process.myPid());
        result.putBoolean("isolated", isolated);
        try {
            Bundle data = request.getData();
            data.setClassLoader(ParcelFileDescriptor.class.getClassLoader());
            try (ParcelFileDescriptor model = data.getParcelable("descriptor")) {
                if (!isolated) throw new IllegalStateException("Isolation required");
                System.loadLibrary("gguf_smoke");
                System.loadLibrary("simpleoffice_gguf");
                long id = GgufNativeInference.nextRequestId();
                byte[] prompt = GgufTextCodec.encodePrompt("One day, Lily");
                int fd = model == null ? -1 : model.getFd();
                byte[] text = GgufNativeInference.infer(id, fd, data.getLong("bytes"),
                        16L * 1024 * 1024, data.getLong("available"), data.getLong("reserve"),
                        128L * 1024 * 1024, 64, 8, 1, 120000, prompt);
                if (GgufNativeInference.cancel(id)) throw new IllegalStateException("Completed request still active");
                if (text != null) {
                    if (GgufNativeInference.infer(id, fd, data.getLong("bytes"),
                            16L * 1024 * 1024, data.getLong("available"), data.getLong("reserve"),
                            128L * 1024 * 1024, 64, 8, 1, 120000, prompt) != null) {
                        throw new IllegalStateException("Reused request accepted");
                    }
                    // Both native calls borrow the same exclusively owned open file.
                    Os.lseek(model.getFileDescriptor(), 0, OsConstants.SEEK_SET);
                }
                byte[] output = GgufAcceptance.nativeInfer(fd,
                        data.getLong("bytes"), data.getLong("available"), data.getLong("reserve"), prompt);
                verifyNativeText(text, output);
                // The fixture returns an ASCII token/hex receipt, not user-facing text.
                result.putString("output", output == null ? null : GgufTextCodec.decodeOutput(output));
            }
        } catch (IOException | ErrnoException | RuntimeException | LinkageError failure) {
            // A transport/loader failure must not look like a successful negative test.
            result.putBoolean("error", true);
        }
        if (request.replyTo != null) {
            Message reply = Message.obtain(null, INFER);
            reply.arg1 = request.arg1;
            reply.setData(result);
            try {
                request.replyTo.send(reply);
            } catch (RemoteException disconnected) {
                // Client disappeared; the received descriptor is already closed.
            }
        }
        return true;
    }
}
