package com.aambrose123.musicguide;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageInstaller;
import android.os.Build;

import org.json.JSONObject;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;

/**
 * Keeps the app up to date by itself. Your PC always has the newest app (it comes with Music Guide), so the phone
 * checks it now and then, quietly downloads a newer version, and installs it the next time you're not using the
 * app and nothing is playing - so an update never cuts a song off or closes the app in your hands.
 * After the first update Android lets the app update itself without asking; until then it asks once.
 */
public class Updater extends BroadcastReceiver {
    static final String ACTION = "com.aambrose123.musicguide.INSTALLED";
    static volatile boolean busy = false, installing = false;
    static volatile long lastCheck = 0;
    static volatile int readyCode = 0;            // a downloaded update waiting to be installed
    static volatile Intent needsTap = null;      // Android wants a tap to install it
    static volatile boolean visible = false;     // the app is on screen

    static File apk(Context c) { return new File(c.getCacheDir(), "update.apk"); }

    static long myCode(Context c) {
        try { return c.getPackageManager().getPackageInfo(c.getPackageName(), 0).getLongVersionCode(); } catch (Exception e) { return 0; }
    }

    /** Look for a newer app on the PC (at most every 10 minutes unless asked), and get it ready. */
    static void check(final Context ctx, final boolean now) {
        final Context c = ctx.getApplicationContext();
        if (busy || Conn.token(c).isEmpty()) return;
        if (!now && System.currentTimeMillis() - lastCheck < 10 * 60 * 1000) { maybeInstall(c); return; }
        busy = true;
        new Thread(new Runnable() {
            @Override
            public void run() {
                try {
                    lastCheck = System.currentTimeMillis();
                    String base = Conn.base(c);
                    if (base.isEmpty()) base = Conn.pick(c);
                    if (base == null || base.isEmpty()) return;
                    String r = Conn.get(c, base + "/phone/apk_version?k=" + Conn.enc(Conn.token(c)), 8000);
                    if (r == null) return;
                    int code = new JSONObject(r).optInt("code");
                    if (code <= myCode(c)) { readyCode = 0; return; }
                    if (readyCode != code || !apk(c).isFile()) {
                        if (!download(c, base, code)) return;
                    }
                    readyCode = code;
                } catch (Exception ignored) {
                } finally {
                    busy = false;
                }
                maybeInstall(c);
            }
        }, "update-check").start();
    }

    static boolean download(Context c, String base, int code) {
        File tmp = new File(c.getCacheDir(), "update.part");
        HttpURLConnection h = null;
        try {
            h = Conn.open(c, base + "/phone/MusicGuide.apk?k=" + Conn.enc(Conn.token(c)), 10000);
            h.setReadTimeout(60000);
            if (h.getResponseCode() != 200) return false;
            InputStream in = h.getInputStream();
            OutputStream out = new FileOutputStream(tmp);
            byte[] buf = new byte[65536];
            int n;
            long total = 0;
            while ((n = in.read(buf)) > 0) { out.write(buf, 0, n); total += n; }
            out.close();
            in.close();
            long want = h.getContentLengthLong();
            if (total < 10000 || (want > 0 && total != want)) { tmp.delete(); return false; }
            // make sure it really is a newer Music Guide signed with the same key before using it
            android.content.pm.PackageInfo pi = c.getPackageManager().getPackageArchiveInfo(tmp.getPath(), 0);
            if (pi == null || !c.getPackageName().equals(pi.packageName) || pi.getLongVersionCode() <= myCode(c)) { tmp.delete(); return false; }
            File dst = apk(c);
            dst.delete();
            return tmp.renameTo(dst);
        } catch (Exception e) {
            tmp.delete();
            return false;
        } finally {
            if (h != null) h.disconnect();
        }
    }

    static boolean playing(Context c) {
        Player p = Player.I;
        return p != null && (p.isPlaying() || p.wantPlay);
    }

    /** Install a waiting update if now is a good moment: app not on screen and no music playing. */
    static void maybeInstall(Context c) {
        if (readyCode == 0 || installing || visible || playing(c)) return;
        install(c.getApplicationContext());
    }

    /** The "Update" button: install now (the app closes; open it again afterwards). */
    static void installNow(final MainActivity a) {
        if (needsTap != null) {
            try { a.startActivity(needsTap); return; } catch (Exception ignored) { }
        }
        if (readyCode != 0 && apk(a).isFile()) { install(a.getApplicationContext()); return; }
        a.js("window.toast && toast('Getting the update…')");
        lastCheck = 0;
        new Thread(new Runnable() {
            @Override
            public void run() {
                check(a, true);
                for (int i = 0; i < 120 && busy; i++) {
                    try { Thread.sleep(500); } catch (InterruptedException e) { return; }
                }
                if (readyCode != 0) install(a.getApplicationContext());
                else a.js("window.toast && toast('You have the newest version')");
            }
        }).start();
    }

    static synchronized void install(Context c) {
        if (installing) return;
        installing = true;
        try {
            PackageInstaller pi = c.getPackageManager().getPackageInstaller();
            PackageInstaller.SessionParams sp = new PackageInstaller.SessionParams(PackageInstaller.SessionParams.MODE_FULL_INSTALL);
            sp.setAppPackageName(c.getPackageName());
            if (Build.VERSION.SDK_INT >= 31) sp.setRequireUserAction(PackageInstaller.SessionParams.USER_ACTION_NOT_REQUIRED);
            int id = pi.createSession(sp);
            PackageInstaller.Session s = pi.openSession(id);
            File f = apk(c);
            InputStream in = new FileInputStream(f);
            OutputStream out = s.openWrite("MusicGuide.apk", 0, f.length());
            byte[] buf = new byte[65536];
            int n;
            while ((n = in.read(buf)) > 0) out.write(buf, 0, n);
            s.fsync(out);
            out.close();
            in.close();
            Intent done = new Intent(ACTION).setPackage(c.getPackageName());
            int flags = PendingIntent.FLAG_UPDATE_CURRENT | (Build.VERSION.SDK_INT >= 31 ? PendingIntent.FLAG_MUTABLE : 0);
            s.commit(PendingIntent.getBroadcast(c, 7, done, flags).getIntentSender());
            s.close();
        } catch (Exception e) {
            installing = false;
        }
    }

    /** Android reporting back on the install. */
    @Override
    public void onReceive(Context c, Intent i) {
        installing = false;
        int st = i.getIntExtra(PackageInstaller.EXTRA_STATUS, PackageInstaller.STATUS_FAILURE);
        if (st == PackageInstaller.STATUS_PENDING_USER_ACTION) {
            Intent confirm = i.getParcelableExtra(Intent.EXTRA_INTENT);
            if (confirm == null) return;
            confirm.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            needsTap = confirm;
            if (visible) {
                try { c.startActivity(confirm); return; } catch (Exception ignored) { }
            }
            Updater.note(c, "Music Guide update ready", "Tap to install the new version",
                    PendingIntent.getActivity(c, 8, confirm, PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE));
        } else if (st == PackageInstaller.STATUS_SUCCESS) {
            apk(c).delete();
            readyCode = 0;
            needsTap = null;
        } else {
            needsTap = null;                          // try again at the next good moment
        }
    }

    static void note(Context c, String title, String text, PendingIntent tap) {
        try {
            NotificationManager nm = (NotificationManager) c.getSystemService(Context.NOTIFICATION_SERVICE);
            nm.createNotificationChannel(new NotificationChannel("updates", "App updates", NotificationManager.IMPORTANCE_DEFAULT));
            Notification n = new Notification.Builder(c, "updates").setSmallIcon(android.R.drawable.stat_sys_download_done)
                    .setContentTitle(title).setContentText(text).setContentIntent(tap).setAutoCancel(true).build();
            nm.notify(77, n);
        } catch (Exception ignored) { }
    }

    /** After an update: a quiet note so you know it happened. */
    public static class Replaced extends BroadcastReceiver {
        @Override
        public void onReceive(Context c, Intent i) {
            Intent open = new Intent(c, MainActivity.class).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            String v = "?";
            try { v = c.getPackageManager().getPackageInfo(c.getPackageName(), 0).versionName; } catch (Exception ignored) { }
            Updater.note(c, "Music Guide updated", "Now on version " + v,
                    PendingIntent.getActivity(c, 9, open, PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE));
        }
    }
}
