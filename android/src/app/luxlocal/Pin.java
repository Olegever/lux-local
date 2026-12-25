package app.luxlocal;

import android.net.http.SslCertificate;
import android.os.Bundle;
import android.util.Base64;

import java.io.ByteArrayInputStream;
import java.net.HttpURLConnection;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.security.cert.Certificate;
import java.security.cert.CertificateException;
import java.security.cert.CertificateFactory;
import java.security.cert.X509Certificate;

import javax.net.ssl.HostnameVerifier;
import javax.net.ssl.HttpsURLConnection;
import javax.net.ssl.SSLContext;
import javax.net.ssl.SSLSession;
import javax.net.ssl.TrustManager;
import javax.net.ssl.X509TrustManager;

/** The key of the gateway's own certificate, remembered as the gateway shows it: base64 of SHA-256 of the public key. */
final class Pin {
    private Pin() {}

    static String of(Certificate c) {
        try {
            return Base64.encodeToString(MessageDigest.getInstance("SHA-256").digest(c.getPublicKey().getEncoded()), Base64.NO_WRAP);
        } catch (Exception e) {
            return null;
        }
    }

    /** The fingerprint of the certificate a WebView refused; null when it cannot be read. */
    static String of(SslCertificate seen) {
        Bundle b = SslCertificate.saveState(seen);
        byte[] der = b == null ? null : b.getByteArray("x509-certificate");
        if (der == null) return null;
        try {
            return of(CertificateFactory.getInstance("X.509").generateCertificate(new ByteArrayInputStream(der)));
        } catch (CertificateException e) {
            return null;
        }
    }

    /** For a download made outside the WebView: trust exactly the remembered key, nothing else. */
    static void apply(HttpURLConnection c, final String pin) throws Exception {
        if (pin == null || !(c instanceof HttpsURLConnection)) return;       // a certificate everybody trusts
        SSLContext tls = SSLContext.getInstance("TLS");
        tls.init(null, new TrustManager[] {new X509TrustManager() {
            @Override public void checkClientTrusted(X509Certificate[] chain, String type) throws CertificateException {
                throw new CertificateException();
            }

            @Override public void checkServerTrusted(X509Certificate[] chain, String type) throws CertificateException {
                if (chain.length == 0 || !pin.equals(of(chain[0]))) throw new CertificateException("another key");
            }

            @Override public X509Certificate[] getAcceptedIssuers() {
                return new X509Certificate[0];
            }
        }}, new SecureRandom());
        HttpsURLConnection s = (HttpsURLConnection) c;
        s.setSSLSocketFactory(tls.getSocketFactory());
        s.setHostnameVerifier(new HostnameVerifier() {         // the key is what identifies the gateway, not the name
            @Override public boolean verify(String host, SSLSession session) {
                return true;
            }
        });
    }
}
