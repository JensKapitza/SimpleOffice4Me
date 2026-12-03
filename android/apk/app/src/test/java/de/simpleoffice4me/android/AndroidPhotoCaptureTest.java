package de.simpleoffice4me.android;

import org.junit.Test;

import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

public final class AndroidPhotoCaptureTest {
    @Test
    public void explicitSinglePhotoGoesToCamera() {
        assertTrue(AndroidPhotoCapture.requested(true, true, new String[]{"image/*"}));
        assertTrue(AndroidPhotoCapture.requested(true, true, new String[]{"image/jpeg", "image/png"}));
    }

    @Test
    public void galleryAndOtherFileTypesDoNotGoToCamera() {
        assertFalse(AndroidPhotoCapture.requested(false, true, new String[]{"image/*"}));
        assertFalse(AndroidPhotoCapture.requested(false, false, new String[]{"image/*"}));
        assertFalse(AndroidPhotoCapture.requested(true, false, new String[]{"image/*"}));
        assertFalse(AndroidPhotoCapture.requested(true, true, new String[]{"image/*", "application/pdf"}));
        assertFalse(AndroidPhotoCapture.requested(true, true, new String[]{"video/*"}));
        assertFalse(AndroidPhotoCapture.requested(true, true, new String[]{"*/*"}));
        assertFalse(AndroidPhotoCapture.requested(true, true, new String[]{}));
    }
}
