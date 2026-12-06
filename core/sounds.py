"""
Song: what you pick in the Music form's wizard (the Visual wizard's dialog, panel/static/visual-wizard.js), a card a
step: the language, occasion, genre, mood, voice, tempo, instruments, sound and era, and the song's structure. Each card
is a few words, the tags YuE2 reads in a style. With Exact, the picks' tags go after your style, in the order YuE2's
template asks for (language, genre, voice, tempo, instruments, then the mood and sound); with an LLM writing the song,
it's told them as requirements (paragraph), and it writes them into its style. Structure is the LLM's alone: with Exact,
the lyrics you typed are the song's structure.

The form sends sound_<step>; the pipeline gets them as --sound STEP=ID, repeatable. A card's sample is a short song
made with only its own step changed from a neutral one (sample_style), by scripts/make_music_samples.py, as
panel/static/sounds/<family>/<step>-<id>.mp3; a card without one shows its words.

A new card is one line in its step's table below, and its sample one run of the script.
"""

# --- The cards: (id, what its card says, its kind or None, the words a style gets) ---

OCCASION_KINDS = ("Seasons & holidays", "Celebrations", "Love & life", "For children")
OCCASIONS = (
    ("christmas", "Christmas", "Seasons & holidays", "Christmas song, festive"),
    ("christmas_carol", "Christmas carol", "Seasons & holidays", "classic Christmas carol, timeless and warm"),
    ("winter", "Winter", "Seasons & holidays", "wintry, snowy atmosphere"),
    ("summer", "Summer", "Seasons & holidays", "summer anthem, sunny and carefree"),
    ("halloween", "Halloween", "Seasons & holidays", "Halloween song, spooky fun"),
    ("new_year", "New Year", "Seasons & holidays", "New Year's Eve celebration, countdown energy"),
    ("easter", "Easter & spring", "Seasons & holidays", "spring song, fresh and blooming"),
    ("birthday", "Birthday", "Celebrations", "birthday song, celebratory"),
    ("wedding", "Wedding", "Celebrations", "wedding song, romantic and celebratory"),
    ("anniversary", "Anniversary", "Celebrations", "anniversary song, devoted and grateful"),
    ("graduation", "Graduation", "Celebrations", "graduation song, proud and forward-looking"),
    ("party", "Party", "Celebrations", "party anthem, singalong"),
    ("national_day", "National day", "Celebrations", "national day celebration, proud and festive"),
    ("sports", "Sports anthem", "Celebrations", "stadium sports anthem, chant-along"),
    ("love", "Love song", "Love & life", "love song"),
    ("breakup", "Breakup", "Love & life", "breakup song, heartbroken"),
    ("friendship", "Friendship", "Love & life", "song about friendship, loyal and warm"),
    ("tribute", "Tribute", "Love & life", "heartfelt tribute song"),
    ("farewell", "Farewell", "Love & life", "farewell song, bittersweet goodbye"),
    ("road_trip", "Road trip", "Love & life", "road trip song, open-road freedom"),
    ("motivation", "Motivation", "Love & life", "motivational anthem, never give up"),
    ("homesick", "Home", "Love & life", "song about home, longing and belonging"),
    ("lullaby", "Lullaby", "For children", "lullaby, gentle and soothing"),
    ("kids", "Children's song", "For children", "children's song, simple and singalong"),
    ("kids_dance", "Kids' dance", "For children", "playful kids' dance song, bouncy"),
)

GENRE_KINDS = ("Pop", "Rock & metal", "Electronic", "Hip hop & R&B", "Folk & country", "Jazz, blues & soul",
               "Classical & cinematic", "World & Latin", "Nordic")
GENRES = (
    ("pop", "Pop", "Pop", "contemporary pop"),
    ("indie_pop", "Indie pop", "Pop", "indie pop"),
    ("synth_pop", "Synth-pop", "Pop", "synth-pop"),
    ("dream_pop", "Dream pop", "Pop", "dream pop, hazy and reverb-drenched"),
    ("dance_pop", "Dance pop", "Pop", "dance pop"),
    ("acoustic_pop", "Acoustic pop", "Pop", "acoustic pop"),
    ("pop_ballad", "Pop ballad", "Pop", "pop ballad"),
    ("k_pop", "K-pop", "Pop", "K-pop, polished and punchy"),
    ("j_pop", "J-pop", "Pop", "J-pop, bright and melodic"),
    ("hyperpop", "Hyperpop", "Pop", "hyperpop, glitchy and maximal"),
    ("rock", "Rock", "Rock & metal", "rock"),
    ("indie_rock", "Indie rock", "Rock & metal", "indie rock"),
    ("alt_rock", "Alternative rock", "Rock & metal", "alternative rock"),
    ("classic_rock", "Classic rock", "Rock & metal", "classic rock"),
    ("pop_punk", "Pop punk", "Rock & metal", "pop punk"),
    ("punk", "Punk", "Rock & metal", "raw punk rock"),
    ("hard_rock", "Hard rock", "Rock & metal", "hard rock"),
    ("metal", "Metal", "Rock & metal", "heavy metal"),
    ("grunge", "Grunge", "Rock & metal", "grunge"),
    ("shoegaze", "Shoegaze", "Rock & metal", "shoegaze"),
    ("post_rock", "Post-rock", "Rock & metal", "post-rock, slow-building crescendos"),
    ("edm", "EDM", "Electronic", "EDM, festival drop"),
    ("house", "House", "Electronic", "house"),
    ("deep_house", "Deep house", "Electronic", "deep house"),
    ("techno", "Techno", "Electronic", "techno"),
    ("trance", "Trance", "Electronic", "trance"),
    ("drum_and_bass", "Drum and bass", "Electronic", "drum and bass"),
    ("dubstep", "Dubstep", "Electronic", "dubstep"),
    ("synthwave", "Synthwave", "Electronic", "synthwave, retro 80s"),
    ("lofi_beats", "Lo-fi beats", "Electronic", "lo-fi hip hop beats"),
    ("ambient", "Ambient", "Electronic", "ambient electronic"),
    ("eurodance", "Eurodance", "Electronic", "90s eurodance"),
    ("hip_hop", "Hip hop", "Hip hop & R&B", "hip hop"),
    ("trap", "Trap", "Hip hop & R&B", "trap"),
    ("boom_bap", "Boom bap", "Hip hop & R&B", "boom bap hip hop"),
    ("rnb", "R&B", "Hip hop & R&B", "contemporary R&B"),
    ("neo_soul", "Neo-soul", "Hip hop & R&B", "neo-soul"),
    ("folk", "Folk", "Folk & country", "folk"),
    ("indie_folk", "Indie folk", "Folk & country", "indie folk"),
    ("singer_songwriter", "Singer-songwriter", "Folk & country", "singer-songwriter"),
    ("country", "Country", "Folk & country", "country"),
    ("americana", "Americana", "Folk & country", "americana"),
    ("bluegrass", "Bluegrass", "Folk & country", "bluegrass"),
    ("celtic", "Celtic", "Folk & country", "Celtic folk"),
    ("jazz", "Jazz", "Jazz, blues & soul", "jazz"),
    ("smooth_jazz", "Smooth jazz", "Jazz, blues & soul", "smooth jazz"),
    ("swing", "Swing", "Jazz, blues & soul", "big band swing"),
    ("bossa_nova", "Bossa nova", "Jazz, blues & soul", "bossa nova"),
    ("blues", "Blues", "Jazz, blues & soul", "blues"),
    ("soul", "Soul", "Jazz, blues & soul", "soul"),
    ("motown", "Motown", "Jazz, blues & soul", "60s Motown soul"),
    ("gospel", "Gospel", "Jazz, blues & soul", "gospel"),
    ("funk", "Funk", "Jazz, blues & soul", "funk"),
    ("disco", "Disco", "Jazz, blues & soul", "disco"),
    ("orchestral", "Cinematic orchestral", "Classical & cinematic", "cinematic orchestral"),
    ("epic", "Epic trailer", "Classical & cinematic", "epic trailer music"),
    ("classical_piano", "Classical piano", "Classical & cinematic", "classical piano"),
    ("musical", "Musical theatre", "Classical & cinematic", "musical theatre"),
    ("game", "Video game", "Classical & cinematic", "video game soundtrack"),
    ("anime", "Anime opening", "Classical & cinematic", "anime opening theme"),
    ("latin_pop", "Latin pop", "World & Latin", "Latin pop"),
    ("reggaeton", "Reggaeton", "World & Latin", "reggaeton"),
    ("salsa", "Salsa", "World & Latin", "salsa"),
    ("flamenco", "Flamenco", "World & Latin", "flamenco"),
    ("reggae", "Reggae", "World & Latin", "reggae"),
    ("afrobeats", "Afrobeats", "World & Latin", "afrobeats"),
    ("bollywood", "Bollywood", "World & Latin", "Bollywood"),
    ("nordic_pop", "Scandinavian pop", "Nordic", "Scandinavian pop"),
    ("nordic_folk", "Nordic folk", "Nordic", "Nordic folk"),
    ("visesang", "Visesang", "Nordic", "Scandinavian visesang, storytelling ballad"),
    ("dansband", "Dansband", "Nordic", "Scandinavian dansband"),
    ("schlager", "Schlager", "Nordic", "schlager"),
)

MOODS = (
    ("happy", "Happy", None, "happy"),
    ("uplifting", "Uplifting", None, "uplifting"),
    ("energetic", "Energetic", None, "energetic"),
    ("playful", "Playful", None, "playful"),
    ("euphoric", "Euphoric", None, "euphoric"),
    ("triumphant", "Triumphant", None, "triumphant"),
    ("hopeful", "Hopeful", None, "hopeful"),
    ("cozy", "Cozy", None, "cozy"),
    ("tender", "Tender", None, "tender"),
    ("romantic", "Romantic", None, "romantic"),
    ("dreamy", "Dreamy", None, "dreamy"),
    ("calm", "Calm", None, "calm"),
    ("nostalgic", "Nostalgic", None, "nostalgic"),
    ("bittersweet", "Bittersweet", None, "bittersweet"),
    ("melancholic", "Melancholic", None, "melancholic"),
    ("sad", "Sad", None, "sad"),
    ("groovy", "Groovy", None, "groovy"),
    ("mysterious", "Mysterious", None, "mysterious"),
    ("dark", "Dark", None, "dark"),
    ("spooky", "Spooky", None, "spooky"),
    ("angry", "Angry", None, "angry"),
    ("defiant", "Defiant", None, "defiant"),
    ("epic", "Epic", None, "epic"),
)

VOICE_KINDS = ("Female", "Male", "Together", "Rap & spoken")
VOICES = (
    ("female_warm", "Warm female", "Female", "warm female vocal"),
    ("female_bright", "Bright pop female", "Female", "bright pop female vocal"),
    ("female_breathy", "Breathy female", "Female", "breathy, intimate female vocal"),
    ("female_powerful", "Powerful female", "Female", "powerful belting female vocal"),
    ("female_soulful", "Soulful female", "Female", "soulful female vocal"),
    ("female_husky", "Husky female", "Female", "husky, smoky female vocal"),
    ("female_folk", "Gentle folk female", "Female", "gentle folk female vocal"),
    ("female_soprano", "Soprano", "Female", "clear operatic soprano"),
    ("male_warm", "Warm male", "Male", "warm male vocal"),
    ("male_raspy", "Raspy male", "Male", "raspy rock male vocal"),
    ("male_baritone", "Deep baritone", "Male", "deep baritone male vocal"),
    ("male_tenor", "Soaring tenor", "Male", "soaring tenor male vocal"),
    ("male_soulful", "Soulful male", "Male", "soulful male vocal"),
    ("male_falsetto", "Falsetto male", "Male", "airy falsetto male vocal"),
    ("male_crooner", "Crooner", "Male", "smooth crooner male vocal"),
    ("male_gritty", "Gritty male", "Male", "gritty blues male vocal"),
    ("duet", "Duet", "Together", "male and female duet"),
    ("harmonies", "Group harmonies", "Together", "close group vocal harmonies"),
    ("choir", "Choir", "Together", "full choir"),
    ("gospel_choir", "Gospel choir", "Together", "gospel choir"),
    ("kids_choir", "Children's choir", "Together", "children's choir"),
    ("rap_male", "Male rap", "Rap & spoken", "male rap vocal"),
    ("rap_female", "Female rap", "Rap & spoken", "female rap vocal"),
    ("spoken", "Spoken word", "Rap & spoken", "spoken word vocal"),
)

LANGUAGES = (
    ("english", "English", None, "English"),
    # Norwegian is written two ways, and an LLM told only "Norwegian" writes Bokmål: each says which. Bokmål keeps the
    # id it had as plain Norwegian, so forms and runs from before still read.
    ("norwegian", "Norwegian (Bokmål)", None, "Norwegian (Bokmål)"),
    ("nynorsk", "Norwegian (Nynorsk)", None, "Norwegian (Nynorsk)"),
    ("swedish", "Swedish", None, "Swedish"),
    ("danish", "Danish", None, "Danish"),
    ("finnish", "Finnish", None, "Finnish"),
    ("german", "German", None, "German"),
    ("dutch", "Dutch", None, "Dutch"),
    ("french", "French", None, "French"),
    ("spanish", "Spanish", None, "Spanish"),
    ("italian", "Italian", None, "Italian"),
    ("portuguese", "Portuguese", None, "Portuguese"),
    ("japanese", "Japanese", None, "Japanese"),
    ("korean", "Korean", None, "Korean"),
    ("mandarin", "Mandarin", None, "Mandarin Chinese"),
    ("cantonese", "Cantonese", None, "Cantonese"),
)

TEMPOS = (
    ("very_slow", "Very slow", None, "very slow, 60 BPM"),
    ("slow", "Slow", None, "slow, 72 BPM"),
    ("relaxed", "Relaxed", None, "relaxed, 88 BPM"),
    ("mid", "Mid-tempo", None, "mid-tempo, 100 BPM"),
    ("upbeat", "Upbeat", None, "upbeat, 116 BPM"),
    ("fast", "Fast", None, "fast, 128 BPM"),
    ("very_fast", "Very fast", None, "very fast, 150 BPM"),
    ("half_time", "Half-time", None, "half-time feel, 140 BPM"),
)

INSTRUMENT_KINDS = ("Keys", "Guitars & strings", "Drums & beats", "Orchestra & winds", "Electronic", "Folk & festive")
INSTRUMENTS = (
    ("piano", "Piano", "Keys", "piano"),
    ("rhodes", "Rhodes", "Keys", "Rhodes electric piano"),
    ("organ", "Hammond organ", "Keys", "Hammond organ"),
    ("church_organ", "Church organ", "Keys", "church organ"),
    ("acoustic_guitar", "Acoustic guitar", "Guitars & strings", "acoustic guitar"),
    ("electric_guitar", "Clean electric", "Guitars & strings", "clean electric guitar"),
    ("jangly_guitar", "Jangly guitar", "Guitars & strings", "jangly electric guitar"),
    ("distorted_guitar", "Distorted guitar", "Guitars & strings", "distorted electric guitar"),
    ("slide_guitar", "Slide guitar", "Guitars & strings", "slide guitar"),
    ("bass", "Electric bass", "Guitars & strings", "melodic electric bass"),
    ("upright_bass", "Double bass", "Guitars & strings", "double bass"),
    ("ukulele", "Ukulele", "Guitars & strings", "ukulele"),
    ("banjo", "Banjo", "Guitars & strings", "banjo"),
    ("mandolin", "Mandolin", "Guitars & strings", "mandolin"),
    ("harp", "Harp", "Guitars & strings", "harp"),
    ("live_drums", "Live drums", "Drums & beats", "punchy live drums"),
    ("brushed_drums", "Brushed drums", "Drums & beats", "brushed drums"),
    ("drum_machine", "Drum machine", "Drums & beats", "vintage drum machine"),
    ("trap_808", "808s", "Drums & beats", "808 bass and trap hi-hats"),
    ("four_on_floor", "Four on the floor", "Drums & beats", "four-on-the-floor kick"),
    ("handclaps", "Handclaps", "Drums & beats", "handclaps"),
    ("percussion", "Hand percussion", "Drums & beats", "hand percussion, congas"),
    ("strings", "String section", "Orchestra & winds", "lush string section"),
    ("violin", "Violin", "Orchestra & winds", "solo violin"),
    ("cello", "Cello", "Orchestra & winds", "cello"),
    ("brass", "Brass section", "Orchestra & winds", "brass section"),
    ("trumpet", "Trumpet", "Orchestra & winds", "trumpet"),
    ("saxophone", "Saxophone", "Orchestra & winds", "saxophone"),
    ("flute", "Flute", "Orchestra & winds", "flute"),
    ("timpani", "Cinematic drums", "Orchestra & winds", "timpani and cinematic drums"),
    ("synth_pads", "Synth pads", "Electronic", "warm synth pads"),
    ("synth_bass", "Synth bass", "Electronic", "synth bass"),
    ("arpeggio", "Arpeggiated synths", "Electronic", "arpeggiated synths"),
    ("supersaw", "Supersaw leads", "Electronic", "supersaw leads"),
    ("chiptune", "Chiptune", "Electronic", "8-bit chiptune"),
    ("vocoder", "Vocoder", "Electronic", "vocoder"),
    ("fiddle", "Fiddle", "Folk & festive", "fiddle"),
    ("hardanger", "Hardanger fiddle", "Folk & festive", "Hardanger fiddle"),
    ("accordion", "Accordion", "Folk & festive", "accordion"),
    ("sleigh_bells", "Sleigh bells", "Folk & festive", "sleigh bells"),
    ("glockenspiel", "Glockenspiel", "Folk & festive", "glockenspiel"),
    ("bagpipes", "Bagpipes", "Folk & festive", "bagpipes"),
    ("steel_drums", "Steel drums", "Folk & festive", "steel drums"),
    ("sitar", "Sitar", "Folk & festive", "sitar"),
)

SOUND_KINDS = ("Era", "Production")
SOUNDS = (
    ("fifties", "1950s", "Era", "1950s doo-wop era"),
    ("sixties", "1960s", "Era", "1960s vintage"),
    ("seventies", "1970s", "Era", "1970s analog warmth"),
    ("eighties", "1980s", "Era", "1980s, gated reverb"),
    ("nineties", "1990s", "Era", "1990s"),
    ("noughties", "2000s", "Era", "2000s pop production"),
    ("modern", "Modern", "Era", "modern 2020s production"),
    ("polished", "Polished", "Production", "polished radio-ready mix"),
    ("lofi", "Lo-fi", "Production", "lo-fi, tape hiss, warm and dusty"),
    ("live", "Live band", "Production", "live band recording, room sound"),
    ("intimate", "Intimate", "Production", "intimate, close-mic, stripped back"),
    ("unplugged", "Unplugged", "Production", "acoustic unplugged"),
    ("stadium", "Stadium", "Production", "big stadium sound, huge reverb"),
    ("wall_of_sound", "Wall of sound", "Production", "wall of sound"),
    ("vinyl", "Vintage vinyl", "Production", "vintage vinyl warmth, crackle"),
)

# How the song is laid out: told to the LLM writing the lyrics, never a style tag.
STRUCTURES = (
    ("classic", "Verse and chorus", None, "verse, chorus, verse, chorus, bridge, chorus"),
    ("short", "Short and catchy", None, "short: verse, chorus, chorus, with a hook that repeats"),
    ("story", "Story ballad", None, "a story told over several verses, with a short refrain between them"),
    ("anthem", "Anthem", None, "an anthem: a big repeated chorus and a chant-along hook"),
    ("rap_hook", "Rap with sung hook", None, "rapped verses with a sung chorus hook"),
    ("call_response", "Call and response", None, "call and response lines between the lead and the backing vocals"),
    ("build", "Building to the end", None, "verses and choruses building to a last, bigger chorus"),
)

# --- The steps: (name, heading, its short name along the top, what it's called when told, how many can be picked,
# its table, its kinds). In the wizard's order: the language it's sung in first, as it decides much of the rest, then
# what the song is for and is, its voice, its pace and sound, and its layout last.
STEPS = (
    ("language", "Language", "Language", "language", 1, LANGUAGES, ()),
    ("occasion", "Occasion", "Occasion", "occasion", 1, OCCASIONS, OCCASION_KINDS),
    ("genre", "Genre", "Genre", "genre", 2, GENRES, GENRE_KINDS),
    ("mood", "Mood", "Mood", "mood", 2, MOODS, ()),
    ("voice", "Voice", "Voice", "voice", 1, VOICES, VOICE_KINDS),
    ("tempo", "Tempo", "Tempo", "tempo", 1, TEMPOS, ()),
    ("instruments", "Instruments", "Instr.", "instruments", 4, INSTRUMENTS, INSTRUMENT_KINDS),
    ("sound", "Sound & era", "Sound", "sound and era", 1, SOUNDS, SOUND_KINDS),
    ("structure", "Structure", "Structure", "song structure", 1, STRUCTURES, ()),
)
ORDER = tuple(name for name, *_ in STEPS)
CARDS = {name: {id_: (label, words) for id_, label, _, words in table} for name, _, _, _, _, table, _ in STEPS}
KIND_OF = {name: {id_: kind for id_, _, kind, _ in table if kind} for name, _, _, _, _, table, _ in STEPS}
TOLD = {name: told for name, _, _, told, *_ in STEPS}
MOST = {name: most for name, _, _, _, most, *_ in STEPS}
# The order a style's tags go in, as YuE2's template asks: "Language + Genre + Vocal Character + Tempo + Instruments
# + Musical Characteristics". The occasion goes with the genre it colours. Structure is never a tag.
STYLE_ORDER = ("language", "occasion", "genre", "voice", "tempo", "instruments", "mood", "sound")
# A step's note in the wizard, under its cards.
NOTES = {
    "language": "YuE2 sings English, Mandarin, Cantonese, Japanese and Korean best; others can come out accented.",
    "structure": "For the LLM writing the lyrics. With Exact, the lyrics you typed are the structure.",
}

# --- A card's sample: a short song with only its own step changed from these ---
NEUTRAL = {"language": "English", "genre": "contemporary pop", "voice": "clear female vocal", "tempo": "100 BPM",
           "instruments": "piano, bass, drums", "mood": "warm"}
SAMPLE_LYRICS = ("[Verse]\nMorning light across the window\nCity waking down below\n\n"
                 "[Chorus]\nRun with me into the sunlight\nLeave the shadows far behind")
SAMPLE_SECONDS = 30
SAMPLE_SEED = 20261206
# Language is heard in the lyrics, which stay English, and structure only in a whole song: neither has samples.
NO_SAMPLES = ("language", "structure")
SAMPLE_EXTENSION = ".mp3"
DEFAULT_SET = "yue2"


def form_names(step):
    """Its fields in the form, one a pick: sound_genre, sound_genre_2."""
    return [f"sound_{step}"] + [f"sound_{step}_{n}" for n in range(2, MOST[step] + 1)]


def sample_name(step, card):
    return f"{step}-{card}{SAMPLE_EXTENSION}"


def steps(sets=None):
    """
    The wizard's steps for Music, as the page gets them, in the Visual wizard's shape (core/visuals.py steps): each its
    name, heading, short, how many can be picked (most), its fields, its kinds and its cards {id, label, words, kind,
    sound: its sample's address where one is made}; a step's note. sets: {family: the sample files made for it}.
    """
    sets = sets or {}
    families = sorted(sets, key=lambda family: (family != DEFAULT_SET, family))
    out = []
    for name, heading, short, _, most, table, kinds in STEPS:
        cards = []
        for id_, label, kind, words in table:
            family = next((family for family in families if sample_name(name, id_) in sets[family]), None)
            cards.append({"id": id_, "label": label, "words": words, **({"kind": kind} if kind else {}),
                          **({"sound": f"/static/sounds/{family}/{sample_name(name, id_)}"} if family else {})})
        out.append({"name": name, "heading": heading, "short": short, "chip": None, "most": most,
                    "fields": form_names(name), "cards": cards, **({"kinds": list(kinds)} if kinds else {}),
                    **({"note": NOTES[name]} if name in NOTES else {})})
    return out


def _ids(value):
    if isinstance(value, (list, tuple)):
        return [str(card) for card in value if card]
    return [card.strip() for card in str(value or "").split(",") if card.strip()]


def parse(values):
    """{step: [cards]} from --sound's STEP=ID values (a blend as STEP=ID,ID), in step order. ValueError for one it
    doesn't know, or more than its step takes."""
    chosen = {}
    for value in values or ():
        step, _, cards = str(value).partition("=")
        step = step.strip()
        if step not in CARDS:
            raise ValueError(f"'{step}' is not a song wizard step: {', '.join(ORDER)}.")
        for card in _ids(cards):
            if card not in CARDS[step]:
                raise ValueError(f"'{card}' is not a {TOLD[step]} the song wizard has.")
            if card not in chosen.setdefault(step, []):
                chosen[step].append(card)
        if len(chosen.get(step, ())) > MOST[step]:
            raise ValueError(f"at most {MOST[step]} of {TOLD[step]}.")
    return {step: chosen[step] for step in ORDER if chosen.get(step)}


def picked(chosen):
    """{step: [cards]} however it was given, only the steps with a pick."""
    return {step: _ids(chosen[step]) for step in ORDER if chosen and _ids(chosen.get(step))}


def flags_from_form(form):
    """(--sound flags, None) or (None, the problem) from the form's sound_<step> fields. A step left empty sends nothing."""
    flags = []
    for step in ORDER:
        cards = []
        for name in form_names(step):
            card = (form.get(name) or "").strip()
            if not card or card in cards:
                continue
            if card not in CARDS[step]:
                return None, f"Unknown {TOLD[step]} in the song wizard."
            cards.append(card)
        if cards:
            flags += ["--sound", f"{step}={','.join(cards)}"]
    return flags, None


def labels(chosen):
    """What a run's picks say, a step each: [('Genre', 'Indie pop + Folk'), ...]."""
    headings = {name: heading for name, heading, *_ in STEPS}
    return [(headings[step], " + ".join(CARDS[step][card][0] for card in cards)) for step, cards in picked(chosen).items()]


def style_tags(chosen):
    """The picks as a style's tags, in YuE2's order: 'Norwegian, Christmas song, festive, acoustic pop, warm female
    vocal'. '' without any."""
    chosen = picked(chosen)
    return ", ".join(CARDS[step][card][1] for step in STYLE_ORDER for card in chosen.get(step, ()))


def appended(style, chosen):
    """Your style as typed, with the picks' tags after it; unchanged without any."""
    tags = style_tags(chosen)
    style = (style or "").strip().rstrip(",.")
    return f"{style}, {tags}" if style and tags else style or tags


def paragraph(chosen):
    """
    What the LLM writing the song is told of the picks ('' without any): all of them are required, the style's in the
    style and the structure in how the lyrics are laid out.
    """
    chosen = picked(chosen)
    if not chosen:
        return ""
    said = "\n".join(f"- {TOLD[step]}: {'; '.join(CARDS[step][card][1] for card in cards)}" for step, cards in chosen.items())
    return ("\n\nThe person also chose these in the song wizard. Each is a requirement, as the idea is: put the musical "
            "ones in the style, write the lyrics in any language chosen here, and lay the lyrics out as the structure says.\n" + said)


def sample_style(step, card):
    """The style its card's sample is made from: the neutral one, with only this step's words in place of its own."""
    tags = dict(NEUTRAL)
    words = CARDS[step][card][1]
    if step == "occasion":
        tags["genre"] = f"{words}, {tags['genre']}"
    elif step == "sound":
        tags["mood"] = f"{tags['mood']}, {words}"
    else:
        tags[step] = words
    return ", ".join(tags[name] for name in ("language", "genre", "voice", "tempo", "instruments", "mood"))


def samples():
    """(step, card, style) for every card with a sample to make."""
    return [(step, card, sample_style(step, card)) for step in ORDER if step not in NO_SAMPLES for card in CARDS[step]]
