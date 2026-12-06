package de.simpleoffice4me.android;

import android.content.Context;
import android.os.Looper;
import android.security.KeyChain;
import android.security.KeyChainException;
import java.security.GeneralSecurityException;
import java.security.cert.X509Certificate;
import javax.net.ssl.SSLContext;

/** Consumes only the alias returned from Android's native chooser on the authorized audio screen. */
final class AndroidBroadcastKeyChain {
    private AndroidBroadcastKeyChain() {}

    // Resolve off the UI thread after local owner confirmation; never accept an alias from a network or WebView request.
    static SSLContext open(Context context, String locallyChosenAlias, X509Certificate reviewedAuthority,
                           String reviewedAuthorityPin, AndroidBroadcastTls.Role role)
            throws GeneralSecurityException, InterruptedException {
        if (Looper.getMainLooper() == Looper.myLooper() || locallyChosenAlias == null
                || locallyChosenAlias.isEmpty() || locallyChosenAlias.length() > 200) {
            throw new GeneralSecurityException("Select the audio identity in the Android credential chooser");
        }
        try {
            return AndroidBroadcastTls.selectedIdentity(
                    KeyChain.getPrivateKey(context, locallyChosenAlias),
                    KeyChain.getCertificateChain(context, locallyChosenAlias), reviewedAuthority, reviewedAuthorityPin, role);
        } catch (KeyChainException | SecurityException removedOrDenied) {
            throw new GeneralSecurityException("The selected local audio identity is unavailable", removedOrDenied);
        }
    }
}
