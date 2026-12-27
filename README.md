# Humbi Bear (früher Tiny Tune Bear) – automatische Kinderlied-Videos

Die Pipeline erstellt jeden Tag **3 Videos mit verschiedenen Liedern** und lädt sie
über **Make** auf YouTube hoch. Aus jedem Lied entsteht zusätzlich ein Hochformat-Clip
(Strophe + Refrain): als **YouTube Short** über Make und **automatisch auf TikTok**
(über Zernio, sonst per Telegram aufs Handy). Alles läuft in GitHub Actions, dein PC muss
nicht an sein.

> **Kanal-Umbau 28.12.2026 (gilt vor allem anderen hier):**
> - **Rhythmus:** 1 Lied an 4 Tagen pro Woche (Mo, Mi, Fr, So), Zeitfenster 13:00 UTC
>   (= morgens an der US-Ostküste). Einstellung `schedule.weekdays` / `slot_hours_utc`.
> - **Klassiker:** gemeinfreie Kinderlieder mit Humbi (`songs/*.json` mit `"classic": true`)
>   im Muster `schedule.classic_pattern` = `CCO` (2 Klassiker, dann 1 anderes Lied).
> - **Geschichten pausiert:** `stories.enabled` = `false` (auf `true` stellen = wieder an).
> - **Schlaflied-Video am Sonntag aus:** `lullaby.enabled` = `false`.
> - **Titel:** Vorlagen in `titles` (Klassiker / eigene Lieder), höchstens 100 Zeichen.
> - **Thumbnails:** großes Humbi-Gesicht, ein Gegenstand, höchstens 2 Wörter (`thumbnails`).
> - **Start:** Humbi sofort im Bild, Gesang sofort; lange Musik-Pausen werden gekürzt
>   (`music.max_gap_sec`, `src/gaps.py`).
> - **Sammelvideo:** samstags 15–30 Minuten mit klarem Thema, höchstens 30 % gleiche Lieder
>   wie ein früheres, alte und neue Lieder nie gemischt.

## So entsteht ein Video

```
songs/<lied>.json            Liedtext, Abschnitte, Szenen, Musikstil
      |
[1] music_generator.py       echter Gesang mit Melodie (ElevenLabs Music)
                             + Zeitstempel für jedes Wort
[2] image_generator.py       ein Bild pro Abschnitt, der Bär aus assets/brand
                             ist immer die Hauptfigur (OpenAI Bilder)
[3] subtitles.py             Karaoke-Untertitel: das gesungene Wort wird gelb
[4] video_assembler.py       Intro-Karte -> Szenen mit Zoom/Schwenk -> Outro-Karte
[5] thumbnail_generator.py   eigenes Gemini-Thumbnail-Bild (Nahaufnahme, Platz für
                             den Titel), kurzer Titel ohne Balken in der freien
                             Ecke, Logo nie auf Gesichtern; Short-Cover 9:16
    metadata.py              Titel, Beschreibung mit Liedtext + Kapiteln, Tags
[6] shorts.py                Hochformat-Clip 1080x1920 (Strophe + Refrain, Karaoke)
[7] make_uploader.py         Übergabe an Make -> YouTube (Video, danach der Short)
    tiktok_uploader.py       Clip automatisch auf TikTok (Zernio)
    telegram_sender.py       Link aufs Handy (ohne Zernio: Clip + TikTok-Text)
```

- **Mindestlänge 1:30:** Ist ein Lied zu kurz geplant, wird der Refrain automatisch
  wiederholt. Ist das fertige Audio trotzdem zu kurz, wird es einmal neu erzeugt.
- **Nie dasselbe Lied doppelt:** Veröffentlichte Lieder stehen in `config/published.json`.
- **Vorrat:** Sind weniger als 6 Lieder übrig, schreibt `song_writer.py` automatisch
  9 neue eigene Lieder (OpenAI) und legt sie in `songs/` ab.
- **Fehler:** Lehnt ElevenLabs ein Lied ab oder klappt der Upload nicht, landet es unter
  `"failed"` in `config/published.json` und das nächste Lied kommt dran. Zum erneuten
  Versuch den Eintrag dort löschen.

## Einmalige Einrichtung

### 1. Bär-Bilder ablegen
Lege dein Profilbild als `assets/brand/bear.png` und dein Banner als
`assets/brand/banner.png` ab (JPG geht auch). Daran orientieren sich alle Bilder.

### 2. GitHub Secrets
Repo auf GitHub -> **Settings -> Secrets and variables -> Actions -> New repository secret**:

| Name | Inhalt |
|---|---|
| `ELEVENLABS_API_KEY` | API-Key von elevenlabs.io (Creator-Plan oder höher, wegen Music-API und kommerzieller Nutzung) |
| `IMAGE_API_KEY` | OpenAI API-Key (automatische neue Lieder, Text) |
| `GEMINI_API_KEY` | Gemini API-Key aus Google AI Studio (Szenenbilder, siehe `images` in settings.json) |
| `MAKE_WEBHOOK_URL` | Webhook-Adresse aus Make (Szenario „Tiny Tunes Kids – YouTube Upload“) |
| `TELEGRAM_BOT_TOKEN` | Token deines Telegram-Bots (von @BotFather) |
| `TELEGRAM_CHAT_ID` | deine Telegram-Chat-ID (von @userinfobot) |
| `ZERNIO_API_KEY` | API-Key von zernio.com (TikTok automatisch posten) |

Die Secrets werden in `.github/workflows/publish.yml` einzeln an die Pipeline
übergeben. Ein neues Secret muss dort zusätzlich eingetragen werden.

### 3. Make
Make braucht eine YouTube-Verbindung (einmal mit dem Google-Konto des Kanals anmelden).
Das Szenario nimmt das Video vom Webhook, lädt es hoch, setzt das Thumbnail und meldet
die Video-ID zurück.

Mit **Make Core** (100 MB pro Datei) laufen die Lieder in 720p, die Shorts in 1080x1920.
Pro Video und pro Short braucht Make 6 Operationen und etwa 2–5 MB Transfer.

### 4. Telegram (für TikTok)
1. In Telegram **@BotFather** öffnen -> `/newbot` -> Namen vergeben -> Token kopieren
   und als Secret `TELEGRAM_BOT_TOKEN` speichern.
2. **@userinfobot** öffnen -> `/start` -> die angezeigte Id als Secret `TELEGRAM_CHAT_ID`.
3. Deinem neuen Bot einmal `/start` schreiben (sonst darf er dir nichts schicken).

Nach jedem Video schickt der Bot den TikTok-Link. Ohne Zernio (oder wenn das
automatische Posten scheitert) kommt stattdessen der Clip mit dem TikTok-Text
(antippen = kopiert) zum Posten von Hand.

### 5. TikTok automatisch (Zernio)
TikTok erlaubt öffentliches Posten nur über geprüfte Apps. Zernio (zernio.com, früher
„Late“) ist so eine App und für 1–2 Konten kostenlos.
1. Auf **zernio.com** ein kostenloses Konto anlegen.
2. Dort unter **Accounts** TikTok verbinden (mit dem TikTok-Konto des Kanals anmelden).
3. Unter **Settings -> API Keys** einen Key erstellen und als Secret `ZERNIO_API_KEY`
   speichern.

Danach postet die Pipeline jeden Clip öffentlich, mit Kennzeichnung „KI-generiert“,
Kommentare, Duett und Stitch aus (Einstellungen in `settings.json -> tiktok`).
Den Stand pro Lied (Post-ID, Link) speichert `config/published.json` unter `tiktok`.

## Ausführen

Automatisch (seit 3.12.2026, Ziel: Wiedergabezeit statt Masse):

| Was | Wann (UTC) | Länge |
|---|---|---|
| Neues Lied (+ Short/TikTok-Clip) | täglich ab 12:00 | 2-3 Min. |
| Themen-Sammelvideo (`src/compilation.py`) | Samstag ab 07:00 | 30-45 Min. |
| Schlaflied-Video (`src/lullaby.py`) | Sonntag ab 17:00 | 60-90 Min. |
| … oder Ersatz: zweites Sammelvideo (`compilation.run_sunday`) | Sonntag ab 17:00, wenn das Schlaflied-Video ausfällt | 30-45 Min. |
| Geschichte (`story_pipeline.py`) | Di + Fr 16:05 Wien | eigene Make-Taktung |

Gestartet wird der Workflow **alle 3 Stunden vom Make-Szenario „Zeitplan Lieder“** (Aufgabe `video`,
Feld „song“ = `auto`). `run_pipeline.py --song auto` fragt dann `scripts/check_due.py`, ob ein Lied
oder ein langes Video fällig ist (`src/weekly.py`). GitHubs eigener Zeitplan bleibt als Reserve in der
Workflow-Datei, startet aber oft stundenlang gar nichts.

Lange Videos: nie zweimal dieselbe Liederliste (Protokoll in `config/published.json -> compilations`
mit `kind`, `songs`, `status`), Sammelvideos höchstens 30 % gleiche Lieder wie ein früheres (`compilation.max_overlap`), Themen dürfen
sich jede Woche wiederholen (`compilation.theme_cooldown_days` = 0, z. B. Winter jeden Samstag im Dezember). Probe ohne
Upload: „Run workflow“ mit Feld song = `weekly-probe:compilation`, `weekly-probe:lullaby` bzw. `weekly-probe:sunday` und
Upload aus (Ergebnis 2 Tage unter Artifacts).

Schlaflied-Video: nur aus veröffentlichten ruhigen Liedern (Lieder-Archiv). Es kommt nur, wenn
mindestens 10 verschiedene ruhige Lieder da sind und jedes Lied höchstens 2-mal im Video vorkommt
(`lullaby.min_songs`, `lullaby.max_repeats`); sonst fällt der Sonntag aus (Log-Zeile „Schlaflied-Video
diese Woche AUSGESETZT: …“ und Telegram). Dann kommt stattdessen (Owner-Regel 5.12.2026,
`lullaby.fallback_compilation`) ein **zweites Sammelvideo** (30-45 Min., Playlist der Sammelvideos):
anderes Thema als das Samstags-Sammelvideo derselben Woche, höchstens 30 % gleiche Lieder wie jedes
frühere Sammelvideo (also auch das vom Samstag), alte (OpenAI) und neue (Gemini) Lieder nie gemischt,
eigenes Gemini-Thumbnail. Alte Lieder nur bis `compilation.sunday_old_until` (2026-12-13, also 6.12. und
13.12.); danach nur neue Gemini-Lieder, und reichen die nicht für ca. 30 Min. ohne Doppelung, fällt der
Sonntag aus. Eintrag in `compilations` mit `"replaces": "lullaby"`. Sobald genug ruhige
Lieder da sind, kommt sonntags automatisch wieder das Schlaflied-Video. Schlaflieder tragen `"category": "lullaby"` im Lied-JSON und
laufen abwechselnd mit den normalen Liedern (`schedule.lullaby_every`); vor `schedule.lullaby_from`
erst nach den vorproduzierten Liedern, ab dann auch zwischen ihnen. Ihre Musik nutzt
`music.lullaby_global_styles` (langsam, leise) statt `global_styles` plus `lullaby_negative_styles`.

Geschichten: Das Make-Szenario „Tiny Tune Bear – Zeitplan Geschichten“ startet **dienstags,
donnerstags und samstags um 16:05 Uhr (Wien)** die Aufgabe `story` mit „song“ = `auto`
(nächste offene Folge, höchstens eine in 36 Stunden). Sind keine Drehbücher mehr übrig,
kommt ein Telegram-Hinweis.

Manuell auf GitHub: **Actions -> Publish Tiny Tune Bear -> Run workflow**
(optional eine Song-ID angeben oder den Upload abschalten).

Weitere Aufgaben (Auswahl „Aufgabe“ beim Start, eingetragen in `run_task.py`):

- **casting**: 4 Entwürfe für Finn den Fuchs und pro Rolle 3 Stimmproben
  (ElevenLabs-Stimmenbibliothek) → `assets/casting/`, per Telegram zum Aussuchen
- **brand-assets**: Profilbild- und Banner-Vorschläge im Video-Stil in
  `assets/brand/candidates/` (per Telegram)
- **story**: eine Folge der Serie „Tiny Tune Bear Stories“ produzieren
  (Feld „song“ leer = nächste offene Folge, oder z. B. `ep002`)

Lokal:
```bash
pip install -r requirements.txt          # dazu ffmpeg installieren
python run_pipeline.py --demo --song brush-brush-little-bear   # kostenloser Probelauf
python run_pipeline.py --no-upload       # echtes Video, ohne Upload
```

## Geschichten-Serie „Tiny Tune Bear Stories“

Aufgabe **story** im Workflow (`story_pipeline.py`). Eine Folge = eine Datei
`stories/ep001.json` (Szenen mit Bildbeschreibung, Figuren und Sätzen je Sprecher).

```
stories/ep001.json           Drehbuch: Szenen, Bild, Figuren, Sätze
      |
[1] story_voice.py           jede Rolle mit ihrer Casting-Stimme (ElevenLabs
                             Text zu Sprache, mit Zeitstempeln je Wort)
[2] story_art.py             Figuren-Vorlagen (einmalig, stories/characters/)
                             + ein Bild pro Szene + eigenes Thumbnail-Bild
[3] story_music.py           leiser Musikteppich je Stimmung (einmalig,
                             stories/music/)
[4] story_video.py           Zeitleiste mit Pausen, Ton-Mischung, Untertitel in
                             der Farbe der Figur, Video 1920x1080
[5] story_meta.py            englischer Titel, Beschreibung, Tags, Stand
[6] make_uploader.py         Make -> YouTube (Kapitel 1: privat) + Playlist
    telegram_sender.py       Thumbnail + Link aufs Handy
```

- **Stand:** `stories/_status.json`. Hochgeladene Folgen werden nicht nochmal erzeugt.
  Zum Wiederholen den Eintrag der Folge löschen (oder die Folge im Feld „song“ angeben).
- **Sichtbarkeit:** `stories.privacy_status` (jetzt `private`). Du prüfst die Folge und
  stellst sie im YouTube Studio auf „Öffentlich“.
- **Playlist:** `stories.playlist_id` = „Tiny Tune Bear Stories“. Make fügt jede Folge hinzu.
- **Dauer eines Laufs:** ca. 25–35 Minuten (Rendern in Full HD braucht am längsten).
- **Kosten pro Folge (ungefähr):** ca. 2.500 ElevenLabs-Zeichen für die Stimmen,
  ca. 20 Bilder (wenige Cent je Bild), Make 7 Operationen.

Lokal ohne Kosten testen: `python story_pipeline.py --demo --episode 1`

## Einstellungen (`config/settings.json`)
- `videos_per_run`, `min_duration_sec`
- `video`: Auflösung, Dateigrößen-Grenze
- `music`: Modell und Musikstil
- `images`: Bildmodell, Qualität, Referenzbilder
- `songwriter`: automatischer Liedernachschub
- `shorts`: Clip-Länge, YouTube Short an/aus, Telegram an/aus, TikTok-Hashtags
- `tiktok`: automatisch posten an/aus, Sichtbarkeit, Kommentare/Duett/Stitch, KI-Kennzeichnung
- `brand_kit`: Modell und Untertitel für Profilbild/Banner
- `fast_start`: schneller Anfang für Lieder (ohne Titelkarte, Gesang fast sofort, Humbi groß, ruhige Bildwechsel alle 3 bis 4 Sekunden). Standard aus, nie für Schlaflieder (`src/fast_start.py`)
- `brand`: Farben, Bärenbeschreibung, Texte auf Intro/Outro
- `stories`: Stimmen und Stimm-Einstellungen je Rolle, Figuren (Vorlagebild +
  Beschreibung), Musik-Stimmungen, Pausen, Untertitel-Farben, Sichtbarkeit, Playlist
- `youtube.daily_upload_limit` (optional, Standard 4): Uploads pro 24 Stunden, siehe unten

## YouTube-Tageslimit (`src/upload_budget.py`)
YouTube erlaubt pro Kanal nur eine begrenzte Zahl Uploads (Videos, Shorts und
Geschichten zusammen; das genaue Limit veröffentlicht YouTube nicht). Darüber lehnt
YouTube ab („The user has exceeded the number of videos they may upload“). Das
Make-Szenario hat dafür eine Fehler-Route am Upload-Modul und schickt den
Fehlertext mit Status 422 an die Pipeline zurück. Hat YouTube das Video trotz
Fehler schon angenommen (erscheint dann als „unknown“ ohne Titel, so geschehen am
8./9. Oktober), findet die Fehler-Route es nach 45 Sekunden, setzt Titel,
Beschreibung, Tags, Thumbnail und Playlist und meldet es als hochgeladen. So
entstehen keine doppelten Videos mehr.

- Die Pipeline zählt die eigenen Uploads der letzten 24 Stunden
  (`config/published.json` inkl. `short_date`, `stories/_status.json`).
- Ist kein Platz frei, wird nichts an Make geschickt. Fertige Videos kommen in
  `pending_uploads` (Release bleibt liegen) und gehen automatisch raus, sobald ein
  Platz frei wird: erst Geschichten, dann Lieder, dann Shorts.
- Solange etwas wartet, wird kein neues Lied erzeugt (spart Kosten). Ein neues Lied
  gibt es nur, wenn Video und Short Platz haben.
- Lehnt YouTube wegen des Limits ab, versucht die Pipeline 24 Stunden lang gar
  nichts (`upload_blocked_until`), weil abgelehnte Versuche offenbar mitzählen. Bei
  anderen Fehlern wird nach 50 Minuten erneut versucht. Wartet etwas länger als
  2 Tage, kommt ein Telegram-Hinweis; nach 8 echten Fehlversuchen wird ein Upload
  aufgegeben und gemeldet.
- Mehr Uploads: im YouTube Studio die erweiterten Funktionen freischalten, dann
  `youtube.daily_upload_limit` in `config/settings.json` erhöhen.

## Kosten (ungefähr, bei 3 Videos am Tag)
- ElevenLabs Music: ca. 0,15 $ pro Minute -> ca. 25–45 $ im Monat (Creator-Plan 22 $ inkl. 40 Minuten)
- Gemini Bilder (gemini-3.1-flash-image): wenige Cent pro Bild; Lieder mit fertigen Bildern in `assets/prepared/<song-id>/` kosten keine Bilder
- Make Core: ca. 1.100 von 10.000 Operationen im Monat (Videos + Shorts)
- Telegram: kostenlos
- Zernio (TikTok): kostenlos für 1–2 Konten
- GitHub Actions: im kostenlosen Kontingent

## Wichtige Regeln für den Kanal
- Alle Lieder sind **eigene Texte**. Keine Texte oder Melodien bestehender Lieder verwenden.
- `madeForKids` ist immer gesetzt (COPPA). Kommentare und personalisierte Werbung sind
  dadurch aus, das ist Pflicht.
- **KI-Kennzeichnung:** Gesang und Musik (ElevenLabs) und die Bilder sind KI-generiert und
  stehen im Mittelpunkt. Jeder Upload (Lieder, Shorts, Geschichten, Sammelvideos) muss
  deshalb als „veränderte oder synthetische Inhalte“ gekennzeichnet sein
  (https://support.google.com/youtube/answer/14328491). Die Pipeline schickt
  `contains_synthetic_media: true` (`settings.json -> upload`) an Make; das Make-Szenario
  „Tiny Tunes Kids – YouTube Upload“ muss das Feld `containsSyntheticMedia` in
  „Upload a Video“ **und** im Ersatz-„Update a Video“ (Fehler-Route) auf `true` setzen.
  Zusätzlich steht in jeder Beschreibung ein kurzer Hinweis, dass Musik und Bilder mit
  KI-Werkzeugen erstellt wurden.
- YouTube stuft massenhaft produzierte Inhalte ohne eigenen kreativen Anteil ab
  („inauthentic content“). Eigene Lieder, einheitlicher Bär und gelegentliche
  Stichproben der Videos helfen dagegen.
