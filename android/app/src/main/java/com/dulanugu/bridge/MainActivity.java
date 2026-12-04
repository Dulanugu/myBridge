package com.dulanugu.bridge;

import android.annotation.SuppressLint;
import android.app.Activity;
import android.os.Bundle;
import android.view.KeyEvent;
import android.webkit.CookieManager;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;

/**
 * The whole app: one Activity showing one WebView pointed at the club's site.
 *
 * Everything that matters -- the table, the auction, the SSE connection that redraws
 * them -- stays on the server. This shell exists to give the site an icon, a window
 * without browser chrome, and (via res/xml/network_security_config.xml) a reason to
 * trust the club's self-signed certificate.
 */
public class MainActivity extends Activity {

    private WebView web;

    @SuppressLint("SetJavaScriptEnabled")
    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        web = new WebView(this);

        WebSettings settings = web.getSettings();
        // The site is one big JavaScript app as far as this shell is concerned.
        settings.setJavaScriptEnabled(true);
        // Session state and UI preferences live in web storage.
        settings.setDomStorageEnabled(true);
        settings.setUseWideViewPort(true);
        settings.setLoadWithOverviewMode(true);

        CookieManager cookies = CookieManager.getInstance();
        cookies.setAcceptCookie(true);
        cookies.setAcceptThirdPartyCookies(web, true);

        // Keep navigation inside the app instead of handing links to a browser.
        web.setWebViewClient(new WebViewClient());

        setContentView(web);

        if (savedInstanceState == null) {
            web.loadUrl(getString(R.string.start_url));
        } else {
            web.restoreState(savedInstanceState);
        }
    }

    @Override
    protected void onSaveInstanceState(Bundle outState) {
        super.onSaveInstanceState(outState);
        // Without this every rotation reloads the table from scratch.
        web.saveState(outState);
    }

    @Override
    public boolean onKeyDown(int keyCode, KeyEvent event) {
        // Back goes through the site's own history first, and only exits at the start.
        if (keyCode == KeyEvent.KEYCODE_BACK && web.canGoBack()) {
            web.goBack();
            return true;
        }
        return super.onKeyDown(keyCode, event);
    }

    @Override
    protected void onDestroy() {
        web.destroy();
        super.onDestroy();
    }
}