package app.luxlocal;

/** Runs on a computer: javac -d out android/src/app/luxlocal/Address.java android/test/AddressTest.java && java -cp out app.luxlocal.AddressTest */
public final class AddressTest {
    private static int failed;

    private static void check(String what, Object got, Object want) {
        if (want == null ? got == null : want.equals(got)) return;
        failed++;
        System.out.println("FAILED " + what + ": " + got + ", expected " + want);
    }

    public static void main(String[] args) {
        check("bare name", Address.clean(" Name.ts.net:8443/#now "), "https://name.ts.net:8443");
        check("bare address", Address.clean("192.168.1.50:48891"), "https://192.168.1.50:48891");
        check("https", Address.clean("https://pc.local:48891/login"), "https://pc.local:48891");
        check("this device", Address.clean("http://127.0.0.1:48892"), "http://127.0.0.1:48892");
        for (String no : new String[] {null, "", "http://192.168.1.50:48890", "ftp://pc", "https://user@evil.example", "two words", "https://", "pc:99999"})
            check("refused " + no, Address.clean(no), null);
        check("same", Address.same("https://a.ts.net", "https://A.ts.net:443/login?x=1#y"), true);
        check("other port", Address.same("https://a.ts.net:8443", "https://a.ts.net/"), false);
        check("other scheme", Address.same("https://a.ts.net", "http://a.ts.net/"), false);
        check("other host", Address.same("https://a.ts.net", "https://a.ts.net.evil.example/"), false);
        check("odd query", Address.same("https://a.ts.net", "https://a.ts.net/x?q=a b"), true);
        for (String home : new String[] {"10.0.2.2", "192.168.1.50", "172.16.0.1", "172.31.255.254", "pc", "pc.local", "pc.home.arpa"})
            check("at home " + home, Address.atHome("https://" + home), true);
        for (String out : new String[] {"a.ts.net", "8.8.8.8", "172.32.0.1", "192.168.1.50.nip.io", "example.com"})
            check("outside " + out, Address.atHome("https://" + out), false);
        if (failed > 0) System.exit(1);
        System.out.println("address: all checks passed");
    }
}
