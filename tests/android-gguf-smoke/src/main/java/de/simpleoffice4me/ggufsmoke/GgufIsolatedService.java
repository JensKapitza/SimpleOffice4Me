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
import android.os.RemoteException;
import java.io.IOException;
import java.nio.charset.StandardCharsets;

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
                byte[] output = GgufAcceptance.nativeInfer(model == null ? -1 : model.getFd(),
                        data.getLong("bytes"), data.getLong("available"), data.getLong("reserve"),
                        "One day, Lily".getBytes(StandardCharsets.UTF_8));
                // The fixture returns an ASCII token/hex receipt, not user-facing text.
                result.putString("output", output == null ? null : new String(output, StandardCharsets.US_ASCII));
            }
        } catch (IOException | RuntimeException | LinkageError failure) {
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
