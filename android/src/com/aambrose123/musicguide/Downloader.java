package com.aambrose123.musicguide;

import android.content.Context;
import android.net.ConnectivityManager;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.ArrayDeque;
import java.util.Iterator;

/**
 * Saves songs (plus their cover and lyrics) on the phone, one at a time in the background, so they play with no
 * signal at all. Files live in the app's own storage and go away if the app is uninstalled.
 */
public class Downloader {
    static class Job { String id, path, ext, al, artPath, lyrPath, title; }

    static Downloader I;
    static synchronized Downloader get(Context c) {
        if (I == null) I = new Downloader(c.getApplicationContext());
        return I;
    }

    final Context ctx;
    final File dir, artDir, lyrDir, indexFile;
    JSONObject index;                    // id -> {f: file name, b: bytes, al: album id}
    final ArrayDeque<Job> queue = new ArrayDeque<>();
    volatile String current = null;
    volatile int pct = 0;
    volatile String lastError = null;
    boolean wifiOnly = true;
    Runnable listener;
    Thread worker;

    Downloader(Context c) {
        ctx = c;
        File base = c.getExternalFilesDir(null);
        if (base == null) base = c.getFilesDir();
        dir = new File(base, "music");
        artDir = new File(base, "art");
        lyrDir = new File(base, "lyrics");
        dir.mkdirs(); artDir.mkdirs(); lyrDir.mkdirs();
        indexFile = new File(c.getFilesDir(), "downloads.json");
        try { index = new JSONObject(Conn.read(new java.io.FileInputStream(indexFile))); } catch (Exception e) { index = new JSONObject(); }
        wifiOnly = Conn.prefs(c).getBoolean("wifiOnly", true);
    }

    synchronized void saveIndex() {
        try {
            FileOutputStream o = new FileOutputStream(indexFile);
            o.write(index.toString().getBytes("UTF-8"));
            o.close();
        } catch (Exception ignored) {
        }
    }

    /** items: [{id, path (e.g. /audio/abc?tc=1&br=320), ext, al, art (path), lyrics (path), title}] - paths, not full URLs */
    synchronized void add(String json) {
        try {
            JSONArray a = new JSONArray(json);
            for (int i = 0; i < a.length(); i++) {
                JSONObject o = a.getJSONObject(i);
                String id = o.getString("id");
                if (index.has(id) || id.equals(current)) continue;
                boolean dup = false;
                for (Job j : queue) if (j.id.equals(id)) { dup = true; break; }
                if (dup) continue;
                Job j = new Job();
                j.id = id; j.path = o.getString("path"); j.ext = o.optString("ext", "mp3"); j.al = o.optString("al");
                j.artPath = o.optString("art"); j.lyrPath = o.optString("lyrics"); j.title = o.optString("title");
                queue.add(j);
            }
        } catch (Exception ignored) {
        }
        lastError = null;
        start();
        changed();
    }

    synchronized void remove(String json) {
        try {
            JSONArray a = new JSONArray(json);
            for (int i = 0; i < a.length(); i++) {
                String id = a.getString(i);
                for (Iterator<Job> it = queue.iterator(); it.hasNext(); ) if (it.next().id.equals(id)) it.remove();
                JSONObject e = index.optJSONObject(id);
                if (e != null) {
                    new File(dir, e.optString("f")).delete();
                    new File(lyrDir, id + ".json").delete();
                    index.remove(id);
                }
            }
            saveIndex();
        } catch (Exception ignored) {
        }
        changed();
    }

    synchronized void cancelAll() { queue.clear(); changed(); }

    void setWifiOnly(boolean on) {
        wifiOnly = on;
        Conn.prefs(ctx).edit().putBoolean("wifiOnly", on).apply();
        start();
    }

    String localPath(String id) {
        JSONObject e = index.optJSONObject(id);
        if (e == null) return "";
        File f = new File(dir, e.optString("f"));
        return f.isFile() ? f.getAbsolutePath() : "";
    }

    String localArt(String al) {
        File f = new File(artDir, al + ".jpg");
        return f.isFile() ? "file://" + f.getAbsolutePath() : "";
    }

    String localLyrics(String id) {
        try { return Conn.read(new java.io.FileInputStream(new File(lyrDir, id + ".json"))); } catch (Exception e) { return ""; }
    }

    synchronized String state() {
        JSONObject o = new JSONObject();
        try {
            JSONObject done = new JSONObject();
            long total = 0;
            for (Iterator<String> it = index.keys(); it.hasNext(); ) {
                String k = it.next();
                long b = index.getJSONObject(k).optLong("b");
                done.put(k, b);
                total += b;
            }
            o.put("done", done);
            o.put("bytes", total);
            JSONArray q = new JSONArray();
            for (Job j : queue) q.put(j.id);
            o.put("queue", q);
            o.put("current", current == null ? JSONObject.NULL : current);
            o.put("pct", pct);
            o.put("waitingForWifi", wifiOnly && metered() && (current != null || !queue.isEmpty()));
            if (lastError != null) o.put("error", lastError);
            File base = ctx.getExternalFilesDir(null);
            if (base != null) o.put("free", base.getUsableSpace());
        } catch (Exception ignored) {
        }
        return o.toString();
    }

    boolean metered() {
        try {
            return ((ConnectivityManager) ctx.getSystemService(Context.CONNECTIVITY_SERVICE)).isActiveNetworkMetered();
        } catch (Exception e) { return false; }
    }

    synchronized void start() {
        if (worker != null && worker.isAlive()) { notifyAll(); return; }
        worker = new Thread(new Runnable() { @Override public void run() { loop(); } }, "downloads");
        worker.setPriority(Thread.MIN_PRIORITY);
        worker.start();
    }

    void loop() {
        while (true) {
            Job j;
            synchronized (this) {
                while (queue.isEmpty()) {
                    current = null;
                    changed();
                    try { wait(60000); } catch (InterruptedException e) { return; }
                    if (queue.isEmpty()) { worker = null; return; }
                }
                if (wifiOnly && metered()) {
                    changed();
                    try { wait(20000); } catch (InterruptedException e) { return; }
                    continue;
                }
                j = queue.peek();
                current = j.id;
                pct = 0;
            }
            changed();
            boolean ok = false;
            for (int attempt = 0; attempt < 3 && !ok; attempt++) {
                if (Conn.base(ctx).isEmpty() && Conn.pick(ctx) == null) { sleep(10000); continue; }
                ok = fetch(LocalProxy.url(ctx), j);
                if (!ok) sleep(2000);
            }
            synchronized (this) {
                queue.remove(j);
                if (!ok) lastError = "Couldn't download " + j.title;
                current = null;
            }
            changed();
        }
    }

    static void sleep(long ms) { try { Thread.sleep(ms); } catch (InterruptedException ignored) { } }

    String withKey(String base, String path) {
        return base + path + (path.contains("?") ? "&" : "?") + "k=" + Conn.enc(Conn.token(ctx));
    }

    boolean fetch(String base, Job j) {
        File tmp = new File(dir, j.id + ".part");
        String name = j.id + "." + j.ext;
        HttpURLConnection c = null;
        try {
            c = (HttpURLConnection) new URL(withKey(base, j.path)).openConnection();
            c.setConnectTimeout(10000);
            c.setReadTimeout(60000);
            if (c.getResponseCode() != 200) return false;
            long total = c.getContentLengthLong();
            InputStream in = c.getInputStream();
            FileOutputStream out = new FileOutputStream(tmp);
            byte[] b = new byte[65536];
            long got = 0;
            int n, lastPct = -1;
            while ((n = in.read(b)) > 0) {
                out.write(b, 0, n);
                got += n;
                if (total > 0) {
                    pct = (int) (got * 100 / total);
                    if (pct / 10 != lastPct / 10) { lastPct = pct; changed(); }
                }
            }
            out.close();
            in.close();
            if (got < 1000) { tmp.delete(); return false; }
            File f = new File(dir, name);
            f.delete();
            if (!tmp.renameTo(f)) return false;
            synchronized (this) {
                index.put(j.id, new JSONObject().put("f", name).put("b", got).put("al", j.al));
                saveIndex();
            }
        } catch (Exception e) {
            tmp.delete();
            return false;
        } finally {
            if (c != null) c.disconnect();
        }
        // the cover and lyrics are nice-to-haves: never fail the song for them
        try {
            File art = new File(artDir, j.al + ".jpg");
            if (!j.al.isEmpty() && !art.isFile() && !j.artPath.isEmpty()) saveTo(withKey(base, j.artPath), art);
            File lyr = new File(lyrDir, j.id + ".json");
            if (!lyr.isFile() && !j.lyrPath.isEmpty()) saveTo(withKey(base, j.lyrPath), lyr);
        } catch (Exception ignored) {
        }
        return true;
    }

    static void saveTo(String url, File dest) throws Exception {
        HttpURLConnection c = (HttpURLConnection) new URL(url).openConnection();
        c.setConnectTimeout(8000);
        c.setReadTimeout(20000);
        if (c.getResponseCode() != 200) { c.disconnect(); return; }
        InputStream in = c.getInputStream();
        File tmp = new File(dest.getPath() + ".part");
        FileOutputStream out = new FileOutputStream(tmp);
        byte[] b = new byte[32768];
        int n;
        while ((n = in.read(b)) > 0) out.write(b, 0, n);
        out.close();
        in.close();
        c.disconnect();
        tmp.renameTo(dest);
    }

    long lastNotify;
    void changed() {
        long now = System.currentTimeMillis();
        if (now - lastNotify < 300) return;
        lastNotify = now;
        Runnable l = listener;
        if (l != null) l.run();
    }
}
