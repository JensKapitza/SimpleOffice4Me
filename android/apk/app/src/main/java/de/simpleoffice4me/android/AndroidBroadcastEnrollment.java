package de.simpleoffice4me.android;

import java.io.ByteArrayInputStream;
import java.security.GeneralSecurityException;
import java.security.MessageDigest;
import java.security.cert.CertPathValidator;
import java.security.cert.CertificateFactory;
import java.security.cert.PKIXParameters;
import java.security.cert.TrustAnchor;
import java.security.cert.X509Certificate;
import java.text.Normalizer;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import java.util.Set;
import java.util.UUID;
import java.util.regex.Pattern;

/** Public, owner-reviewed enrollment. No private material or network-based enrollment lives here. */
final class AndroidBroadcastEnrollment {
    static final int MAX_CERT_BYTES = 16_384;
    private static final String CLIENT_USE = "1.3.6.1.5.5.7.3.2";
    private static final Pattern PIN = Pattern.compile("[a-f0-9]{64}");
    private AndroidBroadcastEnrollment() {}

    static final class ReviewedAuthority {
        private final X509Certificate certificate;
        private final String fingerprint;

        private ReviewedAuthority(X509Certificate certificate, String fingerprint) {
            this.certificate = certificate;
            this.fingerprint = fingerprint;
        }

        X509Certificate certificate() { return certificate; }
        String fingerprint() { return fingerprint; }
    }

    // Enrollment returns identity metadata only: it never changes the recipient's playback grant.
    record Sender(UUID personId, String localLabel, String certificatePin, String authorityPin) {}

    static ReviewedAuthority confirmAuthority(byte[] publicCertificate, String verifiedPin)
            throws GeneralSecurityException {
        X509Certificate candidate = certificate(publicCertificate);
        candidate.checkValidity();
        boolean[] usage = candidate.getKeyUsage();
        if (candidate.getBasicConstraints() < 0 || (usage != null && (usage.length <= 5 || !usage[5]))) {
            throw new GeneralSecurityException("The selected document is not a CA certificate");
        }
        candidate.verify(candidate.getPublicKey());
        return new ReviewedAuthority(candidate, requireFingerprint(candidate, verifiedPin));
    }

    static Sender confirmSender(UUID personId, String locallyEnteredLabel, List<byte[]> chain,
                               String senderPinFromPairing, ReviewedAuthority authority)
            throws GeneralSecurityException {
        if (personId == null || authority == null || chain == null || chain.isEmpty() || chain.size() > 5) {
            throw new GeneralSecurityException("Incomplete reviewed audio pairing");
        }
        var leaf = validateLeaf(chain, senderPinFromPairing, authority, CLIENT_USE);
        return new Sender(personId, label(locallyEnteredLabel), AndroidBroadcastStream.certificatePin(leaf),
                authority.fingerprint());
    }

    static X509Certificate confirmReceiver(byte[] publicCertificate, String approvedPin, ReviewedAuthority authority)
            throws GeneralSecurityException {
        if (authority == null) throw new GeneralSecurityException("No reviewed audio authority");
        return validateLeaf(java.util.Collections.singletonList(publicCertificate), approvedPin, authority,
                "1.3.6.1.5.5.7.3.1");
    }

    private static X509Certificate validateLeaf(List<byte[]> chain, String approvedPin,
                                                ReviewedAuthority authority, String use)
            throws GeneralSecurityException {
        X509Certificate leaf = certificate(chain.get(0));
        List<String> uses = leaf.getExtendedKeyUsage();
        boolean[] keyUsage = leaf.getKeyUsage();
        if (leaf.getBasicConstraints() >= 0 || uses == null || !uses.contains(use)
                || (keyUsage != null && (keyUsage.length == 0 || !keyUsage[0]))) {
            throw new GeneralSecurityException("The selected certificate does not authorize this audio role");
        }
        requireFingerprint(leaf, approvedPin);
        List<X509Certificate> path = new ArrayList<>();
        path.add(leaf);
        for (int i = 1; i < chain.size(); i++) path.add(certificate(chain.get(i)));
        // A chain supplied by a peer may never replace the native, previously reviewed authority.
        if (path.size() > 1 && path.get(path.size() - 1).equals(authority.certificate())) path.remove(path.size() - 1);
        authority.certificate().checkValidity();
        var params = new PKIXParameters(java.util.Collections.singleton(new TrustAnchor(authority.certificate(), null)));
        params.setRevocationEnabled(false);
        var certPath = CertificateFactory.getInstance("X.509").generateCertPath(path);
        CertPathValidator.getInstance("PKIX").validate(certPath, params);
        return leaf;
    }

    private static X509Certificate certificate(byte[] bytes) throws GeneralSecurityException {
        if (bytes == null || bytes.length == 0 || bytes.length > MAX_CERT_BYTES) {
            throw new GeneralSecurityException("Invalid audio public certificate size");
        }
        try (var source = new ByteArrayInputStream(bytes)) {
            var parsed = CertificateFactory.getInstance("X.509").generateCertificate(source);
            int next;
            while ((next = source.read()) >= 0) {
                if (next != ' ' && next != '\r' && next != '\n' && next != '\t') {
                    throw new GeneralSecurityException("Only one public audio certificate is accepted per item");
                }
            }
            if (parsed instanceof X509Certificate x509) return x509;
            throw new GeneralSecurityException("The selected document is not an X.509 certificate");
        } catch (java.io.IOException failure) {
            throw new GeneralSecurityException("Could not read the public audio certificate", failure);
        }
    }

    private static String requireFingerprint(X509Certificate certificate, String reviewed)
            throws GeneralSecurityException {
        // Accept common visual separators, without matching an abbreviation or a displayed name.
        if (reviewed == null || reviewed.length() > 200) throw new GeneralSecurityException("Missing reviewed fingerprint");
        String expected = reviewed.replace(":", "").replace(" ", "").toLowerCase(Locale.ROOT);
        String actual = AndroidBroadcastStream.certificatePin(certificate);
        if (!PIN.matcher(expected).matches() || !MessageDigest.isEqual(
                expected.getBytes(java.nio.charset.StandardCharsets.US_ASCII),
                actual.getBytes(java.nio.charset.StandardCharsets.US_ASCII))) {
            throw new GeneralSecurityException("The audio certificate does not match the reviewed fingerprint");
        }
        return actual;
    }

    static String label(String userInput) throws GeneralSecurityException {
        if (userInput == null || userInput.length() > 160) throw new GeneralSecurityException("Invalid sender label");
        String value = Normalizer.normalize(userInput.trim(), Normalizer.Form.NFC);
        if (value.isEmpty() || value.codePointCount(0, value.length()) > 60 || value.codePoints()
                .anyMatch(cp -> Character.isISOControl(cp) || Character.getType(cp) == Character.FORMAT
                        || Character.getType(cp) == Character.SURROGATE
                        || Character.getType(cp) == Character.LINE_SEPARATOR
                        || Character.getType(cp) == Character.PARAGRAPH_SEPARATOR)) {
            throw new GeneralSecurityException("Invalid sender label");
        }
        return value;
    }
}
