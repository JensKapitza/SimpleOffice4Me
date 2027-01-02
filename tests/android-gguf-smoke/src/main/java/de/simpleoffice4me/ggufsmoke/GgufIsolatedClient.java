// SPDX-License-Identifier: GPL-3.0-or-later
package de.simpleoffice4me.ggufsmoke;

import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.ServiceConnection;
import android.os.Bundle;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.os.Message;
import android.os.Messenger;
import android.os.ParcelFileDescriptor;
import android.os.Process;
import android.os.RemoteException;
import de.simpleoffice4me.android.gguf.GgufReplyGate;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;

/** Test-only client, invoked serially from the instrumentation worker. */
final class GgufIsolatedClient implements AutoCloseable {
    private final Context context;
    private final CountDownLatch connected = new CountDownLatch(1);
    private final CountDownLatch died = new CountDownLatch(1);
    private final GgufReplyGate<Message> replies = new GgufReplyGate<>(Message::recycle);
    private final Messenger receiver = new Messenger(new Handler(Looper.getMainLooper(), message -> {
        if (message.what == GgufIsolatedService.INFER) {
            Message copy = Message.obtain();
            copy.copyFrom(message);
            if (!replies.offer(message.arg1, copy)) copy.recycle();
        }
        return true;
    }));
    private volatile IBinder binder;
    private int sequence;
    private int workerUid = -1;
    private int workerPid = -1;

    private void markDead() {
        replies.fail();
        died.countDown();
    }

    private final ServiceConnection connection = new ServiceConnection() {
        @Override public void onServiceConnected(ComponentName name, IBinder service) {
            if (binder != null || died.getCount() == 0) return; // Never reuse a failed session.
            try {
                service.linkToDeath(GgufIsolatedClient.this::markDead, 0);
                binder = service;
            } catch (RemoteException failure) {
                markDead();
            } finally {
                connected.countDown();
            }
        }

        @Override public void onServiceDisconnected(ComponentName name) {
            markDead();
        }

        @Override public void onBindingDied(ComponentName name) {
            markDead();
            connected.countDown();
        }

        @Override public void onNullBinding(ComponentName name) {
            markDead();
            connected.countDown();
        }
    };

    GgufIsolatedClient(Context context) throws Exception {
        this.context = context;
        if (!context.bindService(new Intent(context, GgufIsolatedService.class),
                connection, Context.BIND_AUTO_CREATE)) {
            throw new IllegalStateException("Could not bind isolated GGUF service");
        }
        try {
            if (!connected.await(15, TimeUnit.SECONDS) || binder == null || died.getCount() == 0) {
                throw new IllegalStateException("Isolated GGUF service unavailable");
            }
        } catch (Exception failure) {
            close();
            throw failure;
        }
    }

    String infer(ParcelFileDescriptor descriptor, long bytes, long available, long reserve) throws Exception {
        Bundle data = new Bundle();
        data.putParcelable("descriptor", descriptor);
        data.putLong("bytes", bytes);
        data.putLong("available", available);
        data.putLong("reserve", reserve);
        Message request = Message.obtain(null, GgufIsolatedService.INFER);
        request.arg1 = ++sequence;
        request.replyTo = receiver;
        request.setData(data);
        replies.begin(sequence, 310, TimeUnit.SECONDS);
        try {
            new Messenger(binder).send(request);
        } catch (RemoteException | RuntimeException failure) {
            replies.fail();
            throw failure;
        }
        Message reply = replies.await();
        try {
            return validateReply(reply);
        } finally {
            reply.recycle();
        }
    }

    private String validateReply(Message reply) {
        if (died.getCount() == 0 || !binder.isBinderAlive()) {
            replies.fail();
            throw new IllegalStateException("Isolated GGUF worker died");
        }
        Bundle result = reply.getData();
        int uid = result.getInt("uid", -1);
        int pid = result.getInt("pid", -1);
        if (!result.getBoolean("isolated") || result.getBoolean("error") || uid < 0 || pid <= 0
                || uid == Process.myUid() || pid == Process.myPid()
                || (workerUid >= 0 && (workerUid != uid || workerPid != pid))) {
            replies.fail();
            throw new IllegalStateException("GGUF process isolation or execution failed");
        }
        workerUid = uid;
        workerPid = pid;
        return result.getString("output");
    }

    void verifyProcessDeath() throws Exception {
        if (workerUid < 0 || workerPid <= 0 || died.getCount() == 0) {
            throw new IllegalStateException("No live isolated worker to terminate");
        }
        new Messenger(binder).send(Message.obtain(null, GgufIsolatedService.TERMINATE));
        if (!died.await(10, TimeUnit.SECONDS) || binder.isBinderAlive()) {
            throw new IllegalStateException("Isolated worker death not observed");
        }
    }

    @Override public void close() {
        replies.fail();
        context.unbindService(connection);
    }
}
