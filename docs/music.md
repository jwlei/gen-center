# Music

The Music pipeline of [gen-center](../README.md). Songs are played and downloaded in Output, or found in
`output/music`.

Makes songs with vocals from a style and lyrics, with a music workflow saved in ComfyUI, such as YuE2. Each song is
made on its own seed, so a run of several gives several takes of the same song, or with an LLM and Variety, songs
of their own.

```
"warm indie pop, female vocals, 110 BPM" + lyrics with [Verse] and [Chorus] + 3 songs, up to 120 s
  → ComfyUI makes each song (YuE2: a score plan, then the music)
  → output/music/music_<date>_<time>/01_<title>.flac, 02_<title>.flac ... and run.json
```

## Setting it up for YuE2

1. ComfyUI 0.36 or newer, which has YuE2's nodes built in.
2. The model, `yue2_3b_int8_convrot.safetensors`, in ComfyUI's `models/checkpoints` (from
   [Comfy-Org/YuE2 on Hugging Face](https://huggingface.co/Comfy-Org/YuE2/tree/main/checkpoints)).
3. In ComfyUI, open the template **YuE2: Text to Music** and save it as `music_YuE2`.

Settings, Workflows, Refresh shows what the panel found in it: the style and lyrics as typed in its two text boxes,
and the length as the music node's Max Duration.

## Setting it up for ACE-Step 1.5

ACE-Step 1.5 makes songs too, and is the model that sings over a recording or takes its sound (Source, below).

1. The model, `ace_step_1.5_turbo_aio.safetensors`, in ComfyUI's `models/checkpoints` (from
   [Comfy-Org/ace_step_1.5_ComfyUI_files on Hugging Face](https://huggingface.co/Comfy-Org/ace_step_1.5_ComfyUI_files)).
2. In ComfyUI, open the template **ACE-Step 1.5** (Audio) and save it as `music_ACE-Step 1.5`.

For a melody from a source with YuE2, ComfyUI also needs `sheetsage2_bf16.safetensors` in `models/audio_encoders`
(Comfy-Org/YuE2). Links are fetched with yt-dlp (in requirements.txt), which needs [deno](https://deno.com) for
YouTube: `winget install DenoLand.Deno`.

## The panel

Press **Music** at the top, or open `/music`. On a phone, tap Generate again in the footer and pick Music.

- **Workflow:** the workflows saved in ComfyUI with a name starting `music_`, or that save audio and no video or image.
  Its own settings are under **Workflow settings**; the (i) beside each says what it does. Besides steps, sampler and
  the model file, those are the music model's own, as its nodes have them: for ACE-Step its BPM, key, beats per bar,
  language, audio codes, guidance and sampling (temperature, top P, top K, min P) and the shift; for YuE2 its score
  mode and sampling. **ABC planning** has YuE2 write the song out as sheet music first (its melody, and its chords),
  then play and sing it from that plan; off, it makes the music straight from the style and lyrics. The planner's
  own settings fold out under it.
- **Amount:** 1 to 10 songs, each on the next seed after the one before.
- **Length:** the longest a song may be, 10 to 360 seconds. YuE2 can end it sooner, and a long style and lyrics leave
  it less room. A song that runs into its length is cut off there, mid-music: its last 4 seconds fade out, so it
  still ends (not a song put back in its recording, whose end is the recording's).
- **Source:** a song made from part of a recording: a link (YouTube, or any site yt-dlp reads) or **Upload** for a
  file of your own. Leave it empty for a new song. For your own use: don't publish songs made from other people's
  recordings. A link is fetched once and kept in `output/music/sources`, as an upload is.
  - **Make**, by the workflow's model (the others are listed greyed out with the model they need):
    - **New words, same recording** (ACE-Step 1.5): the part is sung again with your lyrics over the recording itself,
      then put back in the whole song with a second's crossfade at each join (untick **Put it back in the whole
      song** for the part alone). **Strength** is how much of it is made again: tried on a real song, 0.4 kept the
      recording and changed few words, 0.6 sang most of the new ones and let the music drift.
    - **New song, its sound** (ACE-Step 1.5): a new song from your style and lyrics with the part as its sound
      reference. Best from a part without singing: on a real song, a voice in the part garbled the new words.
    - **New version, its melody** (YuE2): SheetSage2 writes the part's melody out as a score, and YuE2 sings your
      lyrics to it in your style.
  - **Part:** where it starts and ends, as m:ss.
  - **Listening:** with an LLM writing the song, the part is listened to first, and the LLM is given its sound and,
    unless you typed lyrics, its words. The sound is the style's starting point, unless the idea asks for another,
    so a song sung over its recording keeps its sound. An idea such as "Translate to Norwegian" is about the words,
    translated line for line to fit the music. Who listens follows the LLM, so a recording goes to Google only when
    Gemini writes:
    - **Gemini** hears the whole part in one call, its words and its sound. Each of its models gets 90 seconds, in one
      pass through them; if none answers, Whisper hears the words.
    - **Local:** Whisper hears the words (faster-whisper's large-v3-turbo, on the CPU, about a minute for a
      2.5-minute part), and the local Gemma 4 the sound, from 30 seconds in the part's middle (given a whole song it
      said nothing). Gemma 4 12B's own builds hear through their vision projector's audio encoder; a fine-tune may
      not (one replied with a made-up tool call), and its reply is then dropped with a warning. Qwen3 14B can't.

    What was heard is kept by the part's contents in `output/music/sources`, so a part is listened to once, and
    Brief & prompt shows it as **Heard in the source**. Without faster-whisper a local run has no words to work from.
  - **As long as the source** (on by default): the songs are as long as the part, whatever Make, and without an end the
    part goes to the end of the recording (at most 6 minutes); Length is greyed out. Off, a part without an end goes
    on for Length, and a new song with its sound is as long as Length (new words and a melody are always as long as
    the part).
- **Song:** who writes it, as on Image and Video.
  - **LLM** (Gemini or the local model, as for prompts): the box is **Idea**, what the song is about and how it should
    sound in your own words, and the LLM writes the style and the lyrics from it, about a line every eight seconds of
    Length, always ending with an `[Outro]` that closes the song (a reply without one is asked again). At a line every
    five seconds, every YuE2 song ran into its length and was cut off mid-chorus. Left empty, it picks a song itself.
    Lyrics you type are sung word for word, and it writes only the title and style for them. Status shows this as the
    **Lyrics** step; the songs' run keeps your idea beside what was written.
  - **Variety**, with two songs or more: how different they are, as on Image. **Slight** (the default) is takes of one
    song, written once; **Mixed** keeps the idea and the sound and writes each song new words; **Wide** makes each
    clearly its own. The chips say what changes (tap once) or stays (twice): subject and lyrics; genre, mood, voice,
    tempo, instruments and sound. Each song after the first is written told the ones before it. Kept lyrics are the
    first song's, sung again. Output shows each such song's own title, style and lyrics.
  - **Exact:** your style and lyrics go in as you typed them.
- **Style:** genre, voice, language, tempo, instruments and mood. Musical directions go here, not in the lyrics.
- **Song wizard** (the wand by Style): the Visual wizard of Image and Video, for a song. One step at a time:
  language (Norwegian as Bokmål or Nynorsk), occasion (Christmas, a birthday, a lullaby), genre (up to two, blended),
  mood (up to two), voice, tempo, instruments (up to four), sound (an era or a production) and structure. What's picked shows as chips under Style.
  With **Exact**, the picks' tags go after your style, in the order YuE2 reads them; with an **LLM**, it's told each is
  a requirement, as the idea is, and the structure shapes the lyrics. Picks alone are a style: the box may stay empty.
  A card plays its sample, where one is made: the same two lines sung each time, only that card's words changed.
  `python scripts/make_music_samples.py` makes them (a few hours on one GPU; `--only genre`, `--list`), into
  `panel/static/sounds/yue2/`. Language and structure have none.
- **Lyrics:** only the words to sing, with `[Verse]`, `[Chorus]`, `[Bridge]` or `[Outro]` on a line of their own
  before each part and an empty line between parts.
- **Title:** names the songs' files; left empty, the LLM's title or the first sung line does.

Output, while Music is chosen, lists each run newest first, with its style, its lyrics folded away, and a player and
Download for each song. A song is deleted with two taps on Delete; a run goes with its last song.

The queue, Status, ETA and notifications treat a Music job as any other. The estimate is learned per workflow, as
seconds of work per second of song.

## Other music workflows

Any workflow that takes lyrics works: the panel fills the style into the `style`, `tags`, `prompt` or `caption` input
beside the lyrics (ACE-Step's `tags`, say), or the text node feeding it, and the length into `max_duration`, `seconds`
or `duration`. Where it guesses wrong, tag the node's title in ComfyUI: `gc:prompt` for the style, `gc:lyrics`,
`gc:seconds`. The song is saved in the format the workflow's Save Audio node chooses (FLAC, MP3, Opus or WAV).

## From the command line

```
python -m pipelines.music.main --workflow logs/workflows/music_YuE2.json --style "dream pop, airy female vocals" \
    --lyrics-file song.txt --seconds 150 --count 2 --seed 42
```

`--option NAME=VALUE` sets one of the workflow's own settings, as the panel lists them. `--llm gemini` or `--llm local`
(with `--local-model`) has an LLM write the style and lyrics first, from the idea in `--style`. `--sound STEP=ID` is a
song wizard pick, repeatable (`--sound genre=indie_pop,folk --sound voice=female_warm`); the ids are in
`core/sounds.py`.

A song from a source: `--source` (a link or a file), `--edit lyrics|sound|melody`, `--start` and `--end` (seconds or
m:ss), `--match-length` for songs as long as the part (to the end of the recording without `--end`), with
`--strength` and `--no-splice` for new words. With `--llm` and `--count` over 1, `--variety slight|mixed|wide`,
`--vary` and `--keep` (comma-separated: subject, lyrics, genre, mood, voice, tempo, instruments, sound) say how the
songs differ.

```
python -m pipelines.music.main --workflow "logs/workflows/music_ACE-Step_1.5.json" --style "dance pop, female vocal"     --lyrics-file verse.txt --source https://youtu.be/... --start 0:17.5 --end 0:40 --edit lyrics --strength 0.55
```

## Not yet

A source's vocals aren't separated from its music, which would let "its sound" take only the instruments.

A stopped run keeps the songs it made but isn't continued: start it again for the rest. Music has no presets yet.
