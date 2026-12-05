package de.simpleoffice4me.android;

import java.net.Socket;
import java.security.GeneralSecurityException;
import java.security.KeyStore;
import java.security.Principal;
import java.security.PrivateKey;
import java.security.SecureRandom;
import java.security.Signature;
import java.security.cert.X509Certificate;
import java.util.Arrays;
import java.util.List;
import javax.net.ssl.KeyManager;
import javax.net.ssl.SSLContext;
import javax.net.ssl.SSLEngine;
import javax.net.ssl.TrustManager;
import javax.net.ssl.TrustManagerFactory;
import javax.net.ssl.X509ExtendedKeyManager;
import javax.net.ssl.X509TrustManager;

/** Isolated TLS identity/trust for broadcast; neither system roots nor the browser key store are used. */
final class AndroidBroadcastTls {
    enum Role {
        SENDER("1.3.6.1.5.5.7.3.2"), RECEIVER("1.3.6.1.5.5.7.3.1");
        private final String extendedKeyUse;
        Role(String extendedKeyUse) { this.extendedKeyUse = extendedKeyUse; }
    }

    private AndroidBroadcastTls() {}

    static SSLContext selectedIdentity(PrivateKey localKey, X509Certificate[] localChain,
                                       X509Certificate pairedAuthority, String reviewedCaPin, Role role)
            throws GeneralSecurityException {
        if (role == null || localKey == null || localChain == null || localChain.length < 1
                || localChain.length > 6 || Arrays.stream(localChain).anyMatch(java.util.Objects::isNull)
                || pairedAuthority == null || reviewedCaPin == null) {
            throw new GeneralSecurityException("Incomplete locally reviewed audio identity");
        }
        localChain = localChain.clone();
        X509Certificate leaf = localChain[0];
        leaf.checkValidity();
        pairedAuthority.checkValidity();
        if (leaf.getBasicConstraints() >= 0 || !("EC".equals(leaf.getPublicKey().getAlgorithm()) || "RSA".equals(leaf.getPublicKey().getAlgorithm()))
                || !localKey.getAlgorithm().equals(leaf.getPublicKey().getAlgorithm())
                || pairedAuthority.getBasicConstraints() < 0
                || !reviewedCaPin.equals(AndroidBroadcastStream.certificatePin(pairedAuthority))) {
            throw new GeneralSecurityException("Incorrect local audio identity or reviewed authority");
        }
        List<String> uses = leaf.getExtendedKeyUsage();
        if (uses == null || !uses.contains(role.extendedKeyUse)) {
            throw new GeneralSecurityException("Local certificate is not issued for this audio role");
        }
        boolean[] canSign = leaf.getKeyUsage();
        if (canSign != null && (canSign.length == 0 || !canSign[0])) {
            throw new GeneralSecurityException("Local certificate cannot sign");
        }
        checkKey(localKey, leaf);
        TrustManager[] trust = trustOnly(pairedAuthority);
        X509TrustManager identityValidator = Arrays.stream(trust).filter(X509TrustManager.class::isInstance)
                .map(X509TrustManager.class::cast).findFirst()
                .orElseThrow(() -> new GeneralSecurityException("No X.509 validation available"));
        String auth = leaf.getPublicKey().getAlgorithm().equals("EC")
                ? "ECDHE_ECDSA" : "ECDHE_RSA";
        if (role == Role.SENDER) identityValidator.checkClientTrusted(localChain, leaf.getPublicKey().getAlgorithm());
        else identityValidator.checkServerTrusted(localChain, auth);
        var context = SSLContext.getInstance("TLS");
        context.init(new KeyManager[]{new Selected(localKey, localChain, role)}, trust, null);
        return context;
    }

    private static TrustManager[] trustOnly(X509Certificate authority) throws GeneralSecurityException {
        KeyStore isolated = KeyStore.getInstance(KeyStore.getDefaultType());
        try {
            isolated.load(null, null);
        } catch (java.io.IOException failure) {
            throw new GeneralSecurityException("Could not initialize isolated audio trust", failure);
        }
        isolated.setCertificateEntry("reviewed-audio-root", authority);
        TrustManagerFactory factory = TrustManagerFactory.getInstance(TrustManagerFactory.getDefaultAlgorithm());
        factory.init(isolated);
        return factory.getTrustManagers();
    }

    private static void checkKey(PrivateKey key, X509Certificate leaf) throws GeneralSecurityException {
        // Prove key/certificate binding through the provider without reading encoded private key bytes.
        Signature proof = Signature.getInstance(key.getAlgorithm().equals("EC") ? "SHA256withECDSA" : "SHA256withRSA");
        byte[] nonce = new byte[32];
        new SecureRandom().nextBytes(nonce);
        proof.initSign(key);
        proof.update(nonce);
        byte[] signature = proof.sign();
        proof.initVerify(leaf);
        proof.update(nonce);
        if (!proof.verify(signature)) throw new GeneralSecurityException("The selected key does not match the certificate");
    }

    private static final class Selected extends X509ExtendedKeyManager {
        private static final String ALIAS = "selected-broadcast-identity";
        private final PrivateKey key;
        private final X509Certificate[] chain;
        private final Role role;
        private final String keyType;

        Selected(PrivateKey key, X509Certificate[] chain, Role role) {
            this.key = key;
            this.chain = chain;
            this.role = role;
            keyType = chain[0].getPublicKey().getAlgorithm();
        }

        private boolean accepts(String type, Principal[] issuers) {
            if (type == null || !(type.equals(keyType) || type.startsWith(keyType + "_"))) return false;
            if (issuers == null || issuers.length == 0) return true;
            return Arrays.stream(chain).anyMatch(cert -> Arrays.asList(issuers).contains(cert.getIssuerX500Principal()));
        }
        @Override public String[] getClientAliases(String type, Principal[] issuers) {
            return role == Role.SENDER && accepts(type, issuers) ? new String[]{ALIAS} : null;
        }
        @Override public String chooseClientAlias(String[] types, Principal[] issuers, Socket socket) {
            return types != null && Arrays.stream(types).anyMatch(type -> getClientAliases(type, issuers) != null)
                    ? ALIAS : null;
        }
        @Override public String chooseEngineClientAlias(String[] types, Principal[] issuers, SSLEngine engine) {
            return chooseClientAlias(types, issuers, null);
        }
        @Override public String[] getServerAliases(String type, Principal[] issuers) {
            return role == Role.RECEIVER && accepts(type, issuers) ? new String[]{ALIAS} : null;
        }
        @Override public String chooseServerAlias(String type, Principal[] issuers, Socket socket) {
            return getServerAliases(type, issuers) == null ? null : ALIAS;
        }
        @Override public String chooseEngineServerAlias(String type, Principal[] issuers, SSLEngine engine) {
            return chooseServerAlias(type, issuers, null);
        }
        @Override public X509Certificate[] getCertificateChain(String alias) {
            return ALIAS.equals(alias) ? chain.clone() : null;
        }
        @Override public PrivateKey getPrivateKey(String alias) { return ALIAS.equals(alias) ? key : null; }
    }
}
