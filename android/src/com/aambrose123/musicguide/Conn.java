package com.aambrose123.musicguide;

import android.content.Context;
import android.content.SharedPreferences;
import android.net.ConnectivityManager;
import android.net.LinkAddress;
import android.net.LinkProperties;
import android.net.Network;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.Inet4Address;
import java.net.HttpURLConnection;
import java.net.URL;
import java.net.URLEncoder;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;

/**
 * How the phone reaches Music Guide on the PC: at home straight over the Wi-Fi, away from home through the PC's
 * private web link (Tailscale Funnel). The phone keeps both and uses whichever answers - home first, it's faster.
 */
public class Conn {
    static final int PORT = 48721;

    static SharedPreferences prefs(Context c) {
        return c.getSharedPreferences("mg", Context.MODE_PRIVATE);
    }

    static String token(Context c) { return prefs(c).getString("token", ""); }
    static boolean paired(Context c) { return !token(c).isEmpty(); }

    static String enc(String s) {
        try { return URLEncoder.encode(s, "UTF-8"); } catch (Exception e) { return s; }
    }

    // ------------------------------------------------------------------ the PC's own certificate (away from home)
    static javax.net.ssl.SSLSocketFactory pinnedFactory;
    static String pinnedFor = "";

    static String hex(byte[] b) {
        StringBuilder s = new StringBuilder();
        for (byte x : b) s.append(String.format("%02x", x & 0xff));
        return s.toString();
    }

    /** Trusts exactly one certificate: the one this phone saw when it paired with the PC at home. */
    static synchronized javax.net.ssl.SSLSocketFactory pinned(final String fp) throws Exception {
        if (pinnedFactory != null && fp.equals(pinnedFor)) return pinnedFactory;
        javax.net.ssl.TrustManager tm = new javax.net.ssl.X509TrustManager() {
            @Override
            public void checkClientTrusted(java.security.cert.X509Certificate[] c, String a) throws java.security.cert.CertificateException {
                throw new java.security.cert.CertificateException("not used");
            }

            @Override
            public void checkServerTrusted(java.security.cert.X509Certificate[] c, String a) throws java.security.cert.CertificateException {
                if (fp == null || fp.isEmpty() || c == null || c.length == 0) throw new java.security.cert.CertificateException("no pin");
                try {
                    String got = hex(java.security.MessageDigest.getInstance("SHA-256").digest(c[0].getEncoded()));
                    if (!got.equalsIgnoreCase(fp)) throw new java.security.cert.CertificateException("not your PC");
                } catch (java.security.NoSuchAlgorithmException e) {
                    throw new java.security.cert.CertificateException(e);
                }
            }

            @Override
            public java.security.cert.X509Certificate[] getAcceptedIssuers() { return new java.security.cert.X509Certificate[0]; }
        };
        javax.net.ssl.SSLContext sc = javax.net.ssl.SSLContext.getInstance("TLS");
        sc.init(null, new javax.net.ssl.TrustManager[]{tm}, null);
        pinnedFactory = sc.getSocketFactory();
        pinnedFor = fp;
        return pinnedFactory;
    }

    /** A connection to the PC: plain on the home Wi-Fi, encrypted and pinned to the PC's certificate away from home. */
    static HttpURLConnection open(Context c, String url, int timeoutMs) throws Exception {
        HttpURLConnection h = (HttpURLConnection) new URL(url).openConnection();
        if (h instanceof javax.net.ssl.HttpsURLConnection) {
            javax.net.ssl.HttpsURLConnection s = (javax.net.ssl.HttpsURLConnection) h;
            s.setSSLSocketFactory(pinned(c == null ? "" : prefs(c).getString("fp", "")));
            s.setHostnameVerifier(new javax.net.ssl.HostnameVerifier() {
                @Override public boolean verify(String host, javax.net.ssl.SSLSession ss) { return true; }   // the pin above is the check
            });
        }
        h.setConnectTimeout(timeoutMs);
        h.setUseCaches(false);
        return h;
    }

    // ------------------------------------------------------------------ tiny HTTP helpers
    static String get(String url, int timeoutMs) { return get(null, url, timeoutMs); }

    static volatile String problem = "";

    static String host(String url) {
        return url.replaceAll("^https?://", "").replaceAll("/.*$", "");
    }

    static String get(Context ctx, String url, int timeoutMs) {
        HttpURLConnection c = null;
        try {
            c = open(ctx, url, timeoutMs);
            c.setReadTimeout(timeoutMs + 2000);
            c.setUseCaches(false);
            int code = c.getResponseCode();
            if (code != 200) { note(url, "answered " + code); return null; }
            return read(c.getInputStream());
        } catch (Exception e) {
            note(url, e.getClass().getSimpleName() + (e.getMessage() == null ? "" : ": " + e.getMessage()));
            return null;
        } finally {
            if (c != null) c.disconnect();
        }
    }

    static String post(String url, String json, int timeoutMs) {
        HttpURLConnection c = null;
        try {
            c = (HttpURLConnection) new URL(url).openConnection();
            c.setConnectTimeout(timeoutMs);
            c.setReadTimeout(timeoutMs + 2000);
            c.setDoOutput(true);
            c.setRequestProperty("Content-Type", "application/json");
            OutputStream o = c.getOutputStream();
            o.write(json.getBytes("UTF-8"));
            o.close();
            InputStream in = c.getResponseCode() < 400 ? c.getInputStream() : c.getErrorStream();
            return in == null ? null : read(in);
        } catch (Exception e) {
            return null;
        } finally {
            if (c != null) c.disconnect();
        }
    }

    static String read(InputStream in) throws Exception {
        ByteArrayOutputStream bo = new ByteArrayOutputStream();
        byte[] b = new byte[8192];
        int n;
        while ((n = in.read(b)) > 0) bo.write(b, 0, n);
        in.close();
        return bo.toString("UTF-8");
    }

    // ------------------------------------------------------------------ which address to use right now
    static List<String> candidates(final Context c) {
        List<String> out = new ArrayList<>();
        try {
            JSONArray lan = new JSONArray(prefs(c).getString("lan", "[]"));
            for (int i = 0; i < lan.length(); i++) out.add("http://" + lan.getString(i));
        } catch (Exception ignored) {
        }
        return out;
    }

    static synchronized void note(String url, String what) {
        String h = host(url);
        String line = h + " - " + what;
        if (problem.contains(h + " - ")) problem = problem.replaceAll("(?m)^" + java.util.regex.Pattern.quote(h) + " - .*$", java.util.regex.Matcher.quoteReplacement(line));
        else problem = problem.isEmpty() ? line : problem + "\n" + line;
    }

    static boolean works(Context ctx, String base, String token, int timeoutMs) {
        String r = get(ctx, base + "/api/ping?k=" + enc(token), timeoutMs);
        if (r == null) return false;
        try {
            JSONObject o = new JSONObject(r);
            if (!o.optBoolean("paired")) note(base, "this phone isn't paired with it any more");
            return "Music Guide".equals(o.optString("app")) && o.optBoolean("paired");
        } catch (Exception e) {
            return false;
        }
    }

    /** The address that works now (home Wi-Fi first, then the away link), or null. */
    static String pick(final Context c) {
        final String tok = token(c);
        if (tok.isEmpty()) return null;
        problem = "";
        List<String> lan = candidates(c);
        if (!lan.isEmpty()) {
            ExecutorService ex = Executors.newFixedThreadPool(Math.min(4, lan.size()));
            List<Future<Boolean>> fs = new ArrayList<>();
            for (final String b : lan) fs.add(ex.submit(new java.util.concurrent.Callable<Boolean>() {
                @Override public Boolean call() { return works(c, b, tok, 1500); }
            }));
            try {
                for (int i = 0; i < lan.size(); i++) {
                    if (fs.get(i).get(4, TimeUnit.SECONDS)) { remember(c, lan.get(i)); ex.shutdownNow(); return lan.get(i); }
                }
            } catch (Exception ignored) {
            }
            ex.shutdownNow();
        }
        String away = prefs(c).getString("away", "");
        if (!away.isEmpty() && works(c, away, tok, 8000)) { remember(c, away); return away; }
        return null;
    }

    static void remember(Context c, String base) {
        prefs(c).edit().putString("base", base).apply();
    }

    static String base(Context c) { return prefs(c).getString("base", ""); }

    /** Ask the PC for its current home and away addresses (they can change). */
    static void refresh(Context c, String base) {
        String r = get(c, base + "/api/phone/info?k=" + enc(token(c)), 6000);
        if (r == null) return;
        try {
            save(c, new JSONObject(r), base.startsWith("http://") ? base.substring(7) : null);
        } catch (Exception ignored) {
        }
    }

    static void save(Context c, JSONObject o, String alsoLan) throws Exception {
        JSONArray lan = new JSONArray();
        if (alsoLan != null) lan.put(alsoLan);
        JSONArray l = o.optJSONArray("lan");
        int port = o.optInt("port", PORT);
        if (l != null) for (int i = 0; i < l.length(); i++) {
            String hp = l.getString(i) + ":" + port;
            if (!hp.equals(alsoLan)) lan.put(hp);
        }
        SharedPreferences.Editor e = prefs(c).edit().putString("lan", lan.toString());
        if (o.has("name")) e.putString("pc", o.optString("name"));
        String away = o.optString("away", "");
        if (!away.isEmpty() && !"null".equals(away)) e.putString("away", away);
        else if (o.has("away")) e.remove("away");
        if (o.has("token")) e.putString("token", o.getString("token"));
        String fp = o.optString("fp", "");
        if (!fp.isEmpty()) e.putString("fp", fp);
        e.apply();
    }

    static void forget(Context c) {
        prefs(c).edit().remove("token").remove("lan").remove("away").remove("base").remove("pc").remove("fp").apply();
    }

    // ------------------------------------------------------------------ finding the PC on the Wi-Fi
    /** This phone's IPv4 address and prefix on the current network, e.g. {192.168.1.23, 24}. */
    static Object[] myNet(Context c) {
        try {
            ConnectivityManager cm = (ConnectivityManager) c.getSystemService(Context.CONNECTIVITY_SERVICE);
            Network n = cm.getActiveNetwork();
            LinkProperties lp = cm.getLinkProperties(n);
            if (lp == null) return null;
            for (LinkAddress la : lp.getLinkAddresses())
                if (la.getAddress() instanceof Inet4Address && !la.getAddress().isLoopbackAddress())
                    return new Object[]{la.getAddress().getHostAddress(), la.getPrefixLength()};
        } catch (Exception ignored) {
        }
        return null;
    }

    /** Music Guide PCs on this Wi-Fi: asks every address nearby (takes a few seconds). */
    static JSONArray sweep(Context c) {
        final JSONArray found = new JSONArray();
        Object[] me = myNet(c);
        if (me == null) return found;
        String ip = (String) me[0];
        String[] p = ip.split("\\.");
        if (p.length != 4) return found;
        String net = p[0] + "." + p[1] + "." + p[2] + ".";
        ExecutorService ex = Executors.newFixedThreadPool(48);
        List<Future<?>> fs = new ArrayList<>();
        for (int i = 1; i < 255; i++) {
            final String host = net + i;
            if (host.equals(ip)) continue;
            fs.add(ex.submit(new Runnable() { @Override public void run() {
                String r = get("http://" + host + ":" + PORT + "/api/ping", 900);
                if (r == null) return;
                try {
                    JSONObject o = new JSONObject(r);
                    if (!"Music Guide".equals(o.optString("app"))) return;
                    JSONObject f = new JSONObject().put("ip", host).put("name", o.optString("name", host));
                    synchronized (found) { found.put(f); }
                } catch (Exception ignored) {
                }
            } }));
        }
        for (Future<?> f : fs) {
            try { f.get(6, TimeUnit.SECONDS); } catch (Exception ignored) { }
        }
        ex.shutdownNow();
        return found;
    }

    /** Ask the PC to let this phone in; the person clicks Allow on the PC. Reports progress through cb. */
    interface Progress { void on(String state, String detail); }

    static boolean pair(Context c, String host, String device, Progress cb) {
        String hp = host.contains(":") ? host : host + ":" + PORT;
        String base = "http://" + hp;
        String r = post(base + "/api/pair/request", new JSONObject() {{
            try { put("device", device); } catch (Exception ignored) { }
        }}.toString(), 5000);
        if (r == null) { cb.on("unreachable", hp); return false; }
        String id, secret;
        try {
            JSONObject o = new JSONObject(r);
            if (o.has("error")) { cb.on("error", o.optString("error")); return false; }
            id = o.getString("id");
            secret = o.getString("secret");
            cb.on("waiting", o.optBoolean("window", true) ? "" : "closed");
        } catch (Exception e) {
            cb.on("error", "That isn't Music Guide");
            return false;
        }
        long end = System.currentTimeMillis() + 3 * 60 * 1000;
        while (System.currentTimeMillis() < end) {
            try { Thread.sleep(1000); } catch (InterruptedException e) { return false; }
            String s = get(base + "/api/pair/status?id=" + enc(id) + "&secret=" + enc(secret), 4000);
            if (s == null) continue;
            try {
                JSONObject o = new JSONObject(s);
                String st = o.optString("state");
                if ("allowed".equals(st)) {
                    save(c, o, hp);
                    remember(c, base);
                    cb.on("allowed", o.optString("name"));
                    return true;
                }
                if ("denied".equals(st) || "gone".equals(st)) { cb.on("denied", ""); return false; }
                cb.on("waiting", o.optBoolean("window", true) ? "" : "closed");
            } catch (Exception ignored) {
            }
        }
        cb.on("timeout", "");
        return false;
    }
}
