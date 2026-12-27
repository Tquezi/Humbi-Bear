"""
metadata.py
-----------
YouTube-Titel, Beschreibung (mit Liedtext und Kapiteln) und Tags.
Regeln fuer "Made for Kids": keine Aufforderung an Kinder zu kommentieren,
keine Links fuer Kinder. Die Einladung zum Abonnieren richtet sich an Eltern.
"""

# Hinweis fuer Eltern: Gesang, Musik und Bilder sind KI-generiert. Zusaetzlich
# setzt der Upload status.containsSyntheticMedia (settings.json -> upload).
AI_NOTE = ("Music and pictures were made with the help of AI tools and put "
           "together with love by the {channel} team.")

BASE_TAGS = ["nursery rhymes", "kids songs", "toddler songs",
             "songs for kids", "preschool songs", "sing along",
             "children's songs", "baby songs", "humbi bear", "tiny tune bear"]


def _clean(text: str) -> str:
    return text.replace("<", "").replace(">", "")


# Passendes Emoji fuer den Titel (erstes passendes Stichwort gewinnt).
# Kinderlied-Titel mit Emoji und klarem Thema fallen in den Vorschlaegen
# mehr auf (so machen es auch die Kanaele, neben denen unsere Lieder laufen).
EMOJIS = [("bath", "🛁"), ("bubble", "🫧"), ("teeth", "🪥"), ("brush", "🪥"),
          ("tidy", "🧸"), ("clean", "🧹"), ("wash", "🧼"), ("hand", "🧼"),
          ("school", "🎒"), ("puddle", "☔"), ("shar", "🤝"),
          ("kindness", "💛"), ("kind\\b", "💛"), ("friend", "💛"),
          ("count", "🔢"), ("number", "🔢"), ("finger", "🖐️"),
          ("apple", "🍎"), ("rainbow", "🌈"), ("color", "🌈"),
          ("colour", "🌈"), ("shape", "🔺"), ("move", "💃"), ("dance", "💃"),
          ("jump", "🐸"), ("frog", "🐸"), ("bug", "🐞"), ("garden", "🌻"),
          ("flower", "🌻"), ("weather", "☀️"), ("rain", "☔"), ("cloud", "☁️"),
          ("sun", "☀️"), ("tree", "🌳"), ("leaf", "🍂"), ("leaves", "🍂"),
          ("autumn", "🍂"), ("animal", "🐾"), ("pet", "🐶"), ("farm", "🐮"),
          ("sea\\b", "🐠"), ("fish", "🐠"), ("boat", "⛵"), ("vehicle", "🚗"),
          ("car\\b", "🚗"), ("feel", "😊"), ("famil", "🏡"),
          ("morning", "🌞"), ("bedtime", "🌙"), ("night", "🌙"),
          ("moon", "🌙"), ("sleep", "🌙"), ("star", "⭐")]
SMALL = {"for", "and", "the", "of", "with", "to", "a", "an", "in", "on"}


def title_emoji(song: dict) -> str:
    """Erst im Titel suchen, dann in den Tags."""
    import re
    for text in (song.get("title", ""), " ".join(song.get("tags", []))):
        text = text.lower()
        for word, emoji in EMOJIS:
            if re.search(r"\b" + word, text):
                return emoji
    return "🎵"


GENERIC_TAGS = {"toddler songs", "kids songs", "songs for kids",
                "nursery rhymes", "preschool songs", "children's songs",
                "childrens songs", "baby songs", "sing along songs",
                "songs for toddlers", "kids song", "toddler song"}
TOPICS = [("bath", "Bath Song"), ("bubble", "Bath Song"),
          ("teeth", "Brushing Teeth Song"), ("brush", "Brushing Teeth Song"),
          ("tidy", "Clean Up Song"), ("clean", "Clean Up Song"),
          ("wash", "Hand Washing Song"), ("shar", "Sharing Song"),
          ("kind", "Kindness Song"), ("friend", "Friendship Song"),
          ("finger", "Finger Counting Song"), ("count", "Counting Song"),
          ("number", "Numbers Song"), ("rainbow", "Colors Song"),
          ("color", "Colors Song"), ("colour", "Colors Song"),
          ("shape", "Shapes Song"), ("dance", "Dance Song"),
          ("move", "Action Song"), ("weather", "Weather Song"),
          ("rain", "Rain Song"), ("farm", "Farm Animals Song"),
          ("animal", "Animal Song"), ("pet", "Pets Song"),
          ("feel", "Feelings Song"), ("morning", "Good Morning Song"),
          ("bedtime", "Bedtime Song"), ("sleep", "Bedtime Song"),
          ("night", "Bedtime Song"), ("school", "School Song"),
          ("garden", "Garden Song"), ("tree", "Nature Song")]


def search_phrase(song: dict) -> str:
    """Suchbegriff fuer den Titel, z. B. 'Bath Song for Kids': aus dem
    ersten passenden Tag mit 'song' (allgemeine wie 'toddler songs'
    zaehlen nicht), sonst aus dem Thema (Titel, Lernziel, Tags), sonst
    'Nursery Rhymes & Kids Songs'."""
    import re
    for tag in song.get("tags", []):
        t = tag.strip()
        if t.lower() in GENERIC_TAGS:
            continue
        if "song" in t.lower() and 8 <= len(t) <= 40 \
                and t.lower() != song.get("title", "").lower():
            words = t.split()
            phrase = " ".join(wd if (i and wd.lower() in SMALL) else
                              wd[:1].upper() + wd[1:]
                              for i, wd in enumerate(words))
            if not any(k in phrase.lower() for k in
                       ("kid", "toddler", "child", "baby", "preschool")):
                phrase += " for Kids"
            return phrase
    for text in (song.get("title", ""), song.get("learning_goal", ""),
                 " ".join(song.get("tags", []))):
        text = text.lower()
        for word, phrase in TOPICS:
            if re.search(r"\b" + word, text):
                return f"{phrase} for Kids"
    return "Nursery Rhymes & Kids Songs"


def _mmss(t: float) -> str:
    t = int(t)
    return f"{t // 60}:{t % 60:02d}"


def chapters(windows: list[dict]) -> list[str]:
    """YouTube-Kapitel: Start 0:00, mindestens 3, je mindestens 10 s."""
    marks = []
    for w in windows:
        name = w["section"]["name"].replace(" (Repeat)", "")
        if marks and w["start"] - marks[-1][0] < 10:
            # kurzes Intro mit dem ersten Abschnitt zusammenfassen
            if marks[-1][1] == "Intro" and len(marks) == 1:
                marks[-1] = (0.0, name)
            continue
        marks.append((w["start"], name))
    if not marks or marks[0][0] > 0.5:
        marks.insert(0, (0.0, "Intro"))
    marks[0] = (0.0, marks[0][1])
    # letztes Kapitel muss auch >= 10 s lang sein
    total = windows[-1]["end"]
    if len(marks) > 1 and total - marks[-1][0] < 10:
        marks.pop()
    if len(marks) < 3:
        return []
    return [f"{_mmss(t)} {n}" for t, n in marks]


# Titel-Vorlagen (Owner-Freigabe 28.12.2026): bekannter Liedname zuerst,
# danach die Suchbegriffe, die Eltern eintippen. Die alte Vorlage
# "X | Nursery Rhymes & Kids Songs | Tiny Tune Bear" hatte im Median 137
# Aufrufe, "X <Emoji> | <Thema> | Humbi Bear" nur 3.
DEFAULT_TITLES = {
    "classic": "{title} | Nursery Rhymes & Kids Songs | {channel}",
    "original": "{title} | Nursery Rhymes for Toddlers | Kids Songs | {channel}",
    "short": "{title} | Kids Songs | {channel}",
}


def build_title(song: dict, settings: dict) -> str:
    """YouTube-Titel nach settings.json -> titles (hoechstens 100 Zeichen)."""
    channel = settings["brand"]["channel_name"]
    tpl = {**DEFAULT_TITLES, **(settings.get("titles") or {})}
    kind = "classic" if song.get("classic") else "original"
    for key in (kind, "short"):
        t = _clean(tpl[key].format(title=song["title"], channel=channel))
        if len(t) <= 100:
            return t
    return _clean(song["title"])[:100]


def build_metadata(song: dict, settings: dict, windows: list[dict]) -> dict:
    channel = settings["brand"]["channel_name"]
    title = build_title(song, settings)
    # Liedtext ohne Wiederholungen doppelt aufzulisten
    seen, lyric_blocks = set(), []
    for s in song["sections"]:
        if not s.get("lines"):
            continue
        key = tuple(s["lines"])
        if key in seen:
            continue
        seen.add(key)
        lyric_blocks.append("\n".join(s["lines"]))

    if song.get("classic"):
        hook = song.get("description_hook") or (
            f"Sing \"{song['title']}\", the traditional nursery rhyme, with "
            f"{channel} and his friends!")
        hook += (f" {song['title']} is one of the best-loved nursery rhymes "
                 "and kids songs, gently sung with the classic tune and "
                 "on-screen lyrics for toddlers and preschoolers.")
    else:
        hook = song.get("description_hook") or (
            f"Sing along to \"{song['title']}\" with {channel}!")
        hook += (" A gentle nursery rhyme for toddlers and an easy kids "
                 "song for preschoolers, with on-screen lyrics so little "
                 "ones can sing along.")
    parts = [hook]
    if song.get("learning_goal"):
        parts.append(f"What children learn: {song['learning_goal']}")
    chap = chapters(windows)
    if chap:
        parts.append("Chapters:\n" + "\n".join(chap))
    parts.append("Lyrics:\n\n" + "\n\n".join(lyric_blocks))
    if str(song.get("source", "")).startswith("traditional"):
        parts.append("Traditional public-domain nursery rhyme, newly arranged "
                     f"and illustrated by {channel}.")
    parts.append(AI_NOTE.format(channel=channel))
    parts.append(f"Parents: subscribe to {channel} for new sing-along "
                 "songs every week.")
    parts.append("#nurseryrhymes #kidssongs #singalong")
    description = _clean("\n\n".join(parts))[:4900]

    tags, total = [], 0
    extra = (["nursery rhymes & kids songs", "classic nursery rhymes",
              f"{song['title'].lower().replace(',', '')} nursery rhyme"]
             if song.get("classic") else
             ["nursery rhymes for toddlers", "kids songs for toddlers"])
    for t in ([song["title"].lower().replace(",", "")]
              + list(song.get("tags", [])) + extra + BASE_TAGS):
        t = _clean(t).strip()
        if not t or t in tags:
            continue
        if total + len(t) + 2 > 480:
            break
        tags.append(t)
        total += len(t) + 2

    up = settings["upload"]
    return {
        "title": title,
        "description": description,
        "tags": tags,
        "category_id": up["category_id"],
        "made_for_kids": up["made_for_kids"],
        "contains_synthetic_media": up["contains_synthetic_media"],
        "privacy_status": up["privacy_status"],
        "default_language": song.get("language", "en"),
    }


# --------------------------------------------------------------------------
# Shorts / TikTok
# --------------------------------------------------------------------------

def build_short_metadata(song: dict, settings: dict,
                         full_video_id: str | None) -> dict:
    """Texte fuer den YouTube Short (Ausschnitt mit Refrain)."""
    channel = settings["brand"]["channel_name"]
    title = f"{song['title']} | Sing Along with {channel} #shorts"
    if len(title) > 100:
        title = f"{song['title']} #shorts"
    title = _clean(title)[:100]

    parts = [f"Sing along to \"{song['title']}\" with {channel}! "
             "A short sing-along clip for toddlers and preschoolers."]
    if full_video_id:
        parts.append(f"Full song: https://youtu.be/{full_video_id}")
    parts.append(AI_NOTE.format(channel=channel))
    parts.append(f"Parents: subscribe to {channel} for new sing-along "
                 "songs every week.")
    parts.append("#shorts #kidssongs #nurseryrhymes #singalong")
    description = _clean("\n\n".join(parts))

    tags = []
    for t in ["shorts"] + list(song.get("tags", []))[:6] + BASE_TAGS:
        t = _clean(t).strip()
        if t and t not in tags:
            tags.append(t)

    up = settings["upload"]
    return {
        "title": title,
        "description": description,
        "tags": tags[:15],
        "category_id": up["category_id"],
        "made_for_kids": up["made_for_kids"],
        "contains_synthetic_media": up["contains_synthetic_media"],
        "privacy_status": up["privacy_status"],
        "default_language": song.get("language", "en"),
    }


def tiktok_caption(song: dict, settings: dict) -> str:
    """Einzeilige Bildunterschrift fuer TikTok (richtet sich an Eltern)."""
    channel = settings["brand"]["channel_name"]
    tags = list(settings.get("shorts", {}).get("tiktok_hashtags", []))
    # ein passender Hashtag aus dem Lied selbst (z. B. "rainydaysongs")
    for t in song.get("tags", []):
        h = "".join(ch for ch in t.lower() if ch.isalnum())
        if 4 <= len(h) <= 24 and h not in tags:
            tags.insert(0, h)
            break
    text = (f"{song['title']} \U0001F3B5 Sing along with your little one! "
            f"Full song on YouTube: {channel}")
    return _clean(text + " " + " ".join(f"#{t}" for t in tags))
