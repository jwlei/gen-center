"""
The panel's Music side: songs from a style and lyrics, made with a workflow saved in ComfyUI as music_<something> (or
one that saves audio), such as ComfyUI's YuE2 Text to Music template. Its runs aren't continued: each song is saved as it
is made, and a stopped run keeps those it made. A song can be made from a part of a recording, a link or a file uploaded
(pipelines/music/edits.py).
"""
import os
import sys
from types import SimpleNamespace

from flask import abort, request, send_file

from core import h3_refiner, pills, seeds, sounds, variety
from core.saved_workflows import display_label
from panel import settings
from panel.server import (MUSIC_TIMINGS, PIPELINES, app, busy_runs, form_options, password_required, queue_form_snapshot,
                          run_queue, saved_workflows)
from pipelines.music import edits, songs, source as sources
from pipelines.music.run_eta import RunEta
from pipelines.video import planner

COMMAND = [sys.executable, "-m", "pipelines.music.main"]
AUDIO_TYPES = {".flac": "audio/flac", ".mp3": "audio/mpeg", ".opus": "audio/ogg", ".ogg": "audio/ogg", ".wav": "audio/wav",
               ".m4a": "audio/mp4"}


def music_workflows():
    return [entry for entry in saved_workflows() if entry.get("pipeline") == "music"]


def chosen_workflow(name):
    """The saved workflow a run uses: the one named, else the first that runs. Returns (entry, error)."""
    entries = music_workflows()
    if name:
        entry = next((entry for entry in entries if entry["name"] == name), None)
        if not entry:
            return None, f"ComfyUI has no saved workflow called {display_label(name)} any more."
        if "problem" in entry:
            return None, f"{display_label(entry['label'])} can't run: {entry['problem']}"
        return entry, None
    entry = next((entry for entry in entries if "problem" not in entry), None)
    if entry:
        return entry, None
    why = "; ".join(f"{display_label(entry['label'])}: {entry['problem']}" for entry in entries if "problem" in entry)
    return None, (f"No Music workflow can run. {why}" if why else
                  "No Music workflow is saved in ComfyUI. Open its YuE2 Text to Music template and save it as music_YuE2.")


def _number(form, name, default, lowest, highest, what):
    """A whole number from the form, within its limits. Returns (value, error)."""
    text = (form.get(name) or "").strip()
    try:
        value = int(text) if text else default
    except ValueError:
        return None, f"{what} must be a whole number."
    if not lowest <= value <= highest:
        return None, f"{what} is {lowest}-{highest}, not {value}."
    return value, None


def writer_flags(form):
    """
    Who writes the song, as the command line says it: an LLM from your idea (the Style box) and any lyrics you typed, as
    on Image and Video, or none: Exact, your style and lyrics as typed. A form without a mode is Exact, as every Music
    form was before it had one. Returns (flags, error).
    """
    mode = form.get("prompt_mode") or "direct"
    if mode == "direct":
        return [], None
    if mode != "llm":
        return None, "Unknown prompt mode."
    llm = form.get("llm") or planner.default_llm()
    if llm not in dict(planner.LLMS):
        return None, "Unknown LLM."
    flags = ["--llm", llm]
    if llm == "local":
        model = form.get("local_model") or h3_refiner.local_llm_model()
        if model not in {item["id"] for item in settings.local_models()}:
            return None, "Choose an available local model."
        flags += ["--local-model", model]
    return flags, None


def source_flags(form, entry):
    """
    A song from a source, as the command line says it: the recording (a link, or a file uploaded here), what's made from
    it, the part, whether the songs are as long as it (Match), and for new words on the recording how much is made
    again and whether it goes back in the song. Returns (flags, the part's length where the songs are as long as it and
    it's known, error). No source: ([], None, None).
    """
    link, kept = (form.get("source") or "").strip(), (form.get("source_file") or "").strip()
    if not link and not kept:
        return [], None, None
    if kept:
        path = sources.kept_path(kept)
        if not path or not os.path.exists(path):
            return None, None, "The uploaded source is gone: upload it again."
        recording = path
    elif sources.is_link(link):
        recording = link
    else:
        return None, None, "The source is a link starting https://, such as a YouTube address, or a file uploaded."
    edit = form.get("source_edit") or ""
    if edit not in edits.EDITS:
        return None, None, "Choose what to make from the source."
    if edit not in edits.possible_in(entry["path"]):
        needed = edits.EDITS[edit]
        return None, None, f"{needed.label} needs a workflow running {needed.model}: choose one above."
    try:
        start, end = sources.parse_time(form.get("source_start")), sources.parse_time(form.get("source_end"))
    except ValueError as e:
        return None, None, f"The part: {e}"
    if start is not None and end is not None and end <= start:
        return None, None, "The part ends after it starts."
    # Its hidden 0 comes first: the last value is the box. A form from before it had one doesn't match.
    match = form.getlist("source_match")[-1:] == ["1"]
    flags = ["--source", recording, "--edit", edit]
    flags += ["--start", f"{start:g}"] if start is not None else []
    flags += ["--end", f"{end:g}"] if end is not None else []
    flags += ["--match-length"] if match else []
    seconds = None
    if end is not None and (edits.EDITS[edit].keeps_length or match):
        seconds = end - (start or 0)
        if seconds > songs.MOST_SECONDS:
            return None, None, f"The part is {seconds:g} seconds; keep it under {songs.MOST_SECONDS}."
    elif match:
        # To the end of the recording: known if it's here already (uploaded, or fetched for a run before).
        here = sources.on_disk(recording)
        total = here and songs.length_of(here)
        if total:
            seconds = min(max(total - (start or 0), 1), songs.MOST_SECONDS)
    if edit == "lyrics":
        least, most, usual = edits.STRENGTH
        text = (form.get("source_strength") or "").strip()
        try:
            strength = float(text) if text else usual
        except ValueError:
            return None, None, "Strength is a number."
        if not least <= strength <= most:
            return None, None, f"Strength is {least}-{most}, not {strength:g}."
        flags += ["--strength", f"{strength:g}"]
        if form.getlist("source_splice")[-1:] == ["0"]:
            flags.append("--no-splice")
    return flags, seconds, None


def build_run(form, ready=True):
    """The form as a pipelines/music/main.py command line and its environment. Returns (argv, env, error).

    ready=False is a form still being filled in, as the estimate reads it: an empty style is no error yet, and it
    doesn't change how long the songs take."""
    style = (form.get("style") or "").strip()
    lyrics = (form.get("lyrics") or "").strip()
    writer, error = writer_flags(form)
    if error:
        return None, None, error
    picks, error = sounds.flags_from_form(form)
    if error:
        return None, None, error
    # An LLM can pick the song itself; your own words need a style to be sung in, typed or picked in the wizard.
    if not style and not writer and not picks and ready:
        return None, None, "Describe the style: genre, voice, instruments, tempo, mood, or pick them with the wand."
    # With Exact, what's sung to is your style with the picks' tags after it (pipelines/music/main.py), checked whole.
    sung = style if writer else sounds.appended(style, sounds.parse(picks[1::2]))
    if len(sung) > songs.MOST_STYLE_CHARACTERS:
        extra = " with the song wizard's picks" if sung != style else ""
        return None, None, f"The style is {len(sung)} characters{extra}; keep it under {songs.MOST_STYLE_CHARACTERS}."
    if len(lyrics) > songs.MOST_LYRICS_CHARACTERS:
        return None, None, f"The lyrics are {len(lyrics)} characters; keep them under {songs.MOST_LYRICS_CHARACTERS}."
    count, error = _number(form, "count", 1, 1, songs.MOST_SONGS, "Amount")
    if error:
        return None, None, error
    seconds, error = _number(form, "seconds", songs.DEFAULT_SECONDS, songs.FEWEST_SECONDS, songs.MOST_SECONDS, "Length")
    if error:
        return None, None, error
    try:
        seed = seeds.parse(form.get("seed"))
    except ValueError:
        return None, None, f"The seed must be a whole number from 0 to {seeds.MOST}, or empty for random."
    entry, error = chosen_workflow(form.get("workflow"))
    if error:
        return None, None, error
    chosen, error = form_options(form, entry.get("takes") or {})
    if error:
        return None, None, error
    made_from, part_seconds, error = source_flags(form, entry)
    if error:
        return None, None, error
    # How different the songs are, when an LLM writes several (core/variety.py): takes of one, or each its own.
    varied = []
    if writer and count > 1:
        varied, error = variety.flags_from_form(form, variety.MUSIC_CHIPS, variety.MUSIC_DEFAULT)
        if error:
            return None, None, error
    # A song as long as its part: Length is how far the part goes when no end is given, and the estimate's length.
    if part_seconds:
        seconds = max(1, round(part_seconds))
    argv = [*COMMAND, "--workflow", entry["path"], "--style", style, "--lyrics", lyrics, "--seconds", str(seconds),
            "--count", str(count), *writer, *varied, *picks, *made_from]
    title = (form.get("title") or "").strip()
    if title:
        argv += ["--title", title[:60]]
    if seed is not None:
        argv += ["--seed", str(seed)]
    for name, value in (chosen or {}).items():
        argv += ["--option", f"{name}={value}"]
    return argv, {"COMFYUI_WORKFLOW": entry["path"]}, None


def describe_run(form, argv):
    """The queue's label and small print for a run built from this form."""
    count, seconds = argv[argv.index("--count") + 1], argv[argv.index("--seconds") + 1]
    style, lyrics = (form.get("style") or "").strip(), (form.get("lyrics") or "").strip()
    llm = argv[argv.index("--llm") + 1] if "--llm" in argv else None
    picked = sounds.parse([argv[index + 1] for index, arg in enumerate(argv[:-1]) if arg == "--sound"])
    style = style or sounds.style_tags(picked)
    title = ((form.get("title") or "").strip() or (songs.title_of(style, lyrics) if style or lyrics else None)
             or "A song of the LLM's choosing")
    workflow = display_label(os.path.basename(argv[argv.index("--workflow") + 1]))
    songs_text = "1 song" if count == "1" else f"{count} songs"
    edit = edits.EDITS[argv[argv.index("--edit") + 1]].label.lower() if "--edit" in argv else None
    length = "as long as the source" if "--match-length" in argv else f"up to {seconds}s"
    level = argv[argv.index("--variety") + 1] if "--variety" in argv else None
    vary = argv[argv.index("--vary") + 1].split(",") if "--vary" in argv else []
    varied = level and variety.songs_differ(int(count), level, vary) and f"{level} variety"
    return title, " · ".join(part for part in (songs_text, length, workflow, llm and f"written by {llm}", varied, edit) if part)


@app.route("/api/estimate/music", methods=["POST"], endpoint="music_estimate")
@password_required
def estimate():
    """What a run with the form's current options should take. Starts nothing."""
    argv, env, error = build_run(request.form, ready=False)
    if error:
        return {"ok": False, "error": error}
    return {"ok": True, **RunEta(argv, MUSIC_TIMINGS, env).plan()}


@app.route("/generate/music", methods=["POST"], endpoint="music_generate")
@password_required
def generate():
    """Starts a run, or queues it behind the one in progress."""
    argv, env, error = build_run(request.form)
    if error:
        return {"ok": False, "error": error}, 400
    label, detail = describe_run(request.form, argv)
    item = {"pipeline": "music", "label": label, "detail": detail, "argv": argv, "env": env, "form": queue_form_snapshot(),
            "estimate": RunEta(argv, MUSIC_TIMINGS, env).plan()["total"]}
    # Later and top of the queue, and a queued job being edited, are read from the form by add().
    queued = run_queue.add(item)
    if item.get("error"):
        return {"ok": False, "error": item["error"]}, 500
    return {"ok": True, "queued": queued}


# Who wrote a song, as its pill says it; the local model's own pill follows.
LLM_PILLS = {"gemini": "LLM: Gemini", "local": "LLM: Local"}
# A workflow switch worth a pill when it's on: by its option id (core/workflow_options.py).
SWITCH_PILLS = {"face_abc_planning": "ABC planning"}


def _local_label(model_id):
    return next((model["label"] for model in settings.local_models() if model["id"] == model_id), model_id.split(":")[-1])


def facts_of(run):
    """
    What a run was made with, as Output's pills (core/pills.py): its workflow, who wrote the song (Exact, or the LLM and
    its local model), the workflow's switches and sampling, and the length asked for.
    """
    options, llm = run.get("options") or {}, run.get("llm")
    found = [("workflow", run.get("workflow_label") or "Music"), ("llm", LLM_PILLS.get(llm, f"LLM: {llm}") if llm else pills.EXACT)]
    if llm == "local" and run.get("local_model"):
        found.append(("model", _local_label(run["local_model"])))
    found += [("mode", label) for option, label in SWITCH_PILLS.items() if str(options.get(option)) == "1"]
    # The song wizard's picks, a pill a step: "Indie pop + Folk", "Warm female".
    found += [("variety", label) for _, label in sounds.labels(run.get("sound") or {})]
    if run.get("variety") and variety.songs_differ(run.get("count") or 1, run["variety"], run.get("vary") or ()):
        found.append(("variety", f"Variety: {run['variety'].title()}"))
    if options.get("sampler") and options.get("steps"):
        found.append(("sampling", f"{options['sampler']}, {options['steps']} steps"))
    made_from = run.get("source")
    if made_from and made_from.get("edit") in edits.EDITS:
        found.append(("mode", f"{edits.EDITS[made_from['edit']].label}, "
                              f"{sources.time_text(made_from['start'])}-{sources.time_text(made_from['end'])}"))
        if made_from.get("strength") is not None:
            found.append(("mode", f"Strength {made_from['strength']:g}"))
    elif run.get("seconds"):
        found.append(("length", f"Up to {run['seconds']} s"))
    return pills.pills(found, [])


def described(run):
    """A run as Output lists it: what it was made from, its pills, and each song with its address."""
    making = run["id"] in busy_runs()
    return {"id": run["id"], "title": run.get("title") or "Untitled", "style": run.get("style", ""), "lyrics": run.get("lyrics", ""),
            "seconds": run.get("seconds"), "workflow": run.get("workflow_label") or "", "created": run.get("created"),
            "making": making, "llm": run.get("llm"), "idea": run.get("idea"), "asked": run.get("asked") or [],
            "pills": facts_of(run), "picks": [list(pair) for pair in sounds.labels(run.get("sound") or {})],
            "source": run.get("source"),
            "songs": [{"position": position, "seed": song.get("seed"), "length": song.get("length"), "took": song.get("took"),
                       "url": f"/music-runs/{run['id']}/songs/{position}", "name": os.path.basename(song["file"]),
                       # Its own words, where the run's songs were each written on their own (core/variety.py).
                       **{key: song[key] for key in ("title", "style", "lyrics") if key in song}}
                      for position, song in enumerate(run["songs"], 1)]}


@app.route("/api/music/songs")
@password_required
def list_songs():
    return {"ok": True, "runs": [described(run) for run in songs.list_runs()]}


def _run_or_404(run_id):
    if not songs.RUN_ID.fullmatch(run_id):
        abort(404)
    run = songs.load(run_id)
    if not run:
        abort(404)
    return run


@app.route("/music-runs/<run_id>/songs/<int:position>")
@password_required
def song_file(run_id, position):
    """The song to play or download: whole, or the part asked for, so the player can seek."""
    path = songs.song_path(_run_or_404(run_id), position)
    if not path:
        abort(404)
    return send_file(path, mimetype=AUDIO_TYPES.get(os.path.splitext(path)[1].lower(), "application/octet-stream"),
                     conditional=True, as_attachment=request.args.get("download") == "1", download_name=os.path.basename(path))


@app.route("/music-runs/<run_id>/songs/<int:position>/delete", methods=["POST"])
@password_required
def delete_song(run_id, position):
    _run_or_404(run_id)
    if run_id in busy_runs():
        return {"ok": False, "error": "That run is still making songs: delete it once it's done."}, 409
    try:
        deleted = songs.delete_song(run_id, position)
    except OSError as error:
        return {"ok": False, "error": f"It couldn't be deleted, a file being in use: {error}. Try again in a moment."}, 409
    return {"ok": True} if deleted else ({"ok": False, "error": "That song is gone already."}, 404)


@app.route("/api/music/source", methods=["POST"])
@password_required
def upload_source():
    """An audio file of your own to make a song from: kept by its contents (pipelines/music/source.py), named back."""
    file = request.files.get("file")
    if not file or not file.filename:
        return {"ok": False, "error": "Choose an audio file."}, 400
    try:
        name = sources.keep_upload(file.stream, file.filename)
    except ValueError as e:
        return {"ok": False, "error": str(e)}, 400
    except OSError as e:
        return {"ok": False, "error": f"It couldn't be kept: {e}"}, 500
    return {"ok": True, "file": name, "label": os.path.basename(file.filename)}


def context():
    least, most, usual = edits.STRENGTH
    return {"music_limits": {"seconds": [songs.FEWEST_SECONDS, songs.MOST_SECONDS, songs.DEFAULT_SECONDS],
                             "songs": songs.MOST_SONGS, "style": songs.MOST_STYLE_CHARACTERS, "lyrics": songs.MOST_LYRICS_CHARACTERS,
                             "strength": [least, most, usual]},
            "music_variety": {"default": variety.MUSIC_DEFAULT, "levels": variety.MUSIC_LEVELS,
                              "groups": variety.music_chip_groups(), "hints": variety.music_chip_hints()},
            "music_edits": [{"id": name, "label": edit.label, "hint": edit.hint, "model": edit.model, "keeps_length": edit.keeps_length}
                            for name, edit in edits.EDITS.items()]}


def _not_continued(run_id):
    return {"ok": False, "error": "A Music run isn't continued: the songs it made are kept in Output."}, 409


PIPELINES["music"] = SimpleNamespace(
    # Nothing to continue: load_run says so to the queue, which then starts a stopped Music job over with its settings.
    load_run=lambda run_id: None, describe_runs=lambda: [], continue_run=_not_continued, discard_run=_not_continued,
    delete_video=lambda folder, path: ({"ok": False, "error": "Songs are deleted from Music's Output."}, 400),
    captions=lambda: (lambda name: {}), context=context,
    estimate=lambda argv, env: RunEta(argv, MUSIC_TIMINGS, env).plan()["total"])
