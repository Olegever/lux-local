package app.luxlocal;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.ActivityNotFoundException;
import android.content.DialogInterface;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.ApplicationInfo;
import android.content.pm.ActivityInfo;
import android.content.res.Configuration;
import android.graphics.Insets;
import android.net.Uri;
import android.net.http.SslError;
import android.os.Build;
import android.os.Bundle;
import android.view.KeyEvent;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowInsets;
import android.view.WindowManager;
import android.view.inputmethod.EditorInfo;
import android.view.inputmethod.InputMethodManager;
import android.webkit.CookieManager;
import android.webkit.DownloadListener;
import android.webkit.SslErrorHandler;
import android.webkit.URLUtil;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.TextView;
import android.widget.Toast;

import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;

/**
 * The dashboard of the owner's own gateway in a window of its own. The app keeps the address, a fingerprint for the
 * home network and the browser's session cookie; it asks nothing from anybody but that gateway.
 * No lambdas: the build also has to work with the old dx compiler.
 */
public class MainActivity extends Activity {
    private static final String CHANGE = "app.luxlocal.CHANGE";
    private static final int SAVE = 1;

    private SharedPreferences prefs;
    private FrameLayout root, full;
    private WebView web;
    private View setup, error;
    private WebChromeClient.CustomViewCallback fullDone;
    private String base, downloadUrl;
    private boolean failed, asking;

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        prefs = getSharedPreferences("gateway", MODE_PRIVATE);
        setContentView(R.layout.main);
        root = findViewById(R.id.root);
        full = findViewById(R.id.full);
        web = findViewById(R.id.web);
        setup = findViewById(R.id.setup);
        error = findViewById(R.id.error);
        // only a test build is debuggable: there the page can be driven from a computer
        if ((getApplicationInfo().flags & ApplicationInfo.FLAG_DEBUGGABLE) != 0) WebView.setWebContentsDebuggingEnabled(true);
        keepClearOfSystemBars();
        setUpWeb();
        setUpButtons();

        base = prefs.getString("url", null);
        if (base == null || CHANGE.equals(getIntent().getAction())) {
            showSetup();
        } else {
            show(web);
            if (state == null || web.restoreState(state) == null) web.loadUrl(base + "/");
        }
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        if (CHANGE.equals(intent.getAction())) showSetup();
    }

    /** Android 15 draws apps under the status and navigation bars: the page gets the room between them. */
    private void keepClearOfSystemBars() {
        root.setOnApplyWindowInsetsListener(new View.OnApplyWindowInsetsListener() {
            @Override
            public WindowInsets onApplyWindowInsets(View v, WindowInsets in) {
                if (Build.VERSION.SDK_INT >= 30) {
                    Insets i = in.getInsets(WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout() | WindowInsets.Type.ime());
                    v.setPadding(i.left, i.top, i.right, i.bottom);
                    return WindowInsets.CONSUMED;
                }
                v.setPadding(in.getSystemWindowInsetLeft(), in.getSystemWindowInsetTop(),
                        in.getSystemWindowInsetRight(), in.getSystemWindowInsetBottom());
                return in.consumeSystemWindowInsets();
            }
        });
    }

    private void setUpButtons() {
        final EditText url = findViewById(R.id.url);
        final View.OnClickListener connect = new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                connect(url.getText().toString());
            }
        };
        findViewById(R.id.connect).setOnClickListener(connect);
        url.setOnEditorActionListener(new TextView.OnEditorActionListener() {
            @Override
            public boolean onEditorAction(TextView v, int action, KeyEvent key) {
                if (action != EditorInfo.IME_ACTION_GO) return false;
                connect.onClick(v);
                return true;
            }
        });
        findViewById(R.id.retry).setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                open();
            }
        });
        findViewById(R.id.change).setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                showSetup();
            }
        });
    }

    private void connect(String typed) {
        String clean = Address.clean(typed);
        if (clean == null) {
            ((TextView) findViewById(R.id.problem)).setText(R.string.bad_address);
            return;
        }
        SharedPreferences.Editor e = prefs.edit().putString("url", clean);
        if (!clean.equals(base)) e.remove("pin");
        e.apply();
        base = clean;
        ((InputMethodManager) getSystemService(INPUT_METHOD_SERVICE)).hideSoftInputFromWindow(root.getWindowToken(), 0);
        web.clearHistory();
        open();
    }

    private void open() {
        show(web);
        web.loadUrl(base + "/");
    }

    private void show(View which) {
        for (View v : new View[] {web, setup, error}) v.setVisibility(v == which ? View.VISIBLE : View.GONE);
    }

    private void showSetup() {
        web.stopLoading();
        ((TextView) findViewById(R.id.problem)).setText("");
        ((EditText) findViewById(R.id.url)).setText(base == null ? "" : base);
        show(setup);
    }

    private void showError(int text) {
        failed = true;
        ((TextView) findViewById(R.id.why)).setText(getString(text, base));
        show(error);
    }

    private void setUpWeb() {
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setAllowFileAccess(false);
        s.setAllowContentAccess(false);
        s.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        s.setUserAgentString(s.getUserAgentString() + " lux-local-app");      // the page words its hints for the app
        web.setBackgroundColor(getColor(R.color.page));
        CookieManager.getInstance().setAcceptThirdPartyCookies(web, false);

        web.setWebViewClient(new WebViewClient() {
            @Override
            public void onPageStarted(WebView view, String url, android.graphics.Bitmap icon) {
                failed = false;
            }

            @Override
            public void onPageFinished(WebView view, String url) {
                CookieManager.getInstance().flush();
                // "back" must not lead to the sign-in form once the owner is inside
                android.webkit.WebBackForwardList h = view.copyBackForwardList();
                int i = h.getCurrentIndex();
                if (i > 0 && h.getItemAtIndex(i - 1).getUrl().contains("/login") && !url.contains("/login")) view.clearHistory();
            }

            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                Uri to = request.getUrl();
                if (Address.same(base, to.toString())) return false;
                String scheme = to.getScheme();
                if ("https".equals(scheme) || "http".equals(scheme) || "mailto".equals(scheme)) {
                    try {
                        startActivity(new Intent(Intent.ACTION_VIEW, to));
                    } catch (ActivityNotFoundException e) {
                        Toast.makeText(MainActivity.this, to.toString(), Toast.LENGTH_LONG).show();
                    }
                }
                return true;
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError e) {
                if (request.isForMainFrame() && setup.getVisibility() != View.VISIBLE) showError(R.string.no_answer);
            }

            @Override
            public void onReceivedHttpError(WebView view, WebResourceRequest request, WebResourceResponse r) {
                if (request.isForMainFrame() && r.getStatusCode() >= 500) showError(R.string.no_answer);
            }

            @Override
            public void onReceivedSslError(WebView view, SslErrorHandler handler, SslError e) {
                String seen = Pin.of(e.getCertificate()), kept = prefs.getString("pin", null);
                if (seen != null && Address.same(base, e.getUrl()) && seen.equals(kept)) {
                    handler.proceed();
                    return;
                }
                handler.cancel();
                if (!Address.same(base, e.getUrl())) return;
                if (seen == null || !Address.atHome(base)) showError(R.string.bad_certificate);
                else if (kept != null) showError(R.string.other_key);
                else askToTrust(seen);
            }
        });

        web.setWebChromeClient(new WebChromeClient() {        // also gives the page its confirm() and alert()
            @Override
            public void onShowCustomView(View view, CustomViewCallback done) {
                fullDone = done;
                full.addView(view, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
                full.setVisibility(View.VISIBLE);
                setRequestedOrientation(ActivityInfo.SCREEN_ORIENTATION_SENSOR_LANDSCAPE);      // the big chart is read sideways
                bars(false);
            }

            @Override
            public void onHideCustomView() {
                full.removeAllViews();
                full.setVisibility(View.GONE);
                fullDone = null;
                setRequestedOrientation(ActivityInfo.SCREEN_ORIENTATION_UNSPECIFIED);
                bars(true);
            }
        });

        web.setDownloadListener(new DownloadListener() {
            @Override
            public void onDownloadStart(String url, String agent, String disposition, String type, long length) {
                if (!Address.same(base, url)) return;
                downloadUrl = url;
                Intent save = new Intent(Intent.ACTION_CREATE_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE)
                        .setType(type == null || type.isEmpty() ? "application/octet-stream" : type)
                        .putExtra(Intent.EXTRA_TITLE, URLUtil.guessFileName(url, disposition, type));
                try {
                    startActivityForResult(save, SAVE);
                } catch (ActivityNotFoundException e) {
                    Toast.makeText(MainActivity.this, R.string.not_saved, Toast.LENGTH_LONG).show();
                }
            }
        });
    }

    @SuppressWarnings("deprecation")
    private void bars(boolean visible) {
        if (visible) getWindow().clearFlags(WindowManager.LayoutParams.FLAG_FULLSCREEN);
        else getWindow().addFlags(WindowManager.LayoutParams.FLAG_FULLSCREEN);
        getWindow().getDecorView().setSystemUiVisibility(visible ? lightBars()
                : View.SYSTEM_UI_FLAG_HIDE_NAVIGATION | View.SYSTEM_UI_FLAG_FULLSCREEN | View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY);
    }

    @SuppressWarnings("deprecation")
    private int lightBars() {
        boolean night = (getResources().getConfiguration().uiMode & Configuration.UI_MODE_NIGHT_MASK) == Configuration.UI_MODE_NIGHT_YES;
        return night ? 0 : View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR | View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR;
    }

    /** The first visit in the home network: the owner compares the key with the one the gateway shows on the computer. */
    private void askToTrust(final String seen) {
        if (asking || isFinishing()) return;
        asking = true;
        showError(R.string.not_trusted);
        new AlertDialog.Builder(this)
                .setTitle(R.string.trust_title)
                .setMessage(getString(R.string.trust_text, seen))
                .setPositiveButton(R.string.trust_yes, new DialogInterface.OnClickListener() {
                    @Override
                    public void onClick(DialogInterface d, int which) {
                        prefs.edit().putString("pin", seen).apply();
                        web.clearSslPreferences();
                        open();
                    }
                })
                .setNegativeButton(R.string.cancel, null)
                .setOnDismissListener(new DialogInterface.OnDismissListener() {
                    @Override
                    public void onDismiss(DialogInterface d) {
                        asking = false;
                    }
                })
                .show();
    }

    @Override
    protected void onActivityResult(int request, int result, Intent data) {
        if (request != SAVE || result != RESULT_OK || data == null || downloadUrl == null) return;
        final Uri to = data.getData();
        final String from = downloadUrl, cookie = CookieManager.getInstance().getCookie(from), pin = prefs.getString("pin", null);
        new Thread() {
            @Override
            public void run() {
                final int said = save(from, cookie, pin, to) ? R.string.saved : R.string.not_saved;
                runOnUiThread(new Runnable() {
                    @Override
                    public void run() {
                        Toast.makeText(MainActivity.this, said, Toast.LENGTH_LONG).show();
                    }
                });
            }
        }.start();
    }

    private boolean save(String from, String cookie, String pin, Uri to) {
        try {
            HttpURLConnection c = (HttpURLConnection) new URL(from).openConnection();
            Pin.apply(c, pin);
            c.setInstanceFollowRedirects(false);        // the session cookie goes to the gateway only
            c.setConnectTimeout(15000);
            c.setReadTimeout(60000);
            if (cookie != null) c.setRequestProperty("Cookie", cookie);
            if (c.getResponseCode() != 200) return false;
            try (InputStream in = c.getInputStream(); OutputStream out = getContentResolver().openOutputStream(to)) {
                byte[] buf = new byte[16384];
                for (int n; (n = in.read(buf)) > 0; ) out.write(buf, 0, n);
            }
            return true;
        } catch (Exception e) {
            return false;
        }
    }

    @Override
    @SuppressWarnings("deprecation")
    public void onBackPressed() {
        if (fullDone != null) {
            web.evaluateJavascript("document.exitFullscreen()", null);
        } else if (setup.getVisibility() == View.VISIBLE && prefs.contains("url")) {
            open();
        } else if (web.getVisibility() == View.VISIBLE && web.canGoBack()) {
            web.goBack();
        } else {
            super.onBackPressed();
        }
    }

    @Override
    protected void onResume() {
        super.onResume();
        web.onResume();
        // the network may be back since the app was last looked at
        if (failed && !asking && error.getVisibility() == View.VISIBLE) open();
    }

    @Override
    protected void onPause() {
        web.onPause();          // nothing is asked from the gateway while nobody looks
        CookieManager.getInstance().flush();
        super.onPause();
    }

    @Override
    protected void onSaveInstanceState(Bundle out) {
        super.onSaveInstanceState(out);
        web.saveState(out);
    }
}
