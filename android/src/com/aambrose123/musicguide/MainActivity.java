package com.aambrose123.musicguide;

import android.app.Activity;
import android.app.DownloadManager;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.database.Cursor;
import android.graphics.Color;
import android.net.ConnectivityManager;
import android.net.Network;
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

/**
 * Music Guide for Android. First run: finds Music Guide on the PC over the Wi-Fi and pairs (you click Allow on
 * the PC). After that it opens the PC's phone page - over the home Wi-Fi, or the PC's away-from-home link anywhere
 * else - and falls back to a saved copy that plays downloaded songs when there's no connection at all.
 * Music plays in Player (native), so it keeps going in the background and on the lock screen.
 */
public class MainActivity extends Activity {
    static final String CONNECT = "file:///android_asset/connect.html";
    WebView web;
    SharedPreferences prefs;
    volatile boolean opening = false;
    long lastError = 0;

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        prefs = Conn.prefs(this);
        getWindow().setStatusBarColor(0xff0a0b10);
        getWindow().setNavigationBarColor(0xff0a0b10);
        web = new WebView(this);
        web.setBackgroundColor(0xff0a0b10);
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setMediaPlaybackRequiresUserGesture(false);
        s.setAllowFileAccess(true);                    // the offline copy of the phone page and downloaded covers
        s.setUserAgentString(s.getUserAgentString() + " MusicGuideApp/" + version());
        web.addJavascriptInterface(new Bridge(), "Native");
        web.setWebChromeClient(new android.webkit.WebChromeClient() {    // lets the page open the phone's photo picker
            @Override
            public boolean onShowFileChooser(WebView v, ValueCallback<Uri[]> cb, FileChooserParams p) {
                if (fileCb != null) fileCb.onReceiveValue(null);
                fileCb = cb;
                try {
                    Intent i = new Intent(Intent.ACTION_GET_CONTENT).addCategory(Intent.CATEGORY_OPENABLE).setType("image/*");
                    startActivityForResult(Intent.createChooser(i, "Choose a picture"), 42);
                } catch (Exception e) {
                    fileCb = null;
                    return false;
                }
                return true;
            }
        });
        web.setWebViewClient(new WebViewClient() {
            @Override
            public void onReceivedError(WebView v, WebResourceRequest req, WebResourceError err) {
                if (req.isForMainFrame() && req.getUrl().toString().startsWith("http")) {
                    Conn.note(req.getUrl().toString(), "page: " + err.getDescription());
                    long now = System.currentTimeMillis();
                    boolean again = now - lastError < 8000;
                    lastError = now;
                    if (again) showOffline(); else openHome();
                }
            }

            @Override
            public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest req) {
                String u = req.getUrl().toString();
                String base = LocalProxy.url(MainActivity.this);
                if (u.startsWith("http") && !u.startsWith(base)) {   // e.g. "From Wikipedia": the browser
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
        Downloader.get(this).listener = new Runnable() {
            @Override
            public void run() { js("window.onDownloads && onDownloads()"); }
        };
        watchNetwork();
        if (state != null && web.restoreState(state) != null) return;
        openHome();
    }

    /** Paired: connect (home Wi-Fi first, then the away link), else the saved offline copy. Not paired: find the PC. */
    void openHome() {
        if (!Conn.paired(this)) { web.loadUrl(CONNECT); return; }
        if (opening) return;
        opening = true;
        web.loadUrl(CONNECT + "?connecting=1");
        new Thread(new Runnable() {
            @Override
            public void run() {
                final String base = Conn.pick(MainActivity.this);
                if (base != null) Conn.refresh(MainActivity.this, base);
                runOnUiThread(new Runnable() {
                    @Override
                    public void run() {
                        opening = false;
                        if (base != null) web.loadUrl(LocalProxy.url(MainActivity.this) + "/phone?k=" + Conn.enc(Conn.token(MainActivity.this)));
                        else showOffline();
                    }
                });
            }
        }).start();
    }

    File offlinePage() { return new File(getFilesDir(), "offline/phone_ui.html"); }

    void showOffline() {
        runOnUiThread(new Runnable() {
            @Override
            public void run() {
                File f = offlinePage();
                if (f.isFile()) web.loadUrl("file://" + f.getAbsolutePath() + "?offline=1");
                else web.loadUrl(CONNECT + "?lost=1");
            }
        });
    }

    /** Coming back into Wi-Fi or signal while showing the offline copy: try the PC again. */
    void watchNetwork() {
        try {
            ConnectivityManager cm = (ConnectivityManager) getSystemService(Context.CONNECTIVITY_SERVICE);
            cm.registerDefaultNetworkCallback(new ConnectivityManager.NetworkCallback() {
                @Override
                public void onAvailable(Network n) {
                    runOnUiThread(new Runnable() {
                        @Override
                        public void run() { web.evaluateJavascript("window.onNetwork && onNetwork()", null); }
                    });
                }
            });
        } catch (Exception ignored) {
        }
    }

    @Override
    protected void onSaveInstanceState(Bundle out) {
        super.onSaveInstanceState(out);
        web.saveState(out);
    }

    ValueCallback<Uri[]> fileCb;

    @Override
    protected void onActivityResult(int req, int res, Intent data) {
        super.onActivityResult(req, res, data);
        if (req == 42 && fileCb != null) {
            Uri u = res == RESULT_OK && data != null ? data.getData() : null;
            fileCb.onReceiveValue(u == null ? null : new Uri[]{u});
            fileCb = null;
        }
    }

    @Override
    protected void onStart() {
        super.onStart();
        Updater.visible = true;
        Updater.check(this, false);
    }

    @Override
    protected void onStop() {
        Updater.visible = false;
        Updater.maybeInstall(this);          // left the app with nothing playing: a good moment to update
        super.onStop();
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
        try { return getPackageManager().getPackageInfo(getPackageName(), 0).getLongVersionCode(); } catch (Exception e) { return 0; }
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

    static String phoneName() {
        String m = Build.MODEL == null ? "Phone" : Build.MODEL;
        String b = Build.MANUFACTURER == null ? "" : Build.MANUFACTURER;
        if (!b.isEmpty() && !m.toLowerCase().startsWith(b.toLowerCase())) m = Character.toUpperCase(b.charAt(0)) + b.substring(1) + " " + m;
        return m;
    }

    /** What the pages can call as Native.something(...) */
    class Bridge {
        // ---- finding and pairing with the PC
        @JavascriptInterface
        public String saved() {
            try {
                return new JSONObject().put("pc", prefs.getString("pc", "")).put("paired", Conn.paired(MainActivity.this))
                        .put("phone", phoneName()).put("base", Conn.base(MainActivity.this))
                        .put("away", prefs.getString("away", "")).toString();
            } catch (Exception e) { return "{}"; }
        }

        @JavascriptInterface
        public void discover() {
            new Thread(new Runnable() {
                @Override
                public void run() {
                    String found = Conn.sweep(MainActivity.this).toString();
                    js("window.onFound && onFound(" + found + ")");
                }
            }).start();
        }

        @JavascriptInterface
        public void pair(final String host) {
            new Thread(new Runnable() {
                @Override
                public void run() {
                    boolean ok = Conn.pair(MainActivity.this, host.trim(), phoneName(), new Conn.Progress() {
                        @Override
                        public void on(String st, String detail) {
                            js("window.onPair && onPair(" + JSONObject.quote(st) + "," + JSONObject.quote(detail) + ")");
                        }
                    });
                    if (ok) runOnUiThread(new Runnable() {
                        @Override
                        public void run() {
                            web.postDelayed(new Runnable() { @Override public void run() { openHome(); } }, 900);
                        }
                    });
                }
            }).start();
        }

        @JavascriptInterface
        public void forget() {
            Conn.forget(MainActivity.this);
            runOnUiThread(new Runnable() { @Override public void run() { web.loadUrl(CONNECT); } });
        }

        @JavascriptInterface
        public void retry() {
            runOnUiThread(new Runnable() { @Override public void run() { openHome(); } });
        }

        @JavascriptInterface
        public String problem() { return Conn.problem; }

        @JavascriptInterface
        public void prefetchArt(String json) {
            try {
                org.json.JSONArray a = new org.json.JSONArray(json);
                java.util.List<String> l = new java.util.ArrayList<>();
                for (int i = 0; i < a.length(); i++) l.add(a.getString(i));
                LocalProxy.get(MainActivity.this).prefetch(l);
            } catch (Exception ignored) { }
        }

        @JavascriptInterface
        public boolean online() { return !Conn.base(MainActivity.this).isEmpty(); }

        /** Is the PC reachable again? (used by the offline copy) - answers through onRecheck(true/false) */
        @JavascriptInterface
        public void recheck() {
            new Thread(new Runnable() {
                @Override
                public void run() {
                    String b = Conn.pick(MainActivity.this);
                    js("window.onRecheck && onRecheck(" + (b != null) + ")");
                }
            }).start();
        }

        // ---- small caches: the library list, playlists/pins, and the page itself (for offline use)
        @JavascriptInterface
        public String cacheGet(String name) {
            try {
                File f = new File(getFilesDir(), "cache_" + name.replaceAll("\\W", "") + ".json");
                if (!f.isFile()) return "";
                return Conn.read(new FileInputStream(f));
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

        @JavascriptInterface
        public void saveOfflinePage(String html) {
            try {
                File f = offlinePage();
                f.getParentFile().mkdirs();
                FileOutputStream o = new FileOutputStream(f);
                o.write(html.getBytes("UTF-8"));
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

        // ---- downloads
        @JavascriptInterface public void download(String json) { Downloader.get(MainActivity.this).add(json); }
        @JavascriptInterface public void removeDownloads(String json) { Downloader.get(MainActivity.this).remove(json); }
        @JavascriptInterface public void cancelDownloads() { Downloader.get(MainActivity.this).cancelAll(); }
        @JavascriptInterface public String downloads() { return Downloader.get(MainActivity.this).state(); }
        @JavascriptInterface public String localPath(String id) { return Downloader.get(MainActivity.this).localPath(id); }
        @JavascriptInterface public String localArt(String al) { return Downloader.get(MainActivity.this).localArt(al); }
        @JavascriptInterface public String localLyrics(String id) { return Downloader.get(MainActivity.this).localLyrics(id); }
        @JavascriptInterface public void setWifiOnly(boolean on) { Downloader.get(MainActivity.this).setWifiOnly(on); }
        @JavascriptInterface public boolean wifiOnly() { return Downloader.get(MainActivity.this).wifiOnly; }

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
                v.vibrate(VibrationEffect.createOneShot(Math.max(5, ms), 60));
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
                        getWindow().setStatusBarColor(Color.rgb(Color.red(col) / 6 + 6, Color.green(col) / 6 + 6, Color.blue(col) / 6 + 8));
                    } catch (Exception ignored) { }
                }
            });
        }

        @JavascriptInterface
        public void installUpdate() {
            Updater.installNow(MainActivity.this);
        }
    }

    /** Download the new app from the PC, then open Android's installer ("Update" is all that's left). */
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
