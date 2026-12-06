package com.aambrose123.musicguide;

import android.app.NotificationManager;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.os.Build;
import android.os.IBinder;

/** Keeps the app alive while music plays and shows the "now playing" notification with its buttons. */
public class PlayerService extends Service {
    static PlayerService I;
    static final int ID = 7;
    boolean foreground;

    @Override
    public void onCreate() {
        super.onCreate();
        I = this;
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        Player p = Player.get(this);
        String a = intent != null ? intent.getAction() : null;
        goForeground(p);                                   // must happen right away on Android 8+
        if ("toggle".equals(a)) p.toggle();
        else if ("next".equals(a)) p.next();
        else if ("prev".equals(a)) p.prev();
        else if ("stop".equals(a)) { p.pause(); stopForeground(true); foreground = false; stopSelf(); return START_NOT_STICKY; }
        refresh();
        return START_NOT_STICKY;
    }

    void goForeground(Player p) {
        try {
            if (Build.VERSION.SDK_INT >= 29)
                startForeground(ID, p.buildNotification(), ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK);
            else startForeground(ID, p.buildNotification());
            foreground = true;
        } catch (Exception ignored) {
        }
    }

    /** Redraw the notification; while paused it can be swiped away. */
    void refresh() {
        Player p = Player.get(this);
        boolean playing = p.isPlaying() || p.wantPlay;
        NotificationManager nm = (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
        if (playing && !foreground) goForeground(p);
        else if (!playing && foreground) {
            if (Build.VERSION.SDK_INT >= 24) stopForeground(STOP_FOREGROUND_DETACH);
            else stopForeground(false);
            foreground = false;
        }
        try { nm.notify(ID, p.buildNotification()); } catch (Exception ignored) { }
    }

    @Override
    public void onTaskRemoved(Intent rootIntent) {
        Player p = Player.get(this);
        if (!p.isPlaying()) { stopForeground(true); stopSelf(); }    // app swiped away while paused: tidy up
    }

    @Override
    public void onDestroy() {
        I = null;
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }
}
