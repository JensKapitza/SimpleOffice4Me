package de.simpleoffice4me.android;

import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.ServiceConnection;
import android.os.Build;
import android.os.Bundle;
import android.os.IBinder;
import android.os.Looper;
import android.os.Message;
import android.os.Messenger;
import android.os.ParcelFileDescriptor;
import android.os.RemoteException;
import android.os.SystemClock;
import android.system.ErrnoException;
import android.system.Os;
import android.system.OsConstants;
import android.system.StructPollfd;

import com.chaquo.python.Python;
import com.chaquo.python.android.AndroidPlatform;

import java.io.BufferedInputStream;
import java.io.FileDescriptor;
import java.io.IOException;
import java.io.InputStream;
import java.net.SocketTimeoutException;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.Semaphore;
import java.util.concurrent.TimeUnit;

/** Embedded-server entry point. No public intent API, WebView bridge or file path. */
public final class AndroidPdfPageOcr {
    private static final long CONNECT_AND_RENDER_TIMEOUT_MILLIS = 15_000;
    private static final long CONNECT_TIMEOUT_MILLIS = 3_000;
    private static final Semaphore SLOT = new Semaphore(1);

    private AndroidPdfPageOcr() { }

    public static String[] recognize(int sourceFd, int page, int rotation) {
        if (sourceFd < 0 || !PdfOcrRaster.validRequest(page, rotation)
                || Looper.myLooper() == Looper.getMainLooper()) return result("failed", "");
        if (!SLOT.tryAcquire()) return result("busy", "");
        try {
            Context context = ((AndroidPlatform) Python.getPlatform()).getApplication();
            PdfOcrRaster raster = render(context, sourceFd, page, rotation);
            String text = AndroidPhotoOcr.recognize(raster.gray, raster.width, raster.height);
            return text == null ? result("unavailable", "") : result("ok", text);
        } catch (SocketTimeoutException expired) {
            return result("timeout", "");
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
            return result("timeout", "");
        } catch (IOException | RemoteException | RuntimeException failed) {
            // Do not disclose document contents or local details even in an error.
            return result("failed", "");
        } finally {
            SLOT.release();
        }
    }

    /** Read the selectable text, never automatically rasterize or run OCR. */
    public static String[] extractText(int sourceFd, int page) {
        if (sourceFd < 0 || !PdfOcrRaster.validRequest(page, 0)
                || Looper.myLooper() == Looper.getMainLooper()) return result("failed", "");
        if (Build.VERSION.SDK_INT < 35) return result("unavailable", "");
        if (!SLOT.tryAcquire()) return result("busy", "");
        try {
            Context context = ((AndroidPlatform) Python.getPlatform()).getApplication();
            return exchange(context, sourceFd, page, 0, PdfOcrRaster.EXTRACT_TEXT, PdfTextFrame::read);
        } catch (SocketTimeoutException expired) {
            return result("timeout", "");
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
            return result("timeout", "");
        } catch (IOException | RemoteException | RuntimeException failed) {
            return result("failed", "");
        } finally {
            SLOT.release();
        }
    }

    public static boolean supportsTextWindow() {
        return Build.VERSION.SDK_INT >= 35;
    }

    /** Read a single bounded window through the same isolated descriptor transport. */
    public static String[] extractTextWindow(int sourceFd, int firstPage) {
        if (sourceFd < 0 || !PdfOcrRaster.validRequest(firstPage, 0)
                || Looper.myLooper() == Looper.getMainLooper()) return windowError("failed");
        if (!supportsTextWindow()) return windowError("unavailable");
        if (!SLOT.tryAcquire()) return windowError("busy");
        try {
            Context context = ((AndroidPlatform) Python.getPlatform()).getApplication();
            return exchange(context, sourceFd, firstPage, 0, PdfOcrRaster.EXTRACT_TEXT_WINDOW,
                    input -> PdfTextWindowFrame.read(input, firstPage).bridgeResult());
        } catch (SocketTimeoutException expired) {
            return windowError("timeout");
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
            return windowError("timeout");
        } catch (IOException | RemoteException | RuntimeException failed) {
            return windowError("failed");
        } finally {
            SLOT.release();
        }
    }

    private static String[] windowError(String status) {
        return new String[]{status, "0", "0"};
    }

    private static String[] result(String status, String text) {
        return new String[]{status, text};
    }

    static PdfOcrRaster render(Context context, int sourceFd, int page, int rotation)
            throws IOException, InterruptedException, RemoteException {
        return exchange(context, sourceFd, page, rotation, PdfOcrRaster.RENDER, PdfOcrRaster::read);
    }

    private interface PipeReader<T> {
        T read(InputStream source) throws IOException;
    }

    private static <T> T exchange(Context context, int sourceFd, int page, int rotation,
            int operation, PipeReader<T> reader) throws IOException, InterruptedException, RemoteException {
        if (sourceFd < 0 || !PdfOcrRaster.validRequest(page, rotation)
                || Looper.myLooper() == Looper.getMainLooper()) throw new IOException("Invalid PDF render request");
        long deadline = SystemClock.elapsedRealtime() + CONNECT_AND_RENDER_TIMEOUT_MILLIS;
        RenderConnection connection = new RenderConnection();
        Intent intent = new Intent(context, AndroidPdfOcrRenderService.class);
        try {
            if (!context.bindService(intent, connection, Context.BIND_AUTO_CREATE)) {
                throw new IOException("PDF render service could not bind");
            }
            if (!connection.ready.await(CONNECT_TIMEOUT_MILLIS, TimeUnit.MILLISECONDS)) {
                throw new SocketTimeoutException("PDF render service timed out");
            }
            IBinder service = connection.binder;
            if (service == null) throw new IOException("PDF render service unavailable");
            if (SystemClock.elapsedRealtime() >= deadline) throw new SocketTimeoutException("PDF render deadline expired");
            try (ParcelFileDescriptor source = ParcelFileDescriptor.fromFd(sourceFd)) {
                long size = source.getStatSize();
                if (size < 1 || size > PdfOcrRaster.MAX_PDF_BYTES) throw new IOException("Invalid staged PDF size");
                ParcelFileDescriptor[] pipe = ParcelFileDescriptor.createPipe();
                try (ParcelFileDescriptor receiver = pipe[0]) {
                    try (ParcelFileDescriptor sender = pipe[1]) {
                        Message request = Message.obtain(null, operation, page, rotation);
                        Bundle data = new Bundle();
                        data.putParcelable(PdfOcrRaster.SOURCE, source);
                        data.putParcelable(PdfOcrRaster.SINK, sender);
                        request.setData(data);
                        // Messenger is asynchronous. Its message carries only descriptor handles.
                        new Messenger(service).send(request);
                    } // Keep no local copy of the write end: errors and service death must reach EOF.
                    return reader.read(new BufferedInputStream(
                            new DeadlinePipe(receiver.getFileDescriptor(), deadline), 8192));
                }
            }
        } finally {
            try { context.unbindService(connection); } catch (IllegalArgumentException ignored) { }
        }
    }

    private static final class RenderConnection implements ServiceConnection {
        final CountDownLatch ready = new CountDownLatch(1);
        volatile IBinder binder;

        @Override public void onServiceConnected(ComponentName name, IBinder service) {
            binder = service;
            ready.countDown();
        }

        @Override public void onServiceDisconnected(ComponentName name) {
            binder = null;
            ready.countDown();
        }

        @Override public void onNullBinding(ComponentName name) {
            onServiceDisconnected(name);
        }

        @Override public void onBindingDied(ComponentName name) {
            onServiceDisconnected(name);
        }
    }

    private static final class DeadlinePipe extends InputStream {
        private final FileDescriptor descriptor;
        private final long deadline;
        private final byte[] single = new byte[1];
        private final StructPollfd port = new StructPollfd();
        private final StructPollfd[] ports = {port};

        DeadlinePipe(FileDescriptor descriptor, long deadline) {
            this.descriptor = descriptor;
            this.deadline = deadline;
            port.fd = descriptor;
            port.events = (short) (OsConstants.POLLIN | OsConstants.POLLHUP);
        }

        @Override public int read() throws IOException {
            return read(single, 0, 1) == -1 ? -1 : single[0] & 255;
        }

        @Override public int read(byte[] data, int offset, int length) throws IOException {
            if (length == 0) return 0;
            while (true) {
                long remaining = deadline - SystemClock.elapsedRealtime();
                if (remaining <= 0 || Thread.currentThread().isInterrupted()) {
                    throw new SocketTimeoutException("PDF raster read expired");
                }
                try {
                    if (Os.poll(ports, (int) remaining) == 0) throw new SocketTimeoutException("PDF raster read timed out");
                    if ((port.revents & (OsConstants.POLLIN | OsConstants.POLLHUP)) == 0) {
                        throw new IOException("PDF raster pipe failed");
                    }
                    int count = Os.read(descriptor, data, offset, length);
                    return count > 0 ? count : -1;
                } catch (ErrnoException error) {
                    if (error.errno != OsConstants.EINTR && error.errno != OsConstants.EAGAIN) {
                        throw new IOException("PDF raster pipe unavailable");
                    }
                }
            }
        }
    }
}
