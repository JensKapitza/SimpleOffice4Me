package de.simpleoffice4me.android;

import android.app.Activity;
import android.app.Instrumentation;
import android.content.Context;
import android.graphics.Bitmap;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Paint;
import android.graphics.Rect;
import android.graphics.Typeface;
import android.graphics.pdf.PdfDocument;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.os.Build;
import android.os.Bundle;
import android.os.ParcelFileDescriptor;
import android.provider.Settings;

import com.chaquo.python.Python;
import com.chaquo.python.android.AndroidPlatform;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.nio.file.Files;
import java.security.MessageDigest;
import java.util.Arrays;
import java.util.Locale;

/** Tests real Android PDF rendering, private Binder transfer and bundled OCR offline. */
public final class AndroidPdfOcrAcceptance extends Instrumentation {
    @Override public void onCreate(Bundle arguments) {
        super.onCreate(arguments);
        if (arguments == null || !"yes".equals(arguments.getString("disposable"))
                || !("ranchu".equals(Build.HARDWARE) || "goldfish".equals(Build.HARDWARE))) {
            Bundle reply = new Bundle();
            reply.putString("simpleoffice_pdf_ocr_android", "refused_non_test_device");
            finish(Activity.RESULT_CANCELED, reply);
            return;
        }
        start();
    }

    @Override public void onStart() {
        Bundle reply = new Bundle();
        try {
            verify(getTargetContext());
            reply.putString("simpleoffice_pdf_ocr_android", "pass");
            finish(Activity.RESULT_OK, reply);
        } catch (Exception | AssertionError failure) {
            // Only fixed test labels and type names, never document content.
            reply.putString("simpleoffice_pdf_ocr_android", "failed");
            reply.putString("stage", failure instanceof AssertionError
                    ? failure.getMessage() : failure.getClass().getSimpleName());
            finish(Activity.RESULT_CANCELED, reply);
        }
    }

    private static void verify(Context context) throws Exception {
        check(Settings.Global.getInt(context.getContentResolver(), Settings.Global.AIRPLANE_MODE_ON, 0) == 1,
                "airplane_mode_required");
        ConnectivityManager connectivity = (ConnectivityManager) context.getSystemService(Context.CONNECTIVITY_SERVICE);
        // No active internet-capable default network is allowed; don't depend on internet validation probes.
        for (int attempt = 0; attempt < 25 && networkAvailable(connectivity); attempt++) {
            Thread.sleep(200);
        }
        check(!networkAvailable(connectivity), "internet_network_active");
        if (!Python.isStarted()) Python.start(new AndroidPlatform(context));
        File path = File.createTempFile("pdf-ocr-android-fixture-", ".pdf", context.getCacheDir());
        try {
            fixture(path);
            byte[] digest = digest(path);
            try (ParcelFileDescriptor descriptor = ParcelFileDescriptor.open(path, ParcelFileDescriptor.MODE_READ_ONLY)) {
                int fd = descriptor.getFd();
                if (Build.VERSION.SDK_INT >= 35) {
                    assertText(AndroidPdfPageOcr.extractText(fd, 1),
                            "NATIVE PAGE", "19072", "MAGNETIC COMPASS");
                    String[] scan = AndroidPdfPageOcr.extractText(fd, 2);
                    check("ok".equals(scan[0]) && scan[1].trim().isEmpty(), "scan_has_unexpected_text_layer");
                    assertText(AndroidPdfPageOcr.extractText(fd, 3),
                            "SELECTABLE FOOTER", "84019", "LANTERN INVENTORY");
                    check("invalid_page".equals(AndroidPdfPageOcr.extractText(fd, 4)[0]),
                            "invalid_native_text_page");
                } else {
                    check("unavailable".equals(AndroidPdfPageOcr.extractText(fd, 1)[0]),
                            "legacy_native_text_not_unavailable");
                }
                assertText(AndroidPdfPageOcr.recognize(fd, 2, 0),
                        "MAGNETIC COMPASS", "68214", "LANTERN INVENTORY");
                assertText(AndroidPdfPageOcr.recognize(fd, 3, 0),
                        "LANTERN INVENTORY", "73126", "MAGNETIC COMPASS");
                PdfOcrRaster turn = AndroidPdfPageOcr.render(context, fd, 3, 90);
                check(turn.width > turn.height && PdfOcrRaster.validDimensions(turn.width, turn.height),
                        "rotated_raster_dimensions");
                String[] invalid = AndroidPdfPageOcr.recognize(fd, 4, 0);
                check(!"ok".equals(invalid[0]), "out_of_range_page_was_rendered");
            }
            check(Arrays.equals(digest, digest(path)), "source_changed");
        } finally {
            if (!path.delete()) path.deleteOnExit();
        }
    }

    private static boolean networkAvailable(ConnectivityManager connectivity) {
        if (connectivity == null) return false;
        Network active = connectivity.getActiveNetwork();
        NetworkCapabilities caps = active == null ? null : connectivity.getNetworkCapabilities(active);
        return caps != null && caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET);
    }

    private static void assertText(String[] recognized, String body, String digits, String other) {
        check(recognized != null && recognized.length == 2 && "ok".equals(recognized[0]),
                "bundled_ocr_failed_" + (recognized == null ? "missing" : recognized[0]));
        String normalized = recognized[1].toUpperCase(Locale.ROOT).replaceAll("\\s+", " ");
        check(normalized.contains(body) && normalized.contains(digits), "selected_scan_text_missing");
        check(!normalized.contains(other), "non_selected_page_text_seen");
    }

    private static void fixture(File file) throws IOException {
        PdfDocument doc = new PdfDocument();
        Paint print = new Paint(Paint.ANTI_ALIAS_FLAG);
        print.setColor(Color.BLACK);
        print.setTypeface(Typeface.DEFAULT_BOLD);
        print.setTextSize(29);
        Bitmap[] images = new Bitmap[2];
        try {
            PdfDocument.Page nativePage = doc.startPage(new PdfDocument.PageInfo.Builder(600, 650, 1).create());
            nativePage.getCanvas().drawText("NATIVE PAGE 19072", 45, 190, print);
            doc.finishPage(nativePage);
            for (int position = 2; position <= 3; position++) {
                Bitmap raster = Bitmap.createBitmap(1450, 615, Bitmap.Config.ARGB_8888);
                images[position - 2] = raster;
                raster.eraseColor(Color.WHITE);
                Canvas pixels = new Canvas(raster);
                Paint ink = new Paint(Paint.ANTI_ALIAS_FLAG);
                ink.setTypeface(Typeface.DEFAULT_BOLD);
                ink.setColor(Color.BLACK);
                ink.setTextSize(86);
                pixels.drawText(position == 2 ? "MAGNETIC COMPASS 68214" : "LANTERN INVENTORY 73126",
                        85, 245, ink);
                ink.setTextSize(50);
                pixels.drawText("SAMPLE RECORD FOR OFFLINE READING", 85, 390, ink);
                PdfDocument.Page page = doc.startPage(new PdfDocument.PageInfo.Builder(600, 650, position).create());
                page.getCanvas().drawBitmap(raster, null, new Rect(40, 170, 560, 390), null);
                if (position == 3) page.getCanvas().drawText("SELECTABLE FOOTER 84019", 50, 520, print);
                doc.finishPage(page);
            }
            try (FileOutputStream output = new FileOutputStream(file)) {
                doc.writeTo(output);
            }
        } finally {
            doc.close();
            for (Bitmap raster : images) if (raster != null) raster.recycle();
        }
    }

    private static byte[] digest(File file) throws Exception {
        return MessageDigest.getInstance("SHA-256").digest(Files.readAllBytes(file.toPath()));
    }

    private static void check(boolean condition, String fixedLabel) {
        if (!condition) throw new AssertionError(fixedLabel);
    }
}
