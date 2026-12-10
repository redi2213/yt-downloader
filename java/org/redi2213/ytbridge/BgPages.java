package org.redi2213.ytbridge;

import android.app.Activity;
import android.view.View;
import android.view.ViewGroup;
import android.webkit.CookieManager;
import android.webkit.JavascriptInterface;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.FrameLayout;
import org.json.JSONObject;
import org.json.JSONTokener;
import java.io.ByteArrayInputStream;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;

/**
 * Hidden pages: several WebViews that load pages at the same time (the dlpsgame "Refresh all links" reads six
 * middle pages at once). They are NOT browser tabs: the user's tabs are never touched. They share the cookies of
 * the browser profile that is active (so a Cloudflare check passed in the visible browser counts here too).
 * Python (core/android_bg.py + core/bg_fetch.py) calls the static methods and polls info()/html().
 */
public class BgPages {
    private static final int MAX_HTML = 400000;
    private static final String HTML_JS = "'<!-- '+location.href+' -->\\n'+document.documentElement.outerHTML";
    private static final Map<String, Page> PAGES = new ConcurrentHashMap<String, Page>();

    private static class Page {
        WebView view;
        volatile String url = "";
        volatile String title = "";
        volatile boolean finished = false;
        volatile String html = null;
        volatile long started = System.currentTimeMillis();
    }

    public static boolean ready() { return true; }

    public static void open(final Activity act, final String id, final String url) {
        if (act == null) return;
        act.runOnUiThread(new Runnable() {
            public void run() {
                close0(id);
                try {
                    final Page p = new Page();
                    p.url = url;
                    WebView v = new WebView(act);
                    p.view = v;
                    BrowserHelper.bgProfile(v);
                    WebSettings s = v.getSettings();
                    s.setJavaScriptEnabled(true);
                    s.setDomStorageEnabled(true);
                    s.setMixedContentMode(WebSettings.MIXED_CONTENT_COMPATIBILITY_MODE);
                    s.setSupportMultipleWindows(false);
                    s.setJavaScriptCanOpenWindowsAutomatically(false);
                    String ua = BrowserHelper.bgUa();
                    if (ua == null || ua.length() == 0) ua = s.getUserAgentString().replace("; wv", "");
                    s.setUserAgentString(ua);
                    CookieManager.getInstance().setAcceptCookie(true);
                    v.setWebViewClient(new WebViewClient() {
                        public void onPageStarted(WebView w, String u, android.graphics.Bitmap f) { p.finished = false; p.url = u; }
                        public void onPageFinished(WebView w, String u) {
                            p.finished = true;
                            p.url = u;
                            String t = w.getTitle();
                            if (t != null) p.title = t;
                        }
                        public WebResourceResponse shouldInterceptRequest(WebView w, WebResourceRequest r) {
                            try {
                                if (!r.isForMainFrame() && r.getUrl() != null && BrowserHelper.bgIsAd(r.getUrl().getHost()))
                                    return new WebResourceResponse("text/plain", "utf-8", new ByteArrayInputStream(new byte[0]));
                            } catch (Throwable t) { }
                            return null;
                        }
                    });
                    v.setWebChromeClient(new WebChromeClient() {
                        public void onReceivedTitle(WebView w, String t) { if (t != null) p.title = t; }
                        public boolean onCreateWindow(WebView w, boolean d, boolean g, android.os.Message m) { return false; }
                    });
                    // normal page width, but transparent and pushed off the screen: never seen, never in the way
                    ViewGroup root = (ViewGroup) act.findViewById(android.R.id.content);
                    int w = Math.max(360, root.getWidth());
                    int h = Math.max(640, root.getHeight());
                    FrameLayout.LayoutParams lp = new FrameLayout.LayoutParams(w, h);
                    v.setAlpha(0.01f);
                    v.setTranslationX(-3.0f * w);
                    v.setClickable(false);
                    v.setFocusable(false);
                    root.addView(v, 0, lp);
                    PAGES.put(id, p);
                    v.loadUrl(url);
                } catch (Throwable t) {
                    PAGES.remove(id);
                }
            }
        });
    }

    /** {"title","url","finished","age"} of a page, "" when the id is unknown. */
    public static String info(String id) {
        Page p = PAGES.get(id);
        if (p == null) return "";
        try {
            JSONObject o = new JSONObject();
            o.put("title", p.title);
            o.put("url", p.url);
            o.put("finished", p.finished);
            o.put("age", (System.currentTimeMillis() - p.started) / 1000.0);
            return o.toString();
        } catch (Exception e) { return ""; }
    }

    /** Starts reading the page's HTML; html(id) returns it when ready ("" when it can not be read). */
    public static void read(final String id) {
        final Page p = PAGES.get(id);
        if (p == null || p.view == null) return;
        p.html = null;
        final WebView v = p.view;
        v.post(new Runnable() {
            public void run() {
                try {
                    v.evaluateJavascript("(function(){try{return " + HTML_JS + "}catch(e){return ''}})()",
                        new ValueCallback<String>() {
                            public void onReceiveValue(String value) {
                                String out = "";
                                try {
                                    Object o = new JSONTokener(value).nextValue();
                                    out = (o == null || o == JSONObject.NULL) ? "" : String.valueOf(o);
                                } catch (Exception e) { out = ""; }
                                if (out.length() > MAX_HTML) out = out.substring(0, MAX_HTML);
                                p.html = out;
                            }
                        });
                } catch (Throwable t) { p.html = ""; }
            }
        });
    }

    /** null = still reading (or read() was not called). */
    public static String html(String id) {
        Page p = PAGES.get(id);
        return p == null ? "" : p.html;
    }

    public static void load(final String id, final String url) {
        final Page p = PAGES.get(id);
        if (p == null || p.view == null) return;
        p.view.post(new Runnable() { public void run() { p.finished = false; p.view.loadUrl(url); } });
    }

    public static void close(final String id) {
        final Page p = PAGES.get(id);
        if (p == null || p.view == null) { PAGES.remove(id); return; }
        p.view.post(new Runnable() { public void run() { close0(id); } });
    }

    public static void closeAll() {
        for (final String id : PAGES.keySet()) close(id);
    }

    private static void close0(String id) {
        Page p = PAGES.remove(id);
        if (p == null || p.view == null) return;
        try {
            p.view.stopLoading();
            ViewGroup par = (ViewGroup) p.view.getParent();
            if (par != null) par.removeView(p.view);
            p.view.destroy();
        } catch (Throwable t) { }
    }
}
