package de.simpleoffice4me.android;

import android.content.Context;
import android.content.Intent;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.net.Uri;
import android.provider.MediaStore;

import androidx.core.content.FileProvider;

import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;

/** Verifies the real installed APK provider with a synthetic picture, not a physical camera. */
final class AndroidPhotoCaptureAcceptance {
    static void verify(Context context) throws Exception {
        File directory = new File(context.getCacheDir(), AndroidPhotoCapture.DIRECTORY);
        require(directory.isDirectory() || directory.mkdir(), "Could not prepare photo cache");
        File photo = File.createTempFile("photo-test-", ".jpg", directory);
        String authority = context.getPackageName() + ".web-camera";
        Bitmap fixture = Bitmap.createBitmap(16, 12, Bitmap.Config.ARGB_8888);
        try {
            Uri output = FileProvider.getUriForFile(context, authority, photo);
            Intent intent = AndroidPhotoCapture.cameraIntent(output);
            require(MediaStore.ACTION_IMAGE_CAPTURE.equals(intent.getAction()), "Expected native still camera action");
            require(output.equals(intent.getParcelableExtra(MediaStore.EXTRA_OUTPUT)), "Wrong camera output");
            require(output.equals(intent.getClipData().getItemAt(0).getUri()), "Missing exact camera clip URI");
            require((intent.getFlags() & Intent.FLAG_GRANT_WRITE_URI_PERMISSION) != 0, "No temporary write grant");
            try (FileOutputStream stream = new FileOutputStream(photo)) {
                require(fixture.compress(Bitmap.CompressFormat.JPEG, 90, stream), "Could not produce fixture");
            }
            try (InputStream stream = context.getContentResolver().openInputStream(output)) {
                BitmapFactory.Options size = new BitmapFactory.Options();
                size.inJustDecodeBounds = true;
                BitmapFactory.decodeStream(stream, null, size);
                require(size.outWidth == 16 && size.outHeight == 12, "Captured URI did not supply the full image");
            }
            boolean rejected = false;
            try {
                FileProvider.getUriForFile(context, authority, new File(context.getCacheDir(), "outside.jpg"));
            } catch (IllegalArgumentException disallowed) {
                rejected = true;
            }
            require(rejected, "Capture provider admitted a path outside its dedicated directory");
        } finally {
            fixture.recycle();
            photo.delete();
        }
    }

    private static void require(boolean valid, String message) {
        if (!valid) throw new AssertionError(message);
    }
}
