package de.simpleoffice4me.android;

import android.annotation.TargetApi;
import android.app.Service;
import android.content.Intent;
import android.graphics.Bitmap;
import android.graphics.Matrix;
import android.graphics.pdf.PdfRenderer;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.HandlerThread;
import android.os.IBinder;
import android.os.Looper;
import android.os.Message;
import android.os.Messenger;
import android.os.ParcelFileDescriptor;
import android.os.Process;

import java.io.BufferedOutputStream;
import java.io.DataOutputStream;
import java.io.IOException;

/** Unexported, permissionless renderer. Only two descriptor capabilities cross IPC. */
public final class AndroidPdfOcrRenderService extends Service {
    private static final long RENDER_TIMEOUT = 12_000;
    private final Handler watchdog = new Handler(Looper.getMainLooper());
    private HandlerThread rendering;
    private Messenger messenger;

    @Override
    public void onCreate() {
        super.onCreate();
        rendering = new HandlerThread("simpleoffice-pdf-render");
        rendering.start();
        messenger = new Messenger(new Handler(rendering.getLooper(), this::renderMessage));
    }

    @Override
    public IBinder onBind(Intent intent) {
        return messenger.getBinder();
    }

    @Override
    public void onDestroy() {
        rendering.quitSafely();
        super.onDestroy();
    }

    @SuppressWarnings("deprecation") // The two-argument Parcelable overload requires API 33.
    private boolean renderMessage(Message message) {
        Bundle data = message.getData();
        data.setClassLoader(ParcelFileDescriptor.class.getClassLoader());
        ParcelFileDescriptor source = data.getParcelable(PdfOcrRaster.SOURCE);
        ParcelFileDescriptor sink = data.getParcelable(PdfOcrRaster.SINK);
        if (sink == null) {
            close(source);
            return true;
        }

        // If platform decoding stalls, terminate this isolated process, not the app.
        Runnable stopStalledWork = () -> Process.killProcess(Process.myPid());
        watchdog.postDelayed(stopStalledWork, RENDER_TIMEOUT);
        try (DataOutputStream stream = new DataOutputStream(new BufferedOutputStream(
                new ParcelFileDescriptor.AutoCloseOutputStream(sink)))) {
            boolean textOnly = message.what == PdfOcrRaster.EXTRACT_TEXT;
            boolean textWindow = message.what == PdfOcrRaster.EXTRACT_TEXT_WINDOW;
            if ((!textOnly && !textWindow && message.what != PdfOcrRaster.RENDER) || source == null
                    || !PdfOcrRaster.validRequest(message.arg1, message.arg2)) return true;
            if ((textOnly || textWindow) && (Build.VERSION.SDK_INT < 35 || message.arg2 != 0)) return true;
            long size = source.getStatSize();
            if (size < 1 || size > PdfOcrRaster.MAX_PDF_BYTES) return true;
            PdfRenderer renderer = new PdfRenderer(source);
            source = null; // PdfRenderer now owns the received descriptor.
            try (PdfRenderer owned = renderer) {
                if (textWindow) {
                    NativeText.writeWindow(owned, message.arg1, stream);
                    return true;
                }
                if (message.arg1 > owned.getPageCount()) {
                    if (textOnly) PdfTextFrame.write(stream, PdfTextFrame.INVALID_PAGE, "");
                    return true;
                }
                try (PdfRenderer.Page page = owned.openPage(message.arg1 - 1)) {
                    if (textOnly) NativeText.write(page, stream);
                    else writePage(page, message.arg2, stream);
                }
            }
        } catch (IOException | RuntimeException ignored) {
            // EOF or an incomplete frame is a generic render failure on the caller.
        } finally {
            close(source);
            watchdog.removeCallbacks(stopStalledWork);
        }
        return true;
    }

    // Keep references to API 35 text classes out of the legacy renderer path.
    @TargetApi(35)
    private static final class NativeText {
        static void write(PdfRenderer.Page page, DataOutputStream stream) throws IOException {
            String text = readPage(page);
            PdfTextFrame.write(stream, text == null ? PdfTextFrame.TOO_LARGE : PdfTextFrame.OK,
                    text == null ? "" : text);
        }

        static void writeWindow(PdfRenderer renderer, int first, DataOutputStream stream) throws IOException {
            int total = renderer.getPageCount();
            if (first > total) {
                PdfTextWindowFrame.writeError(stream, PdfTextWindowFrame.INVALID_PAGE, first);
                return;
            }
            if (total > PdfTextWindowFrame.MAX_PAGES) {
                PdfTextWindowFrame.writeError(stream, PdfTextWindowFrame.TOO_LARGE, first);
                return;
            }
            var window = new PdfTextWindowFrame.WindowWriter(first, total);
            int last = Math.min(total, first + PdfTextWindowFrame.WINDOW - 1);
            for (int current = first; current <= last; current++) {
                try (PdfRenderer.Page page = renderer.openPage(current - 1)) {
                    if (!window.add(readPage(page))) {
                        PdfTextWindowFrame.writeError(stream, PdfTextWindowFrame.TOO_LARGE, first);
                        return;
                    }
                }
            }
            window.write(stream);
        }

        private static String readPage(PdfRenderer.Page page) {
            StringBuilder text = new StringBuilder();
            for (android.graphics.pdf.content.PdfPageTextContent block : page.getTextContents()) {
                String value = block.getText();
                if (value.isEmpty()) continue;
                int separator = text.length() != 0 && text.charAt(text.length() - 1) != '\n' ? 1 : 0;
                if (value.length() > PdfTextFrame.MAX_BYTES - text.length() - separator) {
                    return null;
                }
                if (separator != 0) text.append('\n');
                text.append(value);
            }
            return text.toString();
        }
    }

    private static void writePage(PdfRenderer.Page page, int rotation, DataOutputStream stream) throws IOException {
        int pageWidth = page.getWidth();
        int pageHeight = page.getHeight();
        int[] raster = PdfOcrRaster.dimensions(pageWidth, pageHeight, rotation);
        int width = raster[0];
        int height = raster[1];
        if (!PdfOcrRaster.validDimensions(width, height)) throw new IOException("Invalid PDF raster");
        Matrix transform = new Matrix();
        if (!transform.setPolyToPoly(new float[]{0, 0, pageWidth, 0, 0, pageHeight}, 0,
                PdfOcrRaster.destinationCorners(width, height, rotation), 0, 3)) {
            throw new IOException("Invalid PDF page transform");
        }
        Bitmap bitmap = Bitmap.createBitmap(width, height, Bitmap.Config.ARGB_8888);
        try {
            bitmap.eraseColor(0xffffffff);
            page.render(bitmap, null, transform, PdfRenderer.Page.RENDER_MODE_FOR_DISPLAY);
            PdfOcrRaster.writeHeader(stream, width, height);
            int[] color = new int[width];
            byte[] gray = new byte[width];
            for (int y = 0; y < height; y++) {
                bitmap.getPixels(color, 0, width, 0, y, width, 1);
                for (int x = 0; x < width; x++) {
                    int value = color[x];
                    int red = (value >>> 16) & 255;
                    int green = (value >>> 8) & 255;
                    int blue = value & 255;
                    gray[x] = (byte) ((77 * red + 150 * green + 29 * blue + 128) >>> 8);
                }
                stream.write(gray);
            }
        } finally {
            bitmap.recycle();
        }
    }

    private static void close(ParcelFileDescriptor file) {
        if (file != null) {
            try { file.close(); } catch (IOException ignored) { }
        }
    }
}
