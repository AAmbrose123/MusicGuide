package com.aambrose123.musicguide;

import android.content.Context;

import java.io.BufferedInputStream;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * A tiny relay inside the app (only reachable from this phone). The screens, the player and downloads all talk to
 * http://127.0.0.1:48730, and the relay passes each request on to the PC - straight over the home Wi-Fi, or through
 * the PC's encrypted away-from-home door (only trusting the PC's own certificate). If the PC stops answering
 * (you left home, or got back), it finds the right way again and carries on.
 */
public class LocalProxy {
    static final int PREFERRED_PORT = 48730;
    static LocalProxy I;
    final Context ctx;
    ServerSocket server;
    final ExecutorService pool = Executors.newCachedThreadPool();

    static synchronized LocalProxy get(Context c) {
        if (I == null) I = new LocalProxy(c.getApplicationContext());
        return I;
    }

    /** Where the app's own pages and player should send requests. */
    static String url(Context c) {
        return "http://127.0.0.1:" + get(c).server.getLocalPort();
    }

    LocalProxy(Context c) {
        ctx = c;
        InetAddress lo;
        try {
            lo = InetAddress.getByAddress(new byte[]{127, 0, 0, 1});   // not getLoopbackAddress(): on Android that's ::1
        } catch (Exception e) {
            lo = InetAddress.getLoopbackAddress();
        }
        try {
            server = new ServerSocket(PREFERRED_PORT, 50, lo);       // same port each time: the pages keep their settings
        } catch (Exception e) {
            try { server = new ServerSocket(0, 50, lo); } catch (Exception e2) { throw new RuntimeException(e2); }
        }
        Thread t = new Thread(new Runnable() {
            @Override
            public void run() {
                while (true) {
                    try {
                        final Socket s = server.accept();
                        pool.execute(new Runnable() { @Override public void run() { handle(s); } });
                    } catch (Exception e) {
                        if (server.isClosed()) return;
                    }
                }
            }
        }, "relay");
        t.setDaemon(true);
        t.start();
    }

    static String readLine(InputStream in) throws Exception {
        ByteArrayOutputStream b = new ByteArrayOutputStream();
        int c;
        while ((c = in.read()) >= 0) {
            if (c == '\n') break;
            if (c != '\r') b.write(c);
        }
        if (c < 0 && b.size() == 0) return null;
        return b.toString("ISO-8859-1");
    }

    void handle(Socket s) {
        HttpURLConnection c = null;
        try {
            s.setSoTimeout(60000);
            InputStream in = new BufferedInputStream(s.getInputStream());
            OutputStream out = s.getOutputStream();
            String first = readLine(in);
            if (first == null) { s.close(); return; }
            String[] parts = first.split(" ");
            if (parts.length < 2) { s.close(); return; }
            String method = parts[0], path = parts[1];
            java.util.LinkedHashMap<String, String> hdr = new java.util.LinkedHashMap<>();
            String line;
            while ((line = readLine(in)) != null && !line.isEmpty()) {
                int i = line.indexOf(':');
                if (i > 0) hdr.put(line.substring(0, i).trim().toLowerCase(), line.substring(i + 1).trim());
            }
            if ("GET".equals(method) && path.startsWith("/art/")) {      // covers and photos: from the phone's own store
                byte[] img = art(path, hdr);
                if (img != null) {
                    out.write(("HTTP/1.1 200 OK\r\nContent-Type: " + (img.length > 3 && (img[0] & 0xff) == 0x89 ? "image/png" : "image/jpeg")
                            + "\r\nContent-Length: " + img.length + "\r\nCache-Control: max-age=31536000\r\nConnection: close\r\n\r\n").getBytes("ISO-8859-1"));
                    out.write(img);
                } else {
                    out.write("HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n".getBytes("ISO-8859-1"));
                }
                out.flush();
                return;
            }
            byte[] body = null;
            if (hdr.containsKey("content-length")) {
                int n = Integer.parseInt(hdr.get("content-length"));
                body = new byte[n];
                int got = 0;
                while (got < n) {
                    int r = in.read(body, got, n - got);
                    if (r < 0) break;
                    got += r;
                }
            }
            for (int attempt = 0; attempt < 2 && c == null; attempt++) {
                String base = attempt == 0 ? Conn.base(ctx) : Conn.pick(ctx);
                if (base == null || base.isEmpty()) {
                    if (attempt == 0) continue;
                    break;
                }
                c = forward(base, method, path, hdr, body);
            }
            if (c == null) {
                byte[] msg = "{\"error\":\"Can't reach your PC\"}".getBytes("UTF-8");
                out.write(("HTTP/1.1 502 Bad Gateway\r\nContent-Type: application/json\r\nContent-Length: " + msg.length
                        + "\r\nConnection: close\r\n\r\n").getBytes("ISO-8859-1"));
                out.write(msg);
                out.flush();
                s.close();
                return;
            }
            int code = c.getResponseCode();
            StringBuilder h = new StringBuilder("HTTP/1.1 ").append(code).append(" ").append(c.getResponseMessage() == null ? "OK" : c.getResponseMessage()).append("\r\n");
            for (Map.Entry<String, List<String>> e : c.getHeaderFields().entrySet()) {
                String k = e.getKey();
                if (k == null) continue;
                String kl = k.toLowerCase();
                if (kl.equals("connection") || kl.equals("keep-alive") || kl.equals("transfer-encoding")) continue;
                for (String v : e.getValue()) h.append(k).append(": ").append(v).append("\r\n");
            }
            h.append("Connection: close\r\n\r\n");
            out.write(h.toString().getBytes("ISO-8859-1"));
            if (!"HEAD".equals(method)) {
                InputStream up = code >= 400 ? c.getErrorStream() : c.getInputStream();
                if (up != null) {
                    byte[] buf = new byte[65536];
                    int n;
                    while ((n = up.read(buf)) > 0) out.write(buf, 0, n);
                    up.close();
                }
            }
            out.flush();
            c = null;                                  // finished cleanly: the connection to the PC stays open for the next request
        } catch (Exception ignored) {
        } finally {
            try { s.close(); } catch (Exception ignored) { }
            if (c != null) c.disconnect();             // the player jumped elsewhere: stop the old stream from the PC too
        }
    }

    // ------------------------------------------------------------------ pictures, kept on the phone
    // Covers and artist photos are saved the first time they're seen (and fetched ahead of time on Wi-Fi), so they show
    // up instantly afterwards - at home, away, or with a slow connection. Small sizes share one 300px copy.
    final java.util.Set<String> refreshing = java.util.Collections.synchronizedSet(new java.util.HashSet<String>());

    static String artKey(String path) {
        String p = path.replaceAll("([?&])(k|v)=[^&]*", "$1").replaceAll("[?&]+$", "").replace("?&", "?").replaceAll("&&+", "&");
        java.util.regex.Matcher m = java.util.regex.Pattern.compile("[?&]s=(\\d+)").matcher(p);
        int s = m.find() ? Integer.parseInt(m.group(1)) : 0;
        String base = p.replaceAll("\\?.*$", "");
        return base + "?s=" + (s > 0 && s <= 300 ? 300 : s);
    }

    File artFile(String key) {
        String h;
        try {
            byte[] d = java.security.MessageDigest.getInstance("SHA-1").digest(key.getBytes("UTF-8"));
            StringBuilder b = new StringBuilder();
            for (byte x : d) b.append(String.format("%02x", x & 0xff));
            h = b.toString();
        } catch (Exception e) {
            h = Integer.toHexString(key.hashCode());
        }
        File dir = new File(ctx.getCacheDir(), "art");
        dir.mkdirs();
        return new File(dir, h);
    }

    static byte[] readFile(File f) {
        try {
            java.io.FileInputStream in = new java.io.FileInputStream(f);
            byte[] b = new byte[(int) f.length()];
            int got = 0, n;
            while (got < b.length && (n = in.read(b, got, b.length - got)) > 0) got += n;
            in.close();
            return got == b.length ? b : null;
        } catch (Exception e) {
            return null;
        }
    }

    /** Get a picture from the PC and keep it; null if the PC has none. */
    byte[] fetchArt(String key, Map<String, String> hdr) {
        HttpURLConnection c = null;
        for (int attempt = 0; attempt < 2 && c == null; attempt++) {
            String base = attempt == 0 ? Conn.base(ctx) : Conn.pick(ctx);
            if (base == null || base.isEmpty()) continue;
            c = forward(base, "GET", key, hdr, null);
        }
        if (c == null) return null;
        try {
            if (c.getResponseCode() != 200) { c.getErrorStream(); return null; }
            InputStream up = c.getInputStream();
            ByteArrayOutputStream b = new ByteArrayOutputStream();
            byte[] buf = new byte[32768];
            int n;
            while ((n = up.read(buf)) > 0) b.write(buf, 0, n);
            up.close();
            byte[] img = b.toByteArray();
            if (img.length < 100) return null;
            File f = artFile(key), tmp = new File(f.getPath() + ".part");
            java.io.FileOutputStream o = new java.io.FileOutputStream(tmp);
            o.write(img);
            o.close();
            tmp.renameTo(f);
            return img;
        } catch (Exception e) {
            c.disconnect();
            return null;
        }
    }

    byte[] art(String path, final Map<String, String> hdr) {
        final String key = artKey(path);
        File f = artFile(key);
        if (f.isFile()) {
            byte[] b = readFile(f);
            if (b != null) {
                if (System.currentTimeMillis() - f.lastModified() > 7L * 86400000 && refreshing.add(key)) {   // a week old: check for a newer one quietly
                    pool.execute(new Runnable() { @Override public void run() { try { fetchArt(key, hdr); } finally { refreshing.remove(key); } } });
                }
                return b;
            }
        }
        if (!key.endsWith("?s=300")) {                  // a big picture we don't have yet: show the 300px one now, get the big one for next time
            final String small = key.replaceAll("\\?s=\\d+$", "?s=300");
            File sf = artFile(small);
            if (sf.isFile()) {
                byte[] b = readFile(sf);
                if (b != null) {
                    if (refreshing.add(key))
                        pool.execute(new Runnable() { @Override public void run() { try { fetchArt(key, hdr); } finally { refreshing.remove(key); } } });
                    return b;
                }
            }
        }
        Long miss = missing.get(key);
        if (miss != null && System.currentTimeMillis() - miss < 10 * 60000) return null;   // the PC had none a moment ago
        byte[] b = fetchArt(key, hdr);
        if (b == null) missing.put(key, System.currentTimeMillis());
        else missing.remove(key);
        return b;
    }

    final java.util.Map<String, Long> missing = new java.util.concurrent.ConcurrentHashMap<>();

    /** On Wi-Fi: get every cover and artist photo ahead of time, a few at once, so scrolling never waits. */
    static volatile boolean prefetching = false;

    void prefetch(final java.util.List<String> paths) {
        if (prefetching) return;
        prefetching = true;
        new Thread(new Runnable() {
            @Override
            public void run() {
                try {
                    final java.util.concurrent.atomic.AtomicInteger next = new java.util.concurrent.atomic.AtomicInteger();
                    Thread[] ts = new Thread[4];
                    for (int i = 0; i < ts.length; i++) {
                        ts[i] = new Thread(new Runnable() {
                            @Override
                            public void run() {
                                int i;
                                while ((i = next.getAndIncrement()) < paths.size()) {
                                    String key = artKey(paths.get(i));
                                    if (artFile(key).isFile()) continue;
                                    fetchArt(key, new java.util.HashMap<String, String>());
                                }
                            }
                        });
                        ts[i].start();
                    }
                    for (Thread t : ts) t.join();
                } catch (Exception ignored) {
                } finally {
                    prefetching = false;
                }
            }
        }, "art-prefetch").start();
    }

    /** Send one request on to the PC; null if the PC can't be reached that way. */
    HttpURLConnection forward(String base, String method, String path, Map<String, String> hdr, byte[] body) {
        try {
            HttpURLConnection c = Conn.open(ctx, base + path, 6000);
            c.setRequestMethod(method);
            c.setInstanceFollowRedirects(false);
            c.setReadTimeout(60000);
            for (String k : new String[]{"range", "accept", "accept-encoding", "content-type", "cookie", "if-none-match", "if-modified-since"}) {
                String v = hdr.get(k);
                if (v != null) c.setRequestProperty(k, v);
            }
            if (!hdr.containsKey("accept-encoding")) c.setRequestProperty("Accept-Encoding", "identity");
            c.setRequestProperty("X-Key", Conn.token(ctx));          // this phone's key, on every request
            if (body != null && body.length > 0) {
                c.setDoOutput(true);
                OutputStream o = c.getOutputStream();
                o.write(body);
                o.close();
            }
            c.getResponseCode();                                     // connects; throws if the PC isn't there
            return c;
        } catch (Exception e) {
            return null;
        }
    }
}
