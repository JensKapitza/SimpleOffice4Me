package de.simpleoffice4me.android;

import org.junit.Test;

import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

public final class AndroidPhotoCaptureTest {
    @Test
    public void explicitSinglePhotoGoesToCamera() {
        assertTrue(AndroidPhotoCapture.requestedForCapturePage(
                "http://127.0.0.1:8765/inventory/capture", true, true, new String[]{"image/*"}));
        assertTrue(AndroidPhotoCapture.requestedForCapturePage(
                "http://127.0.0.1:8765/inventory/capture?book=new", true, true,
                new String[]{"image/jpeg", "image/png"}));
    }

    @Test
    public void snapshotAndBulkImportStaySeparateOnTheImagePage() {
        String images = "http://127.0.0.1:8765/documents/images#photo-snapshot";
        assertTrue(AndroidPhotoCapture.requestedForCapturePage(images, true, true,
                new String[]{"image/jpeg", "image/png", "image/webp", "image/*"}));
        assertFalse(AndroidPhotoCapture.requestedForCapturePage(images, false, false, new String[]{"image/*"}));
        assertFalse(AndroidPhotoCapture.requestedForCapturePage(images, false, true, new String[]{"image/*"}));
        assertFalse(AndroidPhotoCapture.requestedForCapturePage(images, true, true, new String[]{"application/pdf"}));
        assertFalse(AndroidPhotoCapture.isPhotoCapturePage("http://127.0.0.1:8765/documents/images/other"));
        assertFalse(AndroidPhotoCapture.isPhotoCapturePage("https://127.0.0.1:8765/documents/images"));
        String sample = "http://127.0.0.1:8765/documents/business/bookkeeping/finances/statements/scan-sample";
        assertTrue(AndroidPhotoCapture.requestedForCapturePage(sample, true, true, new String[]{"image/jpeg"}));
        assertFalse(AndroidPhotoCapture.requestedForCapturePage(sample, true, true, new String[]{"application/pdf"}));
        assertFalse(AndroidPhotoCapture.isPhotoCapturePage(sample + "/from-document/example"));
    }

    @Test
    public void galleryAndOtherFileTypesDoNotGoToCamera() {
        String inventory = "http://127.0.0.1:8765/inventory/capture";
        assertFalse(AndroidPhotoCapture.requestedForCapturePage(inventory, false, true, new String[]{"image/*"}));
        assertFalse(AndroidPhotoCapture.requestedForCapturePage(inventory, true, false, new String[]{"image/*"}));
        assertFalse(AndroidPhotoCapture.requestedForCapturePage(
                inventory, true, true, new String[]{"image/*", "application/pdf"}));
        assertFalse(AndroidPhotoCapture.requestedForCapturePage(inventory, true, true, new String[]{"video/*"}));
        assertFalse(AndroidPhotoCapture.requestedForCapturePage(inventory, true, true, new String[]{"*/*"}));
        assertFalse(AndroidPhotoCapture.requestedForCapturePage(inventory, true, true, new String[]{}));
    }

    @Test
    public void cameraOverrideRequiresAnExactBundledPhotoPage() {
        assertTrue(AndroidPhotoCapture.isPhotoCapturePage("http://127.0.0.1:8765/inventory/capture"));
        assertFalse(AndroidPhotoCapture.isPhotoCapturePage("http://127.0.0.1:8765/documents/contacts"));
        assertFalse(AndroidPhotoCapture.isPhotoCapturePage("http://127.0.0.1:8765/admin/federation"));
        assertFalse(AndroidPhotoCapture.isPhotoCapturePage("http://127.0.0.1:8765/inventory/capture/other"));
        assertFalse(AndroidPhotoCapture.isPhotoCapturePage("http://localhost:8765/inventory/capture"));
        assertFalse(AndroidPhotoCapture.isPhotoCapturePage("https://127.0.0.1:8765/inventory/capture"));
        assertFalse(AndroidPhotoCapture.isPhotoCapturePage("http://127.0.0.1:9876/inventory/capture"));
        assertFalse(AndroidPhotoCapture.isPhotoCapturePage("http://user@127.0.0.1:8765/inventory/capture"));
        assertFalse(AndroidPhotoCapture.isPhotoCapturePage("http://127.0.0.1:8765/inventory%2fcapture"));
        assertFalse(AndroidPhotoCapture.requestedForCapturePage(
                "http://127.0.0.1:8765/documents/contacts", true, true, new String[]{"image/*"}));
    }
}
