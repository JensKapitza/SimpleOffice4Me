package de.simpleoffice4me.android;

import org.junit.Test;

import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

public final class AndroidPhotoCaptureTest {
    @Test
    public void explicitSinglePhotoGoesToCamera() {
        assertTrue(AndroidPhotoCapture.requestedForInventory(
                "http://127.0.0.1:8765/inventory/capture", true, true, new String[]{"image/*"}));
        assertTrue(AndroidPhotoCapture.requestedForInventory(
                "http://127.0.0.1:8765/inventory/capture?book=new", true, true,
                new String[]{"image/jpeg", "image/png"}));
    }

    @Test
    public void galleryAndOtherFileTypesDoNotGoToCamera() {
        String inventory = "http://127.0.0.1:8765/inventory/capture";
        assertFalse(AndroidPhotoCapture.requestedForInventory(inventory, false, true, new String[]{"image/*"}));
        assertFalse(AndroidPhotoCapture.requestedForInventory(inventory, true, false, new String[]{"image/*"}));
        assertFalse(AndroidPhotoCapture.requestedForInventory(
                inventory, true, true, new String[]{"image/*", "application/pdf"}));
        assertFalse(AndroidPhotoCapture.requestedForInventory(inventory, true, true, new String[]{"video/*"}));
        assertFalse(AndroidPhotoCapture.requestedForInventory(inventory, true, true, new String[]{"*/*"}));
        assertFalse(AndroidPhotoCapture.requestedForInventory(inventory, true, true, new String[]{}));
    }

    @Test
    public void cameraOverrideIsLimitedToExactBundledInventoryPage() {
        assertTrue(AndroidPhotoCapture.isInventoryCapturePage("http://127.0.0.1:8765/inventory/capture"));
        assertFalse(AndroidPhotoCapture.isInventoryCapturePage("http://127.0.0.1:8765/documents/contacts"));
        assertFalse(AndroidPhotoCapture.isInventoryCapturePage("http://127.0.0.1:8765/admin/federation"));
        assertFalse(AndroidPhotoCapture.isInventoryCapturePage("http://127.0.0.1:8765/inventory/capture/other"));
        assertFalse(AndroidPhotoCapture.isInventoryCapturePage("http://localhost:8765/inventory/capture"));
        assertFalse(AndroidPhotoCapture.isInventoryCapturePage("https://127.0.0.1:8765/inventory/capture"));
        assertFalse(AndroidPhotoCapture.isInventoryCapturePage("http://127.0.0.1:9876/inventory/capture"));
        assertFalse(AndroidPhotoCapture.isInventoryCapturePage("http://user@127.0.0.1:8765/inventory/capture"));
        assertFalse(AndroidPhotoCapture.isInventoryCapturePage("http://127.0.0.1:8765/inventory%2fcapture"));
        assertFalse(AndroidPhotoCapture.requestedForInventory(
                "http://127.0.0.1:8765/documents/contacts", true, true, new String[]{"image/*"}));
    }
}
