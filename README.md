# Music Guide

A sister app to Movie Guide for the music in your folders. It shows album covers, artist photos and bios, and synced lyrics, and lets you make your own playlists and pin the songs, albums and artists you love. It plays music itself, or it can send songs to VLC.

## Start it
Double-click **Music Guide.bat**. On the first run it installs what it needs (pywebview, mutagen, pillow, certifi). Then click **Browse…** and pick the music folder on your network PC, or type the path (for example `\\PCNAME\Music`). You can add more folders later with the gear button. When you have more than one folder, a dropdown at the top switches between them.

The first scan of a network folder can take a few minutes. After that it only reads new or changed files.

## What it does
- **Albums, Singles & EPs, Playlists and Pinned tabs.** Search finds artists and songs too, and clicking an artist's name anywhere opens their page. The app reads each song's tags; when tags are missing it works from `Artist\Album\01 - Title.mp3` folder names. CD1/CD2 subfolders are merged into one album with discs.
- **Albums vs Singles & EPs tabs.** A release-type tag on the songs (set by tools like MusicBrainz Picard) decides first. Otherwise Spotify's rule applies: 1–3 songs under 30 minutes is a single, up to 6 songs under 30 minutes is an EP, and anything else is an album. Songs with no album tag and no track number count as singles. If one lands in the wrong tab, right-click it and choose **Move to Albums** or **Move to Singles & EPs**.
- **Covers.** The app uses `cover.jpg` / `folder.jpg` in the album folder first, then art embedded in the songs. After that it looks online at Deezer, iTunes / Apple Music, then Cover Art Archive. Online covers are 1000 px, and the app prefers the original release over remixes, live versions and karaoke versions.
  - For a cover that's still missing or wrong, right-click the album and choose **Choose cover picture…** to pick your own, or **Find the cover online again**.
  - The gear button has **Find missing covers**, which looks again for every album that has no cover.
- **Artist photos** come from Spotify, through the Spotify link on the artist's MusicBrainz page. If an artist has no Spotify photo, the app uses Deezer, then Wikipedia. The app only uses a photo when the online artist has one of your albums or songs, so lesser-known local artists don't get a stranger's picture.
- **Artist pages.** Each artist page shows a bio from Wikipedia, genres, years active, and the artist's albums and singles in separate sections. Songs the artist sings on other albums are under **Also appears on**.
- **Lyrics.** Press **L** or click the speech-bubble button to see lyrics that follow the song. Click any line to jump to that point. A `.lrc` file with the same name as the song is used first; otherwise lyrics come from LRCLIB.
- **Playlists.** Right-click any song, album or artist and choose **Add to playlist**. Drag songs to reorder them. The save button writes an `.m3u8` file to `Music\Playlists`, which other players, phones and cars can use.
- **Pins.** Click the pin on any song, album or artist to add it to the **Pinned** tab.
- **Player.**
  - The player supports shuffle, repeat (all or one), and a queue you can drag to reorder.
  - Each next song loads early, so there's almost no gap between tracks.
  - Your keyboard's media keys work, and the app remembers where you were.
- **VLC.** VLC buttons appear on albums and playlists, and in the player bar for the whole queue.
- **Other formats.** WMA, APE, ALAC and similar formats play through ffmpeg when it's on the PC. The app also uses Movie Guide's copy of ffmpeg if you downloaded it there. Without ffmpeg, those songs open in VLC.

## Keys
| Key | What it does |
| --- | --- |
| Space | Play or pause |
| ← / → | Skip back or ahead 10 seconds |
| Ctrl + ← / → | Previous or next song |
| Ctrl + ↑ / ↓ | Volume up or down |
| L | Lyrics |
| Q | Queue |
| S | Shuffle |
| R | Repeat |
| M | Mute |
| Ctrl + F or / | Search |
| Esc | Back |
| F11 | Full screen |

## Where things are saved
Settings, playlists, pins, covers and the song cache are in `%APPDATA%\MusicGuide`. Your music files are never changed.

## Build an .exe
Run `build_exe.bat`. It creates `dist\MusicGuide.exe`, which runs without Python.

## Phone app (Android)
The phone connects to **Music Guide on this PC**. The PC reads the music from fractal, so fractal runs nothing extra.
1. Open the gear button → **Phone app**. With the phone on the same Wi-Fi, scan the QR code and install the app.
2. Open the app. It finds this PC on the Wi-Fi by itself. Tap it, then click **Allow** on the PC.
3. **Away from home → Turn on**: Music Guide asks your router to forward one port (48722) to this PC. That port only speaks encrypted HTTPS with this PC's own certificate, and the phone only trusts that certificate, which it learned when you paired at home. Only paired phones get in; each has its own key, and you can remove one under **Paired phones**. No other apps are needed. If the router won't open the port by itself, settings show how to forward it by hand. If your internet provider shares one address between many homes, it can't work, and settings tell you so.
4. **Downloads**: on an album, playlist or the Pinned tab, tap the download button. Downloaded songs play with no signal at all. The phone's Settings let you choose the download quality and whether to download on Wi-Fi only.

The PC has to be on for streaming. **Keep working when I close this window** keeps serving the phone after you close the app, and **Start with Windows** starts it when the PC turns on.

Source: `phone_ui.html` holds the phone screens. The PC serves them, so they update without reinstalling the app. `android/` holds the app itself: a WebView plus a native player for background playback and lock-screen controls, Wi-Fi discovery, pairing and downloads. Build it with `android/build.sh`. The signing key `android/music-guide.jks` stays on this PC; GitHub gets it as the `MG_KEYSTORE_B64` and `MG_KS_PASS` secrets.

## Publishing to GitHub
Double-click **release.bat**. The first time, it creates the `MusicGuide` repository if it doesn't exist, gives GitHub the phone app's signing key, and uploads everything. After that, it asks for a version number and a one-line note. GitHub then builds `MusicGuide.exe` (with the phone app inside it, for the QR code) and `MusicGuide.apk` and attaches them to the release.
