package de.simpleoffice4me.android;

/** Classify the existing loopback root response without following redirects. */
final class AndroidBackendReadiness {
    private AndroidBackendReadiness() {}

    static boolean isReady(int statusCode, String location) {
        if (statusCode >= 200 && statusCode < 300) return true;
        return statusCode == 302 && ("/auth/login".equals(location) || "/documents/dashboard".equals(location));
    }
}
