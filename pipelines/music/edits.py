"""
A song made from a source (pipelines/music/source.py): the part of a recording a run uses, worked into the Music
workflow one of three ways. Which a workflow can do depends on its model: ACE-Step 1.5 sings over the recording itself
or takes its sound, YuE2 takes its melody.

    lyrics  New words on the same recording: the part, noised part of the way (its strength), is sung again with the
            lyrics, then put back in the song. ACE-Step 1.5.
    sound   A new song with its sound: the part as ACE-Step 1.5's reference (ReferenceTimbreAudio), made from silence.
    melody  A new version on its melody: SheetSage2 writes the part's melody out as a score, which YuE2 sings the lyrics to.
"""
import json
from dataclasses import dataclass

ACE_STEP = "TextEncodeAceStepAudio1.5"
YUE2 = "YuE2GenerateMusic"
YUE2_PLANNER = "YuE2GenerateABC"
# The nodes added, by id: a workflow's own are numbers, so these can't be taken.
SOURCE, SOURCE_LATENT, REFERENCE, SCORE_READER, SCORE = "gc_source", "gc_source_latent", "gc_reference", "gc_score_reader", "gc_score"
# The audio encoder SheetSage2 reads a melody with, as ComfyUI's YuE2 cover template names it (models/audio_encoders).
SCORE_READER_FILE = "sheetsage2_bf16.safetensors"
# How far the recording is noised before it's sung again (KSampler's denoise). Tried on a real song: 0.4 keeps the
# recording but sings few of the new words, 0.6 sings most of them and the music drifts.
STRENGTH = (0.2, 0.9, 0.55)  # least, most, usual


@dataclass(frozen=True)
class Edit:
    label: str
    hint: str
    singer: str         # The node a workflow needs for it: the model it's made for
    model: str          # That model, as the form says it
    keeps_length: bool  # The song is as long as the part: Length doesn't apply


EDITS = {
    "lyrics": Edit("New words, same recording",
                   "Sings the part again with your lyrics, over the recording itself, and puts it back in the song. "
                   "Strength is how much of the part is made again: about 0.4 keeps the recording and changes few words, "
                   "0.6 sings most of yours and lets the music drift.", ACE_STEP, "ACE-Step 1.5", True),
    "sound": Edit("New song, its sound",
                  "A new song from your style and lyrics, with the part's instruments and production as its reference. "
                  "Best from a part without singing (an intro, a solo): a voice in it fights the new words.",
                  ACE_STEP, "ACE-Step 1.5", False),
    "melody": Edit("New version, its melody",
                   "Writes the part's melody out as a score, then sings your lyrics to it in your style: a new recording "
                   "of the same tune. Lyrics with about as many syllables as the original fit it best.", YUE2, "YuE2", True),
}


def possible(api):
    """The edits a workflow (API format) can do, by the model it runs."""
    kinds = {node.get("class_type") for node in api.values()}
    return [edit for edit, entry in EDITS.items() if entry.singer in kinds]


def possible_in(path):
    """possible() for a workflow's file: none if it can't be read."""
    try:
        with open(path or "", encoding="utf-8") as f:
            return possible(json.load(f))
    except (OSError, ValueError, AttributeError):
        return []


def _one(api, class_type, what):
    found = [node_id for node_id, node in api.items() if node["class_type"] == class_type]
    if len(found) != 1:
        raise ValueError(f"The workflow needs one {what} node for this, and has {len(found)}.")
    return found[0]


def _sampler_and_vae(api):
    """The sampler the song is made by, and what decodes it: (sampler id, the VAE link). Raises ValueError."""
    samplers = [node_id for node_id, node in api.items() if "latent_image" in node["inputs"]]
    decoders = [node for node in api.values() if node["class_type"] == "VAEDecodeAudio"]
    if len(samplers) != 1 or len(decoders) != 1:
        raise ValueError("The workflow needs one sampler and one VAE Decode Audio for this.")
    return samplers[0], decoders[0]["inputs"]["vae"]


def _with_source_latent(api, audio):
    """The part loaded and encoded as the model's latent. Returns the sampler's id."""
    sampler, vae = _sampler_and_vae(api)
    api[SOURCE] = {"class_type": "LoadAudio", "inputs": {"audio": audio}, "_meta": {"title": "Source"}}
    api[SOURCE_LATENT] = {"class_type": "VAEEncodeAudio", "inputs": {"audio": [SOURCE, 0], "vae": vae},
                          "_meta": {"title": "Source latent"}}
    return sampler


def _without_unused(api, removed):
    """The nodes removed, and every node left reading one of them, until none does."""
    removed = set(removed)
    while removed:
        for node_id in removed:
            api.pop(node_id, None)
        removed = {node_id for node_id, node in api.items()
                   if any(_is_link(value) and value[0] not in api for value in node["inputs"].values())}


def _is_link(value):
    return isinstance(value, list) and len(value) == 2 and isinstance(value[1], int)


def apply(api, edit, audio, strength=STRENGTH[2], score_reader=SCORE_READER_FILE):
    """
    The workflow (API format, changed in place and returned) with the part worked in, as this edit does it. audio is
    the part's name in ComfyUI's input folder. Raises ValueError where the workflow can't do it.
    """
    entry = EDITS[edit]
    if entry.singer not in {node["class_type"] for node in api.values()}:
        raise ValueError(f"{entry.label} needs a workflow running {entry.model}.")
    if entry.singer == ACE_STEP:
        singer = _one(api, ACE_STEP, entry.model)
        # Its audio codes are a plan for a song made from silence: the recording is the plan here. ComfyUI's own advice
        # for a reference, and the codes would fight the source.
        api[singer]["inputs"]["generate_audio_codes"] = False
        sampler = _with_source_latent(api, audio)
        if edit == "lyrics":
            api[sampler]["inputs"].update(latent_image=[SOURCE_LATENT, 0], denoise=float(strength))
        else:
            api[REFERENCE] = {"class_type": "ReferenceTimbreAudio", "inputs": {"conditioning": [singer, 0], "latent": [SOURCE_LATENT, 0]},
                              "_meta": {"title": "Source as reference"}}
            for node_id, node in api.items():
                for name, value in node["inputs"].items():
                    if value == [singer, 0] and node_id != REFERENCE:
                        node["inputs"][name] = [REFERENCE, 0]
        return api
    music = _one(api, YUE2, entry.model)
    api[SOURCE] = {"class_type": "LoadAudio", "inputs": {"audio": audio}, "_meta": {"title": "Source"}}
    api[SCORE_READER] = {"class_type": "AudioEncoderLoader", "inputs": {"audio_encoder_name": score_reader}, "_meta": {"title": "SheetSage2"}}
    api[SCORE] = {"class_type": "SheetSage2AudioToABC", "inputs": {"audio_encoder": [SCORE_READER, 0], "audio": [SOURCE, 0], "mode": "melody"},
                  "_meta": {"title": "Source melody as a score"}}
    api[music]["inputs"].update(abc=[SCORE, 0], mode="melody")
    # The planner would write a score of its own, unused, and its preview keep it running.
    _without_unused(api, [node_id for node_id, node in api.items() if node["class_type"] == YUE2_PLANNER])
    return api
