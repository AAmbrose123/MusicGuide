package com.aambrose123.musicguide;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.SharedPreferences;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.media.AudioAttributes;
import android.media.AudioFocusRequest;
import android.media.AudioManager;
import android.media.MediaMetadata;
import android.media.MediaPlayer;
import android.media.session.MediaSession;
import android.media.session.PlaybackState;
import android.net.wifi.WifiManager;
import android.os.Build;
import android.os.Handler;
import android.os.Looper;
import android.os.PowerManager;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.ArrayList;
import java.util.List;

/**
 * The music player. Lives as long as the app process (the PlayerService keeps that alive while music plays),
 * so songs keep going with the screen off or the app closed. The page in the WebView only sends commands
 * and reads getState(); the lock screen, notification, headphones and Bluetooth buttons come in through the MediaSession.
 */
public class Player implements MediaPlayer.OnPreparedListener, MediaPlayer.OnCompletionListener, MediaPlayer.OnErrorListener {
    static class Item {
        String id, url, title, artist, album, art;     // url/art: paths on the PC (/audio/..), or a file on the phone
        boolean tc, local;
        double dur;
    }

    static Player I;
    static synchronized Player get(Context c) {
        if (I == null) I = new Player(c.getApplicationContext());
        return I;
    }

    final Context ctx;
    final Handler ui = new Handler(Looper.getMainLooper());
    final SharedPreferences prefs;
    final AudioManager am;
    final MediaSession session;
    List<Item> queue = new ArrayList<>();
    int idx = -1;
    MediaPlayer mp, next;
    int nextIdx = -1;
    boolean prepared, nextReady, wantPlay, resumeOnFocus;
    int seekAfter = 0, offset = 0, savedPos = 0;
    String repeat = "off", error = null;
    Runnable listener;
    Bitmap artBmp;
    String artFor;
    AudioFocusRequest focusReq;
    WifiManager.WifiLock wifiLock;
    boolean noisyRegistered;

    Player(Context c) {
        ctx = c;
        prefs = c.getSharedPreferences("mg", Context.MODE_PRIVATE);
        am = (AudioManager) c.getSystemService(Context.AUDIO_SERVICE);
        session = new MediaSession(c, "MusicGuide");
        session.setCallback(new MediaSession.Callback() {
            @Override public void onPlay() { play(); }
            @Override public void onPause() { pause(); }
            @Override public void onSkipToNext() { next(); }
            @Override public void onSkipToPrevious() { prev(); }
            @Override public void onSeekTo(long pos) { seek((int) pos); }
            @Override public void onStop() { pause(); }
        });
        Intent open = new Intent(c, MainActivity.class);
        session.setSessionActivity(PendingIntent.getActivity(c, 0, open, PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT));
        session.setActive(true);
        try {
            WifiManager wm = (WifiManager) c.getSystemService(Context.WIFI_SERVICE);
            wifiLock = wm.createWifiLock(WifiManager.WIFI_MODE_FULL_HIGH_PERF, "MusicGuide");
            wifiLock.setReferenceCounted(false);
        } catch (Exception ignored) {
        }
        restore();
    }

    // ------------------------------------------------------------------ queue
    static List<Item> parse(String json) {
        List<Item> out = new ArrayList<>();
        try {
            JSONArray a = new JSONArray(json);
            for (int i = 0; i < a.length(); i++) {
                JSONObject o = a.getJSONObject(i);
                Item it = new Item();
                it.id = o.optString("id");
                it.url = o.optString("url");
                it.tc = o.optBoolean("tc");
                it.local = o.optBoolean("local");
                it.title = o.optString("title");
                it.artist = o.optString("artist");
                it.album = o.optString("album");
                it.art = o.optString("art");
                it.dur = o.optDouble("dur", 0);
                out.add(it);
            }
        } catch (Exception ignored) {
        }
        return out;
    }

    static String toJson(List<Item> q) {
        JSONArray a = new JSONArray();
        try {
            for (Item it : q) {
                JSONObject o = new JSONObject();
                o.put("id", it.id); o.put("url", it.url); o.put("tc", it.tc); o.put("local", it.local); o.put("title", it.title);
                o.put("artist", it.artist); o.put("album", it.album); o.put("art", it.art); o.put("dur", it.dur);
                a.put(o);
            }
        } catch (Exception ignored) {
        }
        return a.toString();
    }

    synchronized void setQueue(String json, int i, int startMs, boolean autoplay) {
        queue = parse(json);
        playIndex(Math.max(0, Math.min(i, queue.size() - 1)), startMs, autoplay);
        persist();
    }

    synchronized void updateQueue(String json, int i) {
        Item cur = current();
        queue = parse(json);
        idx = Math.max(0, Math.min(i, queue.size() - 1));
        // the song playing now carries on; the "next song" we got ready may have changed
        if (cur != null && current() != null && !cur.id.equals(current().id)) {
            playIndex(idx, 0, isPlaying());
        } else {
            dropNext();
            prepareNext();
        }
        persist();
        changed();
    }

    Item current() {
        return idx >= 0 && idx < queue.size() ? queue.get(idx) : null;
    }

    // ------------------------------------------------------------------ playback
    /** Full address for a song: a file on the phone, or the PC (home Wi-Fi or away link - whichever works now). */
    String resolve(Item it, int startMs) {
        if (it.local) return it.url;
        if (Conn.base(ctx).isEmpty() && Conn.pick(ctx) == null) return null;
        String u = LocalProxy.url(ctx) + it.url + (it.url.contains("?") ? "&" : "?") + "k=" + Conn.enc(Conn.token(ctx));
        if (it.tc && startMs > 0) u += "&start=" + (startMs / 1000.0);
        return u;
    }

    String artUrl(Item it) {
        if (it.art == null || it.art.isEmpty()) return null;
        if (it.art.startsWith("file://")) return it.art;
        return LocalProxy.url(ctx) + it.art + (it.art.contains("?") ? "&" : "?") + "k=" + Conn.enc(Conn.token(ctx));
    }

    MediaPlayer newPlayer() {
        MediaPlayer p = new MediaPlayer();
        p.setAudioAttributes(new AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA)
                .setContentType(AudioAttributes.CONTENT_TYPE_MUSIC).build());
        p.setWakeMode(ctx, PowerManager.PARTIAL_WAKE_LOCK);
        p.setOnPreparedListener(this);
        p.setOnCompletionListener(this);
        p.setOnErrorListener(this);
        return p;
    }

    synchronized void playIndex(int i, int startMs, boolean autoplay) {
        release();
        idx = i;
        Item it = current();
        if (it == null) { changed(); return; }
        offset = 0;
        seekAfter = 0;
        if (startMs > 0) {
            if (it.tc && !it.local) offset = startMs;       // converted stream: the PC starts it there
            else seekAfter = startMs;
        }
        Updater.check(ctx, false);                      // now and then, look for a newer app on the PC
        String url = resolve(it, startMs);
        if (url == null) { error = "Can't reach your PC - downloaded songs still play"; wantPlay = false; changed(); return; }
        try {
            mp = newPlayer();
            mp.setDataSource(url);
            prepared = false;
            wantPlay = autoplay;
            mp.prepareAsync();
        } catch (Exception e) {
            error = "Couldn't play " + it.title;
        }
        if (autoplay) { requestFocus(); startService(); }
        updateSession();
        changed();
    }

    @Override
    public synchronized void onPrepared(MediaPlayer p) {
        if (p == mp) {
            prepared = true;
            Item cur = current();
            try { if (cur != null && cur.dur <= 0 && !cur.tc && p.getDuration() > 0) cur.dur = p.getDuration() / 1000.0; } catch (Exception ignored) { }
            if (seekAfter > 0) { int to = seekAfter; seekAfter = 0; jump(to); }
            if (wantPlay) p.start();
            prepareNext();
            updateSession();
            changed();
        } else if (p == next) {
            nextReady = true;
            try {
                if (mp != null && prepared) mp.setNextMediaPlayer(next);   // gapless hand-over
            } catch (Exception ignored) {
            }
        }
    }

    int nextIndex() {
        if ("one".equals(repeat)) return -1;
        if (idx + 1 < queue.size()) return idx + 1;
        return "all".equals(repeat) && !queue.isEmpty() ? 0 : -1;
    }

    synchronized void prepareNext() {
        int ni = nextIndex();
        if (ni < 0 || (next != null && nextIdx == ni)) return;
        dropNext();
        Item it = queue.get(ni);
        String url = resolve(it, 0);
        if (url == null) return;
        try {
            next = newPlayer();
            next.setDataSource(url);
            nextIdx = ni;
            nextReady = false;
            next.prepareAsync();
        } catch (Exception e) {
            dropNext();
        }
    }

    void dropNext() {
        if (next != null) {
            try { if (mp != null) mp.setNextMediaPlayer(null); } catch (Exception ignored) { }
            try { next.release(); } catch (Exception ignored) { }
        }
        next = null;
        nextIdx = -1;
        nextReady = false;
    }

    @Override
    public synchronized void onCompletion(MediaPlayer p) {
        if (p != mp) return;
        if ("one".equals(repeat)) { p.seekTo(0); p.start(); return; }
        if (next != null && nextReady && nextIdx >= 0) {        // Android already started the next song
            try { mp.release(); } catch (Exception ignored) { }
            mp = next;
            idx = nextIdx;
            next = null; nextIdx = -1; nextReady = false;
            prepared = true; offset = 0;
            if (!mp.isPlaying()) mp.start();
            prepareNext();
            persist();
            updateSession();
            changed();
            return;
        }
        int ni = nextIndex();
        if (ni >= 0) playIndex(ni, 0, true);
        else {                                                 // end of the queue
            wantPlay = false;
            try { mp.pause(); mp.seekTo(0); } catch (Exception ignored) { }
            updateSession();
            changed();
        }
    }

    /** Ask the PC (through the relay) what went wrong with a song, in plain words. */
    static String why(String url, int what, int extra) {
        if (url == null) return "your PC can't be reached";
        java.net.HttpURLConnection c = null;
        try {
            c = (java.net.HttpURLConnection) new java.net.URL(url).openConnection(java.net.Proxy.NO_PROXY);
            c.setConnectTimeout(8000);
            c.setReadTimeout(15000);
            c.setRequestProperty("Range", "bytes=0-1");
            int r = c.getResponseCode();
            String x = c.getHeaderField("X-Error");
            if (x != null && !x.isEmpty()) {
                if (x.equals("offline")) return "your PC can't open the file - is fractal on?";
                if (x.equals("notinlib")) return "your library changed - refreshing it, try again in a moment";
                return x;
            }
            if (r == 502) return "your PC can't be reached";
            if (r == 401 || r == 403) return "this phone isn't paired any more - pair it again";
            if (r == 404) return "your library changed - refreshing it, try again in a moment";
            if (r >= 400) return "your PC answered " + r;
            String t = c.getContentType();
            return "the phone couldn't play this file (" + (t == null ? "unknown type" : t) + ", code " + what + "/" + extra + ")";
        } catch (Exception e) {
            return "no answer (" + e.getClass().getSimpleName() + ")";
        } finally {
            if (c != null) c.disconnect();
        }
    }

    int retries = 0;
    String retryFor = "";

    @Override
    public synchronized boolean onError(MediaPlayer p, int what, int extra) {
        if (p == next) { dropNext(); return true; }
        final Item it = current();
        if (it == null) return true;
        final int at = pos();
        final boolean was = wantPlay || isPlaying();
        final int myIdx = idx;
        release();
        if (!retryFor.equals(it.id)) { retryFor = it.id; retries = 0; }
        if (!it.local && retries < 3) {
            // most often the phone just left (or joined) the home Wi-Fi: find the PC again and carry on from here
            retries++;
            new Thread(new Runnable() {
                @Override
                public void run() {
                    String base = Conn.pick(ctx);
                    synchronized (Player.this) {
                        if (idx != myIdx) return;
                        if (base != null) playIndex(myIdx, at, was);
                        else { error = "Can't reach your PC - downloaded songs still play"; wantPlay = false; savedPos = at; changed(); }
                    }
                }
            }).start();
            return true;
        }
        error = "Couldn't play " + it.title;
        final int ni = idx + 1 < queue.size() ? idx + 1 : -1;
        changed();
        if (!it.local) {
            final String probe = resolve(it, 0);
            final int code = what, more = extra;
            new Thread(new Runnable() {
                @Override
                public void run() {
                    String why = why(probe, code, more);
                    synchronized (Player.this) {
                        if (idx == myIdx || idx == ni) { error = "Couldn't play " + it.title + " - " + why; changed(); }
                    }
                }
            }).start();
        }
        if (ni >= 0) ui.postDelayed(new Runnable() { @Override public void run() { playIndex(ni, 0, true); } }, 1500);
        return true;
    }

    synchronized void release() {
        dropNext();
        if (mp != null) {
            try { mp.release(); } catch (Exception ignored) { }
        }
        mp = null;
        prepared = false;
    }

    synchronized boolean isPlaying() {
        try { return mp != null && prepared && mp.isPlaying(); } catch (Exception e) { return false; }
    }

    synchronized int pos() {
        try { if (mp != null && prepared) return offset + mp.getCurrentPosition(); } catch (Exception ignored) { }
        return mp == null ? savedPos : offset;
    }

    synchronized int dur() {
        Item it = current();
        if (it != null && it.dur > 0) return (int) (it.dur * 1000);
        try { if (mp != null && prepared && mp.getDuration() > 0) return mp.getDuration(); } catch (Exception ignored) { }
        return 0;
    }

    synchronized void play() {
        if (current() == null) return;
        if (mp == null) { playIndex(idx, savedPos, true); return; }
        requestFocus();
        startService();
        wantPlay = true;
        if (prepared) mp.start();
        updateSession();
        changed();
    }

    synchronized void pause() {
        wantPlay = false;
        try { if (mp != null && prepared && mp.isPlaying()) mp.pause(); } catch (Exception ignored) { }
        ui.postDelayed(new Runnable() { @Override public void run() { Updater.maybeInstall(ctx); } }, 60000);
        savedPos = pos();
        persist();
        updateSession();
        changed();
    }

    synchronized void toggle() { if (isPlaying()) pause(); else play(); }

    synchronized void next() {
        if (idx + 1 < queue.size()) playIndex(idx + 1, 0, true);
        else if ("all".equals(repeat) && !queue.isEmpty()) playIndex(0, 0, true);
    }

    synchronized void prev() {
        if (pos() > 3000 || idx <= 0) seek(0);
        else playIndex(idx - 1, 0, true);
    }

    synchronized void seek(int ms) {
        Item it = current();
        if (it == null) return;
        if (mp == null) { savedPos = ms; changed(); return; }
        if (it.tc) playIndex(idx, ms, isPlaying() || wantPlay);
        else if (prepared) jump(ms);
        else seekAfter = ms;
        updateSession();
    }

    int seekTok = 0;

    /** Jump inside a song. If the phone can't do it with this file, the PC starts the song at that spot instead. */
    synchronized void jump(final int ms) {
        final Item it = current();
        final MediaPlayer p = mp;
        if (it == null || p == null) return;
        final int tok = ++seekTok;
        final boolean[] done = {false};
        p.setOnSeekCompleteListener(new MediaPlayer.OnSeekCompleteListener() {
            @Override
            public void onSeekComplete(MediaPlayer x) {
                synchronized (Player.this) {
                    done[0] = true;
                    if (tok == seekTok && x == mp && !it.local && Math.abs(pos() - ms) > 5000) fromPC(it, ms);
                    else changed();
                }
            }
        });
        try { p.seekTo(ms); } catch (Exception e) { if (!it.local) fromPC(it, ms); return; }
        if (it.local) return;
        ui.postDelayed(new Runnable() {
            @Override
            public void run() {
                synchronized (Player.this) {
                    if (tok == seekTok && p == mp && current() == it && (!done[0] || Math.abs(pos() - ms) > 5000)) fromPC(it, ms);
                }
            }
        }, 4000);
    }

    /** Have the PC send the song from a given spot (converted on the PC, 320 kbps) - works with every file. */
    synchronized void fromPC(Item it, int ms) {
        seekTok++;
        if (!it.tc) {
            it.tc = true;
            if (!it.url.contains("tc=1")) it.url += (it.url.contains("?") ? "&" : "?") + "tc=1&br=320";
        }
        playIndex(idx, ms, isPlaying() || wantPlay);
    }

    synchronized void setRepeat(String r) {
        repeat = r == null ? "off" : r;
        dropNext();
        prepareNext();
    }

    synchronized String state() {
        JSONObject o = new JSONObject();
        try {
            o.put("idx", idx);
            o.put("pos", pos() / 1000.0);
            o.put("dur", dur() / 1000.0);
            o.put("playing", isPlaying() || (wantPlay && !prepared && mp != null));
            JSONArray ids = new JSONArray();
            for (Item it : queue) ids.put(it.id);
            o.put("queue", ids);
            if (error != null) { o.put("error", error); error = null; }
        } catch (Exception ignored) {
        }
        return o.toString();
    }

    // ------------------------------------------------------------------ audio focus, headphones, wifi
    final AudioManager.OnAudioFocusChangeListener focus = new AudioManager.OnAudioFocusChangeListener() {
        @Override
        public void onAudioFocusChange(int f) {
            synchronized (Player.this) {
                if (f == AudioManager.AUDIOFOCUS_LOSS) { resumeOnFocus = false; pause(); }
                else if (f == AudioManager.AUDIOFOCUS_LOSS_TRANSIENT) { resumeOnFocus = isPlaying(); pause(); }
                else if (f == AudioManager.AUDIOFOCUS_LOSS_TRANSIENT_CAN_DUCK) { if (mp != null) mp.setVolume(.25f, .25f); }
                else if (f == AudioManager.AUDIOFOCUS_GAIN) {
                    if (mp != null) mp.setVolume(1f, 1f);
                    if (resumeOnFocus) { resumeOnFocus = false; play(); }
                }
            }
        }
    };

    void requestFocus() {
        if (Build.VERSION.SDK_INT >= 26) {
            if (focusReq == null)
                focusReq = new AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN)
                        .setAudioAttributes(new AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA)
                                .setContentType(AudioAttributes.CONTENT_TYPE_MUSIC).build())
                        .setOnAudioFocusChangeListener(focus).build();
            am.requestAudioFocus(focusReq);
        } else {
            am.requestAudioFocus(focus, AudioManager.STREAM_MUSIC, AudioManager.AUDIOFOCUS_GAIN);
        }
        if (!noisyRegistered) {
            try {
                ctx.registerReceiver(noisy, new IntentFilter(AudioManager.ACTION_AUDIO_BECOMING_NOISY));
                noisyRegistered = true;
            } catch (Exception ignored) {
            }
        }
        try { if (wifiLock != null) wifiLock.acquire(); } catch (Exception ignored) { }
    }

    final BroadcastReceiver noisy = new BroadcastReceiver() {           // headphones unplugged / Bluetooth gone
        @Override
        public void onReceive(Context c, Intent i) { pause(); }
    };

    // ------------------------------------------------------------------ lock screen + notification
    void startService() {
        Intent i = new Intent(ctx, PlayerService.class);
        try {
            if (Build.VERSION.SDK_INT >= 26) ctx.startForegroundService(i);
            else ctx.startService(i);
        } catch (Exception ignored) {
        }
    }

    void updateSession() {
        final Item it = current();
        boolean playing = isPlaying() || wantPlay;
        long actions = PlaybackState.ACTION_PLAY | PlaybackState.ACTION_PAUSE | PlaybackState.ACTION_PLAY_PAUSE
                | PlaybackState.ACTION_SKIP_TO_NEXT | PlaybackState.ACTION_SKIP_TO_PREVIOUS | PlaybackState.ACTION_SEEK_TO;
        session.setPlaybackState(new PlaybackState.Builder().setActions(actions)
                .setState(playing ? PlaybackState.STATE_PLAYING : PlaybackState.STATE_PAUSED, pos(), playing ? 1f : 0f).build());
        if (it != null) {
            MediaMetadata.Builder m = new MediaMetadata.Builder()
                    .putString(MediaMetadata.METADATA_KEY_TITLE, it.title)
                    .putString(MediaMetadata.METADATA_KEY_ARTIST, it.artist)
                    .putString(MediaMetadata.METADATA_KEY_ALBUM, it.album)
                    .putLong(MediaMetadata.METADATA_KEY_DURATION, (long) (it.dur * 1000));
            if (it.art.equals(artFor) && artBmp != null) m.putBitmap(MediaMetadata.METADATA_KEY_ALBUM_ART, artBmp);
            session.setMetadata(m.build());
            if (!it.art.equals(artFor)) loadArt(it.art, artUrl(it));
        }
        PlayerService s = PlayerService.I;
        if (s != null) s.refresh();
    }

    void loadArt(final String key, final String url) {
        artFor = key;
        artBmp = null;
        if (url == null) return;
        new Thread(new Runnable() {
            @Override
            public void run() {
                Bitmap b = null;
                try {
                    if (url.startsWith("file://")) b = BitmapFactory.decodeFile(url.substring(7));
                    else {
                        HttpURLConnection c = (HttpURLConnection) new URL(url).openConnection();
                        c.setConnectTimeout(8000);
                        c.setReadTimeout(15000);
                        InputStream in = c.getInputStream();
                        b = BitmapFactory.decodeStream(in);
                        in.close();
                    }
                    if (b != null && b.getWidth() > 600) b = Bitmap.createScaledBitmap(b, 600, 600 * b.getHeight() / b.getWidth(), true);
                } catch (Exception ignored) {
                }
                final Bitmap fb = b;
                ui.post(new Runnable() {
                    @Override
                    public void run() {
                        if (!key.equals(artFor)) return;
                        artBmp = fb;
                        updateSession();
                    }
                });
            }
        }).start();
    }

    Notification buildNotification() {
        NotificationManager nm = (NotificationManager) ctx.getSystemService(Context.NOTIFICATION_SERVICE);
        Notification.Builder b;
        if (Build.VERSION.SDK_INT >= 26) {
            if (nm.getNotificationChannel("play") == null) {
                NotificationChannel ch = new NotificationChannel("play", "Now playing", NotificationManager.IMPORTANCE_LOW);
                ch.setShowBadge(false);
                nm.createNotificationChannel(ch);
            }
            b = new Notification.Builder(ctx, "play");
        } else {
            b = new Notification.Builder(ctx);
        }
        Item it = current();
        boolean playing = isPlaying() || wantPlay;
        b.setSmallIcon(R.drawable.ic_note)
                .setContentTitle(it != null ? it.title : "Music Guide")
                .setContentText(it != null ? it.artist : "")
                .setSubText(it != null ? it.album : null)
                .setLargeIcon(artBmp)
                .setVisibility(Notification.VISIBILITY_PUBLIC)
                .setShowWhen(false)
                .setOngoing(playing)
                .setContentIntent(session.getController().getSessionActivity())
                .addAction(new Notification.Action.Builder(android.R.drawable.ic_media_previous, "Previous", action("prev")).build())
                .addAction(new Notification.Action.Builder(playing ? android.R.drawable.ic_media_pause : android.R.drawable.ic_media_play,
                        playing ? "Pause" : "Play", action("toggle")).build())
                .addAction(new Notification.Action.Builder(android.R.drawable.ic_media_next, "Next", action("next")).build())
                .setDeleteIntent(action("stop"))
                .setStyle(new Notification.MediaStyle().setMediaSession(session.getSessionToken()).setShowActionsInCompactView(0, 1, 2));
        if (Build.VERSION.SDK_INT >= 31) b.setForegroundServiceBehavior(Notification.FOREGROUND_SERVICE_IMMEDIATE);
        return b.build();
    }

    PendingIntent action(String a) {
        Intent i = new Intent(ctx, PlayerService.class).setAction(a);
        return PendingIntent.getService(ctx, a.hashCode(), i, PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
    }

    // ------------------------------------------------------------------ keep the queue across restarts
    long lastPersist;
    void persist() {
        lastPersist = System.currentTimeMillis();
        prefs.edit().putString("queue", toJson(queue)).putInt("idx", idx).putInt("pos", pos()).putString("repeat", repeat).apply();
    }

    void restore() {
        queue = parse(prefs.getString("queue", "[]"));
        idx = Math.min(prefs.getInt("idx", -1), queue.size() - 1);
        savedPos = prefs.getInt("pos", 0);
        repeat = prefs.getString("repeat", "off");
    }

    void changed() {
        final Runnable l = listener;
        if (l != null) ui.post(l);
        if (System.currentTimeMillis() - lastPersist > 10000) persist();
    }
}
