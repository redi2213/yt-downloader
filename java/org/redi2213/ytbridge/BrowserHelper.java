package org.redi2213.ytbridge;

import android.app.Activity;
import android.graphics.Bitmap;
import android.graphics.Color;
import android.graphics.drawable.GradientDrawable;
import android.net.Uri;
import android.os.Message;
import android.util.Base64;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.webkit.CookieManager;
import android.webkit.WebChromeClient;
import android.webkit.DownloadListener;
import android.webkit.JavascriptInterface;
import android.webkit.ValueCallback;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebStorage;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.FrameLayout;

import android.app.AlertDialog;
import android.content.DialogInterface;
import android.content.pm.PackageManager;
import android.webkit.GeolocationPermissions;
import android.webkit.PermissionRequest;
import androidx.webkit.Profile;
import androidx.webkit.ProfileStore;
import androidx.webkit.WebViewCompat;
import androidx.webkit.WebViewFeature;

import org.json.JSONArray;
import org.json.JSONObject;
import org.json.JSONTokener;

import java.io.ByteArrayInputStream;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Date;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.regex.Pattern;

/**
 * The in-app browser's native half. pyjnius cannot subclass WebViewClient, so this class owns the
 * WebView, the round badge (top right) and the list of media seen by shouldInterceptRequest. Python
 * (core/android_browser.py) only calls the static methods below and polls poll() twice a second.
 * Everything that touches a view runs on the UI thread.
 */
public class BrowserHelper {
    private static Activity activity;
    private static WebView web;
    private static Button badge;
    private static int topPx = 0;
    private static String badgeText = "";
    private static boolean visible = false;

    private static final Object LOCK = new Object();
    private static final List<JSONObject> pending = new ArrayList<JSONObject>();
    private static final Set<String> seen = new HashSet<String>();
    private static volatile String pageUrl = "";
    private static volatile String pageTitle = "";
    private static volatile int epoch = 0;
    private static volatile boolean badgeTapped = false;
    private static volatile boolean canBack = false;
    private static String ua = "";
    private static String baseUa = "";
    private static String desktopUa = "";
    private static volatile boolean desktop = false;
    private static volatile boolean darkOn = false;
    private static volatile boolean noImages = false;
    private static volatile boolean noVideos = false;
    private static volatile boolean adBlock = true;
    private static volatile String lastTapHref = "";
    private static String linkMenu = "";   // a long-pressed link as JSON {url, text} (guarded by LOCK; poll() hands it over)
    private static String newTab = "";   // an address the page wants in a new tab (guarded by LOCK; poll() hands it over)
    private static volatile long lastTapAt = 0;
    private static volatile int findIdx = 0;
    private static volatile int findCount = 0;

    // The extensions to report. Python tells the list (setExtensions: the file types switched on in Browser
    // settings); until then only video and audio, as before.
    private static final String DEFAULT_EXTS = "mp4|m4v|webm|mkv|mov|m3u8|mpd|mp3|m4a|aac|ogg|opus|flac|wav";
    private static volatile String extAlt = DEFAULT_EXTS;
    private static volatile Pattern extPattern = Pattern.compile("(?i)\\.(" + DEFAULT_EXTS + ")(?:$|[?#&;])");

    private static final String SCAN_HEAD =
        "(function(){var o=[];"
      + "function add(u){if(u&&typeof u==='string'&&u.indexOf('blob:')!==0&&u.indexOf('data:')!==0){try{o.push(new URL(u,location.href).href)}catch(e){}}}"
      + "document.querySelectorAll('video,audio,source').forEach(function(e){add(e.currentSrc||e.src)});"
      + "document.querySelectorAll(\"meta[property='og:video'],meta[property='og:video:url'],meta[property='og:video:secure_url'],meta[property='og:audio']\").forEach(function(m){add(m.content)});";
    private static final String SCAN_TAIL =
        "return JSON.stringify(o.filter(function(x,i){return o.indexOf(x)===i}))})()";

    /** The page scan: media elements, plus links (a[href]) to a file of a switched-on type or with a download attribute. */
    private static String scanJs() {
        String alt = extAlt;
        String links = "document.querySelectorAll('a[download]').forEach(function(a){add(a.href)});";
        if (alt != null && alt.length() > 0) {
            links += "var re=new RegExp('\\\\.(" + alt + ")($|[?#&;])','i');"
                   + "document.querySelectorAll('a[href]').forEach(function(a){var h=a.href;if(h&&re.test(h))add(h)});";
        }
        return SCAN_HEAD + links + SCAN_TAIL;
    }

    private static final Runnable SCAN_LATER = new Runnable() {
        public void run() { scan(); }
    };

    private static void ui(Runnable r) {
        if (activity != null) activity.runOnUiThread(r);
    }

    // ---- helpers for BgPages (hidden pages that load several links at once) ----
    static String bgUa() { return ua; }

    /** Puts a hidden page in the browser profile that is active, so it shares its cookies. */
    static void bgProfile(WebView v) {
        if (profileName.length() == 0 || !profileOkFlag) return;
        try { WebViewCompat.setProfile(v, profileName); } catch (Throwable t) { }
    }

    static boolean bgIsAd(String host) {
        try { return adBlock && host != null && isAdHost(host); } catch (Throwable t) { return false; }
    }

    // ---- profiles: one WebView profile (androidx.webkit) per browser profile; each keeps its own cookies, local
    //      storage, cache and permissions. "" = the default profile (the data the browser had before profiles).
    private static String profileName = "";
    private static boolean secureProfile = false;
    private static volatile boolean profileOkFlag = true;
    private static volatile CookieManager curCm = null;
    private static volatile WebStorage curWs = null;

    /** The cookies of the profile shown now (also used by the cookie export). */
    private static CookieManager cm() {
        CookieManager c = curCm;
        return c != null ? c : CookieManager.getInstance();
    }

    private static WebStorage ws() {
        WebStorage w = curWs;
        return w != null ? w : WebStorage.getInstance();
    }

    /** True when this phone's WebView can keep profiles apart. */
    public static boolean profilesSupported() {
        try { return WebViewFeature.isFeatureSupported(WebViewFeature.MULTI_PROFILE); } catch (Throwable t) { return false; }
    }

    /** False when the WebView could not be put in the profile asked for: no page is loaded then. */
    public static boolean profileApplied() { return profileOkFlag; }

    /** Called right after the WebView is made, before anything is loaded. */
    private static void applyProfile() {
        curCm = null;
        curWs = null;
        profileOkFlag = true;
        if (profileName.length() == 0) return;
        try {
            if (!profilesSupported()) throw new IllegalStateException("profiles are not supported");
            ProfileStore.getInstance().getOrCreateProfile(profileName);
            WebViewCompat.setProfile(web, profileName);
            Profile p = WebViewCompat.getProfile(web);
            curCm = p.getCookieManager();
            curWs = p.getWebStorage();
        } catch (Throwable t) {
            profileOkFlag = false;
            curCm = null;
            curWs = null;
            navNote("profile failed: " + t);
        }
    }

    /** Throws the WebView away and makes a new one in another profile (name "" = default). Python loads the tabs again. */
    public static void switchProfile(final String name, final boolean secure) {
        synchronized (LOCK) {
            seen.clear();
            pending.clear();
            pageUrl = "";
            pageTitle = "";
            epoch++;
            netLog.clear();
            linkMenu = "";
            newTab = "";
        }
        ui(new Runnable() {
            public void run() {
                try { cm().flush(); } catch (Throwable t) { }
                endCover();
                if (web != null) {
                    try { web.stopLoading(); } catch (Throwable t) { }
                    ViewGroup p = (ViewGroup) web.getParent();
                    if (p != null) p.removeView(web);
                    try { web.destroy(); } catch (Throwable t) { }
                    web = null;
                }
                if (badge != null) {
                    ViewGroup p2 = (ViewGroup) badge.getParent();
                    if (p2 != null) p2.removeView(badge);
                    badge = null;
                }
                tabStates.clear();
                clearPending = false;
                canBack = false;
                profileName = name == null ? "" : name;
                secureProfile = secure;
                if (activity != null) buildNow(activity);   // at once: the tab that is loaded next finds the new WebView
            }
        });
    }

    /** Empties a profile that is not shown. It is deleted at the next app start (a used profile cannot be deleted now). */
    public static void wipeProfile(final String name) {
        ui(new Runnable() {
            public void run() {
                if (name == null || name.length() == 0 || name.equals(profileName) || !profilesSupported()) return;
                try {
                    Profile p = ProfileStore.getInstance().getOrCreateProfile(name);
                    p.getCookieManager().removeAllCookies(null);
                    p.getCookieManager().flush();
                    p.getWebStorage().deleteAllData();
                } catch (Throwable t) { }
            }
        });
    }

    /** Deletes profiles (names separated by commas). Called before the first WebView of a run, so none is loaded yet. */
    public static void deleteProfiles(final String csv) {
        ui(new Runnable() {
            public void run() {
                if (csv == null || !profilesSupported()) return;
                for (String n : csv.split(",")) {
                    n = n.trim();
                    if (n.length() == 0) continue;
                    try { ProfileStore.getInstance().deleteProfile(n); } catch (Throwable t) { }
                }
            }
        });
    }

    // ---- secure profile: no WebRTC (it can show the real IP), no third-party trackers, permissions ask every time
    private static final String RTC_OFF_JS =
        "(function(){['RTCPeerConnection','webkitRTCPeerConnection','mozRTCPeerConnection','RTCDataChannel'].forEach(function(k){"
      + "try{Object.defineProperty(window,k,{value:undefined,configurable:false,writable:false})}catch(e){try{window[k]=undefined}catch(x){}}})})();";

    private static final String[] TRACKER_HOSTS = {
        "google-analytics.com", "googletagmanager.com", "googletagservices.com", "doubleclick.net", "googlesyndication.com",
        "connect.facebook.net", "facebook.net", "pixel.facebook.com", "analytics.twitter.com", "ads-twitter.com",
        "analytics.tiktok.com", "hotjar.com", "clarity.ms", "mixpanel.com", "segment.io", "segment.com", "amplitude.com",
        "fullstory.com", "mouseflow.com", "crazyegg.com", "scorecardresearch.com", "quantserve.com", "chartbeat.net",
        "bat.bing.com", "mc.yandex.ru", "adnxs.com", "criteo.com", "criteo.net", "taboola.com", "outbrain.com",
        "rubiconproject.com", "pubmatic.com", "openx.net", "amazon-adsystem.com", "appsflyer.com", "adjust.com",
        "snap.licdn.com", "px.ads.linkedin.com", "hs-analytics.net", "optimizely.com"
    };

    private static boolean isTrackerHost(String host) {
        if (host == null) return false;
        host = host.toLowerCase();
        for (String d : TRACKER_HOSTS) {
            if (host.equals(d) || host.endsWith("." + d)) return true;
        }
        return false;
    }

    private static void installSecure(WebView v) {
        try {
            if (WebViewFeature.isFeatureSupported(WebViewFeature.DOCUMENT_START_SCRIPT)) {
                Set<String> rules = new HashSet<String>();
                rules.add("*");
                WebViewCompat.addDocumentStartJavaScript(v, RTC_OFF_JS, rules);
            }
        } catch (Throwable t) { }
    }

    private static void osPermissions(String[] perms) {
        try {
            if (android.os.Build.VERSION.SDK_INT < 23 || activity == null) return;
            List<String> need = new ArrayList<String>();
            for (String p : perms) {
                if (activity.checkSelfPermission(p) != PackageManager.PERMISSION_GRANTED) need.add(p);
            }
            if (!need.isEmpty()) activity.requestPermissions(need.toArray(new String[0]), 7701);
        } catch (Throwable t) { }
    }

    private static void ask(String title, String msg, final String[] osPerms, final Runnable yes, final Runnable no) {
        try {
            AlertDialog.Builder b = new AlertDialog.Builder(activity);
            b.setTitle(title);
            b.setMessage(msg);
            b.setCancelable(false);
            b.setPositiveButton("Allow once", new DialogInterface.OnClickListener() {
                public void onClick(DialogInterface d, int w) { osPermissions(osPerms); yes.run(); }
            });
            b.setNegativeButton("Deny", new DialogInterface.OnClickListener() {
                public void onClick(DialogInterface d, int w) { no.run(); }
            });
            b.show();
        } catch (Throwable t) {
            no.run();
        }
    }

    // ---- file chooser (upload buttons on web pages) ------------------------------------
    private static final int FILE_REQ = 7702;
    private static ValueCallback<Uri[]> fileCb = null;
    private static boolean fileMulti = false;
    private static boolean resultHooked = false;

    /** Hooks the activity's onActivityResult (p4a PythonActivity.registerActivityResultListener) once, by reflection. */
    private static void hookResult() {
        if (resultHooked || activity == null) return;
        try {
            Class<?> li = Class.forName("org.kivy.android.PythonActivity$ActivityResultListener");
            Object proxy = java.lang.reflect.Proxy.newProxyInstance(li.getClassLoader(), new Class<?>[] { li },
                new java.lang.reflect.InvocationHandler() {
                    public Object invoke(Object p, java.lang.reflect.Method m, Object[] a) {
                        String n = m.getName();
                        if ("onActivityResult".equals(n) && a != null && a.length == 3) {
                            onFileResult(((Integer) a[0]).intValue(), ((Integer) a[1]).intValue(), (android.content.Intent) a[2]);
                            return null;
                        }
                        if ("hashCode".equals(n)) return Integer.valueOf(System.identityHashCode(p));
                        if ("equals".equals(n)) return Boolean.valueOf(a != null && a.length == 1 && p == a[0]);
                        if ("toString".equals(n)) return "BrowserHelper.FileResultListener";
                        return null;
                    }
                });
            activity.getClass().getMethod("registerActivityResultListener", li).invoke(activity, proxy);
            resultHooked = true;
        } catch (Throwable t) { resultHooked = false; }
    }

    private static void onFileResult(int req, int res, android.content.Intent data) {
        if (req != FILE_REQ) return;
        ValueCallback<Uri[]> cb = fileCb;
        fileCb = null;
        if (cb == null) return;
        Uri[] out = null;
        try {
            if (res == Activity.RESULT_OK && data != null) {
                // Gallery apps often return the picked image only in ClipData (getData() is null),
                // which FileChooserParams.parseResult ignores; read both.
                java.util.ArrayList<Uri> list = new java.util.ArrayList<Uri>();
                Uri d = data.getData();
                if (d != null) list.add(d);
                android.content.ClipData cd = data.getClipData();
                if (cd != null) {
                    for (int i = 0; i < cd.getItemCount(); i++) {
                        Uri u = cd.getItemAt(i).getUri();
                        if (u != null && !list.contains(u)) list.add(u);
                    }
                }
                if (list.isEmpty()) out = WebChromeClient.FileChooserParams.parseResult(res, data);
                else if (fileMulti) out = list.toArray(new Uri[0]);
                else out = new Uri[] { list.get(0) };
            }
        } catch (Throwable t) { out = null; }
        cb.onReceiveValue(out);
    }

    /** The page's <input type=file> / upload button: opens the system file or photo picker. */
    private static boolean startFileChooser(ValueCallback<Uri[]> cb, WebChromeClient.FileChooserParams p) {
        if (activity == null) { cb.onReceiveValue(null); return true; }
        hookResult();
        if (!resultHooked) { cb.onReceiveValue(null); return true; }
        if (fileCb != null) { try { fileCb.onReceiveValue(null); } catch (Throwable t) { } }
        fileCb = cb;
        fileMulti = p != null && p.getMode() == WebChromeClient.FileChooserParams.MODE_OPEN_MULTIPLE;
        try {
            activity.startActivityForResult(p.createIntent(), FILE_REQ);
        } catch (Throwable t) {
            fileCb = null;
            cb.onReceiveValue(null);
        }
        return true;
    }

    // ---- view set-up ----------------------------------------------------------------
    public static void create(final Activity act, final int top) {
        createWithProfile(act, top, profileName, secureProfile);
    }

    /** Makes the WebView in a profile ("" = the default one); `secure` switches the secure-profile protections on. */
    public static void createWithProfile(final Activity act, final int top, final String profile, final boolean secure) {
        activity = act;
        topPx = top;
        if (web == null) {
            profileName = profile == null ? "" : profile;
            secureProfile = secure;
        }
        ui(new Runnable() { public void run() { buildNow(act); } });
    }

    private static void buildNow(final Activity act) {
                if (web != null) return;
                web = new WebView(act);
                applyProfile();
                WebSettings s = web.getSettings();
                s.setJavaScriptEnabled(true);
                s.setDomStorageEnabled(true);
                s.setMixedContentMode(WebSettings.MIXED_CONTENT_COMPATIBILITY_MODE);
                s.setBuiltInZoomControls(true);
                s.setDisplayZoomControls(false);
                s.setUseWideViewPort(true);
                s.setLoadWithOverviewMode(true);
                // a "wv" WebView user agent is refused by some sites (Google, YouTube)
                ua = s.getUserAgentString().replace("; wv", "");
                s.setUserAgentString(ua);
                baseUa = ua;
                desktopUa = makeDesktopUa(ua);
                CookieManager cm = cm();
                cm.setAcceptCookie(true);
                cm.setAcceptThirdPartyCookies(web, !secureProfile);
                web.setWebViewClient(new Client());
                web.setWebChromeClient(new PopupGuard());
                s.setSupportMultipleWindows(adBlock);
                web.addJavascriptInterface(new NetBridge(), "YtbNet");
                web.addJavascriptInterface(new TapBridge(), "YtbTap");
                if (secureProfile) installSecure(web);
                // a long press on a link: the app opens its link menu (open in a background tab, copy, share ...).
                // requestFocusNodeHref gives the address and the text of the link under the finger.
                web.setOnLongClickListener(new View.OnLongClickListener() {
                    public boolean onLongClick(View v) {
                        WebView.HitTestResult hit = web.getHitTestResult();
                        int type = hit == null ? 0 : hit.getType();
                        if (type != WebView.HitTestResult.SRC_ANCHOR_TYPE
                                && type != WebView.HitTestResult.SRC_IMAGE_ANCHOR_TYPE) return false;
                        final String extra = hit.getExtra() == null ? "" : hit.getExtra();
                        android.os.Handler h = new android.os.Handler(android.os.Looper.getMainLooper()) {
                            @Override
                            public void handleMessage(Message m) {
                                String url = m.getData().getString("url");
                                String text = m.getData().getString("title");
                                if (url == null || url.length() == 0) url = extra;
                                if (url.length() == 0) return;
                                try {
                                    JSONObject o = new JSONObject();
                                    o.put("url", url);
                                    o.put("text", text == null ? "" : text);
                                    synchronized (LOCK) { linkMenu = o.toString(); }
                                } catch (Exception e) { }
                            }
                        };
                        web.requestFocusNodeHref(h.obtainMessage());
                        return true;
                    }
                });
                web.setFindListener(new WebView.FindListener() {
                    public void onFindResultReceived(int active, int total, boolean done) {
                        findCount = total;
                        findIdx = total > 0 ? active + 1 : 0;
                    }
                });
                // a download the page starts (a clicked link, an attachment) is reported to the list with the
                // server's headers (type, name, size)
                web.setDownloadListener(new DownloadListener() {
                    public void onDownloadStart(String url, String userAgent, String contentDisposition,
                                                String mimetype, long contentLength) {
                        recordDownload(url, contentDisposition, mimetype, contentLength);
                    }
                });
                web.setVisibility(View.GONE);
                FrameLayout.LayoutParams lp = new FrameLayout.LayoutParams(
                    ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT);
                lp.topMargin = topPx;
                act.addContentView(web, lp);

                float d = act.getResources().getDisplayMetrics().density;
                badge = new Button(act);
                badge.setAllCaps(false);
                badge.setTextColor(Color.WHITE);
                badge.setTextSize(15);
                badge.setPadding(0, 0, 0, 0);
                GradientDrawable g = new GradientDrawable();
                g.setShape(GradientDrawable.OVAL);
                g.setColor(Color.parseColor("#E53935"));
                badge.setBackground(g);
                badge.setVisibility(View.GONE);
                badge.setOnClickListener(new View.OnClickListener() {
                    public void onClick(View v) { badgeTapped = true; }
                });
                int size = (int) (52 * d);
                FrameLayout.LayoutParams bl = new FrameLayout.LayoutParams(size, size);
                bl.gravity = Gravity.TOP | Gravity.END;
                bl.topMargin = topPx + (int) (12 * d);
                bl.rightMargin = (int) (12 * d);
                act.addContentView(badge, bl);
    }

    public static void setTop(final int top) {
        topPx = top;
        ui(new Runnable() {
            public void run() {
                if (web != null && web.getLayoutParams() instanceof FrameLayout.LayoutParams) {
                    FrameLayout.LayoutParams lp = (FrameLayout.LayoutParams) web.getLayoutParams();
                    lp.topMargin = topPx;
                    web.setLayoutParams(lp);
                }
                if (badge != null && badge.getLayoutParams() instanceof FrameLayout.LayoutParams) {
                    float d = activity.getResources().getDisplayMetrics().density;
                    FrameLayout.LayoutParams bl = (FrameLayout.LayoutParams) badge.getLayoutParams();
                    bl.topMargin = topPx + (int) (12 * d);
                    badge.setLayoutParams(bl);
                }
            }
        });
    }

    private static void applyBadge() {
        if (badge == null) return;
        badge.setText(badgeText);
        badge.setVisibility(visible && badgeText.length() > 0 ? View.VISIBLE : View.GONE);
    }

    public static void setVisible(final boolean v) {
        ui(new Runnable() {
            public void run() {
                visible = v;
                if (web != null) web.setVisibility(v ? View.VISIBLE : View.GONE);
                if (cover != null) cover.setVisibility(v && coverOn ? View.VISIBLE : View.GONE);
                applyBadge();
            }
        });
    }

    public static void setBadge(final String text) {
        ui(new Runnable() {
            public void run() {
                badgeText = text == null ? "" : text;
                applyBadge();
            }
        });
    }

    // ---- navigation -----------------------------------------------------------------
    public static void load(final String url) {
        ui(new Runnable() { public void run() { if (web != null && profileOkFlag) web.loadUrl(url); } });
    }

    public static void goBack() {
        ui(new Runnable() { public void run() { if (web != null && web.canGoBack()) web.goBack(); } });
    }

    public static void goForward() {
        ui(new Runnable() { public void run() { if (web != null && web.canGoForward()) web.goForward(); } });
    }

    public static void reload() {
        ui(new Runnable() { public void run() { if (web != null) web.reload(); } });
    }

    public static boolean canBack() { return canBack; }

    /** The list's Refresh: forget what was seen and load the page again, so every file is reported once more. */
    public static void rescan() {
        synchronized (LOCK) {
            seen.clear();
            pending.clear();
        }
        ui(new Runnable() { public void run() { if (web != null) web.reload(); } });
    }

    // ---- what was found -------------------------------------------------------------
    private static void newPage(String url) {
        synchronized (LOCK) {
            if (url == null || url.equals(pageUrl)) return;
            pageUrl = url;
            pageTitle = "";
            epoch++;
            netLog.clear();
            seen.clear();
            pending.clear();
        }
    }

    private static void record(String u, String src) {
        add(u, src, null, null, -1, false);
    }

    private static void recordDownload(String u, String disp, String mime, long len) {
        add(u, "download", mime, disp, len, true);
    }

    /** Remembers one link for poll(). A download event (force) is reported even when the link was seen before:
     *  it carries the server's headers, and the list moves the file to the top. */
    private static void add(String u, String src, String mime, String disp, long len, boolean force) {
        if (u == null || !(u.startsWith("http://") || u.startsWith("https://"))) return;
        Uri p = Uri.parse(u);
        String key = (p.getHost() == null ? "" : p.getHost()) + (p.getPath() == null ? "" : p.getPath());
        synchronized (LOCK) {
            if (!seen.add(key) && !force) return;
            try {
                JSONObject o = new JSONObject();
                o.put("url", u);
                o.put("src", src);
                o.put("referer", pageUrl);
                o.put("ua", ua);
                String c = cm().getCookie(u);
                o.put("cookie", c == null ? "" : c);
                o.put("mime", mime == null ? "" : mime);
                o.put("disp", disp == null ? "" : disp);
                o.put("len", len);
                pending.add(o);
            } catch (Exception e) { }
        }
    }

    /** The file types to report, as extensions without dots ("zip,pdf,mp4"): see core/browser_media.Rules.csv(). */
    public static void setExtensions(String csv) {
        StringBuilder alt = new StringBuilder();
        if (csv != null) {
            for (String s : csv.split(",")) {
                s = s.trim().toLowerCase();
                if (s.startsWith(".")) s = s.substring(1);
                if (s.matches("[a-z0-9]{1,8}")) {
                    if (alt.length() > 0) alt.append('|');
                    alt.append(s);
                }
            }
        }
        extAlt = alt.toString();
        extPattern = alt.length() == 0 ? null : Pattern.compile("(?i)\\.(" + alt + ")(?:$|[?#&;])");
    }

    static void scan() {
        final WebView w = web;
        if (w == null) return;
        w.evaluateJavascript(scanJs(), new ValueCallback<String>() {
            public void onReceiveValue(String value) {
                try {
                    if (value == null || value.equals("null")) return;
                    Object v = new JSONTokener(value).nextValue();
                    if (!(v instanceof String)) return;
                    JSONArray arr = new JSONArray((String) v);
                    for (int i = 0; i < arr.length(); i++) record(arr.getString(i), "page");
                } catch (Exception e) { }
            }
        });
    }

    /** JSON: {epoch, page, title, tapped, can_back, items:[{url, src, referer, ua, cookie, mime, disp, len}]} - new items only. */
    public static String poll() {
        JSONObject out = new JSONObject();
        synchronized (LOCK) {
            JSONArray arr = new JSONArray();
            for (JSONObject o : pending) arr.put(o);
            pending.clear();
            try {
                out.put("epoch", epoch);
                out.put("page", pageUrl);
                out.put("title", pageTitle);
                out.put("tapped", badgeTapped);
                out.put("can_back", canBack);
                out.put("new_tab", newTab);
                out.put("link_menu", linkMenu);
                out.put("find_idx", findIdx);
                out.put("find_n", findCount);
                out.put("items", arr);
            } catch (Exception e) { }
            badgeTapped = false;
            newTab = "";
            linkMenu = "";
        }
        return out.toString();
    }

    // ---- save the page as PDF / HTML / screenshot (Browser menu > Save page as...) -------------------------
    // The file is written into the app's cache (pages/); the Python side moves it to Download/Yt-bridge/Pages.
    private static volatile String exportOut = null;     // JSON {ok, path|error} when finished, null while running
    private static final String HTML_EXPORT_JS =
        "(function(){try{var d=document.documentElement.cloneNode(true);var h=d.querySelector('head');"
        + "if(h&&!d.querySelector('base')){var b=document.createElement('base');b.href=location.href;"
        + "h.insertBefore(b,h.firstChild);}return '<!DOCTYPE html>\\n'+d.outerHTML;}catch(e){return '';}})()";

    private static void exportDone(boolean ok, String info) {
        try {
            JSONObject o = new JSONObject();
            o.put("ok", ok);
            o.put(ok ? "path" : "error", info);
            exportOut = o.toString();
        } catch (Exception e) {
            exportOut = "{\"ok\":false,\"error\":\"failed\"}";
        }
    }

    public static String exportResult() { return exportOut; }

    /** A small JPEG of the page on screen, for the app-tab cards. Runs on the UI thread in the order it was asked, so a
     *  hide() right after it still finds the page drawn. Does nothing when the view is not shown (never a blank picture). */
    public static void thumbShot(final String path, final int maxW) {
        ui(new Runnable() {
            public void run() {
                try {
                    if (web == null || !web.isShown()) return;
                    int w = web.getWidth(), h = web.getHeight();
                    if (w <= 0 || h <= 0) return;
                    float s = Math.min(1f, (float) Math.max(80, maxW) / w);
                    int tw = Math.max(1, (int) (w * s)), th = Math.max(1, (int) (h * s));
                    Bitmap bm = Bitmap.createBitmap(tw, th, Bitmap.Config.ARGB_8888);
                    android.graphics.Canvas c = new android.graphics.Canvas(bm);
                    c.scale(s, s);
                    web.draw(c);
                    java.io.File out = new java.io.File(path);
                    java.io.File dir = out.getParentFile();
                    if (dir != null) dir.mkdirs();
                    java.io.File tmp = new java.io.File(path + ".tmp");
                    java.io.FileOutputStream fo = new java.io.FileOutputStream(tmp);
                    bm.compress(Bitmap.CompressFormat.JPEG, 70, fo);
                    fo.close();
                    bm.recycle();
                    if (!tmp.renameTo(out)) tmp.delete();
                } catch (Throwable t) {
                    // a missing picture is only a blank card
                }
            }
        });
    }

    /** kind: "pdf" (the whole page, paged), "html" (the page as it is now, with a base address) or "shot" (what is on
     *  screen). The page may be hidden (a menu is shown): a screenshot shows the view for a moment. */
    public static void exportPage(final String kind, final String fileName) {
        exportOut = null;
        ui(new Runnable() {
            public void run() {
                if (web == null || activity == null) { exportDone(false, "The browser is not open"); return; }
                try {
                    java.io.File dir = new java.io.File(activity.getCacheDir(), "pages");
                    dir.mkdirs();
                    final java.io.File out = new java.io.File(dir, fileName);
                    if ("shot".equals(kind)) {
                        final int old = web.getVisibility();
                        web.setVisibility(View.VISIBLE);
                        web.postDelayed(new Runnable() {
                            public void run() {
                                try {
                                    int w = web.getWidth(), h = web.getHeight();
                                    if (w <= 0 || h <= 0) { exportDone(false, "The page is not shown"); return; }
                                    Bitmap bm = Bitmap.createBitmap(w, h, Bitmap.Config.ARGB_8888);
                                    web.draw(new android.graphics.Canvas(bm));
                                    java.io.FileOutputStream fo = new java.io.FileOutputStream(out);
                                    bm.compress(Bitmap.CompressFormat.PNG, 100, fo);
                                    fo.close();
                                    bm.recycle();
                                    exportDone(true, out.getAbsolutePath());
                                } catch (Throwable t) {
                                    exportDone(false, String.valueOf(t));
                                } finally {
                                    web.setVisibility(old);
                                }
                            }
                        }, 400);
                    } else if ("pdf".equals(kind)) {
                        android.print.PrintDocumentAdapter ad = web.createPrintDocumentAdapter(fileName);
                        android.print.PdfPrint.save(ad, out, new android.print.PdfPrint.Done() {
                            public void finished(boolean ok, String error) {
                                exportDone(ok, ok ? out.getAbsolutePath() : error);
                            }
                        });
                    } else {
                        web.evaluateJavascript(HTML_EXPORT_JS, new ValueCallback<String>() {
                            public void onReceiveValue(final String v) {
                                new Thread(new Runnable() {
                                    public void run() {
                                        try {
                                            Object o = new JSONTokener(v == null ? "\"\"" : v).nextValue();
                                            String html = o instanceof String ? (String) o : "";
                                            if (html.length() == 0) { exportDone(false, "Nothing to save: open a page first"); return; }
                                            java.io.FileOutputStream fo = new java.io.FileOutputStream(out);
                                            fo.write(html.getBytes("UTF-8"));
                                            fo.close();
                                            exportDone(true, out.getAbsolutePath());
                                        } catch (Throwable t) {
                                            exportDone(false, String.valueOf(t));
                                        }
                                    }
                                }).start();
                            }
                        });
                    }
                } catch (Throwable t) {
                    exportDone(false, String.valueOf(t));
                }
            }
        });
    }

    // ---- network log: Fetch / XHR requests of the page (headers and body) for "Copy as cURL" -----------------
    // A small script (NET_JS) wraps fetch and XMLHttpRequest in the page and reports every request to NetBridge.
    // Requests made before the script runs (very early in a page load) are not seen. Python reads netLog().
    private static final List<String> netLog = new ArrayList<String>();
    private static final int NET_MAX = 150;
    private static final int NET_IN_MAX = 600000;
    private static final String NET_JS =
        "(function(){try{if(window.__ytbNetHook)return;var P=window.YtbNet;if(!P)return;window.__ytbNetHook=1;var CAP=100000;"
      + "function send(o){try{P.push(JSON.stringify(o))}catch(e){}}"
      + "function nid(){window.__ytbN=(window.__ytbN||0)+1;return Date.now().toString(36)+window.__ytbN}"
      + "function hd(h,r){try{if(!h)return;if(typeof Headers!=='undefined'&&h instanceof Headers){h.forEach(function(v,k){r[k]=v})}else if(Array.isArray(h)){h.forEach(function(p){r[p[0]]=p[1]})}else{for(var k in h)r[k]=String(h[k])}}catch(e){}}"
      + "function bd(b,o){try{if(b==null)return;if(typeof b==='string'){o.body=b;return}"
      + "if(typeof URLSearchParams!=='undefined'&&b instanceof URLSearchParams){o.body=b.toString();o.ctype='application/x-www-form-urlencoded;charset=UTF-8';return}"
      + "if(typeof FormData!=='undefined'&&b instanceof FormData){o.form=[];b.forEach(function(v,k){o.form.push([k,typeof v==='string'?v:'[file]'])});return}"
      + "o.bin=1}catch(e){o.bin=1}}"
      + "var of=window.fetch;if(of){window.fetch=function(i,init){var o=null;try{var rq=(typeof Request!=='undefined'&&i instanceof Request);o={id:nid(),k:'fetch',url:new URL(rq?i.url:String(i),location.href).href,method:String((init&&init.method)||(rq&&i.method)||'GET').toUpperCase(),headers:{},page:location.href,ts:Date.now()};if(rq)hd(i.headers,o.headers);if(init)hd(init.headers,o.headers);if(init&&init.body!=null)bd(init.body,o);else if(rq&&o.method!=='GET'&&o.method!=='HEAD')o.bin=1;send(o)}catch(e){o=null}var p=of.apply(this,arguments);try{if(o&&p&&p.then)p.then(function(r){try{var ct=r.headers.get('content-type')||'';if(ct===''||/text|json|xml|javascript|html|urlencoded/i.test(ct)){r.clone().text().then(function(t){send({id:o.id,status:r.status,resp:String(t).slice(0,CAP)})},function(){send({id:o.id,status:r.status})})}else{send({id:o.id,status:r.status,rbin:ct})}}catch(e){}},function(){})}catch(e){}return p}}"
      + "var X=XMLHttpRequest.prototype,oo=X.open,os=X.send,oh=X.setRequestHeader;"
      + "X.open=function(m,u){try{this.__y={method:String(m).toUpperCase(),url:String(u),headers:{}}}catch(e){}return oo.apply(this,arguments)};"
      + "X.setRequestHeader=function(k,v){try{if(this.__y)this.__y.headers[k]=v}catch(e){}return oh.apply(this,arguments)};"
      + "X.send=function(b){try{var y=this.__y;if(y){var o={id:nid(),k:'xhr',url:new URL(y.url,location.href).href,method:y.method,headers:y.headers,page:location.href,ts:Date.now()};if(b!=null)bd(b,o);send(o);this.addEventListener('loadend',function(){try{var t=this.responseType,r={id:o.id,status:this.status};if(t===''||t==='text'){r.resp=String(this.responseText||'').slice(0,CAP)}else if(t==='json'){r.resp=JSON.stringify(this.response).slice(0,CAP)}else{r.rbin=t}send(r)}catch(e){}})}}catch(e){}return os.apply(this,arguments)};"
      + "}catch(e){}})()";

    public static class NetBridge {
        @JavascriptInterface
        public void push(String s) {
            try {
                if (s == null || s.length() > NET_IN_MAX) return;
                JSONObject o = new JSONObject(s);
                if (!o.has("url") && o.has("id")) {         // the answer to a request logged before: status, body
                    String id = o.optString("id");
                    synchronized (LOCK) {
                        for (int i = netLog.size() - 1; i >= 0; i--) {
                            String cur = netLog.get(i);
                            if (cur.indexOf("\"id\":\"" + id + "\"") < 0) continue;
                            JSONObject e = new JSONObject(cur);
                            if (!id.equals(e.optString("id"))) continue;
                            if (o.has("status")) e.put("status", o.optInt("status"));
                            if (o.has("resp")) e.put("resp", o.optString("resp"));
                            if (o.has("rbin")) e.put("rbin", o.optString("rbin"));
                            netLog.set(i, e.toString());
                            break;
                        }
                    }
                    return;
                }
                String u = o.optString("url");
                if (!(u.startsWith("http://") || u.startsWith("https://"))) return;
                String c = cm().getCookie(u);
                o.put("cookie", c == null ? "" : c);
                o.put("ua", ua);
                synchronized (LOCK) {
                    netLog.add(o.toString());
                    while (netLog.size() > NET_MAX) netLog.remove(0);
                }
            } catch (Exception e) { }
        }
    }

    /** JSON: {page, ua, items:[{id, k, url, method, headers, body, form, ctype, bin, page, cookie, ua, status, resp, rbin}]} - oldest first. */
    public static String netLog() {
        JSONObject out = new JSONObject();
        try {
            JSONArray arr = new JSONArray();
            synchronized (LOCK) {
                for (String s : netLog) arr.put(new JSONObject(s));
            }
            out.put("page", pageUrl);
            out.put("ua", ua);
            out.put("items", arr);
        } catch (Exception e) { }
        return out.toString();
    }

    public static void clearNetLog() {
        synchronized (LOCK) { netLog.clear(); }
    }

    // ---- page tools: desktop view, dark mode, find, blocking images / videos, cleaning ------------------
    private static final String DARK_ON =
        "(function(){try{var d=document;if(d.getElementById('ytb-dark'))return;var s=d.createElement('style');s.id='ytb-dark';"
      + "s.textContent='html{background:#fff!important;filter:invert(1) hue-rotate(180deg)!important}"
      + "img,video,canvas,iframe{filter:invert(1) hue-rotate(180deg)!important}';"
      + "(d.head||d.documentElement).appendChild(s)}catch(e){}})()";
    private static final String DARK_OFF =
        "(function(){try{var s=document.getElementById('ytb-dark');if(s)s.remove()}catch(e){}})()";
    private static final String DESKTOP_JS =
        "(function(){try{var m=document.querySelector('meta[name=viewport]');"
      + "if(!m){m=document.createElement('meta');m.name='viewport';(document.head||document.documentElement).appendChild(m)}"
      + "m.setAttribute('content','width=1280')}catch(e){}})()";
    private static final String NOVIDEO_JS =
        "(function(){try{function k(v){try{v.autoplay=false;v.removeAttribute('autoplay');v.preload='none';if(!v.paused)v.pause()}catch(e){}}"
      + "function all(){document.querySelectorAll('video').forEach(k)}all();"
      + "if(!window.__ytbNoVid){window.__ytbNoVid=true;"
      + "document.addEventListener('play',function(e){var t=e.target;if(t&&t.tagName==='VIDEO')t.pause()},true);"
      + "new MutationObserver(all).observe(document.documentElement,{childList:true,subtree:true})}}catch(e){}})()";
    private static final String CLEAR_STORAGE_JS =
        "(function(){try{localStorage.clear()}catch(e){}try{sessionStorage.clear()}catch(e){}"
      + "try{if(indexedDB.databases)indexedDB.databases().then(function(l){l.forEach(function(d){indexedDB.deleteDatabase(d.name)})})}catch(e){}"
      + "try{if(window.caches)caches.keys().then(function(k){k.forEach(function(n){caches.delete(n)})})}catch(e){}})()";

    private static String makeDesktopUa(String phone) {
        return phone.replaceAll("\\(Linux; Android[^)]*\\)", "(X11; Linux x86_64)")
                    .replace(" Version/4.0", "").replace(" Mobile Safari", " Safari");
    }

    /** Desktop version of sites: desktop user agent + a wide viewport (set again after the page loads). */
    public static void setDesktop(final boolean on, final boolean doReload) {
        ui(new Runnable() {
            public void run() {
                if (web == null) return;
                boolean changed = desktop != on;
                desktop = on;
                ua = on ? desktopUa : baseUa;
                WebSettings s = web.getSettings();
                s.setUserAgentString(ua);
                s.setUseWideViewPort(true);
                s.setLoadWithOverviewMode(true);
                if (changed && doReload) web.reload();
            }
        });
    }

    /** Dark pages: the page is inverted by CSS (images, video and frames are inverted back). Works on any Android version. */
    public static void setDark(final boolean on) {
        darkOn = on;
        ui(new Runnable() {
            public void run() {
                if (web != null) web.evaluateJavascript(on ? DARK_ON : DARK_OFF, null);
            }
        });
    }

    /** Images / videos are not requested at all (see shouldInterceptRequest); the page should be loaded again. */
    public static void setBlock(final boolean images, final boolean videos) {
        noImages = images;
        noVideos = videos;
        ui(new Runnable() {
            public void run() {
                if (web == null) return;
                WebSettings s = web.getSettings();
                s.setBlockNetworkImage(images);
                if (videos) s.setMediaPlaybackRequiresUserGesture(true);
            }
        });
    }

    static void applyPageTools(WebView v) {
        v.evaluateJavascript(NET_JS, null);
        if (adBlock) runAdJs(v);
        if (darkOn) v.evaluateJavascript(DARK_ON, null);
        if (desktop) v.evaluateJavascript(DESKTOP_JS, null);
        if (noVideos) v.evaluateJavascript(NOVIDEO_JS, null);
    }

    private static WebResourceResponse blockedResponse() {
        return new WebResourceResponse("text/plain", "utf-8", 204, "No Content",
            new HashMap<String, String>(), new ByteArrayInputStream(new byte[0]));
    }

    private static boolean isImageRequest(WebResourceRequest r, String u) {
        if (r.isForMainFrame()) return false;
        Map<String, String> h = r.getRequestHeaders();
        String a = h == null ? null : h.get("Accept");
        if (a != null && a.startsWith("image/")) return true;
        String p = Uri.parse(u).getPath();
        return p != null && p.toLowerCase().matches(".*\\.(jpe?g|png|gif|webp|avif|bmp|ico)$");
    }

    private static boolean isVideoRequest(WebResourceRequest r, String u) {
        if (r.isForMainFrame()) return false;
        Uri p = Uri.parse(u);
        String path = p.getPath() == null ? "" : p.getPath().toLowerCase();
        if (path.matches(".*\\.(mp4|m4v|webm|mkv|mov|avi|flv|3gp|m3u8|mpd|m4s)$")) return true;
        if (path.contains("/videoplayback")) return true;
        String q = p.getQuery();
        return q != null && q.contains("mime=video");
    }

    // find in page: the counter goes to Python with poll()
    public static void find(final String q) {
        ui(new Runnable() {
            public void run() {
                if (web == null) return;
                if (q == null || q.trim().length() == 0) {
                    web.clearMatches();
                    findIdx = 0;
                    findCount = 0;
                } else {
                    web.findAllAsync(q.trim());
                }
            }
        });
    }

    public static void findNext(final boolean forward) {
        ui(new Runnable() { public void run() { if (web != null) web.findNext(forward); } });
    }

    public static void clearFind() {
        ui(new Runnable() {
            public void run() {
                if (web != null) web.clearMatches();
                findIdx = 0;
                findCount = 0;
            }
        });
    }

    public static void clearCache() {
        ui(new Runnable() { public void run() { if (web != null) web.clearCache(true); } });
    }

    /** All cookies and saved site data (local storage...) of every site; the page loads again. */
    public static void clearAllSiteData() {
        ui(new Runnable() {
            public void run() {
                CookieManager cm = cm();
                cm.removeAllCookies(null);
                cm.flush();
                ws().deleteAllData();
                if (web != null) {
                    web.clearFormData();
                    web.reload();
                }
            }
        });
    }

    /** Cookies of one site (its host and parent domains, any path of the page address) and, when that site is the
     *  page shown, its local storage / IndexedDB / cache storage; the page loads again. */
    public static void clearSiteData(final String url) {
        ui(new Runnable() {
            public void run() {
                Uri u = Uri.parse(url == null ? "" : url);
                String host = u.getHost();
                if (host == null || host.length() == 0) return;
                CookieManager cm = cm();
                List<String> domains = new ArrayList<String>();
                String d = host;
                domains.add(d);
                if (!host.matches("[0-9.]+")) {
                    while (true) {
                        int dot = d.indexOf('.');
                        if (dot < 0) break;
                        String rest = d.substring(dot + 1);
                        if (rest.indexOf('.') < 0) break;      // never the bare suffix (com)
                        d = rest;
                        domains.add(d);
                    }
                }
                Set<String> names = new HashSet<String>();
                List<String> asked = new ArrayList<String>();
                asked.add(url);
                for (String dm : domains) {
                    asked.add("https://" + dm + "/");
                    asked.add("http://" + dm + "/");
                }
                for (String a : asked) {
                    String cs = cm.getCookie(a);
                    if (cs == null) continue;
                    for (String part : cs.split(";")) {
                        int eq = part.indexOf('=');
                        String n = (eq < 0 ? part : part.substring(0, eq)).trim();
                        if (n.length() > 0) names.add(n);
                    }
                }
                List<String> paths = new ArrayList<String>();
                paths.add("/");
                String path = u.getPath();
                if (path != null) {
                    StringBuilder sb = new StringBuilder();
                    for (String seg : path.split("/")) {
                        if (seg.length() == 0) continue;
                        sb.append('/').append(seg);
                        paths.add(sb.toString());
                    }
                }
                String exp = "=; Expires=Thu, 01 Jan 1970 00:00:00 GMT; Max-Age=0; Path=";
                for (String n : names) {
                    for (String pa : paths) {
                        String base = n + exp + pa;
                        cm.setCookie("https://" + host + "/", base);
                        cm.setCookie("https://" + host + "/", base + "; Secure");
                        cm.setCookie("http://" + host + "/", base);
                        for (String dm : domains) cm.setCookie("https://" + host + "/", base + "; Domain=" + dm);
                    }
                }
                cm.flush();
                if (web == null) return;
                String cur = web.getUrl();
                String curHost = cur == null ? null : Uri.parse(cur).getHost();
                if (host.equals(curHost)) web.evaluateJavascript(CLEAR_STORAGE_JS, null);
                web.postDelayed(new Runnable() {
                    public void run() { if (web != null) web.reload(); }
                }, 500);
            }
        });
    }

    /** Cookie export (core/browser_cookies.py): the cookies the WebView would send to each address (one per line):
     *  {ua, page, queries:[{url, cookie}]}. HttpOnly cookies are included; CookieManager does not tell the domain,
     *  path, expiry or flags of a cookie, so Python works the domain out from the addresses it asked about. */
    public static String exportCookies(String urls) {
        JSONObject out = new JSONObject();
        try {
            JSONArray arr = new JSONArray();
            CookieManager cm = cm();
            String[] list = urls == null ? new String[0] : urls.split("\n");
            for (int i = 0; i < list.length && i < 40; i++) {
                String u = list[i].trim();
                if (!(u.startsWith("https://") || u.startsWith("http://"))) continue;
                String c = cm.getCookie(u);
                JSONObject o = new JSONObject();
                o.put("url", u);
                o.put("cookie", c == null ? "" : c);
                arr.put(o);
            }
            out.put("ua", ua);
            out.put("page", pageUrl);
            out.put("queries", arr);
        } catch (Exception e) { }
        return out.toString();
    }

    // ---- tabs: one WebView; the page state (history, scroll) of every other tab is kept as a small Bundle ----
    private static final java.util.Map<String, android.os.Bundle> tabStates =
        new java.util.HashMap<String, android.os.Bundle>();
    private static boolean clearPending = false;   // UI thread only: the next finished page empties the back stack

    // A tab switch shows the tab's last picture over the WebView until the page is painted (the WebView would
    // otherwise keep the old tab on screen for seconds), and restores from the cache first so it comes back fast.
    private static android.widget.ImageView cover;   // UI thread only
    private static boolean coverOn = false;
    private static boolean cacheFirst = false;
    private static int coverToken = 0;

    private static void setCacheFirst(boolean on) {
        cacheFirst = on;
        try {
            if (web != null) web.getSettings().setCacheMode(on ? WebSettings.LOAD_CACHE_ELSE_NETWORK : WebSettings.LOAD_DEFAULT);
        } catch (Throwable t) { }
    }

    private static void hideCover() {
        coverToken++;
        coverOn = false;
        if (cover != null) cover.setVisibility(View.GONE);
    }

    private static void endCover() {
        hideCover();
        if (cacheFirst) setCacheFirst(false);
    }

    private static void showCover(String thumb) {
        hideCover();
        if (activity == null || web == null || thumb == null || thumb.length() == 0) return;
        try {
            if (!new java.io.File(thumb).isFile()) return;
            Bitmap bm = android.graphics.BitmapFactory.decodeFile(thumb);
            if (bm == null) return;
            if (cover == null) {
                cover = new android.widget.ImageView(activity);
                cover.setScaleType(android.widget.ImageView.ScaleType.FIT_XY);
                cover.setBackgroundColor(Color.WHITE);
                FrameLayout.LayoutParams lp = new FrameLayout.LayoutParams(
                    ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT);
                lp.topMargin = topPx;
                activity.addContentView(cover, lp);
            } else if (cover.getLayoutParams() instanceof FrameLayout.LayoutParams) {
                FrameLayout.LayoutParams lp2 = (FrameLayout.LayoutParams) cover.getLayoutParams();
                lp2.topMargin = topPx;
                cover.setLayoutParams(lp2);
            }
            cover.setImageBitmap(bm);
            cover.setVisibility(web.getVisibility() == View.VISIBLE ? View.VISIBLE : View.GONE);
            cover.bringToFront();
            coverOn = true;
            final int token = ++coverToken;
            web.postDelayed(new Runnable() {
                public void run() { if (token == coverToken) endCover(); }
            }, 8000);
        } catch (Throwable t) {
            coverOn = false;
        }
    }

    /** Leaves tab `from` (its page state is kept) and shows tab `to`: its saved state, else a fresh load of `url`. */
    public static void switchTab(final String from, final String to, final String url) {
        switchTab(from, to, url, "");
    }

    /** Same, with the picture (JPEG path) of tab `to`: shown over the view until the new page is painted. */
    public static void switchTab(final String from, final String to, final String url, final String thumb) {
        synchronized (LOCK) {
            seen.clear();
            pending.clear();
            pageUrl = "";
            pageTitle = "";
            epoch++;
            netLog.clear();
        }
        ui(new Runnable() {
            public void run() {
                if (web == null || !profileOkFlag) return;
                web.stopLoading();
                if (from != null && from.length() > 0) {
                    android.os.Bundle b = new android.os.Bundle();
                    web.saveState(b);
                    tabStates.put(from, b);
                }
                android.os.Bundle saved = tabStates.get(to);
                showCover(thumb);
                if (saved != null) {
                    setCacheFirst(true);
                    if (web.restoreState(saved) != null) {
                        canBack = web.canGoBack();
                        return;
                    }
                    setCacheFirst(false);
                }
                clearPending = true;
                web.loadUrl(url);
            }
        });
    }

    /** A tab was closed (all tabs when `id` is empty): its saved page state goes. */
    public static void forgetTab(final String id) {
        ui(new Runnable() {
            public void run() {
                if (id == null || id.length() == 0) tabStates.clear();
                else tabStates.remove(id);
            }
        });
    }

    // ---- inspector: what the page looks like, for sharing (Browser menu > Inspect page) ---------------
    private static final int INSPECT_MAX = 300000;
    private static final String HTML_JS =
        "'<!-- '+location.href+' -->\\n'+document.documentElement.outerHTML";
    // Full page export (inspect("storage")): localStorage and sessionStorage of the shown page as JSON.
    private static final String STORAGE_JS =
        "(function(){function d(s){var o={};try{for(var i=0;i<s.length;i++){var k=s.key(i);o[k]=s.getItem(k)}}catch(e){o['__error__']=String(e)}return o}"
      + "return JSON.stringify({url:location.href,localStorage:d(window.localStorage),sessionStorage:d(window.sessionStorage)},null,2)})()";
    private static final String LINKS_JS =
        "(function(){var o=['PAGE '+location.href];"
      + "function t(e){return (e.textContent||e.getAttribute('title')||'').replace(/\\s+/g,' ').trim().slice(0,80)}"
      + "document.querySelectorAll('a[href],area[href]').forEach(function(a){var x=a.href;if(!x||x.indexOf('javascript:')===0)return;"
      + "o.push('A | '+t(a)+' | '+x+(a.target?' | target='+a.target:'')+(a.getAttribute('onclick')?' | onclick='+a.getAttribute('onclick').slice(0,120):''))});"
      + "document.querySelectorAll('iframe[src],embed[src],source[src],video[src]').forEach(function(e){o.push(e.tagName+' | '+e.src)});"
      + "document.querySelectorAll('[data-href],[data-url],[data-link],[data-src]').forEach(function(e){o.push('DATA | '+t(e)+' | '+(e.dataset.href||e.dataset.url||e.dataset.link||e.dataset.src))});"
      + "document.querySelectorAll('form[action]').forEach(function(f){o.push('FORM | '+f.method+' | '+f.action)});"
      + "return o.join('\\n')})()";
    private static final List<String> NAV = new ArrayList<String>();
    private static final Set<String> adLogged = new HashSet<String>();
    private static final SimpleDateFormat HMS = new SimpleDateFormat("HH:mm:ss", Locale.US);
    private static volatile String inspectOut = null;

    /** One line of the navigation log (page starts, jumps, pop-ups, shortener links, blocked ad hosts). */
    static void navNote(String s) {
        synchronized (NAV) {
            NAV.add(HMS.format(new Date()) + "  " + s);
            while (NAV.size() > 300) NAV.remove(0);
        }
    }

    static void noteAd(String host) {
        synchronized (NAV) { if (!adLogged.add(String.valueOf(host))) return; }
        navNote("ad request blocked: " + host);
    }

    public static String navLogText() {
        synchronized (NAV) {
            StringBuilder b = new StringBuilder();
            for (String s : NAV) b.append(s).append('\n');
            return b.toString();
        }
    }

    public static void clearNavLog() {
        synchronized (NAV) { NAV.clear(); adLogged.clear(); }
    }

    /** Reads the shown page: kind "html" (whole HTML), "storage" (localStorage + sessionStorage as JSON) or "links" (links, frames, forms). The answer comes with
     *  inspectResult() (null while the page has not answered yet). */
    public static void inspect(final String kind) {
        inspectOut = null;
        ui(new Runnable() {
            public void run() {
                if (web == null) { inspectOut = ""; return; }
                String js = "html".equals(kind) ? HTML_JS : "storage".equals(kind) ? STORAGE_JS : LINKS_JS;
                web.evaluateJavascript("(function(){try{return " + js + "}catch(e){return 'ERROR '+e}})()",
                    new ValueCallback<String>() {
                        public void onReceiveValue(String value) {
                            String out = "";
                            try {
                                Object o = new JSONTokener(value).nextValue();
                                out = (o == null || o == JSONObject.NULL) ? "" : String.valueOf(o);
                            } catch (Exception e) { out = ""; }
                            if (out.length() > INSPECT_MAX) out = out.substring(0, INSPECT_MAX) + "\n<!-- cut -->";
                            inspectOut = out;
                        }
                    });
            }
        });
    }

    public static String inspectResult() { return inspectOut; }

    // ---- ads and pop-ups ----------------------------------------------------------------
    // Known ad / pop-up networks (host or any sub-host). Their requests are not made; a page that tries to
    // open one is stopped. Pop-up windows opened by a page are refused unless they go to the same site.
    private static final String[] AD_HOSTS = {
        "doubleclick.net",
        "googlesyndication.com",
        "googleadservices.com",
        "adservice.google.com",
        "2mdn.net",
        "adnxs.com",
        "adsrvr.org",
        "criteo.com",
        "pubmatic.com",
        "rubiconproject.com",
        "openx.net",
        "casalemedia.com",
        "smartadserver.com",
        "adform.net",
        "amazon-adsystem.com",
        "moatads.com",
        "zedo.com",
        "taboola.com",
        "outbrain.com",
        "revcontent.com",
        "mgid.com",
        "adskeeper.com",
        "popads.net",
        "popcash.net",
        "propellerads.com",
        "propellerclick.com",
        "onclickads.com",
        "onclkds.com",
        "exoclick.com",
        "exosrv.com",
        "realsrv.com",
        "magsrv.com",
        "juicyads.com",
        "trafficjunky.com",
        "trafficfactory.biz",
        "ero-advertising.com",
        "adsterra.com",
        "highperformanceformat.com",
        "highcpmrevenuegate.com",
        "profitablecpmrate.com",
        "clickadu.com",
        "hilltopads.net",
        "adcash.com",
        "a-ads.com",
        "ad-maven.com",
        "admaven.com",
        "tsyndicate.com",
        "yllix.com",
        "adspyglass.com",
        "yandexadexchange.net",
        "yektanet.com",
        "tapsell.ir",
        "adivery.com",
        "adro.co",
        "chavoosh.com"
    };
    private static final String AD_JS =
        "(function(){try{if(window.__ytbAd)return;window.__ytbAd=true;"
      + "window.addEventListener('click',function(e){try{var a=e.target&&e.target.closest?e.target.closest('a[href]'):null;if(!a)return;var h=a.href;if(!h||h.indexOf('http')!==0)return;var r=a.getBoundingClientRect();if(r.width>innerWidth*0.9&&r.height>innerHeight*0.9)return;if(!((a.textContent||'').trim().length>0||a.querySelector('img')))return;YtbTap.tap(h)}catch(x){}},true);"
      + "var st=document.createElement('style');"
      + "st.textContent='ins.adsbygoogle,iframe[src*=\"doubleclick\"],iframe[src*=\"googlesyndication\"],[id^=\"google_ads\"],[id*=\"yektanet\"],[class*=\"yektanet\"]{display:none!important}';"
      + "(document.head||document.documentElement).appendChild(st);"
      + "function sweep(){try{var W=innerWidth,H=innerHeight;var els=document.body?document.body.querySelectorAll('div,a,span'):[];"
      + "for(var i=0;i<els.length;i++){var e=els[i];var c=getComputedStyle(e);"
      + "if(c.position!=='fixed'&&c.position!=='absolute')continue;"
      + "var z=parseInt(c.zIndex,10);if(!(z>=100000))continue;"
      + "var r=e.getBoundingClientRect();if(r.width<W*0.8||r.height<H*0.8)continue;"
      + "if(e.querySelector('video,img,iframe,input,button,canvas'))continue;"
      + "if((e.textContent||'').trim().length>0)continue;"
      + "e.remove()}}catch(x){}}"
      + "sweep();var n=0;var t=setInterval(function(){sweep();if(++n>40)clearInterval(t)},1500)"
      + "}catch(e){}})()";

    // Extra ad hosts and page rules of ONE site (core/ad_rules.py): "site=host1,host2" per line. Only requests of
    // the page's parts are stopped (never the page itself), and only while a page of that site is shown.
    private static volatile String[][] extraRules = new String[0][];
    private static volatile String extraAdJs = "";

    public static void setExtraAds(String rules, String js) {
        extraAdJs = js == null ? "" : js;
        ArrayList<String[]> out = new ArrayList<String[]>();
        if (rules != null) {
            for (String line : rules.split("\n")) {
                int eq = line.indexOf('=');
                if (eq <= 0) continue;
                String site = line.substring(0, eq).trim().toLowerCase();
                String[] hs = line.substring(eq + 1).trim().toLowerCase().split(",");
                String[] row = new String[hs.length + 1];
                row[0] = site;
                System.arraycopy(hs, 0, row, 1, hs.length);
                out.add(row);
            }
        }
        extraRules = out.toArray(new String[0][]);
    }

    private static boolean hostIs(String h, String d) {
        return h.equals(d) || h.endsWith("." + d);
    }

    private static boolean isExtraAd(String host) {
        if (host == null) return false;
        host = host.toLowerCase();
        String ph = "";
        try { ph = Uri.parse(pageUrl).getHost(); } catch (Exception e) { }
        if (ph == null) ph = "";
        ph = ph.toLowerCase();
        for (String[] row : extraRules) {
            if (!(row[0].equals("*") || hostIs(ph, row[0]))) continue;
            for (int i = 1; i < row.length; i++) {
                String d = row[i].trim();
                if (d.length() > 0 && hostIs(host, d)) return true;
            }
        }
        return false;
    }

    private static void runAdJs(WebView v) {
        v.evaluateJavascript(AD_JS, null);
        String x = extraAdJs;
        if (x.length() > 0) v.evaluateJavascript(x, null);
    }

    private static boolean isAdHost(String host) {
        if (host == null) return false;
        host = host.toLowerCase();
        for (String d : AD_HOSTS) {
            if (host.equals(d) || host.endsWith("." + d)) return true;
        }
        return false;
    }

    private static String baseDomain(String host) {
        if (host == null) return "";
        String[] p = host.toLowerCase().split("\\.");
        int n = p.length;
        if (n <= 2) return host.toLowerCase();
        String sl = p[n - 2];
        boolean cc = p[n - 1].length() == 2 && (sl.equals("co") || sl.equals("com") || sl.equals("org")
            || sl.equals("net") || sl.equals("gov") || sl.equals("ac"));
        return cc ? p[n - 3] + "." + sl + "." + p[n - 1] : sl + "." + p[n - 1];
    }

    private static boolean sameSite(String a, String b) {
        return a != null && b != null && baseDomain(a).equals(baseDomain(b));
    }

    // Link shorteners (shrinkearn ...) keep the real address in their own address, often as Base64 in url=.
    // The browser opens that address directly and skips the ad page.
    private static final String[] SHORT_HOSTS = {
        "shrinkearn.com", "shrinkme.io", "shrinkme.click", "shrtfly.com", "ouo.io", "ouo.press", "exe.io", "exey.io",
        "gplinks.co", "gplinks.in", "adrinolinks.in", "clk.sh", "droplink.co", "earnlink.io", "linkshrink.net",
        "shorte.st", "bc.vc", "adf.ly", "za.gl", "cuty.io", "fc.lc", "link1s.com", "urlshortx.com", "tii.la",
        "shrinke.me", "uii.io", "ez4short.com"
    };

    private static String decodeTarget(String v) {
        try {
            v = v.trim().replace(' ', '+');
            if (v.startsWith("http://") || v.startsWith("https://")) return v;
            String b = v.replace('-', '+').replace('_', '/');
            while (b.length() % 4 != 0) b += "=";
            String s = new String(Base64.decode(b, Base64.DEFAULT), "UTF-8").trim();
            if ((s.startsWith("http://") || s.startsWith("https://")) && Uri.parse(s).getHost() != null) return s;
        } catch (Exception e) { }
        return null;
    }

    private static String unwrapOnce(String url) {
        try {
            Uri u = Uri.parse(url);
            String host = u.getHost();
            if (host == null) return null;
            host = host.toLowerCase();
            // a list of addresses joined by commas (ad, ad, real file): the last one is the real link
            String low = url.toLowerCase();
            int cut = Math.max(low.lastIndexOf(",http"), low.lastIndexOf("%2chttp"));
            if (cut > 0) {
                String t = url.substring(cut + (url.charAt(cut) == ',' ? 1 : 3));
                String th = Uri.parse(t).getHost();
                if (th != null && !th.equalsIgnoreCase(u.getHost()) && !t.equals(url)) return t;
            }
            boolean known = false;
            for (String d : SHORT_HOSTS) {
                if (host.equals(d) || host.endsWith("." + d)) { known = true; break; }
            }
            if (!known) return null;
            String[] keys = {"url", "u", "link", "r", "to", "dest"};
            for (String k : keys) {
                String v = u.getQueryParameter(k);
                if (v == null || v.length() < 8) continue;
                String t = decodeTarget(v);
                if (t != null && !t.equals(url)) return t;
            }
        } catch (Exception e) { }
        return null;
    }

    /** The real address behind a (chain of) shortener link(s), or null when the address is not one. */
    private static String unwrapAll(String url) {
        String cur = url, last = null;
        for (int i = 0; i < 4; i++) {
            String t = unwrapOnce(cur);
            if (t == null) break;
            last = t;
            cur = t;
        }
        return last;
    }

    /** Turns the ad / pop-up blocking on or off (on by default). The page should be loaded again. */
    public static void setAdBlock(final boolean on) {
        adBlock = on;
        ui(new Runnable() {
            public void run() {
                if (web != null) web.getSettings().setSupportMultipleWindows(on);
            }
        });
    }

    /** The JavaScript of the page tells which real link the user tapped (text or picture, not a hidden overlay). */
    public static class TapBridge {
        @JavascriptInterface
        public void tap(String href) {
            lastTapHref = href == null ? "" : href;
            lastTapAt = System.currentTimeMillis();
        }
    }

    /** A page asked for a new window and it is allowed: the app opens it in a new tab and the page stays as it is.
     *  When the app does not take it within 3 seconds (an older screen), it opens in this view instead. */
    private static void openNewTab(final String url) {
        synchronized (LOCK) { newTab = url; }
        new android.os.Handler(android.os.Looper.getMainLooper()).postDelayed(new Runnable() {
            public void run() {
                boolean still;
                synchronized (LOCK) { still = url.equals(newTab); if (still) newTab = ""; }
                if (still && web != null) web.loadUrl(url);
            }
        }, 3000);
    }

    private static String normUrl(String u) {
        if (u == null) return "";
        int h = u.indexOf('#');
        if (h >= 0) u = u.substring(0, h);
        while (u.endsWith("/")) u = u.substring(0, u.length() - 1);
        return u.trim();
    }

    private static boolean tappedLink(String url) {
        String t = lastTapHref;
        return t.length() > 0 && System.currentTimeMillis() - lastTapAt < 6000 && normUrl(t).equalsIgnoreCase(normUrl(url));
    }

    /** New windows a page opens (window.open, target=_blank). Without a tap: refused. With a tap: the address is
     *  read in a throw-away WebView (no scripts, no requests) and opened in this view only when it is the same
     *  site and not a known ad host; anything else is a pop-up ad and is dropped. */
    static class PopupGuard extends WebChromeClient {
        @Override
        public void onGeolocationPermissionsShowPrompt(final String origin, final GeolocationPermissions.Callback cb) {
            if (!secureProfile) { cb.invoke(origin, false, false); return; }
            ask("Location", origin + " wants to know your location.",
                new String[] { "android.permission.ACCESS_FINE_LOCATION" },
                new Runnable() { public void run() { cb.invoke(origin, true, false); } },
                new Runnable() { public void run() { cb.invoke(origin, false, false); } });
        }

        @Override
        public void onPermissionRequest(final PermissionRequest req) {
            if (!secureProfile) { req.deny(); return; }
            final List<String> grant = new ArrayList<String>();
            List<String> os = new ArrayList<String>();
            StringBuilder what = new StringBuilder();
            for (String res : req.getResources()) {
                if (PermissionRequest.RESOURCE_VIDEO_CAPTURE.equals(res)) {
                    grant.add(res);
                    os.add("android.permission.CAMERA");
                    what.append(what.length() > 0 ? " and the " : "").append("camera");
                } else if (PermissionRequest.RESOURCE_AUDIO_CAPTURE.equals(res)) {
                    grant.add(res);
                    os.add("android.permission.RECORD_AUDIO");
                    what.append(what.length() > 0 ? " and the " : "").append("microphone");
                }
            }
            if (grant.isEmpty()) { req.deny(); return; }
            ask("Permission", req.getOrigin() + " wants to use the " + what + ".", os.toArray(new String[0]),
                new Runnable() { public void run() { req.grant(grant.toArray(new String[0])); } },
                new Runnable() { public void run() { req.deny(); } });
        }

        @Override
        public boolean onShowFileChooser(WebView v, ValueCallback<Uri[]> cb, WebChromeClient.FileChooserParams params) {
            return startFileChooser(cb, params);
        }

        @Override
        public boolean onCreateWindow(WebView v, boolean isDialog, boolean isUserGesture, Message resultMsg) {
            if (adBlock && !isUserGesture) navNote("pop-up window without a tap  => BLOCKED");
            if (!adBlock || resultMsg == null || !isUserGesture) return false;
            try {
                final WebView tmp = new WebView(v.getContext());
                tmp.setWebViewClient(new WebViewClient() {
                    private boolean done = false;
                    private void decide(String url) {
                        if (done || url == null || url.equals("about:blank")) return;
                        done = true;
                        boolean tapped = tappedLink(url);   // the very link the user tapped
                        String via = unwrapAll(url);   // a shortener: go to the real address
                        if (via != null) url = via;
                        Uri u = Uri.parse(url);
                        String sch = u.getScheme();
                        String host = u.getHost();
                        boolean ok = ("http".equals(sch) || "https".equals(sch)) && !isAdHost(host)
                            && (via != null || tapped || sameSite(host, Uri.parse(pageUrl).getHost()));
                        navNote("pop-up window (tap) " + url + (via != null ? " [shortener]" : "") + (tapped ? " [tapped link]" : "")
                            + (ok ? "  => opened in a new tab" : "  => BLOCKED"));
                        if (ok) openNewTab(url);
                        ui(new Runnable() { public void run() { try { tmp.destroy(); } catch (Exception e) { } } });
                    }
                    @Override
                    public boolean shouldOverrideUrlLoading(WebView w, WebResourceRequest r) {
                        decide(r.getUrl().toString());
                        return true;
                    }
                    @Override
                    public WebResourceResponse shouldInterceptRequest(WebView w, WebResourceRequest r) {
                        if (r.isForMainFrame()) decide(r.getUrl().toString());
                        return blockedResponse();
                    }
                });
                WebView.WebViewTransport t = (WebView.WebViewTransport) resultMsg.obj;
                t.setWebView(tmp);
                resultMsg.sendToTarget();
                return true;
            } catch (Exception e) {
                return false;
            }
        }
    }

    static class Client extends WebViewClient {
        @Override
        public void onPageStarted(WebView v, String url, Bitmap favicon) {
            navNote("page started: " + url);
            newPage(url);
            canBack = v.canGoBack();
            v.evaluateJavascript(NET_JS, null);
            if (secureProfile) v.evaluateJavascript(RTC_OFF_JS, null);
            if (adBlock) runAdJs(v);
            if (darkOn) v.evaluateJavascript(DARK_ON, null);
        }

        @Override
        public void onPageCommitVisible(WebView v, String url) {
            if (coverOn) hideCover();
            applyPageTools(v);
        }

        @Override
        public void onPageFinished(WebView v, String url) {
            if (coverOn || cacheFirst) endCover();
            applyPageTools(v);
            String t = v.getTitle();
            pageTitle = t == null ? "" : t;
            if (clearPending) {
                clearPending = false;
                v.clearHistory();   // a tab opened fresh starts with its own back stack
            }
            canBack = v.canGoBack();
            scan();
            v.postDelayed(SCAN_LATER, 2500);
        }

        @Override
        public void doUpdateVisitedHistory(WebView v, String url, boolean isReload) {
            newPage(url);   // also single-page sites (YouTube) that change the address without a reload
            canBack = v.canGoBack();
        }

        @Override
        public WebResourceResponse shouldInterceptRequest(WebView v, WebResourceRequest r) {
            try {
                String u = r.getUrl().toString();
                if (secureProfile && !r.isForMainFrame()) {      // secure profile: third-party trackers and ad hosts
                    String th = r.getUrl().getHost();
                    if (th != null && !sameSite(th, Uri.parse(pageUrl).getHost()) && (isAdHost(th) || isTrackerHost(th))) {
                        noteAd(th);
                        return blockedResponse();
                    }
                }
                if (adBlock && !r.isForMainFrame() && (isAdHost(r.getUrl().getHost()) || isExtraAd(r.getUrl().getHost()))) {
                    noteAd(r.getUrl().getHost());
                    return blockedResponse();
                }
                Pattern pt = extPattern;
                if (pt != null && "GET".equalsIgnoreCase(r.getMethod()) && pt.matcher(u).find()) record(u, "net");
                if (noVideos && isVideoRequest(r, u)) return blockedResponse();      // seen above, so still listed
                if (noImages && isImageRequest(r, u)) return blockedResponse();
            } catch (Exception e) { }
            return null;
        }

        @Override
        public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest r) {
            String s = r.getUrl().getScheme();
            String cur = r.getUrl().toString();
            String how = (r.isForMainFrame() ? "jump" : "frame jump") + (r.hasGesture() ? " (tap)" : "")
                + (r.isRedirect() ? " (redirect)" : "") + " -> " + cur;
            if (adBlock) {
                String real = unwrapAll(cur);   // shortener link: open the real address
                if (real != null && !isAdHost(Uri.parse(real).getHost())) {
                    navNote(how + "  => SHORTENER, opening " + real);
                    v.loadUrl(real);
                    return true;
                }
            }
            if (adBlock && isAdHost(r.getUrl().getHost())) {   // a jump to an ad site is stopped
                navNote(how + "  => BLOCKED (ad host)");
                return true;
            }
            navNote(how);
            return !("http".equals(s) || "https".equals(s));   // intent:, market: ... are not opened
        }
    }
}
