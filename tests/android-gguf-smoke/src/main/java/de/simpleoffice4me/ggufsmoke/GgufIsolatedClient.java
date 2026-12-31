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
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;

/** Test-only client, invoked serially from the instrumentation worker. */
final class GgufIsolatedClient implements AutoCloseable {
    private final Context context;
    private final CountDownLatch connected = new CountDownLatch(1);
    private final CountDownLatch died = new CountDownLatch(1);
    private final ArrayBlockingQueue<Message> replies = new ArrayBlockingQueue<>(1);
    private final Messenger receiver = new Messenger(new Handler(Looper.getMainLooper(), message -> {
        Message copy = Message.obtain();
        copy.copyFrom(message);
        return replies.offer(copy);
    }));
    private volatile IBinder binder;
    private int sequence;
    private int workerUid = -1;
    private int workerPid = -1;

    private final ServiceConnection connection = new ServiceConnection() {
        @Override public void onServiceConnected(ComponentName name, IBinder service) {
            if (binder != null) return; // Do not silently reconnect a failed request.
            try {
                service.linkToDeath(died::countDown, 0);
                binder = service;
            } catch (RemoteException failure) {
                died.countDown();
            } finally {
                connected.countDown();
            }
        }

        @Override public void onServiceDisconnected(ComponentName name) {
            died.countDown();
        }

        @Override public void onNullBinding(ComponentName name) {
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
        new Messenger(binder).send(request);
        Message reply = replies.poll(310, TimeUnit.SECONDS);
        if (reply == null || reply.what != GgufIsolatedService.INFER || reply.arg1 != sequence
                || died.getCount() == 0) throw new IllegalStateException("Missing isolated GGUF reply");
        Bundle result = reply.getData();
        int uid = result.getInt("uid", -1);
        int pid = result.getInt("pid", -1);
        if (!result.getBoolean("isolated") || result.getBoolean("error") || uid < 0 || pid <= 0
                || uid == Process.myUid() || pid == Process.myPid()
                || (workerUid >= 0 && (workerUid != uid || workerPid != pid))) {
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
        context.unbindService(connection);
    }
}
