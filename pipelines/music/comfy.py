"""Makes songs with a Music workflow saved in ComfyUI, as ComfyClient makes clips: its style, lyrics and length filled in."""
import copy
import os

import requests

from core.saved_workflows import SONG_LENGTH_INPUTS, dropdown_choices
from pipelines.music import edits
from pipelines.music.songs import AUDIO_EXTENSIONS
from pipelines.video.comfy import ComfyClient


class MusicClient(ComfyClient):
    """
    The workflow's .map.json (core/saved_workflows.py find_music_fields) says where its style goes (prompt), its lyrics
    and, if it has one, how long a song may be (seconds). Every seed input gets the song's seed. A song from a source
    has it worked in as its edit does (pipelines/music/edits.py).
    """

    def __init__(self, options=None, workflow_path=None):
        if not (workflow_path or os.getenv("COMFYUI_WORKFLOW")):
            raise RuntimeError("No workflow chosen: save one in ComfyUI named music_<something>.")
        super().__init__(options or {}, workflow_path=workflow_path)
        if "lyrics" not in self.fields:
            raise RuntimeError(f"{self.workflow_path} has no lyrics to fill: list the workflows again in Settings.")

    def filled(self, style, lyrics, seconds, source=None):
        """The workflow as it makes this song, before it is sent. source: {edit, audio, strength, score_reader}."""
        workflow = copy.deepcopy(self.workflow)
        self._set(workflow, "prompt", style)
        self._set(workflow, "lyrics", lyrics)
        if "seconds" in self.fields:
            # Every length that was saved as the one filled: ACE-Step's template has one number feed its text encoder
            # and its latent, which the panel's copy has as two.
            node_id, name = self.fields["seconds"]
            saved = self.workflow[node_id]["inputs"][name]
            for node in workflow.values():
                for length in SONG_LENGTH_INPUTS:
                    value = node["inputs"].get(length)
                    if value == saved and isinstance(value, (int, float)) and not isinstance(value, bool):
                        node["inputs"][length] = seconds
            workflow[node_id]["inputs"][name] = seconds
        if source:
            try:
                edits.apply(workflow, source["edit"], source["audio"], source.get("strength", edits.STRENGTH[2]),
                            source.get("score_reader", edits.SCORE_READER_FILE))
            except ValueError as e:
                raise RuntimeError(str(e))
        return workflow

    def score_reader(self):
        """The SheetSage2 file ComfyUI has, for a melody from a source. Raises RuntimeError if it has none."""
        try:
            response = requests.get(f"{self.url}/object_info/AudioEncoderLoader", timeout=30)
            # Either shape ComfyUI lists choices in: [[files]] or, newer, ["COMBO", {"options": [files]}].
            files = dropdown_choices(response.json()["AudioEncoderLoader"]["input"]["required"]["audio_encoder_name"])
        except (requests.RequestException, ValueError, LookupError, TypeError):
            files = None
        if files is None:
            return edits.SCORE_READER_FILE  # Asked by name, then: ComfyUI says so if it isn't there
        found = [name for name in files if "sheetsage" in name.lower()]
        if not found:
            raise RuntimeError(f"SheetSage2 isn't installed in ComfyUI: put {edits.SCORE_READER_FILE} (Comfy-Org/YuE2 on "
                               "Hugging Face) in its models/audio_encoders.")
        return edits.SCORE_READER_FILE if edits.SCORE_READER_FILE in found else found[0]

    def render_song(self, style, lyrics, seconds, save_as, seed, source=None):
        """Makes one song on this seed and saves it as save_as plus its extension (.flac, .mp3...). Returns the path."""
        entry = self._run(self.filled(style, lyrics, seconds, source), seed)
        return self._download(entry, save_as, AUDIO_EXTENSIONS, "a song")
