package com.aambrose123.musicguide;

import android.app.Activity;
import android.app.DownloadManager;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.database.Cursor;
import android.graphics.Color;
import android.net.ConnectivityManager;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.os.VibrationEffect;
import android.os.Vibrator;
import android.webkit.JavascriptInterface;
import android.webkit.ValueCallback;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;

import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.net.URLEncoder;

/**
 * Music Guide for Android. The connect screen is built in (assets/connect.html); after that the app shows the
 * page served by the music PC (fractal), so new features arrive by updating the PC - no reinstall. The music itself
 * plays in Player (native), so it keeps going in the background and on the lock screen.
 */
public class MainActivity extends Activity {
    static final String CONNECT = "file:///android_asset/connect.html";
    static final int PORT = 48721;
    WebView web;
    SharedPreferences prefs;

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        prefs = getSharedPreferences("mg", MODE_PRIVATE);
        getWindow().setStatusBarColor(0xff0a0b10);
        getWindow().setNavigationBarColor(0xff0a0b10);
        web = new WebView(this);
        web.setBackgroundColor(0xff0a0b10);
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setMediaPlaybackRequiresUserGesture(false);
        s.setUserAgentString(s.getUserAgentString() + " MusicGuideApp/" + version());
        web.addJavascriptInterface(new Bridge(), "Native");
        web.setWebViewClient(new WebViewClient() {
            @Override
            public void onReceivedError(WebView v, WebResourceRequest req, WebResourceError err) {
                if (req.isForMainFrame() && req.getUrl().toString().startsWith("http")) v.loadUrl(CONNECT + "?lost=1");
            }

            @Override
            public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest req) {
                String u = req.getUrl().toString();
                if (u.startsWith("http") && !u.startsWith(base())) {           // e.g. "From Wikipedia": open in the browser
                    try { startActivity(new Intent(Intent.ACTION_VIEW, req.getUrl())); } catch (Exception ignored) { }
                    return true;
                }
                return false;
            }
        });
        setContentView(web);
        Player.get(this).listener = new Runnable() {
            @Override
            public void run() { web.evaluateJavascript("window.onNative && onNative()", null); }
        };
        if (state != null && web.restoreState(state) != null) return;
        openHome();
    }

    String base() {
        String h = prefs.getString("host", "");
        return h.isEmpty() ? "" : "http://" + h + "/";
    }

    void openHome() {
        String h = prefs.getString("host", "");
        if (h.isEmpty()) web.loadUrl(CONNECT);
        else web.loadUrl("http://" + h + "/phone?k=" + enc(prefs.getString("key", "")));
    }

    static String enc(String s) {
        try { return URLEncoder.encode(s, "UTF-8"); } catch (Exception e) { return s; }
    }

    static String hostPort(String h) {
        h = h.trim().replaceAll("^https?://", "").replaceAll("/.*$", "");
        if (!h.contains(":")) h += ":" + PORT;
        return h;
    }

    @Override
    protected void onSaveInstanceState(Bundle out) {
        super.onSaveInstanceState(out);
        web.saveState(out);
    }

    @Override
    protected void onResume() {
        super.onResume();
        web.onResume();
        web.evaluateJavascript("window.onNative && onNative()", null);
    }

    @Override
    protected void onPause() {
        web.onPause();
        super.onPause();
    }

    @SuppressWarnings("deprecation")
    @Override
    public void onBackPressed() {
        web.evaluateJavascript("(window.mgBack && window.mgBack()) ? 1 : 0", new ValueCallback<String>() {
            @Override
            public void onReceiveValue(String v) {
                if (!"1".equals(v)) moveTaskToBack(true);          // keep playing; don't close the app
            }
        });
    }

    String version() {
        try { return getPackageManager().getPackageInfo(getPackageName(), 0).versionName; } catch (Exception e) { return "?"; }
    }

    long versionCode() {
        try {
            if (Build.VERSION.SDK_INT >= 28) return getPackageManager().getPackageInfo(getPackageName(), 0).getLongVersionCode();
            return getPackageManager().getPackageInfo(getPackageName(), 0).versionCode;
        } catch (Exception e) { return 0; }
    }

    void js(final String code) {
        runOnUiThread(new Runnable() { @Override public void run() { web.evaluateJavascript(code, null); } });
    }

    void askNotifications() {
        if (Build.VERSION.SDK_INT >= 33 && checkSelfPermission("android.permission.POST_NOTIFICATIONS") != 0
                && !prefs.getBoolean("askedNotif", false)) {
            prefs.edit().putBoolean("askedNotif", true).apply();
            requestPermissions(new String[]{"android.permission.POST_NOTIFICATIONS"}, 1);
        }
    }

    /** What the pages can call as Native.something(...) */
    class Bridge {
        // ---- connecting
        @JavascriptInterface
        public String saved() {
            try {
                return new JSONObject().put("host", prefs.getString("host", "")).put("key", prefs.getString("key", "")).toString();
            } catch (Exception e) { return "{}"; }
        }

        @JavascriptInterface
        public void test(final String host, final String key) {
            new Thread(new Runnable() {
                @Override
                public void run() {
                    String hp = hostPort(host), res;
                    try {
                        HttpURLConnection c = (HttpURLConnection) new URL("http://" + hp + "/api/ping?k=" + enc(key)).openConnection();
                        c.setConnectTimeout(6000);
                        c.setReadTimeout(6000);
                        InputStream in = c.getInputStream();
                        ByteArrayOutputStream bo = new ByteArrayOutputStream();
                        byte[] b = new byte[4096];
                        int n;
                        while ((n = in.read(b)) > 0) bo.write(b, 0, n);
                        JSONObject o = new JSONObject(bo.toString("UTF-8"));
                        o.put("hostport", hp);
                        res = o.toString();
                    } catch (Exception e) {
                        res = "{\"error\":" + JSONObject.quote(String.valueOf(e.getMessage())) + "}";
                    }
                    js("window.onTest && onTest(" + res + ")");
                }
            }).start();
        }

        @JavascriptInterface
        public void connect(String host, String key) {
            prefs.edit().putString("host", hostPort(host)).putString("key", key.trim()).apply();
            runOnUiThread(new Runnable() { @Override public void run() { openHome(); } });
        }

        @JavascriptInterface
        public void forget() {
            prefs.edit().remove("key").apply();
            runOnUiThread(new Runnable() { @Override public void run() { web.loadUrl(CONNECT); } });
        }

        @JavascriptInterface
        public void retry() {
            runOnUiThread(new Runnable() { @Override public void run() { openHome(); } });
        }

        // ---- small cache for the library list (fast start-up)
        @JavascriptInterface
        public String cacheGet(String name) {
            try {
                File f = new File(getFilesDir(), "cache_" + name.replaceAll("\\W", "") + ".json");
                if (!f.isFile()) return "";
                FileInputStream in = new FileInputStream(f);
                ByteArrayOutputStream bo = new ByteArrayOutputStream();
                byte[] b = new byte[65536];
                int n;
                while ((n = in.read(b)) > 0) bo.write(b, 0, n);
                in.close();
                return bo.toString("UTF-8");
            } catch (Exception e) { return ""; }
        }

        @JavascriptInterface
        public void cachePut(String name, String data) {
            try {
                FileOutputStream o = new FileOutputStream(new File(getFilesDir(), "cache_" + name.replaceAll("\\W", "") + ".json"));
                o.write(data.getBytes("UTF-8"));
                o.close();
            } catch (Exception ignored) { }
        }

        // ---- the player
        @JavascriptInterface
        public void setQueue(String json, int idx, int startMs, boolean autoplay) {
            if (autoplay) runOnUiThread(new Runnable() { @Override public void run() { askNotifications(); } });
            Player.get(MainActivity.this).setQueue(json, idx, startMs, autoplay);
        }

        @JavascriptInterface public void updateQueue(String json, int idx) { Player.get(MainActivity.this).updateQueue(json, idx); }
        @JavascriptInterface public void toggle() { Player.get(MainActivity.this).toggle(); }
        @JavascriptInterface public void next() { Player.get(MainActivity.this).next(); }
        @JavascriptInterface public void prev() { Player.get(MainActivity.this).prev(); }
        @JavascriptInterface public void seek(int ms) { Player.get(MainActivity.this).seek(ms); }
        @JavascriptInterface public void setRepeat(String r) { Player.get(MainActivity.this).setRepeat(r); }
        @JavascriptInterface public String getState() { return Player.get(MainActivity.this).state(); }

        // ---- phone bits
        @JavascriptInterface
        public boolean isMetered() {
            try {
                ConnectivityManager cm = (ConnectivityManager) getSystemService(Context.CONNECTIVITY_SERVICE);
                return cm.isActiveNetworkMetered();
            } catch (Exception e) { return false; }
        }

        @JavascriptInterface public String version() { return MainActivity.this.version(); }
        @JavascriptInterface public long versionCode() { return MainActivity.this.versionCode(); }

        @JavascriptInterface
        public void vibrate(int ms) {
            try {
                Vibrator v = (Vibrator) getSystemService(Context.VIBRATOR_SERVICE);
                if (Build.VERSION.SDK_INT >= 26) v.vibrate(VibrationEffect.createOneShot(Math.max(5, ms), 60));
                else v.vibrate(ms);
            } catch (Exception ignored) { }
        }

        @JavascriptInterface
        public void setBarColor(final String css) {
            runOnUiThread(new Runnable() {
                @Override
                public void run() {
                    try {
                        String c = css.trim();
                        int col;
                        if (c.startsWith("rgb")) {
                            String[] p = c.replaceAll("[^0-9,]", "").split(",");
                            col = Color.rgb(Integer.parseInt(p[0]), Integer.parseInt(p[1]), Integer.parseInt(p[2]));
                        } else col = Color.parseColor(c);
                        // a very dark version of the album colour behind the clock and battery
                        int dark = Color.rgb(Color.red(col) / 6 + 6, Color.green(col) / 6 + 6, Color.blue(col) / 6 + 8);
                        getWindow().setStatusBarColor(dark);
                    } catch (Exception ignored) { }
                }
            });
        }

        @JavascriptInterface
        public void installUpdate() {
            final String url = base() + "phone/MusicGuide.apk?k=" + enc(prefs.getString("key", ""));
            new Thread(new Runnable() { @Override public void run() { downloadAndInstall(url); } }).start();
        }
    }

    /** Download the new app from the music PC, then open Android's installer ("Update" is all that's left). */
    void downloadAndInstall(String url) {
        try {
            DownloadManager dm = (DownloadManager) getSystemService(Context.DOWNLOAD_SERVICE);
            File dir = getExternalFilesDir(Environment.DIRECTORY_DOWNLOADS);
            if (dir != null) {
                File old = new File(dir, "MusicGuide.apk");
                if (old.exists()) old.delete();
            }
            DownloadManager.Request req = new DownloadManager.Request(Uri.parse(url));
            req.setTitle("Music Guide update");
            req.setMimeType("application/vnd.android.package-archive");
            req.setDestinationInExternalFilesDir(this, Environment.DIRECTORY_DOWNLOADS, "MusicGuide.apk");
            req.setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE);
            long id = dm.enqueue(req);
            js("window.toast && toast('Downloading the update…')");
            long end = System.currentTimeMillis() + 5 * 60 * 1000;
            while (System.currentTimeMillis() < end) {
                Thread.sleep(400);
                Cursor c = dm.query(new DownloadManager.Query().setFilterById(id));
                if (c == null) continue;
                try {
                    if (!c.moveToFirst()) continue;
                    int status = c.getInt(c.getColumnIndex(DownloadManager.COLUMN_STATUS));
                    if (status == DownloadManager.STATUS_SUCCESSFUL) {
                        Intent i = new Intent(Intent.ACTION_VIEW);
                        i.setDataAndType(dm.getUriForDownloadedFile(id), "application/vnd.android.package-archive");
                        i.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_ACTIVITY_NEW_TASK);
                        startActivity(i);
                        return;
                    }
                    if (status == DownloadManager.STATUS_FAILED) break;
                } finally {
                    c.close();
                }
            }
            js("window.toast && toast('The update download failed')");
        } catch (Exception e) {
            js("window.toast && toast('The update download failed')");
        }
    }
}
