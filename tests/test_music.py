"""
The Music side: which inputs a music workflow fills, the pipeline making songs against the fake ComfyUI, and the panel
queueing, listing, serving and deleting them. Nothing reaches a real ComfyUI; every file goes to a throwaway folder.
"""
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fakes  # noqa: E402, sets the throwaway folder before anything else loads

from core import saved_workflows as sw, sounds, variety, workflow_options  # noqa: E402
from panel import app as _all_sides  # noqa: E402,F401
from panel import music as music_panel  # noqa: E402
from panel import server as webapp  # noqa: E402
import subprocess  # noqa: E402

from pipelines.music import edits, hearing, main as pipeline, songs, source as sources, writer  # noqa: E402
from pipelines.music.comfy import MusicClient  # noqa: E402
from pipelines.music.run_eta import RunEta  # noqa: E402

WRITTEN = {"title": "Open Road", "style": "English, indie pop, warm female vocal, 110 BPM, guitars, uplifting",
           "lyrics": "[Verse]\nWindows down\n\n[Chorus]\nOpen road\n\n[Outro]\nHome again", "asked": ["Road trip song", "Female vocal"]}
# The words Whisper heard in a source's part.
HEARD = "Sweet nights\nDancing slow"


def node(kind, inputs, title=None):
    return {"class_type": kind, "inputs": inputs, "_meta": {"title": title or kind}}


def yue2_api():
    """ComfyUI's YuE2 Text to Music template as the panel makes it: style and lyrics typed in text nodes feeding both
    the planner and the music node, whose length the latent takes."""
    return {
        "1": node("CheckpointLoaderSimple", {"ckpt_name": "yue2_3b_int8_convrot.safetensors"}),
        "2": node("PrimitiveStringMultiline", {"value": "indie pop, warm female vocals"}, "Text (Style)"),
        "3": node("PrimitiveStringMultiline", {"value": "[Verse]\nMorning light"}, "Text (Lyrics)"),
        "4": node("YuE2GenerateABC", {"clip": ["1", 1], "style": ["2", 0], "lyrics": ["3", 0], "seed": 0, "mode": "full"}),
        "5": node("YuE2GenerateMusic", {"clip": ["1", 1], "style": ["2", 0], "lyrics": ["3", 0], "abc": ["4", 0], "seed": 0,
                                        "mode": "full", "max_duration": 120}),
        "6": node("EmptyYuE2LatentAudio", {"seconds": ["5", 1], "batch_size": 1}),
        "7": node("KSampler", {"model": ["1", 0], "positive": ["5", 0], "negative": ["5", 0], "latent_image": ["6", 0],
                               "seed": 0, "steps": 32, "cfg": 1}),
        "8": node("VAEDecodeAudio", {"samples": ["7", 0], "vae": ["1", 2]}),
        "10": node("SaveAudioAdvanced", {"audio": ["8", 0], "filename_prefix": "audio/YuE2", "format": "flac"}),
    }


def ace_api():
    """ComfyUI's ACE-Step 1.5 template as the panel makes it: one length, typed in its text encoder and its latent."""
    return {
        "1": node("CheckpointLoaderSimple", {"ckpt_name": "ace_step_1.5_turbo_aio.safetensors"}),
        "2": node("TextEncodeAceStepAudio1.5", {"clip": ["1", 1], "tags": "pop", "lyrics": "[Verse]\nHello", "seed": 0, "bpm": 120,
                                                "duration": 120, "keyscale": "E minor", "generate_audio_codes": True}),
        "3": node("EmptyAceStep1.5LatentAudio", {"seconds": 120, "batch_size": 1}),
        "4": node("ConditioningZeroOut", {"conditioning": ["2", 0]}),
        "5": node("KSampler", {"model": ["1", 0], "positive": ["2", 0], "negative": ["4", 0], "latent_image": ["3", 0],
                               "seed": 0, "steps": 8, "cfg": 1, "denoise": 1}),
        "6": node("VAEDecodeAudio", {"samples": ["5", 0], "vae": ["1", 2]}),
        "7": node("SaveAudioAdvanced", {"audio": ["6", 0], "filename_prefix": "audio/ace", "format": "flac"}),
    }


def tone(path, seconds):
    """A stereo tone this long, as a recording to make a song from."""
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
                    "-ac", "2", "-ar", "48000", path], check=True)
    return path


def loudness(path, start, end):
    """The mean volume in dB from start to end (seconds) of a recording."""
    done = subprocess.run(["ffmpeg", "-hide_banner", "-ss", str(start), "-to", str(end), "-i", path, "-af", "volumedetect",
                           "-f", "null", "-"], capture_output=True, text=True)
    return float(done.stderr.split("mean_volume:")[1].split("dB")[0])


def save_workflow(folder, name, api):
    """A workflow as the panel keeps it: its API file and the map beside it."""
    path = os.path.join(folder, f"{name}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(api, f)
    with open(os.path.join(folder, f"{name}.map.json"), "w", encoding="utf-8") as f:
        json.dump({"_saved_as": f"{name}.json", "_pipeline": "music",
                   **{field: f"{value[0]}.{value[1]}" for field, value in sw.find_music_fields(api).items()}}, f)
    return path


class MusicFieldsTest(unittest.TestCase):
    def test_yue2_fills_its_text_nodes_and_the_music_nodes_length(self):
        fields = sw.find_music_fields(yue2_api())
        self.assertEqual(fields["prompt"], ["2", "value"])
        self.assertEqual(fields["lyrics"], ["3", "value"])
        # Not the latent's seconds: that one is plugged into what the music node made.
        self.assertEqual(fields["seconds"], ["5", "max_duration"])

    def test_ace_step_takes_its_tags_and_lyrics_where_they_are_typed(self):
        api = {"1": node("TextEncodeAceStepAudio", {"clip": ["9", 0], "tags": "lo-fi, piano", "lyrics": "[inst]"}),
               "2": node("EmptyAceStepLatentAudio", {"seconds": 60, "batch_size": 1}),
               "3": node("SaveAudioMP3", {"audio": ["4", 0], "filename_prefix": "audio/ace", "quality": "V0"})}
        self.assertEqual(sw.find_music_fields(api), {"prompt": ["1", "tags"], "lyrics": ["1", "lyrics"], "seconds": ["2", "seconds"]})

    def test_a_tag_says_where_the_lyrics_go(self):
        api = {"1": node("SomeSinger", {"style": "rock", "words": ["2", 0]}),
               "2": node("PrimitiveStringMultiline", {"value": "la la"}, "Song words gc:lyrics"),
               "3": node("SaveAudio", {"audio": ["1", 0], "filename_prefix": "audio/x"})}
        fields = sw.find_music_fields(api)
        self.assertEqual(fields["lyrics"], ["2", "value"])
        self.assertEqual(fields["_tagged"], ["lyrics"])

    def test_no_lyrics_anywhere_says_how_to_tag_them(self):
        with self.assertRaisesRegex(sw.Unusable, "gc:lyrics"):
            sw.find_music_fields({"1": node("SaveAudio", {"audio": ["2", 0], "filename_prefix": "x"})})


class AbcPlanningTest(unittest.TestCase):
    def test_its_switch_keeps_the_acronym_and_says_what_it_does(self):
        self.assertEqual(workflow_options._words("ABC_planning"), "ABC planning")
        self.assertEqual(workflow_options._words("enable_turbo_mode"), "Enable turbo mode")
        option = workflow_options._hinted([{"id": "face_abc_planning", "label": "ABC planning"}])[0]
        self.assertIn("sheet music", option["hint"])


class MusicSettingsTest(unittest.TestCase):
    """The music models' own settings in Workflow settings (core/workflow_options.py _music_settings)."""
    INFO = {"YuE2GenerateMusic": {"input": {"required": {
                "mode": [["full", "melody"], {"tooltip": "full or melody"}], "temperature": ["FLOAT", {"min": 0, "max": 5, "step": 0.05}],
                "top_k": ["INT", {"min": 1, "max": 32768}], "max_duration": ["FLOAT", {}], "seed": ["INT", {}]}}},
            "YuE2GenerateABC": {"input": {"required": {"mode": ["COMBO", {"options": ["full", "melody"]}],
                                                       "temperature": ["FLOAT", {"min": 0, "max": 5, "step": 0.05}]}}}}

    def api(self):
        api = yue2_api()
        api["4"]["inputs"]["temperature"] = 0.7
        api["5"]["inputs"].update(temperature=1.0, top_k=100)
        return api

    def test_each_input_is_offered_as_its_node_describes_it_the_planners_under_abc_planning(self):
        planning = {"id": "face_abc_planning", "kind": "switch", "label": "ABC planning", "default": "1"}
        found = {option["id"]: option for option in workflow_options._music_settings(self.api(), self.INFO, {}, [planning])}
        # What the pipeline fills (style, lyrics, length, seed) isn't a setting.
        self.assertEqual(set(found), {"song_mode", "song_temperature", "song_top_k", "plan_temperature"})
        self.assertEqual((found["song_mode"]["kind"], found["song_mode"]["choices"]), ("choice", ["full", "melody"]))
        self.assertEqual((found["song_top_k"]["kind"], found["song_top_k"]["max"], found["song_top_k"]["step"]), ("number", 32768, 1))
        self.assertTrue(found["song_temperature"]["advanced"])
        self.assertNotIn("advanced", found["song_mode"])
        self.assertEqual(found["plan_temperature"]["parent"], "face_abc_planning")
        self.assertTrue(planning["rows"])

    def test_a_value_chosen_is_set_as_its_kind_and_a_shared_one_on_every_node(self):
        api = self.api()
        workflow_options._music_settings(api, self.INFO, {"song_mode": "melody", "song_top_k": "40", "plan_temperature": "0.5"}, [])
        self.assertEqual((api["4"]["inputs"]["mode"], api["5"]["inputs"]["mode"]), ("melody", "melody"))
        self.assertEqual((api["5"]["inputs"]["top_k"], api["4"]["inputs"]["temperature"]), (40, 0.5))
        self.assertIsInstance(api["5"]["inputs"]["top_k"], int)
        self.assertEqual(api["5"]["inputs"]["temperature"], 1.0)


class SourceTest(unittest.TestCase):
    """A song from a recording: the part's times, its cut and putting it back (pipelines/music/source.py)."""

    def test_times_are_seconds_or_minutes_and_seconds(self):
        for text, seconds in (("83", 83), ("1:23", 83), ("1:23.5", 83.5), ("1:02:03", 3723), ("", None), (" 0:17.5 ", 17.5)):
            with self.subTest(text=text):
                self.assertEqual(sources.parse_time(text), seconds)
        for text in ("1:75", "a minute", "-3", "1::2"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                sources.parse_time(text)
        self.assertEqual([sources.time_text(value) for value in (83, 17.5, 0, 600.04)], ["1:23", "0:17.5", "0:00", "10:00"])

    def test_only_a_kept_name_or_a_link_is_a_source(self):
        self.assertTrue(sources.is_link("https://youtu.be/abc"))
        self.assertFalse(sources.is_link("C:/music/song.flac"))
        self.assertIsNone(sources.kept_path("../../.env"))
        self.assertTrue(sources.kept_path("0123456789abcdef.mp3").endswith("0123456789abcdef.mp3"))

    def test_the_part_made_goes_back_where_it_was_crossfaded_at_each_join(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        recording = tone(os.path.join(folder, "song.flac"), 10)
        part = sources.cut(recording, 3, 6, os.path.join(folder, "part.flac"), sources.JOIN)
        # A second more either side, where the joins overlap.
        self.assertEqual((part.lead, part.tail, part.seconds), (1.0, 1.0, 5.0))
        self.assertAlmostEqual(songs.length_of(os.path.join(folder, "part.flac")), 5.0, delta=0.1)
        made = tone(os.path.join(folder, "made.flac"), 5)
        sources.spliced(recording, made, part)
        self.assertAlmostEqual(songs.length_of(made), 10.0, delta=0.1)
        # From the start, there's nothing before it to join.
        part = sources.cut(recording, 0, 4, os.path.join(folder, "part.flac"), sources.JOIN)
        self.assertEqual((part.lead, part.tail), (0.0, 1.0))
        self.assertNotIn("[before]", sources.splice_filter(part))
        with self.assertRaisesRegex(RuntimeError, "past its end"):
            sources.cut(recording, 12, None, os.path.join(folder, "part.flac"))


class HearingTest(unittest.TestCase):
    def test_a_part_heard_before_is_read_back_by_its_contents_without_whisper(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        self.addCleanup(shutil.rmtree, sources.SOURCES_DIR, ignore_errors=True)
        part = os.path.join(folder, "source_part.flac")
        with open(part, "wb") as f:
            f.write(b"a part")
        os.makedirs(sources.SOURCES_DIR, exist_ok=True)
        with open(os.path.join(sources.SOURCES_DIR, f"{hearing._key(part)}.words.txt"), "w", encoding="utf-8") as f:
            f.write(HEARD)
        with mock.patch.dict(sys.modules, {"faster_whisper": None}):
            self.assertEqual(hearing.heard(part), HEARD)

    def test_singing_over_music_is_heard_without_the_voice_filter(self):
        # With vad_filter on, Whisper kept two words of a whole sung song: it takes singing over music for no speech.
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        self.addCleanup(shutil.rmtree, sources.SOURCES_DIR, ignore_errors=True)
        part = os.path.join(folder, "source_part.flac")
        with open(part, "wb") as f:
            f.write(b"a sung part")
        whisper = mock.MagicMock()
        whisper.WhisperModel.return_value.transcribe.return_value = (
            [mock.Mock(text=" First line "), mock.Mock(text="Second line")], None)
        with mock.patch.dict(sys.modules, {"faster_whisper": whisper}):
            self.assertEqual(hearing.heard(part), "First line\nSecond line")
        self.assertFalse(whisper.WhisperModel.return_value.transcribe.call_args.kwargs["vad_filter"])


class ListeningTest(unittest.TestCase):
    """What the LLM writing a song hears in its source (pipelines/music/hearing.py listened)."""

    def setUp(self):
        self.temp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.temp, ignore_errors=True)
        self.addCleanup(shutil.rmtree, sources.SOURCES_DIR, ignore_errors=True)
        self.part = tone(os.path.join(self.temp, "source_part.flac"), 40)

    def test_gemini_hears_the_whole_part_once_its_words_and_its_sound(self):
        reply = json.dumps({"sound": "house, female vocals, 124 BPM, synthesizers", "lyrics": HEARD})
        with mock.patch.object(hearing.llm, "_ask", return_value=reply) as ask, \
                mock.patch.object(hearing, "heard") as whisper:
            found = hearing.listened(self.part, "gemini")
            self.assertEqual((found["words"], found["sound"], found["notes"]),
                             (HEARD, "house, female vocals, 124 BPM, synthesizers", []))
            whisper.assert_not_called()
            self.assertEqual(ask.call_args.args[0], "gemini")
            # Whisper can step in: one pass at 90 s a model, not the planners' 6 minutes a model, passed over 4 times.
            self.assertEqual((ask.call_args.kwargs["timeout"], ask.call_args.kwargs["retries"]), (hearing.LISTEN_TIMEOUT, 1))
            sent = ask.call_args.kwargs["audio_wav"]
            self.assertAlmostEqual(len(sent) / (hearing.SAMPLE_RATE * 2), 40, delta=0.5)  # The whole part
            # Kept by the part's contents: heard once.
            hearing.listened(self.part, "gemini")
            ask.assert_called_once()

    def test_with_the_local_model_whisper_hears_the_words_and_gemma_30_seconds_of_its_sound(self):
        reply = json.dumps({"sound": "pop, high female voice, fast, synthesizers"})
        with mock.patch.object(hearing.llm, "_ask", return_value=reply) as ask, \
                mock.patch.object(hearing, "heard", return_value=HEARD):
            found = hearing.listened(self.part, "local", refiner=object())
        self.assertEqual((found["words"], found["sound"]), (HEARD, "pop, high female voice, fast, synthesizers"))
        self.assertAlmostEqual(len(ask.call_args.kwargs["audio_wav"]) / (hearing.SAMPLE_RATE * 2), hearing.SOUND_SECONDS, delta=0.5)

    def test_a_model_that_cant_hear_gives_no_sound_and_says_so(self):
        # What a Gemma 4 fine-tune replied, given a song.
        reply = json.dumps({"sound": '<|tool_call>call:music_app.add_track(genre="Anthem")'})
        with mock.patch.object(hearing.llm, "_ask", return_value=reply), mock.patch.object(hearing, "heard", return_value=HEARD):
            found = hearing.listened(self.part, "local", refiner=object())
        self.assertEqual((found["words"], found["sound"]), (HEARD, ""))
        self.assertIn("fine-tune", found["notes"][0])

    def test_gemini_failing_leaves_the_words_to_whisper_and_typed_lyrics_need_none(self):
        with mock.patch.object(hearing.llm, "_ask", side_effect=RuntimeError("Gemini failed on every model")), \
                mock.patch.object(hearing, "heard", return_value=HEARD) as whisper:
            self.assertEqual(hearing.listened(self.part, "gemini")["words"], HEARD)
            whisper.reset_mock()
            self.assertEqual(hearing.listened(self.part, "gemini", words=False)["words"], "")
            whisper.assert_not_called()

    def test_a_sound_is_a_line_of_tags(self):
        self.assertEqual(hearing.usable_sound("**pop**, fast,\n synths"), "pop, fast, synths")
        for reply in ("The music is a pop song with a fast tempo.", "", "pop, " * 100):
            self.assertEqual(hearing.usable_sound(reply), "")


class EditsTest(unittest.TestCase):
    """The source worked into the workflow, each edit as its model does it (pipelines/music/edits.py)."""

    def test_new_words_sing_over_the_recording_noised_part_way(self):
        api = edits.apply(ace_api(), "lyrics", "part.flac", 0.6)
        self.assertEqual(api[edits.SOURCE]["inputs"]["audio"], "part.flac")
        self.assertEqual(api[edits.SOURCE_LATENT]["inputs"]["vae"], ["1", 2])
        self.assertEqual((api["5"]["inputs"]["latent_image"], api["5"]["inputs"]["denoise"]), ([edits.SOURCE_LATENT, 0], 0.6))
        self.assertFalse(api["2"]["inputs"]["generate_audio_codes"])

    def test_its_sound_is_the_reference_for_both_prompts(self):
        api = edits.apply(ace_api(), "sound", "part.flac")
        self.assertEqual(api[edits.REFERENCE]["inputs"], {"conditioning": ["2", 0], "latent": [edits.SOURCE_LATENT, 0]})
        self.assertEqual((api["5"]["inputs"]["positive"], api["4"]["inputs"]["conditioning"]), ([edits.REFERENCE, 0], [edits.REFERENCE, 0]))
        # Made from silence, as a new song is.
        self.assertEqual((api["5"]["inputs"]["latent_image"], api["5"]["inputs"]["denoise"]), (["3", 0], 1))

    def test_its_melody_is_yue2s_score_and_the_planner_goes(self):
        api = edits.apply(yue2_api(), "melody", "part.flac", score_reader="sheetsage2_bf16.safetensors")
        self.assertNotIn("4", api)
        self.assertEqual((api["5"]["inputs"]["abc"], api["5"]["inputs"]["mode"]), ([edits.SCORE, 0], "melody"))
        self.assertEqual(api[edits.SCORE]["inputs"]["audio"], [edits.SOURCE, 0])

    def test_a_workflow_does_only_what_its_model_can(self):
        self.assertEqual((edits.possible(ace_api()), edits.possible(yue2_api())), (["lyrics", "sound"], ["melody"]))
        with self.assertRaisesRegex(ValueError, "running ACE-Step 1.5"):
            edits.apply(yue2_api(), "lyrics", "part.flac")


class EndingTest(unittest.TestCase):
    """A song that ran into its length was cut off there: its end fades out (pipelines/music/songs.py)."""

    def test_only_a_song_as_long_as_its_length_is_cut_off(self):
        self.assertTrue(songs.cut_off(120.0, 120))
        self.assertTrue(songs.cut_off(119.6, 120))
        self.assertFalse(songs.cut_off(104.2, 120))
        self.assertFalse(songs.cut_off(None, 120))

    def test_its_last_seconds_fade_to_silence(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        path = tone(os.path.join(folder, "song.flac"), 6)
        songs.faded_out(path, 6.0, fade=2.0)
        self.assertAlmostEqual(songs.length_of(path), 6.0, delta=0.1)
        self.assertLess(loudness(path, 5.7, 6.0), loudness(path, 1, 3) - 15)


class MusicVarietyTest(unittest.TestCase):
    """How different a run's songs are, when an LLM writes them (core/variety.py, Music's chips)."""

    def test_slight_without_a_chip_to_vary_is_takes_of_one_song(self):
        self.assertFalse(variety.songs_differ(3, "slight", ()))
        self.assertTrue(variety.songs_differ(3, "slight", ["tempo"]))
        self.assertTrue(variety.songs_differ(3, "mixed", ()))
        self.assertFalse(variety.songs_differ(1, "wide", ()))

    def test_the_form_sends_musics_own_chips(self):
        flags, error = variety.flags_from_form({"variety": "wide", "chip_voice": "keep", "chip_genre": "vary"},
                                               variety.MUSIC_CHIPS, variety.MUSIC_DEFAULT)
        self.assertEqual((flags, error), (["--variety", "wide", "--vary", "genre", "--keep", "voice"], None))
        self.assertEqual(variety.flags_from_form({}, variety.MUSIC_CHIPS, variety.MUSIC_DEFAULT)[0], ["--variety", "slight"])
        with self.assertRaisesRegex(ValueError, "Unknown: pose"):
            variety.parse_names("pose", variety.MUSIC_CHIPS)

    def test_each_song_after_the_first_is_told_the_ones_before_it(self):
        self.assertEqual(variety.music_rule(1, 3, "wide"), "")
        told = variety.music_rule(2, 3, "mixed", ["tempo"], ["voice"], [WRITTEN])
        self.assertIn("song 2 of 3", told)
        self.assertIn('"Open Road"', told)
        self.assertIn('It starts: "Windows down"', told)
        self.assertIn("Keep the voice the same", told)
        self.assertIn("Make the tempo differ", told)


class WriterTest(unittest.TestCase):
    def test_a_reply_without_parts_is_asked_again_and_typed_lyrics_are_kept(self):
        replies = [json.dumps({**WRITTEN, "lyrics": "Windows down, open road"}), json.dumps(WRITTEN)]
        with mock.patch.object(writer.llm, "_ask", side_effect=replies) as ask:
            self.assertEqual(writer.write_song("a road trip", "", 120, "gemini"), WRITTEN)
        self.assertIn("about 15 sung lines", ask.call_args_list[0].args[1])
        self.assertIn("without [Verse] or [Chorus]", ask.call_args_list[1].args[1])
        mine = "[Chorus]\nMy own words"
        with mock.patch.object(writer.llm, "_ask", return_value=json.dumps(WRITTEN)) as ask:
            self.assertEqual(writer.write_song("", mine, 60, "gemini")["lyrics"], mine)
        self.assertIn("My own words", ask.call_args.args[1])

    def test_the_idea_is_required_said_again_and_listed_first(self):
        asked = writer.instructions("En julesang om Vilja, dame vokalist", "", 120)
        self.assertIn("Everything the idea says is a requirement", asked)
        self.assertTrue(asked.endswith("Again, the idea: En julesang om Vilja, dame vokalist"))
        # What it asks for, written before the song, so the song is written to it.
        self.assertEqual(list(writer.SCHEMA["properties"])[0], "asked")

    def test_its_rules_give_no_example_a_small_model_could_take_as_the_song(self):
        """Given "Translate to Norwegian", a 12B model wrote Christmas songs about made-up children from the examples."""
        asked = writer.instructions("Translate to Norwegian", "", 120)
        for example in ("Christmas", "lullaby", "female or male"):
            self.assertNotIn(example, asked)
        self.assertIn("no occasion, holiday, people or names of your own", asked)
        self.assertIn("in the language the idea asks for", asked)

    def test_words_heard_in_the_source_are_what_the_idea_is_about(self):
        asked = writer.instructions("Translate to Norwegian", "", 120, heard=HEARD)
        self.assertIn(HEARD, asked)
        self.assertIn("line for line", asked)
        # Sung to the recording's music: its end is the recording's, so no outro is asked for.
        self.assertNotIn("[Outro]: one to three", asked)
        unended = json.dumps({**WRITTEN, "lyrics": "[Verse]\nSøte netter\nDanser sakte"})
        with mock.patch.object(writer.llm, "_ask", return_value=unended) as ask:
            writer.write_song("Translate to Norwegian", "", 120, "gemini", heard=HEARD)
        self.assertEqual(ask.call_count, 1)

    def test_the_recordings_sound_is_the_style_unless_the_idea_asks_for_another(self):
        sound = "house, female vocals, 124 BPM, synthesizers"
        asked = writer.instructions("Translate to Norwegian", "", 120, heard=HEARD, sound=sound)
        self.assertIn(f"sounds like this, as a machine heard it: {sound}", asked)
        self.assertIn("Unless the idea asks for another sound", asked)
        self.assertNotIn("sounds like this", writer.instructions("Translate to Norwegian", "", 120, heard=HEARD))

    def test_line_breaks_written_out_as_text_become_real_ones(self):
        reply = json.dumps({**WRITTEN, "lyrics": "[Verse]\\nWindows down\\n\\n[Outro]\\nOpen road"})
        with mock.patch.object(writer.llm, "_ask", return_value=reply):
            self.assertEqual(writer.write_song("", "", 60, "gemini")["lyrics"], "[Verse]\nWindows down\n\n[Outro]\nOpen road")

    def test_written_lyrics_end_with_an_outro_and_leave_room_for_it(self):
        """Songs written at a line every five seconds all ran into their length and were cut off mid-chorus."""
        unended = json.dumps({**WRITTEN, "lyrics": "[Verse]\nWindows down\n\n[Chorus]\nOpen road"})
        with mock.patch.object(writer.llm, "_ask", side_effect=[unended, json.dumps(WRITTEN)]) as ask:
            self.assertEqual(writer.write_song("a road trip", "", 120, "gemini"), WRITTEN)
        self.assertIn("always end it with an [Outro]", ask.call_args_list[0].args[1])
        self.assertIn("don't end with an [Outro]", ask.call_args_list[1].args[1])
        self.assertEqual(writer.lines_for(120), 15)
        # Lyrics you typed are yours: no outro asked of them.
        mine = "[Chorus]\nMy own words"
        with mock.patch.object(writer.llm, "_ask", return_value=json.dumps(WRITTEN)) as ask:
            self.assertEqual(writer.write_song("", mine, 60, "gemini")["lyrics"], mine)
        self.assertEqual(ask.call_count, 1)
        self.assertNotIn("always end it with an [Outro]", ask.call_args.args[1])

    def test_it_gives_up_after_its_attempts(self):
        with mock.patch.object(writer.llm, "_ask", return_value="not json"):
            with self.assertRaisesRegex(RuntimeError, "unreadable"):
                writer.write_song("", "", 60, "gemini")


class SongWizardTest(unittest.TestCase):
    def test_every_card_is_one_of_its_steps_and_in_a_kind_it_lists(self):
        for name, _, _, _, most, table, kinds in sounds.STEPS:
            with self.subTest(step=name):
                ids = [row[0] for row in table]
                self.assertEqual(len(ids), len(set(ids)))
                self.assertGreaterEqual(most, 1)
                for _, label, kind, words in table:
                    self.assertTrue(label and words)
                    self.assertEqual(kind in kinds if kinds else kind is None, True, label)

    def test_picks_are_parsed_in_step_order_and_checked(self):
        self.assertEqual(sounds.parse(["voice=female_warm", "genre=indie_pop,folk"]),
                         {"genre": ["indie_pop", "folk"], "voice": ["female_warm"]})
        for value, why in (("colour=red", "not a song wizard step"), ("genre=polka_metal", "is not a"),
                           ("voice=female_warm,female_bright", "at most 1")):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, why):
                sounds.parse([value])

    def test_exact_adds_the_tags_after_your_style_in_the_models_order(self):
        chosen = {"voice": ["female_warm"], "language": ["norwegian"], "genre": ["indie_pop"]}
        self.assertEqual(sounds.appended("dream pop.", chosen), "dream pop, Norwegian (Bokmål), indie pop, warm female vocal")
        self.assertEqual(sounds.appended("", chosen), "Norwegian (Bokmål), indie pop, warm female vocal")
        self.assertEqual(sounds.style_tags({"language": ["nynorsk"]}), "Norwegian (Nynorsk)")

    def test_language_is_the_first_step(self):
        self.assertEqual(sounds.ORDER[0], "language")
        self.assertEqual(sounds.appended("dream pop", {}), "dream pop")

    def test_the_llm_is_told_each_pick_is_required(self):
        self.assertEqual(sounds.paragraph({}), "")
        told = sounds.paragraph({"genre": ["folk"], "structure": ["short"]})
        self.assertIn("Each is a requirement", told)
        self.assertIn("folk", told)
        self.assertIn("short: verse, chorus, chorus", told)

    def test_the_form_sends_a_flag_a_step_and_refuses_what_it_doesnt_know(self):
        form = {"sound_genre": "indie_pop", "sound_genre_2": "indie_pop", "sound_voice": "", "sound_tempo": "slow"}
        self.assertEqual(sounds.flags_from_form(form), (["--sound", "genre=indie_pop", "--sound", "tempo=slow"], None))
        self.assertEqual(sounds.flags_from_form({"sound_genre": "polka_metal"}), (None, "Unknown genre in the song wizard."))

    def test_a_card_has_a_sample_only_where_one_is_made_the_default_sets_first(self):
        steps = sounds.steps({"other": {"genre-folk.mp3", "genre-pop.mp3"}, sounds.DEFAULT_SET: {"genre-folk.mp3"}})
        genre = {card["id"]: card for card in next(step for step in steps if step["name"] == "genre")["cards"]}
        self.assertEqual(genre["folk"]["sound"], f"/static/sounds/{sounds.DEFAULT_SET}/genre-folk.mp3")
        self.assertEqual(genre["pop"]["sound"], "/static/sounds/other/genre-pop.mp3")
        self.assertNotIn("sound", genre["indie_pop"])
        self.assertEqual(next(step for step in steps if step["name"] == "genre")["fields"], ["sound_genre", "sound_genre_2"])

    def test_a_sample_changes_only_its_own_cards_words(self):
        self.assertEqual(sounds.sample_style("voice", "female_warm"),
                         "English, contemporary pop, warm female vocal, 100 BPM, piano, bass, drums, warm")
        self.assertNotIn(("language", "english"), [(step, card) for step, card, _ in sounds.samples()])


class MusicEtaTest(unittest.TestCase):
    def test_the_llm_writing_is_a_step_of_its_own(self):
        path = os.path.join(tempfile.mkdtemp(), "timings.json")
        self.addCleanup(shutil.rmtree, os.path.dirname(path), ignore_errors=True)
        exact = RunEta(["--count", "1", "--seconds", "60"], path).plan()
        written = RunEta(["--count", "1", "--seconds", "60", "--llm", "gemini"], path).plan()
        self.assertEqual([step["name"] for step in written["steps"]], ["Lyrics", "Songs"])
        self.assertEqual(exact["steps"][0]["seconds"], 0)
        self.assertGreater(written["total"], exact["total"])


class MusicSideTest(unittest.TestCase):
    def ui(self, *kinds):
        return {"nodes": [{"id": number, "type": kind} for number, kind in enumerate(kinds, 1)]}

    def test_named_music_or_saving_audio_is_musics(self):
        self.assertEqual(sw.pipeline_of("music_YuE2.json"), "music")
        self.assertEqual(sw.pipeline_of("folder/Music_ACE.json"), "music")
        self.assertEqual(sw.pipeline_of("YuE2 text to music.json", self.ui("KSampler", "SaveAudioAdvanced")), "music")

    def test_audio_beside_a_video_or_image_stays_on_that_side(self):
        self.assertEqual(sw.pipeline_of("talking.json", self.ui("LoadAudio", "SaveAudio", "VHS_VideoCombine")), "video")
        self.assertEqual(sw.pipeline_of("image_cover.json", self.ui("SaveImage", "SaveAudio")), "image")
        self.assertEqual(sw.pipeline_of("music_promo_shorts.json"), "shorts")

    def test_label_drops_music_(self):
        self.assertEqual(sw.display_label("music_YuE2.json"), "YuE2")


class MusicPipelineTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.temp, ignore_errors=True)
        self.comfy = fakes.fake_comfy(self.temp)
        self.addCleanup(self.comfy.shutdown)
        self.addCleanup(shutil.rmtree, songs.OUTPUT_DIR, ignore_errors=True)
        env = mock.patch.dict(os.environ, {"COMFYUI_URL": self.comfy.url})
        env.start()
        self.addCleanup(env.stop)
        api = yue2_api()
        self.workflow = os.path.join(self.temp, "music_YuE2.json")
        with open(self.workflow, "w", encoding="utf-8") as f:
            json.dump(api, f)
        with open(os.path.join(self.temp, "music_YuE2.map.json"), "w", encoding="utf-8") as f:
            json.dump({"_saved_as": "music_YuE2.json", "_pipeline": "music",
                       **{field: f"{value[0]}.{value[1]}" for field, value in sw.find_music_fields(api).items()}}, f)

    def test_each_song_gets_the_style_lyrics_length_and_the_next_seed(self):
        code = pipeline.main(["--workflow", self.workflow, "--style", "dream pop", "--lyrics", "[Chorus]\nStay awake",
                              "--seconds", "90", "--count", "2", "--seed", "5"])
        self.assertEqual(code, 0)
        sent = [prompt["prompt"] for prompt in self.comfy.prompts]
        self.assertEqual(len(sent), 2)
        for number, workflow in enumerate(sent):
            self.assertEqual(workflow["2"]["inputs"]["value"], "dream pop")
            self.assertEqual(workflow["3"]["inputs"]["value"], "[Chorus]\nStay awake")
            self.assertEqual(workflow["5"]["inputs"]["max_duration"], 90)
            self.assertEqual(workflow["7"]["inputs"]["seed"], 5 + number)
        run = songs.list_runs()[0]
        self.assertEqual(run["title"], "Stay awake")
        self.assertEqual([song["seed"] for song in run["songs"]], [5, 6])
        self.assertEqual([song["length"] for song in run["songs"]], [1.0, 1.0])
        self.assertTrue(all(songs.song_path(run, position) for position in (1, 2)))

    def test_with_an_llm_the_songs_get_what_it_wrote_and_the_idea_is_kept(self):
        with mock.patch.object(pipeline.planner, "llm_configured", return_value=True), \
                mock.patch.object(writer.llm, "_ask", return_value=json.dumps(WRITTEN)):
            code = pipeline.main(["--workflow", self.workflow, "--style", "a road trip", "--llm", "gemini"])
        self.assertEqual(code, 0)
        sent = self.comfy.prompts[0]["prompt"]
        self.assertEqual((sent["2"]["inputs"]["value"], sent["3"]["inputs"]["value"]), (WRITTEN["style"], WRITTEN["lyrics"]))
        run = songs.list_runs()[0]
        self.assertEqual((run["title"], run["idea"], run["llm"]), ("Open Road", "a road trip", "gemini"))
        self.assertEqual(run["asked"], WRITTEN["asked"])
        pills = [pill["text"] for pill in music_panel.facts_of(run)]
        self.assertIn("LLM: Gemini", pills)

    def test_wizard_picks_go_into_the_style_with_exact_and_are_told_to_an_llm(self):
        pipeline.main(["--workflow", self.workflow, "--style", "dream pop", "--lyrics", "[Chorus]\nStay awake",
                       "--sound", "genre=indie_pop", "--sound", "voice=female_warm"])
        self.assertEqual(self.comfy.prompts[0]["prompt"]["2"]["inputs"]["value"], "dream pop, indie pop, warm female vocal")
        run = songs.list_runs()[0]
        self.assertEqual(run["sound"], {"genre": ["indie_pop"], "voice": ["female_warm"]})
        self.assertIn("Warm female", [pill["text"] for pill in music_panel.facts_of(run)])
        with mock.patch.object(pipeline.planner, "llm_configured", return_value=True), \
                mock.patch.object(writer.llm, "_ask", return_value=json.dumps(WRITTEN)) as ask:
            pipeline.main(["--workflow", self.workflow, "--style", "a road trip", "--llm", "gemini", "--sound", "genre=folk"])
        self.assertIn("- genre: folk", ask.call_args.args[1])
        self.assertEqual(self.comfy.prompts[-1]["prompt"]["2"]["inputs"]["value"], WRITTEN["style"])

    def test_a_melody_from_a_source_is_its_part_sung_by_yue2(self):
        recording = tone(os.path.join(self.temp, "song.wav"), 6)
        code = pipeline.main(["--workflow", self.workflow, "--style", "folk", "--lyrics", "[Verse]\nNew words",
                              "--source", recording, "--edit", "melody", "--start", "1", "--end", "0:04"])
        self.assertEqual(code, 0)
        sent = self.comfy.prompts[0]["prompt"]
        self.assertEqual(len(self.comfy.uploads), 1)
        self.assertEqual(sent["5"]["inputs"]["abc"], [edits.SCORE, 0])
        # As long as the part: Length doesn't apply.
        self.assertEqual(sent["5"]["inputs"]["max_duration"], 3.0)
        run = songs.list_runs()[0]
        self.assertEqual({key: run["source"][key] for key in ("from", "edit", "start", "end")},
                         {"from": "song.wav", "edit": "melody", "start": 1.0, "end": 4.0})
        self.assertIn("New version, its melody, 0:01-0:04", [pill["text"] for pill in music_panel.facts_of(run)])

    def test_new_words_on_a_recording_are_sung_over_it_and_put_back(self):
        workflow = save_workflow(self.temp, "music_ACE", ace_api())
        recording = tone(os.path.join(self.temp, "song.wav"), 6)
        with mock.patch.object(pipeline.sources, "spliced") as spliced:
            code = pipeline.main(["--workflow", workflow, "--style", "pop", "--lyrics", "[Verse]\nNew words",
                                  "--source", recording, "--edit", "lyrics", "--start", "2", "--end", "4", "--strength", "0.6"])
        self.assertEqual(code, 0)
        sent = self.comfy.prompts[0]["prompt"]
        self.assertEqual((sent["5"]["inputs"]["latent_image"], sent["5"]["inputs"]["denoise"]), ([edits.SOURCE_LATENT, 0], 0.6))
        # The part with a second either side for the joins, in the text encoder and the latent it was saved with.
        self.assertEqual((sent["2"]["inputs"]["duration"], sent["3"]["inputs"]["seconds"]), (4.0, 4.0))
        made, part = spliced.call_args.args[1:]
        self.assertTrue(made.endswith(".wav"))
        self.assertEqual((part.start, part.end, part.lead, part.tail), (2.0, 4.0, 1.0, 1.0))
        self.assertEqual(songs.list_runs()[0]["source"]["strength"], 0.6)

    def test_the_score_reader_is_found_in_either_shape_comfyui_lists_choices_in(self):
        """ComfyUI's newer ["COMBO", {"options": [...]}] was read as the file list "COMBO": SheetSage2 seemed missing."""
        comfy = MusicClient(workflow_path=self.workflow)
        files = ["other.safetensors", "sheetsage2_bf16.safetensors"]
        for listed in (["COMBO", {"options": files}], [files]):
            reply = mock.Mock(json=lambda listed=listed: {"AudioEncoderLoader": {"input": {"required": {"audio_encoder_name": listed}}}})
            with self.subTest(listed=listed[0]), mock.patch("pipelines.music.comfy.requests.get", return_value=reply):
                self.assertEqual(comfy.score_reader(), "sheetsage2_bf16.safetensors")
        reply = mock.Mock(json=lambda: {"AudioEncoderLoader": {"input": {"required": {"audio_encoder_name": ["COMBO", {"options": ["x.st"]}]}}}})
        with mock.patch("pipelines.music.comfy.requests.get", return_value=reply), self.assertRaisesRegex(RuntimeError, "isn't installed"):
            comfy.score_reader()

    def test_songs_that_differ_are_each_written_told_the_ones_before(self):
        second = {**WRITTEN, "title": "Back Roads", "style": "English, folk, male vocal", "lyrics": "[Verse]\nDust\n\n[Outro]\nGone"}
        with mock.patch.object(pipeline.planner, "llm_configured", return_value=True), \
                mock.patch.object(writer.llm, "_ask", side_effect=[json.dumps(WRITTEN), json.dumps(second)]) as ask:
            code = pipeline.main(["--workflow", self.workflow, "--style", "a road trip", "--llm", "gemini", "--count", "2",
                                  "--variety", "wide", "--keep", "voice"])
        self.assertEqual(code, 0)
        self.assertEqual(ask.call_count, 2)
        self.assertIn('"Open Road"', ask.call_args_list[1].args[1])
        sent = [prompt["prompt"] for prompt in self.comfy.prompts]
        self.assertEqual([workflow["2"]["inputs"]["value"] for workflow in sent], [WRITTEN["style"], second["style"]])
        run = songs.list_runs()[0]
        self.assertEqual([song["title"] for song in run["songs"]], ["Open Road", "Back Roads"])
        self.assertEqual((run["title"], run["variety"], run["keep"]), ("Open Road", "wide", ["voice"]))
        self.assertIn("Variety: Wide", [pill["text"] for pill in music_panel.facts_of(run)])
        described = music_panel.described(run)
        self.assertEqual(described["songs"][1]["lyrics"], second["lyrics"])

    def test_slight_writes_once_and_kept_lyrics_are_the_first_songs(self):
        with mock.patch.object(pipeline.planner, "llm_configured", return_value=True), \
                mock.patch.object(writer.llm, "_ask", return_value=json.dumps(WRITTEN)) as ask:
            pipeline.main(["--workflow", self.workflow, "--style", "a road trip", "--llm", "gemini", "--count", "3"])
        self.assertEqual(ask.call_count, 1)
        self.assertNotIn("title", songs.list_runs()[0]["songs"][0])
        other = {**WRITTEN, "title": "Same Words", "lyrics": "[Verse]\nSomething else\n\n[Outro]\nBye"}
        with mock.patch.object(pipeline.planner, "llm_configured", return_value=True), \
                mock.patch.object(writer.llm, "_ask", side_effect=[json.dumps(WRITTEN), json.dumps(other)]) as ask:
            pipeline.main(["--workflow", self.workflow, "--style", "a road trip", "--llm", "gemini", "--count", "2",
                           "--variety", "mixed", "--keep", "lyrics"])
        # Kept: the second is written for the first one's words, which it sings whatever the reply says.
        self.assertIn(WRITTEN["lyrics"], ask.call_args_list[1].args[1])
        self.assertEqual(self.comfy.prompts[-1]["prompt"]["3"]["inputs"]["value"], WRITTEN["lyrics"])

    def test_a_song_that_ran_into_its_length_fades_out(self):
        # The fake ComfyUI's songs are a second long: asked for ten seconds, they ended on their own.
        with mock.patch.object(pipeline.songs, "faded_out") as faded:
            pipeline.main(["--workflow", self.workflow, "--style", "folk", "--seconds", "10"])
            faded.assert_not_called()
            with mock.patch.object(pipeline.songs, "length_of", return_value=10.0):
                pipeline.main(["--workflow", self.workflow, "--style", "folk", "--seconds", "10"])
            faded.assert_called_once()

    def test_matching_the_source_makes_the_songs_as_long_as_the_rest_of_it(self):
        workflow = save_workflow(self.temp, "music_ACE", ace_api())
        recording = tone(os.path.join(self.temp, "song.wav"), 6)
        code = pipeline.main(["--workflow", workflow, "--style", "pop", "--lyrics", "[Verse]\nNew", "--seconds", "60",
                              "--source", recording, "--edit", "sound", "--start", "2", "--match-length"])
        self.assertEqual(code, 0)
        sent = self.comfy.prompts[0]["prompt"]
        # From 0:02 to the end of the recording, not Length on from it.
        self.assertEqual((sent["2"]["inputs"]["duration"], sent["3"]["inputs"]["seconds"]), (4.0, 4.0))
        self.assertTrue(songs.list_runs()[0]["source"]["match_length"])
        # Without it, a new song with its sound is as long as Length.
        pipeline.main(["--workflow", workflow, "--style", "pop", "--lyrics", "[Verse]\nNew", "--seconds", "60",
                       "--source", recording, "--edit", "sound", "--start", "2"])
        self.assertEqual(self.comfy.prompts[-1]["prompt"]["2"]["inputs"]["duration"], 60)

    def test_the_llm_writes_from_what_it_heard_in_the_source(self):
        recording = tone(os.path.join(self.temp, "song.wav"), 6)
        argv = ["--workflow", self.workflow, "--style", "Translate to Norwegian", "--llm", "gemini", "--source", recording,
                "--edit", "melody"]
        found = {"words": HEARD, "sound": "house, female vocals, 124 BPM", "notes": []}
        configured = mock.patch.object(pipeline.planner, "llm_configured", return_value=True)
        with configured, mock.patch.object(pipeline.hearing, "listened", return_value=found) as listened, \
                mock.patch.object(writer.llm, "_ask", return_value=json.dumps(WRITTEN)) as ask:
            self.assertEqual(pipeline.main(argv), 0)
            self.assertTrue(listened.call_args.args[0].endswith(pipeline.PART_FILE))
            self.assertEqual(listened.call_args.args[1], "gemini")
            self.assertIn(HEARD, ask.call_args.args[1])
            self.assertIn("house, female vocals, 124 BPM", ask.call_args.args[1])
            self.assertEqual({key: songs.list_runs()[0]["source"][key] for key in ("heard", "sound")},
                             {"heard": HEARD, "sound": "house, female vocals, 124 BPM"})
            # Lyrics you typed are the song's: only its sound is listened for.
            pipeline.main(argv + ["--lyrics", "[Verse]\nMine"])
            self.assertFalse(listened.call_args.kwargs["words"])
        # Hearing nothing, the song is still written, from the idea alone.
        with mock.patch.object(pipeline.planner, "llm_configured", return_value=True), \
                mock.patch.object(pipeline.hearing, "listened", return_value={"words": "", "sound": "", "notes": ["no"]}), \
                mock.patch.object(writer.llm, "_ask", return_value=json.dumps(WRITTEN)):
            self.assertEqual(pipeline.main(argv), 0)

    def test_an_edit_the_workflows_model_cant_do_stops_before_comfyui(self):
        recording = tone(os.path.join(self.temp, "song.wav"), 3)
        self.assertEqual(pipeline.main(["--workflow", self.workflow, "--style", "pop", "--source", recording, "--edit", "lyrics"]), 1)
        self.assertEqual(self.comfy.prompts, [])

    def test_the_last_song_deleted_takes_its_run(self):
        pipeline.main(["--workflow", self.workflow, "--style", "folk", "--count", "2"])
        run_id = songs.list_runs()[0]["id"]
        self.assertTrue(songs.delete_song(run_id, 1))
        self.assertEqual(len(songs.load(run_id)["songs"]), 1)
        self.assertTrue(songs.delete_song(run_id, 1))
        self.assertFalse(os.path.exists(songs.folder_of(run_id)))
        self.assertFalse(songs.delete_song(run_id, 1))

    def test_a_run_id_from_outside_is_refused(self):
        with self.assertRaises(ValueError):
            songs.folder_of("../image")


class MusicPanelTest(unittest.TestCase):
    ENTRY = {"name": "music_YuE2.json", "label": "music_YuE2.json", "pipeline": "music", "path": "C:/wf/music_YuE2.json",
             "takes": {"options": [{"id": "steps", "kind": "number", "label": "Steps", "default": "32", "min": 1, "max": 200, "step": 1}]}}

    def setUp(self):
        self.client = webapp.app.test_client()
        self.queue = mock.Mock()
        self.queue.add.return_value = False
        for target in (mock.patch.object(music_panel, "saved_workflows", return_value=[self.ENTRY]),
                       mock.patch.object(music_panel, "run_queue", self.queue),
                       mock.patch.object(music_panel, "busy_runs", return_value=set())):
            target.start()
            self.addCleanup(target.stop)
        self.addCleanup(shutil.rmtree, songs.OUTPUT_DIR, ignore_errors=True)

    def test_generate_queues_the_pipeline_with_the_forms_song(self):
        reply = self.client.post("/generate/music", data={"style": "synthwave", "lyrics": "[Verse]\nNeon", "seconds": "150",
                                                          "count": "3", "seed": "7", "opt_steps": "40"})
        self.assertEqual(reply.get_json(), {"ok": True, "queued": False})
        item = self.queue.add.call_args.args[0]
        argv = item["argv"]
        self.assertEqual(argv[argv.index("--workflow") + 1], "C:/wf/music_YuE2.json")
        self.assertEqual(argv[argv.index("--style") + 1], "synthwave")
        self.assertEqual(argv[argv.index("--seconds") + 1], "150")
        self.assertEqual(argv[argv.index("--seed") + 1], "7")
        self.assertIn("steps=40", argv)
        self.assertEqual((item["pipeline"], item["label"], item["env"]), ("music", "Neon", {"COMFYUI_WORKFLOW": "C:/wf/music_YuE2.json"}))
        self.assertGreater(item["estimate"], 0)

    def test_the_form_is_checked_before_anything_is_queued(self):
        for form, why in (({"style": " "}, "Describe the style"), ({"style": "pop", "seconds": "5"}, "Length is"),
                          ({"style": "pop", "count": "99"}, "Amount is"), ({"style": "pop", "workflow": "gone.json"}, "no saved workflow")):
            with self.subTest(form=form):
                reply = self.client.post("/generate/music", data=form)
                self.assertEqual(reply.status_code, 400)
                self.assertIn(why, reply.get_json()["error"])
        self.queue.add.assert_not_called()

    def test_with_an_llm_the_style_may_be_empty_and_it_is_passed_on(self):
        reply = self.client.post("/generate/music", data={"prompt_mode": "llm", "llm": "gemini", "style": ""})
        self.assertEqual(reply.status_code, 200, reply.get_json())
        item = self.queue.add.call_args.args[0]
        self.assertEqual(item["argv"][item["argv"].index("--llm") + 1], "gemini")
        self.assertEqual(item["label"], "A song of the LLM's choosing")
        self.assertIn("written by gemini", item["detail"])
        for form, why in (({"prompt_mode": "llm", "llm": "someone"}, "Unknown LLM"),
                          ({"prompt_mode": "llm", "llm": "local", "local_model": "gone"}, "available local model")):
            with self.subTest(form=form):
                self.assertIn(why, self.client.post("/generate/music", data=form).get_json()["error"])

    def test_wizard_picks_alone_are_a_style(self):
        reply = self.client.post("/generate/music", data={"style": "", "sound_genre": "folk", "sound_voice": "female_warm"})
        self.assertEqual(reply.status_code, 200, reply.get_json())
        argv = self.queue.add.call_args.args[0]["argv"]
        self.assertEqual([argv[at + 1] for at, flag in enumerate(argv) if flag == "--sound"], ["genre=folk", "voice=female_warm"])
        self.assertIn("Unknown genre", self.client.post("/generate/music", data={"sound_genre": "nope"}).get_json()["error"])
        # With Exact the picks' tags are added to the style, so the limit is checked on the two together.
        long = "x" * (music_panel.songs.MOST_STYLE_CHARACTERS - 5)
        error = self.client.post("/generate/music", data={"style": long, "sound_genre": "folk"}).get_json()["error"]
        self.assertIn("with the song wizard's picks", error)

    def test_the_estimate_needs_no_style_yet(self):
        # The form is estimated as soon as it shows: an empty style is the form not filled in yet, not an error.
        reply = self.client.post("/api/estimate/music", data={"count": "2", "seconds": "60"}).get_json()
        self.assertTrue(reply["ok"], reply)
        self.assertGreater(reply["total"], 0)
        # Still checked there: what can't run whatever the style says.
        self.assertIn("Amount is", self.client.post("/api/estimate/music", data={"count": "99"}).get_json()["error"])

    def ace_entry(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        return {**self.ENTRY, "name": "music_ACE.json", "path": save_workflow(folder, "music_ACE", ace_api())}

    def test_a_source_goes_on_as_its_flags_the_songs_as_long_as_its_part(self):
        with mock.patch.object(music_panel, "saved_workflows", return_value=[self.ace_entry()]):
            reply = self.client.post("/generate/music", data={
                "style": "pop", "lyrics": "[Verse]\nNew", "source": "https://youtu.be/abc", "source_edit": "lyrics",
                "source_start": "0:17.5", "source_end": "0:40", "source_strength": "0.6", "source_splice": ["0"]})
        self.assertEqual(reply.status_code, 200, reply.get_json())
        item = self.queue.add.call_args.args[0]
        argv = item["argv"]
        self.assertEqual(argv[argv.index("--source"):argv.index("--source") + 4], ["--source", "https://youtu.be/abc", "--edit", "lyrics"])
        self.assertEqual([argv[argv.index(flag) + 1] for flag in ("--start", "--end", "--strength", "--seconds")], ["17.5", "40", "0.6", "22"])
        self.assertIn("--no-splice", argv)
        self.assertIn("new words, same recording", item["detail"])

    def test_as_long_as_the_source_sends_its_flag_and_the_length_it_knows(self):
        upload = self.client.post("/api/music/source", data={"file": (io.BytesIO(b"x"), "song.wav")}, content_type="multipart/form-data")
        kept = sources.kept_path(upload.get_json()["file"])
        tone(kept, 6)
        form = {"style": "pop", "lyrics": "[Verse]\nNew", "seconds": "60", "source_file": os.path.basename(kept),
                "source_edit": "sound", "source_start": "1", "source_match": ["0", "1"]}
        with mock.patch.object(music_panel, "saved_workflows", return_value=[self.ace_entry()]):
            self.assertEqual(self.client.post("/generate/music", data=form).status_code, 200)
            item = self.queue.add.call_args.args[0]
            self.assertIn("--match-length", item["argv"])
            self.assertEqual(item["argv"][item["argv"].index("--seconds") + 1], "5")
            self.assertIn("as long as the source", item["detail"])
            # Unticked, its hidden 0 is all that's sent: Length it is.
            self.client.post("/generate/music", data={**form, "source_match": ["0"]})
            argv = self.queue.add.call_args.args[0]["argv"]
            self.assertNotIn("--match-length", argv)
            self.assertEqual(argv[argv.index("--seconds") + 1], "60")

    def test_variety_goes_on_only_where_an_llm_writes_several_songs(self):
        form = {"prompt_mode": "llm", "llm": "gemini", "style": "a road trip", "variety": "mixed", "chip_voice": "keep"}
        self.client.post("/generate/music", data={**form, "count": "2"})
        item = self.queue.add.call_args.args[0]
        self.assertEqual(item["argv"][item["argv"].index("--variety"):item["argv"].index("--variety") + 4],
                         ["--variety", "mixed", "--keep", "voice"])
        self.assertIn("mixed variety", item["detail"])
        for other in ({**form, "count": "1"}, {**form, "prompt_mode": "direct", "count": "2"}):
            with self.subTest(form=other):
                self.client.post("/generate/music", data=other)
                self.assertNotIn("--variety", self.queue.add.call_args.args[0]["argv"])
        self.assertIn("Unknown choice", self.client.post("/generate/music", data={**form, "count": "2", "chip_voice": "x"}).get_json()["error"])

    def test_a_source_is_checked_against_the_workflows_model(self):
        for form, why in (({"source": "not a link", "source_edit": "lyrics"}, "a link starting https://"),
                          ({"source": "https://youtu.be/abc", "source_edit": "lyrics"}, "needs a workflow running ACE-Step 1.5"),
                          ({"source_file": "0123456789abcdef.mp3", "source_edit": "melody"}, "upload it again")):
            with self.subTest(form=form):
                reply = self.client.post("/generate/music", data={"style": "pop", **form})
                self.assertEqual(reply.status_code, 400)
                self.assertIn(why, reply.get_json()["error"])
        with mock.patch.object(music_panel, "saved_workflows", return_value=[self.ace_entry()]):
            for form, why in (({"source_start": "0:40", "source_end": "0:20"}, "ends after it starts"),
                              ({"source_strength": "2"}, "Strength is"), ({"source_end": "1:75"}, "The part: '1:75'")):
                with self.subTest(form=form):
                    reply = self.client.post("/generate/music", data={"style": "pop", "source": "https://youtu.be/a",
                                                                      "source_edit": "lyrics", **form})
                    self.assertIn(why, reply.get_json()["error"])
        self.queue.add.assert_not_called()

    def test_an_uploaded_source_is_kept_by_its_contents(self):
        reply = self.client.post("/api/music/source", data={"file": (io.BytesIO(b"fLaC song"), "My song.flac")},
                                 content_type="multipart/form-data").get_json()
        self.assertTrue(reply["ok"], reply)
        self.assertEqual(reply["label"], "My song.flac")
        with open(sources.kept_path(reply["file"]), "rb") as f:
            self.assertEqual(f.read(), b"fLaC song")
        refused = self.client.post("/api/music/source", data={"file": (io.BytesIO(b"x"), "notes.txt")}, content_type="multipart/form-data")
        self.assertEqual(refused.status_code, 400)

    def test_songs_are_listed_served_and_deleted(self):
        run = {"id": "music_20261205_120000", "title": "Neon", "style": "synthwave", "lyrics": "", "seconds": 60, "count": 1,
               "created": 1.0, "songs": [{"file": "01_Neon.wav", "seed": 3, "length": 1.0}]}
        songs.save(run)
        with open(os.path.join(songs.folder_of(run["id"]), "01_Neon.wav"), "wb") as f:
            f.write(b"RIFF....WAVE")
        listed = self.client.get("/api/music/songs").get_json()["runs"]
        self.assertEqual([(r["id"], r["songs"][0]["url"]) for r in listed], [(run["id"], f"/music-runs/{run['id']}/songs/1")])
        self.assertEqual([pill["text"] for pill in listed[0]["pills"]], ["Music", "Exact", "Up to 60 s"])
        served = self.client.get(f"/music-runs/{run['id']}/songs/1")
        self.assertEqual((served.status_code, served.mimetype), (200, "audio/wav"))
        served.close()
        self.assertEqual(self.client.get("/music-runs/nothing/songs/1").status_code, 404)
        self.assertEqual(self.client.post(f"/music-runs/{run['id']}/songs/1/delete").get_json(), {"ok": True})
        self.assertEqual(self.client.get("/api/music/songs").get_json()["runs"], [])


if __name__ == "__main__":
    unittest.main()
