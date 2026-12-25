package app.luxlocal;

import java.net.URI;
import java.net.URISyntaxException;
import java.util.Locale;
import java.util.regex.Pattern;

/** The address of the gateway as the owner types it. No Android in here, so it can be tested on a computer. */
final class Address {
    private static final Pattern HOME_IP =
            Pattern.compile("(10(\\.\\d{1,3}){3})|(192\\.168(\\.\\d{1,3}){2})|(172\\.(1[6-9]|2\\d|3[01])(\\.\\d{1,3}){2})");

    private Address() {}

    /** "name.ts.net:8443/#now" becomes "https://name.ts.net:8443"; null when it cannot be an address of a gateway. */
    static String clean(String typed) {
        String text = typed == null ? "" : typed.trim();
        if (text.isEmpty()) return null;
        if (!text.contains("://")) text = "https://" + text;
        try {
            URI u = new URI(text);
            String scheme = u.getScheme().toLowerCase(Locale.ROOT);
            String host = u.getHost();
            if (host == null || u.getUserInfo() != null || u.getPort() > 65535) return null;
            host = host.toLowerCase(Locale.ROOT);
            // the password must not travel in the open: plain http only to this very device (a tunnel, a test)
            if (!scheme.equals("https") && !(scheme.equals("http") && (host.equals("127.0.0.1") || host.equals("localhost")))) return null;
            return scheme + "://" + host + (u.getPort() < 0 ? "" : ":" + u.getPort());
        } catch (URISyntaxException e) {
            return null;
        }
    }

    /** True when both lead to the same server: scheme, name and port. */
    static boolean same(String base, String url) {
        try {
            URI a = new URI(base), b = new URI(url.split("[?#]", 2)[0]);
            return a.getScheme().equalsIgnoreCase(b.getScheme()) && a.getHost().equalsIgnoreCase(b.getHost()) && port(a) == port(b);
        } catch (URISyntaxException | NullPointerException e) {
            return false;
        }
    }

    private static int port(URI u) {
        return u.getPort() >= 0 ? u.getPort() : u.getScheme().equalsIgnoreCase("http") ? 80 : 443;
    }

    /** Only there may the gateway's own certificate be accepted: nobody outside can vouch for such an address. */
    static boolean atHome(String base) {
        try {
            String h = new URI(base).getHost().toLowerCase(Locale.ROOT);
            return HOME_IP.matcher(h).matches() || !h.contains(".") || h.endsWith(".local") || h.endsWith(".lan")
                    || h.endsWith(".home") || h.endsWith(".home.arpa");
        } catch (URISyntaxException | NullPointerException e) {
            return false;
        }
    }
}
