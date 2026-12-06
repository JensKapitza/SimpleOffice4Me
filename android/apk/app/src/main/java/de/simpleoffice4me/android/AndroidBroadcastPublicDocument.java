package de.simpleoffice4me.android;

import android.content.ContentResolver;
import android.content.Intent;
import android.net.Uri;
import java.io.ByteArrayOutputStream;
import java.io.IOException;

/** Read exactly the document selected by Android SAF; no URI grant retained after parsing. */
final class AndroidBroadcastPublicDocument {
    private AndroidBroadcastPublicDocument() {}

    static Intent picker() {
        return new Intent(Intent.ACTION_OPEN_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE)
                .setType("*/*").addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
    }

    // Only the result of our own current native picker is accepted by the calling screen.
    static byte[] read(ContentResolver resolver, Uri explicitlySelected) throws IOException {
        if (explicitlySelected == null || !ContentResolver.SCHEME_CONTENT.equals(explicitlySelected.getScheme())
                || explicitlySelected.getAuthority() == null) {
            throw new IOException("Select a public certificate with the Android document picker");
        }
        try (var input = resolver.openInputStream(explicitlySelected); var output = new ByteArrayOutputStream()) {
            if (input == null) throw new IOException("The selected certificate cannot be read");
            byte[] slab = new byte[2048];
            int count;
            while ((count = input.read(slab)) != -1) {
                if (count == 0 || output.size() + count > AndroidBroadcastEnrollment.MAX_CERT_BYTES) {
                    throw new IOException("The selected public certificate could not be bounded");
                }
                output.write(slab, 0, count);
            }
            return output.toByteArray();
        } catch (SecurityException denied) {
            throw new IOException("Read permission for the selected public certificate was not granted", denied);
        }
    }
}
