import argparse
import hashlib
import json
import math
import os
import re
import shutil
import sys
import time
import uuid

import ffmpeg
import requests
from dotenv import load_dotenv

from core import director, h3_refiner, run_checkpoint, run_form, seeds, visuals
from core import lora_tests, pills, prompt_words, titles, variety, workflow_options
from core.audio import AudioEngine
from core.paths import LOGS_DIR, comfyui_url
from core.saved_workflows import shorthand, title_words, unique_name
from panel import settings as panel_settings
from pipelines.video import h3_infinite, h3_multishot, h3_prompt, media, paths, planner, roles
from pipelines.video.comfy import ComfyClient
from pipelines.video.run_state import STAGES, RunState, claimed_films, list_runs

# The built-in workflow's short name in a film's file name.
BUILT_IN = "LTX23_I2V_T2V"

CLIP_ATTEMPTS = 2
# Clip render time per second of video, from the yt-auto-shorts runs on this GPU.
RENDER_SECONDS_PER_SECOND = 31


def parse_duration(text):
    """'90', '90s', '3m' or '2m30' as seconds, within the film limits."""
    match = re.fullmatch(r"(?:(\d+)m)?(\d+)?s?", text.strip().lower())
    if not match or not any(match.groups()):
        raise argparse.ArgumentTypeError(f"'{text}' is not a duration. Use 90, 3m or 2m30.")
    seconds = int(match.group(1) or 0) * 60 + int(match.group(2) or 0)
    if not planner.MIN_FILM_SECONDS <= seconds <= planner.MAX_FILM_SECONDS:
        raise argparse.ArgumentTypeError(f"The film has to be {planner.MIN_FILM_SECONDS}-{planner.MAX_FILM_SECONDS} seconds long, got {seconds}.")
    return seconds


def parse_seed(text):
    try:
        return seeds.parse(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"'{text}' is not a seed: use a whole number from 0 to {seeds.MOST}, or random.")


def parse_size(text):
    match = re.fullmatch(r"(\d+)x(\d+)", text.strip().lower())
    if not match:
        raise argparse.ArgumentTypeError(f"'{text}' is not a size. Use 1280x736.")
    return media.on_grid(int(match.group(1))), media.on_grid(int(match.group(2)))


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Turns one image and a short prompt into a film of up to 10 minutes, made of ComfyUI clips.")
    parser.add_argument("image", nargs="?", help="The image the film opens on.")
    parser.add_argument("--no-image", action="store_true", help="Make the film from text alone, if the workflow can: give only the prompt.")
    parser.add_argument("--reference", action="append", default=[], metavar="IMAGE",
                        help="Another image. The first is image 2: if the clips only take one image, it goes to the LLM alone.")
    parser.add_argument("--image-role", "--image-2-role", dest="image_roles", action="append", choices=planner.IMAGE_ROLES, default=[],
                        help="What an image after the first is, once per image from image 2: view (more of the subject), "
                             "character (someone else), place (where it happens), or context (the LLM tells by looking, the default)."),
    parser.add_argument("--ref-video", action="append", default=[], metavar="FILE",
                        help="A reference video every clip gets (2-15 s), on a workflow that takes them such as MiniMax H3. Repeatable.")
    parser.add_argument("--ref-video-role", action="append", choices=roles.VIDEO_ROLES, default=[],
                        help="What a reference video is for, once per video in order: motion (movement and camera, the default), "
                             "character or place.")
    parser.add_argument("--ref-audio", action="append", default=[], metavar="FILE",
                        help="A reference audio clip every clip gets (2-15 s), on a workflow that takes them such as MiniMax H3. Repeatable.")
    parser.add_argument("--ref-audio-role", action="append", choices=roles.AUDIO_ROLES, default=[],
                        help="What a reference audio clip is for, once per clip in order: voice (the main character's), music, "
                             "or sound (ambience, the default).")
    parser.add_argument("prompt", nargs="?", help="What should happen, in a sentence or two.")
    parser.add_argument("--duration", type=parse_duration, default="2m",
                        help="Film length: 90, 3m or 2m30 (default 2m, from 5 seconds to 10 minutes). Each clip is as long as "
                             "the video model makes them: 5-10 s on LTX, 5-15 s on MiniMax H3, 3-5 s on Wan.")
    parser.add_argument("--start", choices=("chain", "image", "multishot", "director", "infinite"), default="chain",
                        help="Start each clip on the last frame of the one before (chain, default), or on the input image. "
                             "infinite: H3 Infinite Continuation Suite, each clip continuing the one before's video and "
                             "audio; image 1 is the first frame and each image after it where the next clip ends.")
    parser.add_argument("--clip-relationship", choices=planner.CLIP_RELATIONSHIPS, default="progressive",
                        help="How LLM-planned clips relate: build one story (default), make related but self-contained "
                             "scenes, or variations of one clip, each saved as a video of its own (with --variations).")
    parser.add_argument("--variations", type=int, metavar=f"1-{planner.MOST_VARIATIONS}",
                        help="With --clip-relationship variations: how many variations to make, each as long as the fixed "
                             "--clip-seconds N-N. Each starts on the image (or its prompt alone), and none is stitched.")
    parser.add_argument("--h3-first-frame", action="store_true", help="Use image 1 as the Multishot first frame as well as a reference.")
    parser.add_argument("--h3-multishot-steps", type=int, default=20, choices=range(1, 51), metavar="1-50",
                        help="Sampling steps for H3 Multishot (default: 20).")
    parser.add_argument("--llm", choices=[name for name, _ in planner.LLMS], default=None,
                        help="Who writes the prompts (default: LLM_PROVIDER in .env, else local).")
    parser.add_argument("--local-model", help="Local prompt model (default: the model selected in Settings).")
    parser.add_argument("--size", type=parse_size, help="Render size such as 1280x736 (default: the image's shape).")
    parser.add_argument("--audio", metavar="FILE", help="An audio file for the film: its length sets the film's, and a workflow with Load Audio gets it per clip.")
    parser.add_argument("--narration", metavar="TEXT", help="Text to voice with Gemini TTS, used the same way as --audio.")
    parser.add_argument("--voice", help="Gemini TTS voice for --narration, such as en-gb-tutor-13.")
    parser.add_argument("--seed", type=parse_seed, help="The first clip's seed. Each clip after it gets the next one, so the film "
                                                       "can be made again. Default: a random seed for every clip.")
    parser.add_argument("--plan-only", action="store_true", help="Write the prompts and stop before rendering.")
    parser.add_argument("--words", type=int, default=None,
                        help=f"How long each clip's prompt is, in words ({prompt_words.LEAST}-{prompt_words.MOST['video']}; "
                             "default: the video model's own).")
    parser.add_argument("--variety", choices=variety.VARIETIES, default=None,
                        help="With variations: how different they are, slight, mixed or wide (default: as the writer sees fit).")
    parser.add_argument("--vary", default="", help=f"What changes from one clip to the next, comma-separated: {', '.join(variety.NAMES)}.")
    parser.add_argument("--keep", default="", help="What stays the same in every clip, from the same list.")
    parser.add_argument("--visual", action="append", default=[], metavar="STEP=ID",
                        help="A look from the Visual wizard, repeatable, such as style=film_noir or motion=orbit "
                             "(core/visuals.py). Your prompt as written gets its words after it; the LLM is told it.")
    parser.add_argument("--direct", action="store_true", help="Every clip gets the prompt as it is: no LLM writes them.")
    parser.add_argument("--h3-enhance", choices=h3_refiner.TIMINGS, default="off",
                        help="Use OpenH3-IR before prompt review or before each render.")
    parser.add_argument("--h3-creativity", choices=h3_refiner.CREATIVITY, default="balanced",
                        help="OpenH3-IR creativity (default: balanced).")
    parser.add_argument("--clip-seconds", type=parse_clip_seconds, default=None, metavar="MIN-MAX",
                        help="How long each clip is, such as 5-8, within what the video model makes (its own range otherwise).")
    parser.add_argument("--fixed-clips", action="store_true",
                        help="Use a fixed --clip-seconds N-N and round the film to whole clips.")
    parser.add_argument("--first-only", action="store_true", help="Render the first clip and stop, to see it before rendering the rest.")
    parser.add_argument("--resume", metavar="RUN", help="Continue a saved run, with its original options.")
    parser.add_argument("--redo", type=int, metavar="SHOT", help="With --resume: render this shot again (chained: and every shot after it).")
    parser.add_argument("--list", action="store_true", help="List saved runs.")
    parser.add_argument("--check", action="store_true", help="Check ffmpeg, the LLM key and ComfyUI, and make nothing.")
    args = parser.parse_args(argv)

    if args.redo is not None and not args.resume:
        parser.error("--redo needs --resume.")
    variations = args.clip_relationship == planner.VARIATIONS
    # Variety only says how variations differ: a story or related scenes say how their clips differ themselves.
    if not variations and (args.variety or args.vary or args.keep):
        parser.error("--variety, --vary and --keep are only for --clip-relationship variations.")
    if variations and not args.resume:
        if args.variations is None or not 1 <= args.variations <= planner.MOST_VARIATIONS:
            parser.error(f"Variations need --variations 1-{planner.MOST_VARIATIONS}.")
        if not args.clip_seconds or args.clip_seconds[0] != args.clip_seconds[1]:
            parser.error("Variations need one clip length: --clip-seconds N-N.")
        if args.start in ("multishot", "director", "infinite"):
            parser.error("Variations are separate clips: they start on the image, not on each other.")
        if args.audio or args.narration:
            parser.error("Variations have no film to give --audio or --narration to.")
        # N clips of one fixed length, each starting on the image.
        args.start, args.fixed_clips, args.duration = "image", True, args.variations * args.clip_seconds[0]
    elif args.variations is not None:
        parser.error("--variations needs --clip-relationship variations.")
    try:
        args.vary, args.keep = variety.parse_names(args.vary), variety.parse_names(args.keep)
    except ValueError as e:
        parser.error(f"--vary and --keep: {e}")
    if set(args.vary) & set(args.keep):
        parser.error("Something can't both vary and stay the same.")
    try:
        args.visual = visuals.parse(args.visual)
    except ValueError as e:
        parser.error(f"--visual: {e}")
    args.vary = visuals.unvaried(args.vary, args.visual)
    if args.words is not None and not prompt_words.LEAST <= args.words <= prompt_words.MOST["video"]:
        parser.error(f"--words is from {prompt_words.LEAST} to {prompt_words.MOST['video']}.")
    if args.plan_only and args.resume:
        parser.error("--plan-only writes a new plan: --resume already has one.")
    if args.audio and args.narration:
        parser.error("--audio and --narration both give the film its audio: choose one.")
    if args.fixed_clips and (not args.clip_seconds or args.clip_seconds[0] != args.clip_seconds[1]):
        parser.error("--fixed-clips needs --clip-seconds N-N.")
    if args.start == "multishot" and not args.fixed_clips:
        parser.error("H3 Multishot needs --fixed-clips and a fixed --clip-seconds N-N.")
    if args.start == "multishot" and (args.first_only or args.h3_enhance != "off" or args.ref_video or args.ref_audio):
        parser.error("H3 Multishot does not support first-clip-only, OpenH3-IR, reference video or reference audio.")
    if args.start == "infinite" and (args.h3_enhance != "off" or args.ref_video or args.ref_audio or args.audio or args.narration):
        parser.error("H3 Infinite continuation makes its own sound and does not support OpenH3-IR, reference video, "
                     "reference audio, --audio or --narration.")
    if len(args.ref_video_role) > len(args.ref_video) or len(args.ref_audio_role) > len(args.ref_audio):
        parser.error("--ref-video-role and --ref-audio-role go with a --ref-video or --ref-audio each.")
    if args.no_image and args.reference:
        parser.error("--reference adds to an image, and --no-image has none.")
    if args.no_image:
        args.image, args.prompt = None, args.image
    if not (args.resume or args.list or args.check or (args.prompt and (args.image or args.no_image))):
        parser.error("give an image and a prompt, --no-image and a prompt, or --resume RUN, --list or --check.")
    return args


def fmt_time(seconds):
    minutes = round(seconds / 60)
    return f"{minutes // 60}h {minutes % 60:02d}m" if minutes >= 60 else f"{minutes} min"


def parse_clip_seconds(text):
    match = re.fullmatch(r"(\d{1,2})-(\d{1,2})", text or "")
    if not match or not 1 <= int(match.group(1)) <= int(match.group(2)) <= 60:
        raise argparse.ArgumentTypeError(f"'{text}' is not a clip length: use MIN-MAX in seconds, such as 5-8.")
    return int(match.group(1)), int(match.group(2))


def print_stage(name, stages):
    print(f"▶ Stage {stages.index(name) + 1}/{len(stages)}: {name}")


def print_runs():
    runs = list_runs()
    if not runs:
        print("No saved runs.")
    for run in runs:
        done = "finished" if run.final else f"{len(run.clips)}/{len(run.shots or [])} clips"
        print(f"{run.id}  {run.seconds}s  {done}  {run.title or run.brief}")


def check_setup(args):
    """Each thing a run needs, without making anything."""
    llm = args.llm or planner.default_llm()
    problems = []
    if shutil.which("ffmpeg") and shutil.which("ffprobe"):
        print("✅ ffmpeg found.")
    else:
        problems.append("ffmpeg isn't installed, or isn't on the PATH.")
    if llm == "local":
        try:
            h3_refiner._paths(getattr(args, "local_model", None) or h3_refiner.local_llm_model(), require_compiler=False)
            print("✅ Local model and llama.cpp found.")
        except (RuntimeError, ValueError) as e:
            problems.append(str(e))
    elif planner.llm_configured(llm):
        print(f"✅ {llm} has credentials.")
    else:
        problems.append(f"{llm} has no credentials: see .env.example.")
    try:
        comfy = ComfyClient()
        print(f"✅ Workflow loaded: {os.path.basename(comfy.workflow_path)}")
        if comfy.wait_until_reachable():
            print(f"✅ ComfyUI is running at {comfy.url}.")
        else:
            problems.append(f"ComfyUI isn't running at {comfy.url}.")
    except (RuntimeError, ValueError) as e:
        problems.append(str(e))
    for problem in problems:
        print(f"❌ {problem}")
    return 1 if problems else 0


def preflight(needs_comfy):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        raise RuntimeError("ffmpeg isn't installed, or isn't on the PATH.")
    if needs_comfy:
        comfy = ComfyClient()
        if not comfy.wait_until_reachable():
            raise RuntimeError(f"ComfyUI isn't running at {comfy.url}. Start it first: nothing has been spent yet.")


def voiced_narration(args):
    """The text as audio. Kept by what it says and who reads it: an abort must not pay for the same voice twice."""
    name = media.audio_fingerprint(text=args.narration, voice=args.voice)
    path = os.path.join(LOGS_DIR, "voice_cache", f"{name}.wav")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    print("🎙️ Voicing the narration...")
    return AudioEngine(voice=args.voice, output_dir=os.path.dirname(path)).voice_text(args.narration, path)


def reference_roles(args):
    """(path, role) for each reference video, then each reference audio clip. One without a role gets the first."""
    videos = [(path, (args.ref_video_role + [roles.MOTION] * len(args.ref_video))[number])
              for number, path in enumerate(args.ref_video)]
    audios = [(path, (args.ref_audio_role + [roles.SOUND] * len(args.ref_audio))[number])
              for number, path in enumerate(args.ref_audio)]
    return videos, audios


def check_references(takes, images, videos, audios):
    """Raises if the workflow can't take this many reference videos, audio clips or references of every kind."""
    if len(videos) > takes.get("max_videos", 0):
        raise RuntimeError(f"This workflow takes {takes.get('max_videos', 0) or 'no'} reference videos, not {len(videos)}.")
    if len(audios) > takes.get("max_audios", 0):
        raise RuntimeError(f"This workflow takes {takes.get('max_audios', 0) or 'no'} reference audio clips, not {len(audios)}.")
    most = takes.get("max_references", takes["max_images"])
    if images + len(videos) + len(audios) > most:
        raise RuntimeError(f"This workflow takes {most} references at most, of every kind together, not {images + len(videos) + len(audios)}.")


def keep_references(state, videos, audios):
    """Copies the reference videos and audio clips into the run's folder, in the shape the clips take them."""
    for number, (path, role) in enumerate(videos, 1):
        name = f"ref_video_{number}.mp4"
        sound = media.reference_video(path, os.path.join(state.folder, name))
        state.ref_videos.append({"file": name, "role": role, "sound": sound})
    for number, (path, role) in enumerate(audios, 1):
        name = f"ref_audio_{number}.wav"
        media.reference_audio(path, os.path.join(state.folder, name))
        state.ref_audios.append({"file": name, "role": role})


def plan_run(args, stages):
    images = [media.load_image(path) for path in ([args.image] if args.image else []) + args.reference]
    videos, audios = reference_roles(args)
    inputs = media.inputs_fingerprint(images, args.image_roles,
                                      media.audio_fingerprint(path=args.audio, text=args.narration, voice=args.voice),
                                      videos + audios)
    comfy = ComfyClient()
    takes = comfy.takes()
    # Clips with room for one image can't show the video model a second, so the LLM puts it into words.
    image_2_in_words = images.pop(1) if len(images) == 2 and takes["max_images"] == 1 else None
    if not takes["min_images"] <= len(images) <= takes["max_images"]:
        raise RuntimeError(f"This workflow takes {takes['min_images']}-{takes['max_images']} images, not {len(images)}.")
    check_references(takes, len(images), videos, audios)
    video_model = comfy.video_model()
    if args.h3_enhance != "off" and not h3_refiner.supports(comfy.workflow):
        raise RuntimeError("OpenH3-IR requires a supported MiniMax H3 workflow.")
    # A clip can only start on the last one's final frame if an image is all it takes.
    if args.start == "multishot":
        if not h3_multishot.supports(comfy.workflow):
            raise RuntimeError("H3 Multishot needs a supported H3 reference-to-video workflow.")
        if args.h3_first_frame and not images:
            raise RuntimeError("Choose image 1 to use it as the first frame.")
        start = "multishot"
    elif args.start == "infinite":
        if not h3_infinite.supports(comfy.workflow):
            raise RuntimeError("H3 Infinite continuation needs a supported H3 reference-to-video workflow, for its text encoder and VAEs.")
        start = "infinite"
    elif args.start == "director":
        adapted = comfy.workflow.get(director.INPUTS_ID, {}).get("class_type") == director.INPUTS
        if not adapted or not any(node.get("class_type") == director.DIRECTOR for node in comfy.workflow.values()) or len(images) != 1:
            raise RuntimeError("Motion Director continuous takes require an adapted H3 Director workflow and exactly one image.")
        start = "chain"
    else:
        start = args.start if takes["max_images"] == 1 else "image"
    if args.size and media.size_problem(video_model, *args.size):
        raise RuntimeError(media.size_problem(video_model, *args.size))
    width, height = args.size or media.render_size(*(images[0].size if images else media.DEFAULT_SHAPE),
                                                   media.default_area(video_model))
    llm = args.llm or planner.default_llm()
    local_model = getattr(args, "local_model", None) or (h3_refiner.local_llm_model() if not args.direct and llm == "local" else None)
    if not args.direct and llm == "local" and panel_settings.model_family(local_model) == "qwen3-14b" and (images or image_2_in_words):
        raise RuntimeError("Qwen3 14B is text-only and cannot analyze attached images. Choose a Gemma 4 model.")
    if not args.direct and not planner.llm_configured(llm):
        raise RuntimeError(f"{llm} has no credentials: see .env.example.")
    state = RunState.new(args.prompt, args.duration, start, width, height, llm,
                         os.getenv("COMFYUI_WORKFLOW") or None, len(images))
    state.inputs = inputs
    state.local_model = local_model
    state.visual = getattr(args, "visual", None) or None
    state.options = workflow_options.chosen_in_env() or None
    state.h3_mode, state.h3_creativity, state.image_roles = args.h3_enhance, args.h3_creativity, args.image_roles
    state.clip_relationship = args.clip_relationship
    state.h3_first_frame, state.h3_multishot_steps = args.h3_first_frame, args.h3_multishot_steps
    state.connection_mode = args.start if args.start in ("director", "multishot", "infinite") else start
    state.direct, state.seed, state.plan_only, state.first_only = args.direct, args.seed, args.plan_only, args.first_only
    state.clip_seconds = list(args.clip_seconds) if args.clip_seconds else None
    if (not args.direct and llm == "local") or args.h3_enhance != "off":
        # The model that wrote the plan, when the local one did; else OpenH3-IR's, which enhanced it.
        state.h3_model = local_model or h3_refiner.selected_model()
    state.form = run_form.from_env()
    print_stage("Plan", stages)
    keep_references(state, videos, audios)
    audio = args.audio or (voiced_narration(args) if args.narration else None)
    if audio:
        media.to_wav(audio, state.audio_path)
        state.has_audio = True
        # The audio decides how long the film is.
        state.seconds = math.ceil(media.duration(state.audio_path))
        if not planner.MIN_FILM_SECONDS <= state.seconds <= planner.MAX_FILM_SECONDS:
            raise RuntimeError(f"The audio is {state.seconds}s, and a film has to be {planner.MIN_FILM_SECONDS}-{planner.MAX_FILM_SECONDS} seconds long.")
    if args.fixed_clips and planner.clip_seconds(video_model, args.clip_seconds)[:2] != args.clip_seconds:
        raise RuntimeError("The fixed clip length is outside this video model's supported range.")
    rounded = planner.fixed_film_seconds(state.seconds, video_model, args.clip_seconds) if args.fixed_clips else state.seconds
    if rounded != state.seconds and state.clip_relationship != planner.VARIATIONS:
        print(f"🎞️ Fixed clip length adjusts the film from {state.seconds}s to {rounded}s."
              + (" The audio will be trimmed or padded with silence." if audio else ""))
        state.seconds = rounded
    state.fixed_clip = args.fixed_clips
    brief = args.prompt + (f"\n\nThe film is narrated, and the shots follow this narration in order: {args.narration}" if args.narration else "")
    print(f"🗂️ Run folder: {state.id}")

    shortest, longest, usual = planner.clip_seconds(video_model, args.clip_seconds)
    if args.direct:
        # Your prompt as it is, for every clip, at lengths that add up to the film.
        count = planner.shot_count(state.seconds, video_model, args.clip_seconds)
        lengths = planner.fit_durations([usual] * count, state.seconds, video_model, args.clip_seconds)
        title = " ".join(args.prompt.split()[:6]) or "Untitled"
        # Visual: its words after your prompt.
        prompt = visuals.appended(args.prompt, getattr(args, "visual", None))
        shots = [{"title": f"Clip {n}", "seconds": length, "prompt": prompt} for n, length in enumerate(lengths, 1)]
        print(f"✍️ Your prompt for each of {count} clips, {shortest}-{longest}s a clip, at {width}x{height}.")
        for image, path in zip(images, state.image_paths):
            media.save_input(image, path)
        comparison = lora_tests.in_env()
        if comparison and len(comparison) != 1:
            raise RuntimeError("Each video comparison must select one LoRA and strength.")
        for index, shot in enumerate(shots):
            shot["seed"] = seeds.nth(args.seed, index)
            if comparison:
                shot["lora_test"] = dict(comparison[0])
        state.update(title=titles.titled(title, state.brief, "a short film", comfy.url, None,
                                       model_id=local_model or state.h3_model), shots=shots)
        return state
    count = planner.shot_count(state.seconds, video_model, args.clip_seconds)
    if state.clip_relationship == planner.VARIATIONS:
        print(f"🧠 {llm} is writing {count} variations of a {longest}s clip at {width}x{height}...")
    else:
        print(f"🧠 {llm} is writing {count} prompts for a {state.seconds}s film at {width}x{height}, {shortest}-{longest}s a clip...")
    if image_2_in_words:
        print("🖼️ This workflow's clips take one image, so image 2 only reaches them through what the prompts say.")
    varied = {"variety": getattr(args, "variety", None), "vary": getattr(args, "vary", []), "keep": getattr(args, "keep", []),
              "words": getattr(args, "words", None),
              "visual": getattr(args, "visual", None)}
    plan_args = ([media.preview_jpeg(image) for image in images], brief, state.seconds, state.start, llm,
                 video_model, args.image_roles, media.preview_jpeg(image_2_in_words) if image_2_in_words else None,
                 state.references())
    if llm == "local":
        # The images it sees: the clips' own, and image 2 when only the prompts can carry it.
        sees_images = bool(plan_args[0] or plan_args[7])
        with h3_refiner.Refiner(comfy.url, require_compiler=False, model_id=local_model, vision=sees_images) as refiner:
            title, shots = planner.plan_film(*plan_args, chosen=args.clip_seconds, refiner=refiner,
                                             first_frame=state.start == "multishot" and state.h3_first_frame,
                                             clip_relationship=state.clip_relationship, **varied)
    else:
        title, shots = planner.plan_film(*plan_args, chosen=args.clip_seconds,
                                         first_frame=state.start == "multishot" and state.h3_first_frame,
                                         clip_relationship=state.clip_relationship, **varied)
    for image, path in zip(images, state.image_paths):
        media.save_input(image, path)
    for index, shot in enumerate(shots):
        shot["seed"] = seeds.nth(args.seed, index)
        shot["planner_prompt"] = shot["prompt"]
    title = titles.titled(title, state.brief, "a short film", comfy.url, llm, model_id=local_model or state.h3_model)
    state.update(title=title, shots=shots)

    print(f"🎞️ {title}")
    for number, shot in enumerate(shots, 1):
        print(f"\n{number}. {shot['title']} ({shot['seconds']}s)\n   {shot['prompt']}")
    print(f"\n⏳ Rendering should take about {fmt_time(state.seconds * RENDER_SECONDS_PER_SECOND * width * height / media.RENDER_AREA)}.")
    return state


def clip_images(state, index):
    if state.start == "infinite":
        return infinite_frames(state, index)
    if state.start == "chain" and index > 0:
        return [media.last_frame(state.clip_path(index - 1), state.frame_path)]
    return state.image_paths


def infinite_frames(state, index):
    """H3 Infinite: image 1 is clip 1's first frame, and image n + 1 is where clip n ends. Either may be missing."""
    first = state.image_paths[0] if index == 0 and state.image_paths else None
    last = state.image_paths[index + 1] if index + 1 < len(state.image_paths) else None
    return [first, last]


def previous_clip(state, index):
    """Which version of the clip before this one continues from: a redo makes a new one."""
    if not index or index - 1 not in state.clips:
        return None
    path = state.clip_path(index - 1)
    return f"{state.clips[index - 1]}@{os.stat(path).st_mtime_ns}" if os.path.exists(path) else state.clips[index - 1]


def refine_shot(refiner, state, shot, images, workflow):
    videos = [{"path": state.reference_path(v), "role": v["role"], "sound": v.get("sound"),
               "seconds": media.duration(state.reference_path(v))} for v in state.ref_videos]
    audios = [{"path": state.reference_path(a), "role": a["role"],
               "seconds": media.duration(state.reference_path(a))} for a in state.ref_audios]
    return refiner.compile(shot["prompt"], shot["seconds"], state.width, state.height, state.h3_creativity,
                           images, state.image_roles, videos, audios, shot.get("seed"),
                           first_frame=h3_refiner.first_frame(workflow, images))


def refinement_key(state, shot, images, model_id=None):
    refs = [state.reference_path(ref) for ref in state.ref_videos + state.ref_audios]
    data = {"prompt": shot["prompt"], "seconds": shot["seconds"], "seed": shot.get("seed"),
            "size": [state.width, state.height], "creativity": state.h3_creativity,
            "h3_model": model_id or h3_refiner.selected_model(),
            "image_roles": state.image_roles, "videos": state.ref_videos, "audios": state.ref_audios,
            "files": [h3_refiner.digest(path) for path in [*images, *refs]]}
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode("utf-8")).hexdigest()


def refine_review(state):
    pending = [shot for shot in state.shots if not shot.get("h3_reviewed")]
    if not pending:
        return
    approved = state.approved_prompt_key == state.prompt_key()
    url = comfyui_url()
    with h3_refiner.Refiner(url) as refiner:
        workflow = ComfyClient().workflow
        for shot in pending:
            enhanced = refine_shot(refiner, state, shot, state.image_paths, workflow)
            shot["enhanced_prompt"] = enhanced
            shot["enhancer_prompt"] = enhanced
            shot["prompt"] = enhanced
            shot["h3_reviewed"] = True
            if approved:
                state.approved_prompt_key = state.prompt_key()
            state.save()


def clip_audio(state, comfy, index):
    """This shot's stretch of the film's audio, uploaded, if the workflow can use it."""
    if not state.has_audio or not comfy.takes_audio():
        return None
    start = sum(shot["seconds"] for shot in state.shots[:index])
    part = media.audio_slice(state.audio_path, start, state.shots[index]["seconds"], os.path.join(state.parts_dir, "shot_audio.wav"))
    return comfy.upload(part, f"autogen_{state.id}_audio.wav")


def upload_references(state, comfy):
    """The run's reference videos and audio clips, uploaded: (videos, audio clips)."""
    return ([comfy.upload(state.reference_path(video), f"autogen_{state.id}_{video['file']}") for video in state.ref_videos],
            [comfy.upload(state.reference_path(audio), f"autogen_{state.id}_{audio['file']}") for audio in state.ref_audios])


def record_comfy_prompts(state, index, prompts):
    for shot, prompt in zip(state.shots[index:], prompts):
        shot["comfy_prompt"] = prompt
    state.save()


def render_shot(state, comfy, index, images, audio=None, references=((), ()), prompt=None):
    """Renders until the file holds up, on a new seed each time. Returns its path, or None."""
    shot = state.shots[index]
    prompt = shot["prompt"] if prompt is None else prompt
    save_as = os.path.join(state.clips_dir, f"shot_{index + 1:03d}")
    for attempt in range(1, CLIP_ATTEMPTS + 1):
        seed = seeds.pick(shot.get("seed"), 1 if shot.get("lora_test") else attempt)
        print(f"      🌱 Seed {seed}")
        try:
            kwargs = {"h3_refined": True} if state.h3_mode != "off" else {}
            if state.start == "infinite":
                clip = comfy.render_continuation(state.id, index, prompt, shot["seconds"], state.width, state.height,
                                                 save_as, seed, *images, previous=previous_clip(state, index),
                                                 on_prompt=lambda prompts: record_comfy_prompts(state, index, prompts))
            else:
                clip = comfy.render(prompt, images, shot["seconds"], state.width, state.height, save_as, audio, *references,
                                    seed=seed, on_prompt=lambda prompts: record_comfy_prompts(state, index, prompts), **kwargs)
        except run_checkpoint.CheckpointError:
            raise
        except (RuntimeError, OSError, ValueError) as e:
            print(f"      ❌ {e} (attempt {attempt}/{CLIP_ATTEMPTS}).")
            continue
        problem = media.clip_problem(clip, shot["seconds"])
        if not problem:
            shot["used_seed"] = seed
            workflow_enhanced = getattr(comfy, "enhanced", None)
            if isinstance(workflow_enhanced, str) and workflow_enhanced:
                shot["workflow_enhanced_prompt"] = workflow_enhanced
            else:
                shot.pop("workflow_enhanced_prompt", None)
            return clip
        print(f"      ⚠️ Rejected: {problem} (attempt {attempt}/{CLIP_ATTEMPTS}).")
    return None


def render_clips(state, comfy, most=None):
    """Returns True once every shot has an accepted clip, or the most asked for are made."""
    total = len(state.shots)
    time_spent = film_rendered = 0
    references = None
    made = 0
    for index, shot in enumerate(state.shots):
        if index in state.clips:
            print(f"   ♻️ Clip {index + 1}/{total} kept from earlier.")
            continue
        if most is not None and made >= most:
            break
        made += 1

        started = time.time()
        print(f"   🎬 Clip {index + 1}/{total} · {shot['title']} · {shot['seconds']}s")
        image_paths = clip_images(state, index)
        if state.h3_mode == "render":
            key = refinement_key(state, shot, image_paths)
            if shot.get("h3_key") == key and shot.get("enhanced_prompt"):
                enhanced = shot["enhanced_prompt"]
                print("   ♻️ Keeping the OpenH3-IR prompt already written.")
            else:
                with h3_refiner.Refiner(comfy.url) as refiner:
                    enhanced = refine_shot(refiner, state, shot, image_paths, comfy.workflow)
                    key = refinement_key(state, shot, image_paths, refiner.model_id)
                shot["enhanced_prompt"], shot["h3_key"] = enhanced, key
                shot["enhancer_prompt"] = enhanced
                state.save()
            print(f"   ✍️ OpenH3-IR prompt:\n{enhanced}")
        else:
            enhanced = None
        try:
            if state.start == "infinite":
                # [first frame, last frame], either None.
                images = [path and comfy.upload(path, f"autocomfyui_{state.id}_{role}_{index + 1}.png")
                          for role, path in zip(("first", "last"), image_paths)]
            else:
                images = [comfy.upload(path, f"autocomfyui_{state.id}{'' if number == 1 else f'_{number}'}.png")
                          for number, path in enumerate(image_paths, 1)]
            # Once a run: they're the same for every clip.
            references = references or upload_references(state, comfy)
        except (OSError, ffmpeg.Error, requests.RequestException) as e:
            print(f"   ❌ Could not give ComfyUI the start frame or references: {e}")
            return False
        clip = render_shot(state, comfy, index, images, clip_audio(state, comfy, index), references, prompt=enhanced)
        if not clip:
            print(f"   ❌ Clip {index + 1} failed.")
            return False
        state.keep_clip(index, os.path.basename(clip))

        time_spent += time.time() - started
        film_rendered += shot["seconds"]
        left = sum(s["seconds"] for i, s in enumerate(state.shots) if i not in state.clips)
        print(f"      ✅ Done, about {fmt_time(left * time_spent / film_rendered)} left.")
    return True


def film_tag(state, workflow):
    """
    What tells this film apart from the films its prompt made before, for its name (core/pills.py): fixed once
    it is made. Nothing for the first.
    """
    key = pills.sibling_key("video", state.brief)
    others = [pills.run_facts(other, "video", shorthand(other.workflow, BUILT_IN)) for other in list_runs()
              if other.id != state.id and other.final and key and pills.sibling_key("video", other.brief) == key]
    return pills.fixed_tag(pills.run_facts(state, "video", workflow), others, pills.run_stamp(state.id))


def stitch_film(state):
    print("🧵 Stitching the film...")
    # Made again (a shot redone), it keeps its name; a new film never takes another's, nor a name another run has chosen.
    taken = claimed_films(state.id)
    if not state.film_name:
        workflow = shorthand(state.workflow, BUILT_IN)
        name = f"{title_words(state.title, 'film')}_{workflow}"
        tag = film_tag(state, workflow)
        state.update(film_name=unique_name(paths.OUTPUT_DIR, f"{name}_{tag}" if tag else name, ".mp4", taken))
    elif state.film_name in taken:
        # Named when queued, as a latent upscale's copy is: another run has it now, so this one goes beside it.
        clash = state.film_name
        state.update(film_name=unique_name(paths.OUTPUT_DIR, clash, ".mp4", taken))
        print(f"   ⚠️ {clash}.mp4 is another run's film: this one is {state.film_name}.mp4.")
    output = os.path.join(paths.OUTPUT_DIR, f"{state.film_name}.mp4")
    token = uuid.uuid4().hex
    temp = os.path.join(paths.OUTPUT_DIR, f".{state.film_name}.{token}.mp4")
    backup = temp + ".backup"
    keep_backup = False
    try:
        if state.start == "multishot":
            shutil.copyfile(os.path.join(state.parts_dir, state.take_file), temp)
        elif state.start == "infinite":
            # The suite stitches its own chain, trimming carried-over heads and smoothing seams.
            print(f"   🧵 H3 Infinite is stitching {len(state.shots)} saved clips in ComfyUI...")
            ComfyClient().stitch_continuation(state.id, len(state.shots), os.path.splitext(temp)[0])
        else:
            clips = [state.clip_path(i) for i in range(len(state.shots))]
            width, height = media.film_size(clips, state.width, state.height)
            media.stitch(clips, state.parts_dir, temp, width, height, state.start == "chain")
        if state.has_audio:
            media.with_audio(temp, state.audio_path, pad=state.fixed_clip)
        try:
            length, streams = media._probe(temp)
        except (ffmpeg.Error, OSError, KeyError, ValueError, TypeError) as error:
            raise RuntimeError(f"Stitched film cannot be read: {error}") from error
        if not math.isfinite(length) or length <= 0 or "video" not in streams or (state.has_audio and "audio" not in streams):
            raise RuntimeError("Stitched film is invalid: expected a positive duration, video and any requested audio.")
        had_output = os.path.exists(output)
        if had_output:
            shutil.copyfile(output, backup)
        os.replace(temp, output)
        previous_final = state.final
        try:
            state.update(final=output)
        except Exception as error:
            state.final = previous_final
            try:
                if had_output:
                    os.replace(backup, output)
                else:
                    os.remove(output)
            except OSError as restore_error:
                keep_backup = had_output
                raise RuntimeError(f"Checkpoint failed and the previous film could not be restored; backup: {backup}: {restore_error}") from error
            raise
    finally:
        for path in (temp, temp + ".part", None if keep_backup else backup):
            if path:
                try:
                    os.remove(path)
                except FileNotFoundError:
                    pass
    return output


def variation_names(state):
    """Each variation's name, chosen once as a film's is: <title words>_<workflow>[_tag]_v<n>. A redo keeps them."""
    if state.variations and len(state.variations) == len(state.shots):
        return state.variations
    taken = claimed_films(state.id)
    workflow = shorthand(state.workflow, BUILT_IN)
    name = f"{title_words(state.title, 'clip')}_{workflow}"
    tag = film_tag(state, workflow)
    base = f"{name}_{tag}" if tag else name
    names = []
    for number in range(1, len(state.shots) + 1):
        names.append(unique_name(paths.OUTPUT_DIR, f"{base}_v{number}", ".mp4", taken | set(names)))
    state.update(variations=names)
    return names


def save_variations(state):
    """Variations aren't stitched: each clip is copied out as a video of its own. Returns their paths."""
    print(f"💾 Saving {len(state.shots)} variations...")
    os.makedirs(paths.OUTPUT_DIR, exist_ok=True)
    outputs = []
    for index, name in enumerate(variation_names(state)):
        output = os.path.join(paths.OUTPUT_DIR, f"{name}.mp4")
        temp = os.path.join(paths.OUTPUT_DIR, f".{name}.{uuid.uuid4().hex}.mp4")
        try:
            shutil.copyfile(state.clip_path(index), temp)
            os.replace(temp, output)
        finally:
            if os.path.exists(temp):
                os.remove(temp)
        outputs.append(output)
    # The first stands for the run, as a film does: it is finished once every variation is saved.
    state.update(final=outputs[0])
    return outputs


def render_take(state, comfy):
    if len({shot["seconds"] for shot in state.shots}) != 1:
        raise RuntimeError("H3 Multishot requires every shot to have the same duration.")
    try:
        response = requests.get(f"{comfy.url}/object_info/H3MultishotSampler", timeout=10)
        response.raise_for_status()
        if "H3MultishotSampler" not in response.json():
            raise RuntimeError("Install the H3 Multishot custom nodes in ComfyUI and restart ComfyUI.")
        images = [comfy.upload(path, f"autocomfyui_{state.id}_{number}.png")
                  for number, path in enumerate(state.image_paths, 1)]
    except requests.RequestException as e:
        raise RuntimeError(f"Could not prepare H3 Multishot: {e}") from e
    seed = seeds.pick(state.shots[0].get("seed"), 1)
    print(f"   🎬 Rendering the whole H3 Multishot take ({len(state.shots)} shots).")
    print(f"      🌱 Seed {seed}")
    path = comfy.render_take([shot["prompt"] for shot in state.shots], images, state.shots[0]["seconds"],
                             state.width, state.height, os.path.join(state.parts_dir, "multishot"),
                             seed, state.h3_first_frame, state.h3_multishot_steps,
                             on_prompt=lambda prompts: record_comfy_prompts(state, 0, prompts))
    problem = media.clip_problem(path, state.seconds)
    if problem:
        raise RuntimeError(f"H3 Multishot output was rejected: {problem}.")
    frames = h3_prompt.clip_frames(state.shots[0]["seconds"]) * len(state.shots) - (len(state.shots) - 1)
    expected = frames / h3_prompt.FPS
    actual = media.duration(path)
    if actual < expected - 2 / h3_prompt.FPS:
        raise RuntimeError(f"H3 Multishot output was rejected: it is {actual:.2f}s long, expected about {expected:.2f}s.")
    state.shots[0]["used_seed"] = seed
    state.update(take_file=os.path.basename(path))


def hold_prompt_warnings(state):
    state.check_prompts()
    if not state.prompt_warning_pending:
        return False
    state.save()
    pairs = "; ".join(f"Items {warning['items'][0]} and {warning['items'][1]}" for warning in state.prompt_warnings)
    print(f"Warning: Check prompts ({pairs}). Rendering is held; starting this run in the panel approves it.")
    return True


def run(args):
    if args.list:
        print_runs()
        return 0
    if args.check:
        return check_setup(args)

    if args.resume:
        state = RunState.load(args.resume)
        if not state or not state.shots:
            raise RuntimeError(f"No saved run called '{args.resume}'. --list shows them.")
        if state.start == "multishot" and args.first_only:
            raise RuntimeError("H3 Multishot cannot render only the first clip.")
        if state.start == "multishot" and args.redo not in (None, 1):
            raise RuntimeError("H3 Multishot can only render the whole take again.")
        # The rest of the film has to match the clips already made.
        if state.workflow:
            os.environ["COMFYUI_WORKFLOW"] = state.workflow
        # The rest of the film is made with the options the first clips were.
        os.environ["COMFYUI_OPTIONS"] = json.dumps(state.options or {})
        if args.redo is not None:
            if not 1 <= args.redo <= len(state.shots):
                raise RuntimeError(f"This film has shots 1-{len(state.shots)}, not {args.redo}.")
            state.redo(args.redo - 1)
        if state.final:
            print(f"✅ Already finished: {state.final}")
            return 0
        defer_prompt_approval = args.redo is not None and state.prompt_warning_pending
        if state.prompt_warning_pending and not defer_prompt_approval:
            state.approve_prompts()
        if not defer_prompt_approval and hold_prompt_warnings(state):
            return 0
        # Only stitching left needs no ComfyUI. Saved after this, or a ComfyUI that's
        # down would cost a redo's clips without rendering anything.
        preflight(needs_comfy=state.next_stage() == "Clips" or state.start == "infinite")
        if defer_prompt_approval:
            if state.prompt_warning_pending:
                state.approve_prompts()
            if hold_prompt_warnings(state):
                return 0
        state.save()
        print(f"🗂️ Run folder: {state.id}")
        print(f"🎞️ Continuing {state.title}")
        stages = STAGES
    else:
        preflight(needs_comfy=not args.plan_only)
        stages = STAGES[:1] if args.plan_only else STAGES
        state = plan_run(args, stages)
        if hold_prompt_warnings(state):
            return 0
        if state.h3_mode == "review":
            refine_review(state)
        if args.plan_only:
            print(f"📝 Change any prompt in the panel or {state.path}, then: python -m pipelines.video.main --resume {state.id}")
            return 0

    if args.resume and state.h3_mode == "review":
        refine_review(state)
    print_stage("Clips", stages)
    if state.next_stage() == "Clips":
        comfy = ComfyClient()
        if args.resume:
            # A run that was killed outright leaves its last clip rendering.
            comfy.cancel()
        if state.start == "multishot":
            render_take(state, comfy)
        elif not render_clips(state, comfy, most=1 if args.first_only else None):
            print(f"💾 Kept what's done. Continue with: python -m pipelines.video.main --resume {state.id}")
            return 1
        if args.first_only and state.next_stage() == "Clips":
            print(f"👀 The first clip is made, to look at: continue for the rest. python -m pipelines.video.main --resume {state.id}")
            return 0

    print_stage("Stitching", stages)
    if state.clip_relationship == planner.VARIATIONS:
        outputs = save_variations(state)
        print(f"✅ {len(outputs)} variations saved: " + ", ".join(os.path.basename(path) for path in outputs))
        return 0
    output = stitch_film(state)
    print(f"✅ {media.duration(output):.0f}s film saved: {output}")

    return 0


def main(argv=None):
    sys.stdout.reconfigure(encoding="utf-8")
    load_dotenv(os.path.join(paths.PROJECT_ROOT, ".env"))
    args = parse_args(argv)
    try:
        return run(args)
    except KeyboardInterrupt:
        print("\n🛑 Stopped. A saved run continues with --resume (python -m pipelines.video.main --list shows them).")
        return 130
    except (RuntimeError, OSError) as e:
        print(f"❌ {e}")
        return 1
    except ffmpeg.Error as e:
        print(f"❌ ffmpeg failed: {(e.stderr or b'').decode('utf8', errors='replace')[-800:]}")
        print("💾 Kept what's done. --resume tries again.")
        return 1


if __name__ == "__main__":
    sys.exit(main())
