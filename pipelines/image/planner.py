import math
import random

from pydantic import BaseModel, ValidationError

from core import prompt_words, variety as variety_rules, visuals, writer_tokens
from core.llm_reply import CutOff
from pipelines.image import fibo2_prompt, models
from pipelines.video import planner as llm

PROMPT_ATTEMPTS = 3
# A set's most images: 50, with your prompt as it is or written by an LLM. Its prompts come from one request of up to
# round_size(words) (20, fewer when they're long), else in even rounds (write_prompts), each told what those before it
# wrote: their titles and one in full (_already_written).
MAX_IMAGES = 50
MAX_WRITTEN = MAX_IMAGES
ROUND_SIZE = 20
# How long each new or composed picture's prompt is, in words (the form's number): the workflows' own prompt enhancers
# write about 150-250, and the suggested range is where the image models use what they are told. Edit instructions
# keep their own 20-60, and Fibo 2.0's captions their own shape.
WORDS = 200
LEAST_WORDS, MOST_WORDS = prompt_words.LEAST, prompt_words.MOST["image"]
SUGGESTED_WORDS = (120, 250)
# Tokens, for sizing the rounds and the estimate: what each LLM's replies really took (core/writer_tokens.py), else
# this guess: English prose about 1.35 tokens a word, each version's title and JSON about 20 more. An attached image is
# about 280, and the instructions about 4 characters a token.
TOKENS_PER_WORD = 1.35
# Fibo 2.0's captions are JSON, its keys and quotes counted: a local model's 20 at 200 words took about 19,000 tokens
# for 4,700 words. As prose's, 20 at once came to 12,288 and were cut off.
FIBO_TOKENS_PER_WORD = 4.2
VERSION_TOKENS = 20
IMAGE_TOKENS = 280
CHARS_PER_TOKEN = 4
# One round's reply is kept to this many tokens: two thirds of the local model's 12,288 (core.h3_refiner.PLAN_TOKENS).
# 30 at once at 200 words did not fit.
ROUND_TOKENS = 8000
# A round measured from an LLM's own replies is sized to its estimate times this. From 44 past local sets: a round's
# words ran at most 30% over what the sets before it said (95% within 22%), its tokens a word within 3%, and the prompts
# of one set within 5% of each other. The guess needs none: it takes the top of the range asked, which the LLMs have
# written well under (two thirds of it on average, at most 89%).
MARGIN = 1.25


def margin(measured):
    return MARGIN if measured else 1
# The local model's whole context (core.h3_refiner.CONTEXT): the instructions and images, then the reply, must fit it.
LOCAL_CONTEXT = 16384


class Version(BaseModel):
    title: str
    prompt: str


class Versions(BaseModel):
    title: str
    versions: list[Version]


# The local model's structured output: every object closed and every field required.
VERSIONS_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "versions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"title": {"type": "string"}, "prompt": {"type": "string"}},
                "required": ["title", "prompt"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["title", "versions"],
    "additionalProperties": False,
}


# Ideas first (write_prompts' brainstorm): asked for all at once, a line each, the set's prompts are then written one per
# idea. An LLM listing many versions starts from the most obvious take and works outward, so sets of one brief came out
# with the same ideas in the same order. It writes more ideas than wanted (IDEAS_EXTRA), and which are used, and in what
# order, is chosen here at random. A set of fewer than IDEAS_FROM is written as it was: one request, nothing to spread.
IDEAS_FROM = 4
IDEAS_EXTRA = 1.5
IDEA_WORDS = 15


class Ideas(BaseModel):
    title: str
    ideas: list[str]


IDEAS_SCHEMA = {
    "type": "object",
    "properties": {"title": {"type": "string"}, "ideas": {"type": "array", "items": {"type": "string"}}},
    "required": ["title", "ideas"],
    "additionalProperties": False,
}
# Wide's starting directions: each idea gets two, drawn at random from the Visual wizard's cards (core/visuals.py), so
# the set spreads where the LLM alone keeps to what it reaches for first. Only steps that never change what the picture
# is of; an edit only those an edit can change (visuals.EDIT_STEPS). Each angle is a camera height: which way someone
# faces needs someone there.
DIRECTION_STEPS = ("lighting", "mood", "angle", "composition")
DIRECTIONS_EACH = 2


def _names(images, model):
    """How the prompts refer to the attached images, when there's more than one."""
    if images < 2:
        return ""
    first, second = models.image_name(model, 1), models.image_name(model, 2)
    return f"""
    - You have been given {images} images. The model knows them as {first}, {second} and so on, in the order they are
      attached, so call them that whenever you refer to one."""


def _edit_rules(images, model=None):
    """
    The model gets the image and this instruction, and redraws the image following it. What Kokon's blind A/B tests on
    Qwen-Image settled (enhancer.rs there): lead with the operation, describe only what changes, and end on one clause
    keeping the rest. Describing what stays makes the model draw it again; an example in the instructions turns up in
    the prompts, so there are none.
    """
    return f"""
    An AI image editing model ({models.label(model) if model else "an image editor"}) will edit the attached image
    once per prompt. It sees the image and that prompt, and knows nothing about the others. Look at the image closely
    first: who or what is in it, the pose, the framing, the setting, the light, the medium.

    Each prompt is an instruction to edit that image:
    - Start with the operation: Change, Replace, Remove, Add or Turn. Then say exactly what changes, where it is, and
      what it becomes, plainly and specifically: name its colours, materials, shapes, sizes and textures.
    - Describe only what changes. Never describe what stays: the model redraws whatever a prompt describes.
    - Keep the same person, with the same face and identity, unless the brief asks otherwise; a change to someone
      never makes them someone else.
    - End with exactly one sentence keeping the rest: "Keep everything else in the image unchanged." For a change to
      the whole picture's style, light or mood, end with "Keep the composition and the subjects unchanged." instead.
    - Copy anything the brief fixes exactly: words to show, in double quotes, counts and colours.
    - One short paragraph, 20-60 words, up to about 120 for several changes at once. No lists, no labels, no
      markdown.{_names(images, model)}"""


# The LLM is asked for a range around the number given (core.prompt_words).
WORD_SPREAD = prompt_words.SPREAD
word_range = prompt_words.word_range


def _word_range(words):
    least, most = word_range(words)
    return f"{least}-{most} words"


def prompt_tokens(words, longest=False, measured=None, per_word=TOKENS_PER_WORD):
    """
    One version's tokens in the reply, its title and JSON counted: at {words} (or at the top of its range), or as the
    LLM's replies have measured (core/writer_tokens.calibration): the words it writes for those asked, at its tokens
    a word. per_word: the guess, until measured (per_word_of).
    """
    if measured and measured.get("tokens_per_word"):
        # At least one: replies measured very short (5 words for 200 asked) rounded it to 0, and sizing the rounds
        # divided by it.
        return max(1, round(words * (measured.get("words_ratio") or 1) * measured["tokens_per_word"]))
    return round(words * (1 + WORD_SPREAD if longest else 1) * per_word + VERSION_TOKENS)


def per_word_of(model):
    """The guess of tokens a word for what is written for this model: Fibo 2.0's JSON captions, or prose."""
    return FIBO_TOKENS_PER_WORD if model == models.FIBO2 else TOKENS_PER_WORD


# An edit instruction's length (_edit_rules: 20-60 words), whatever the slider says.
EDIT_WORDS = 40


def _words(words, images, compose, model):
    """How long the prompts written will be: the slider's, except for edit instructions, which keep their own."""
    return EDIT_WORDS if images and not compose and model != models.FIBO2 else words


def round_size(words=WORDS, measured=None, budget=ROUND_TOKENS, per_word=TOKENS_PER_WORD):
    """
    How many prompts one request writes: up to ROUND_SIZE, and as many as fit the reply's budget at their estimated
    tokens: measured, with MARGIN to spare, else the top of the range asked for.
    """
    each = prompt_tokens(words, longest=True, measured=measured, per_word=per_word) * margin(measured)
    return max(1, min(ROUND_SIZE, int(budget // each)))


def reply_budget(llm_name, input_tokens=0):
    """
    The tokens one round's reply may take: ROUND_TOKENS, and for the local model what its context has left after the
    instructions, images and what earlier rounds wrote (input_tokens).
    """
    return max(1, min(ROUND_TOKENS, LOCAL_CONTEXT - input_tokens)) if llm_name == "local" else ROUND_TOKENS


def _input_tokens(instructions, images, before=0, each=0):
    """A request's tokens in: its instructions, its images, and what earlier rounds wrote (about 6 a title, and one prompt)."""
    return len(instructions) // CHARS_PER_TOKEN + images * IMAGE_TOKENS + (before * 6 + each if before else 0)


def _plan_rounds(count, words, images, llm_name, measured, instructions, per_word=TOKENS_PER_WORD):
    """(rounds, their size, a version's estimated tokens, the reply budget) for {count} prompts."""
    each = prompt_tokens(words, longest=not measured, measured=measured, per_word=per_word)
    # The largest request: the last round, told every title before it and shown one prompt.
    budget = reply_budget(llm_name, _input_tokens(instructions, images, count, each))
    rounds = math.ceil(count / round_size(words, measured, budget, per_word))
    return rounds, math.ceil(count / rounds), each, budget


# What the prompt writer is told of the people in a picture, as a rule of a list and as a line of its own.
PEOPLE_RULE = ""
PEOPLE_LINE = ""


def _compose_rules(images, model=None, words=WORDS):
    """
    The images are references for a new picture, not one to edit: as Kokon's compose. Never asking to keep a
    reference unchanged, which turns the new picture into an edit of image 1.
    """
    names = ", ".join(models.image_name(model, number) for number in range(1, images + 1))
    return f"""
    An AI image model ({models.label(model) if model else "an image model"}) will make a new picture once per prompt,
    using the attached images as references: {names}. It sees them and that prompt, and knows nothing about the
    others. Look at each image closely first, and decide what the brief wants from it: a person's face and look, a
    product with its shape, colours and markings, a place, a style.

    Each prompt describes the new picture:
    - Say what is taken from each image, calling it {models.image_name(model, 1)}, {models.image_name(model, 2)} and so on,
      then describe the new scene around it: what happens, the setting, the composition and camera view, the medium
      and the light.
    - Never ask to keep an image unchanged or as it is: the picture is a new one, and only borrows from them.
{PEOPLE_RULE}    - Copy anything the brief fixes exactly: words to show, in double quotes, counts and colours.
    - One paragraph of plain prose, {_word_range(words)}, each as full as if it were the only one. No lists, no labels,
      no markdown."""


def _create_rules(model=None, words=WORDS):
    """
    The rules for a new image from text: the medium early, the light always, fixed content copied word for word. The
    checklist and length follow the workflows' own prompt enhancers, which write one prompt at a time: asked for many,
    a model writes each shorter unless told every one is as full as a single one.
    """
    return f"""
    An AI image model ({models.label(model) if model else "an image model"}) will make one image per prompt. It sees
    only that prompt, and knows nothing about the others, so each has to say everything about how its image looks.
{PEOPLE_LINE}
    Each prompt describes one finished image, as fully as if it were the only prompt you were writing: writing many
    is no reason to make any of them shorter. Name the medium early: a photograph, a painting, an illustration, a
    render. If the brief names one, use that. Put in only the people, animals and characters the brief asks for or
    clearly implies: a landscape, a sky, an object or a place stays without them, however the images vary. Then
    cover, concretely:
    - The subject: what the image is of, with its shapes, colours, materials and scale.
    - Only if there are people: each one's age and ethnicity first, then body and proportions, face, skin texture,
      expression and where they look, hair and its colour, jewellery and accessories, and clothing with its
      materials and fit; their pose, what their hands do, and how they touch and relate to each other.
    - The framing and camera: how close or wide the shot is, the camera angle, and where the subject sits in the frame.
    - The setting: indoors or out, the background with its colours, objects and textures, and the depth of field.
    - The light: its direction, softness and contrast, and the time of day or the lamps it comes from.
    - The look: the style, the lens (wide, portrait compression, bokeh), sharpness and grain, the dominant colours and
      the colour grading.
    Keep each thing's details next to it. If several images share a subject, describe it in the same words in each,
    or they won't look alike.
    - No text in the image: no letters, captions, signs, logos or watermarks, unless the brief gives the exact words,
      in which case copy them exactly, in double quotes.
    - Copy anything else the brief fixes exactly, such as counts and colours.
    - No quality tags, sizes or negative prompts.
    - One dense paragraph of plain prose, {_word_range(words)}. No lists, no labels, no markdown."""


def _look_rule(images):
    """
    A picture shown to the LLM alone, to write more like it: the image model never gets it, so each prompt has to say
    in words everything about it that should carry over.
    """
    which = "The last attached picture" if images else "The attached picture"
    return f"""

    {which} is for you alone: the image model never sees it. The images are to be more like it. Look at it closely
    and carry over what the brief doesn't change: its subject, the people with their looks, the setting, the medium,
    the light and the colours, writing each into every prompt as fully as if the picture weren't there, and varying
    the rest as above."""


TRANSPARENT_RULE = """

    The images are made with a transparent background, to be cut out and placed on others: describe only the subject,
    whole and in view, with no background, floor, frame or scenery around it."""


def _instructions(brief, count, images, model=None, compose=False, transparent=False, variety=variety_rules.DEFAULT,
                  vary=(), keep=(), words=WORDS, seen=0, earlier=()):
    """
    How to write the prompts, for editing what's attached, making a new picture from it, or making one from nothing.
    variety, vary and keep: how different the {count} are, and what changes or stays (core.variety). words: how long
    each new or composed picture's prompt is. seen: pictures after those, shown to the LLM alone (_look_rule).
    earlier: the titles of the last sets of this brief, to stay away from (_earlier_sets).
    """
    versions = "one image" if count == 1 else f"{count} different versions"
    apart = variety_rules.image_rule(count, variety, vary, keep)
    if model == models.FIBO2:
        rules = fibo2_prompt.rules(images)
    elif images and compose:
        rules = _compose_rules(images, model, words)
    elif images:
        rules = _edit_rules(images, model)
    else:
        rules = _create_rules(model, words)
    # With a picture to make more like it, there may be no brief at all: the picture says what to make.
    asked = (f"""from this brief, in the words of the person making them: "{brief}"

    The brief is short on purpose. Invent the detail, in keeping with it and never contradicting it."""
             if (brief or "").strip() or not seen else """with no brief: the attached picture says what to make.""")
    return f"""
    You are writing the prompts for {versions} {asked}{apart}
    {rules}{_look_rule(images) if seen else ""}{TRANSPARENT_RULE if transparent else ""}{_earlier_sets(earlier, variety)}

    Return a title for the set, 2-5 words, and exactly {count} {"version" if count == 1 else "versions"}. For each:
    - title: 2-5 words saying what sets this one apart.
    - prompt: the text the model gets, following the rules above."""


def _tidy(model, has_images):
    """How a prompt goes to this model. Fibo 2.0's are JSON captions: one that isn't the caption asked for comes back empty."""
    return (lambda prompt: fibo2_prompt.tidy(prompt, has_images)) if model == models.FIBO2 else str.strip


def _usable(versions, tidy):
    """The versions with a prompt the model can use, each prompt once, as [{title, prompt}]."""
    seen, usable = set(), []
    for version in versions:
        prompt = tidy(version.prompt)
        if prompt and prompt not in seen:
            seen.add(prompt)
            usable.append({"title": version.title.strip() or f"Version {len(usable) + 1}", "prompt": prompt})
    return usable


def _already_written(written):
    """
    For a later round: what the rounds before it wrote, by title, so its versions differ from them too, and one of
    them in full, so they read as one set. Without it, a later round came out in a style of its own.
    """
    titles = "; ".join(version["title"] for version in written)
    return (f"\n\n    This set already has {len(written)} versions, written before these: {titles}. Make each new one different "
            "from those as well as from each other. Write them in the same manner, at the same length and with the same "
            f"level of detail, as this earlier one:\n    {written[0]['prompt']}")


def _earlier_sets(earlier, variety=variety_rules.DEFAULT):
    """
    What the last sets written from this same brief were, by their versions' titles (pipelines/image/main.py
    earlier_titles): without it, every set of a brief starts from the same few ideas.
    """
    if not earlier:
        return ""
    away = ("Make this set a different shoot from those: its own setting, look or moment." if variety == "slight" else
            "Find new ideas: none of those again, and nothing close to them.")
    return f"\n\n    Earlier sets from this same brief already made: {'; '.join(earlier)}. {away}"


def _ideas_instructions(brief, count, images, compose=False, seen=0, variety=variety_rules.DEFAULT, vary=(), keep=(),
                        earlier=()):
    """The brainstorm before the prompts: {count} ideas, a line each, as different as the variety asks."""
    if images and not compose:
        each = "the change to make to the attached image"
    elif images:
        each = "the new picture to make from the attached images"
    else:
        each = "the picture it is"
    asked = (f'from this brief, in the words of the person making them: "{brief}"'
             if (brief or "").strip() or not seen else "with no brief: the last attached picture says what to make")
    return f"""
    You are planning {count} different images {asked}{variety_rules.image_rule(count, variety, vary, keep)}

    Don't write any prompts yet. List {count} ideas for the images, each one line of at most {IDEA_WORDS} words saying
    {each}. Each idea is its own: never the same idea in other words. Don't start from the most obvious take and work
    outward from it: spread them over everything the brief allows, the unexpected as well as the expected.{_earlier_sets(earlier, variety)}

    Return a title for the set, 2-5 words, and exactly {count} ideas."""


def _write_ideas(image_jpegs, brief, count, llm_name, compose, refiner, variety, vary, keep, seen, visual,
                 earlier):
    """(the set's title, its ideas) from one request, or None if none usable came back: the prompts are then written without."""
    want = math.ceil(count * IDEAS_EXTRA)
    instructions = _ideas_instructions(brief, want, len(image_jpegs), compose, len(seen), variety, vary, keep, earlier)
    instructions += visuals.paragraph(visual, "image")
    for attempt in range(1, PROMPT_ATTEMPTS + 1):
        try:
            if llm_name == "local":
                reply = llm._ask(llm_name, instructions, Ideas, IDEAS_SCHEMA, [*image_jpegs, *seen], refiner=refiner)
            else:
                reply = llm._ask(llm_name, instructions, Ideas, IDEAS_SCHEMA, [*image_jpegs, *seen])
            planned = Ideas.model_validate_json(reply)
        except CutOff:
            break
        except ValueError:  # ValidationError is one: an unreadable reply
            print(f"   ⚠️ The ideas came back unreadable (attempt {attempt}/{PROMPT_ATTEMPTS}).")
            continue
        ideas = list(dict.fromkeys(" ".join(idea.split()) for idea in planned.ideas if idea.strip()))
        if len(ideas) >= count:
            return planned.title.strip() or None, ideas
        print(f"   ⚠️ {len(ideas)} different ideas, fewer than the {count} images (attempt {attempt}/{PROMPT_ATTEMPTS}).")
    print("   ⚠️ No usable ideas: writing the prompts without them.")
    return None


def _directions(count, images, compose, keep=(), visual=None, rng=random):
    """
    Wide's starting directions, one for each of {count} ideas: DIRECTIONS_EACH from different steps, each step's cards
    dealt out at random before any comes round again. None from a step the Visual wizard settled, or whose Variety chip
    is kept.
    """
    chips = {name: chip for name, _, _, chip, _ in visuals.STEPS}
    allowed = visuals.EDIT_STEPS if images and not compose else DIRECTION_STEPS
    steps = [step for step in DIRECTION_STEPS if step in allowed and step not in (visual or {}) and chips.get(step) not in keep]
    if not steps:
        return [None] * count
    heights = {id_ for id_, kind in visuals.STEP_KINDS["angle"][1].items() if kind == "Height"}
    decks = {}

    def deal(step):
        if not decks.get(step):
            cards = [words for id_, (_, words) in visuals.CARDS[step].items() if step != "angle" or id_ in heights]
            rng.shuffle(cards)
            decks[step] = cards
        return decks[step].pop()
    rng.shuffle(steps)
    each = min(DIRECTIONS_EACH, len(steps))
    return ["; ".join(deal(steps[(number * each + n) % len(steps)]) for n in range(each)) for number in range(count)]


def _picked(ideas, count, variety, images, compose, keep=(), visual=None, rng=random):
    """{count} of the ideas, chosen and ordered at random, Wide's each with a starting direction to take it."""
    chosen = rng.sample(ideas, min(count, len(ideas)))
    if variety != "wide":
        return chosen
    directions = _directions(len(chosen), images, compose, keep, visual, rng)
    return [f"{idea} (a direction to take it, where it fits the brief: {direction})" if direction else idea
            for idea, direction in zip(chosen, directions)]


def _assigned(ideas):
    """A round's ideas, one per version, in order."""
    listed = "\n".join(f"    {number}. {idea}" for number, idea in enumerate(ideas, 1))
    return (f"\n\n    Write exactly these {len(ideas)} versions, in this order, one for each idea, making each into a full "
            f"prompt by the rules above:\n{listed}")


def write_prompts(image_jpegs, brief, count, llm_name, model=None, compose=False, transparent=False, refiner=None,
                  variety=variety_rules.DEFAULT, vary=(), keep=(), words=WORDS, seen=(), visual=None,
                  brainstorm=False, earlier=(), rng=None):
    """
    The set's title and {count} versions, from one request for up to round_size(words): the prompts have to know each other
    to differ, and it spends one of a free model's daily requests rather than {count}. More are written in even rounds
    (30 as 15 and 15), each told what the ones before it wrote and shown one of them; a reply cut off for want of
    tokens anyway is asked again half as many at a time. seen: pictures the LLM is shown to write more like them, which
    the image model never gets (_look_rule).

    brainstorm: a set of IDEAS_FROM or more is planned as ideas first, one request more (_write_ideas), and its prompts
    written one per idea, picked and ordered at random (_picked). earlier: the titles of the last sets of this brief,
    which it is told to stay away from.
    """
    rng = rng or random.Random()
    asked = _words(words, len(image_jpegs), compose, model)
    measured = _measured(llm_name, getattr(refiner, "model_id", None), len(image_jpegs), compose, model)
    ideas, title = None, None
    if brainstorm and count >= IDEAS_FROM:
        if earlier:
            print(f"   🧭 Told to stay away from the last sets of this brief: {'; '.join(earlier)}")
        planned = _write_ideas(image_jpegs, brief, count, llm_name, compose, refiner, variety, vary, keep, seen,
                               visual, earlier)
        if planned:
            title, ideas = planned[0], _picked(planned[1], count, variety, len(image_jpegs), compose, keep, visual, rng)
            print(f"   💡 {len(planned[1])} ideas, {len(ideas)} picked at random, in this order:")
            for number, idea in enumerate(ideas, 1):
                print(f"      {number}. {idea}")
    # Told the earlier sets once: in the ideas when there are some, else in every round.
    told = () if ideas else earlier
    instructions = _instructions(brief, ROUND_SIZE, len(image_jpegs), model, compose, transparent, variety, vary, keep,
                                 words, len(seen), told) + (_assigned(ideas) if ideas else "")
    rounds, size, each, budget = _plan_rounds(count, asked, len(image_jpegs) + len(seen), llm_name, measured, instructions,
                                              per_word_of(model))
    planned = f"{rounds} rounds of up to {size}" if rounds > 1 else "one request"
    print(f"   📏 ~{each} tokens a prompt ({_said_measured(measured)}): {count} in {planned}, each reply kept to "
          f"{budget:,} tokens" + (f" with {round((MARGIN - 1) * 100)}% to spare." if measured else ", at the top of the range asked."))
    written, known, missed = [], set(), 0
    while len(written) + missed < count:
        want = min(size, count - len(written) - missed)
        start = len(written) + missed
        if written:
            # What this round is given from the ones before it (_already_written), so the log shows it.
            print(f"   The next {want} are told the {len(written)} written so far by title: "
                  f"{'; '.join(version['title'] for version in written)}")
            example = "\n".join("      " + line for line in written[0]["prompt"].splitlines())
            print(f"   and shown this one to write like:\n{example}")
        try:
            round_title, versions = _write_round(image_jpegs, brief, want, llm_name, model, compose, transparent, refiner,
                                                 variety, vary, keep, written, words, seen, visual,
                                                 ideas[start:start + want] if ideas else None, told)
        except CutOff:
            if want == 1:
                raise RuntimeError("The LLM's reply was cut off even for a single prompt.")
            size = (want + 1) // 2
            print(f"   ⚠️ The reply ran out of tokens: writing the prompts {size} at a time instead.")
            continue
        new = [version for version in versions if version["prompt"] not in known]
        known.update(version["prompt"] for version in new)
        written += new
        title = title or round_title
        # A round that came back short already asked again (and said so): going on with what there is. One within
        # 10% short (_write_round) counts as done, its few missing not asked for again.
        if len(new) < want - want // 10:
            break
        missed += want - len(new)
        if len(written) < count:
            print(f"   ✍️ {len(written)} of {count} prompts written.")
    if not written:
        raise RuntimeError("Could not get usable prompts.")
    return title, written[:count]


def _kind(images, compose, model):
    """What a set's prompts are, for their numbers (core/writer_tokens.py): Fibo 2.0's JSON captions run apart from prose."""
    if model == models.FIBO2:
        return writer_tokens.FIBO
    return writer_tokens.EDIT if images and not compose else writer_tokens.PROSE


def _measured(llm_name, local_model, images, compose, model):
    """The LLM's measured numbers for what this set writes (core/writer_tokens.calibration), or None."""
    kind = _kind(images, compose, model)
    return writer_tokens.calibration(writer_tokens.key(llm_name, local_model), kind) if kind else None


def _said_measured(measured):
    if not measured:
        return "a guess until this LLM's replies are measured"
    ratio = f", {measured['words_ratio']:.2f}x the words asked" if measured.get("words_ratio") else ""
    return f"measured over its last {measured['samples']} rounds: {measured['tokens_per_word']:.2f} tokens a word{ratio}"


def _log_round(llm_name, refiner, versions, asked, kind):
    """What a round's reply took, logged with what it wrote (core/writer_tokens.py), and said in the run's log."""
    usage = llm.last_usage or {}
    entry = writer_tokens.record(llm_name, getattr(refiner, "model_id", None), asked, [version.prompt for version in versions],
                                 usage.get("completion"), usage.get("prompt"), kind=kind) if kind else None
    if entry:
        print(f"   📏 {entry['completion_tokens']:,} tokens for {entry['versions']} prompts of {entry['words_written']:g} words "
              f"(asked {asked}): {entry['tokens_per_word']:.2f} tokens a word.")


def _write_round(image_jpegs, brief, count, llm_name, model, compose, transparent, refiner, variety, vary, keep,
                 written, words=WORDS, seen=(), visual=None, ideas=None, earlier=()):
    """
    {count} versions from one request, asked again if the reply can't be used. Raises CutOff for a reply cut off.
    ideas: what each is to be, in order (_assigned). earlier: the last sets of this brief, to stay away from.
    """
    instructions = _instructions(brief, count, len(image_jpegs), model, compose, transparent, variety, vary, keep, words,
                                 len(seen), earlier)
    # The look chosen in the Visual wizard (core/visuals.py).
    instructions += visuals.paragraph(visual, "image")
    if written:
        instructions += _already_written(written)
    if ideas:
        instructions += _assigned(ideas)
    tidy = _tidy(model, bool(image_jpegs))
    # A local model writes Fibo 2.0's captions as objects, in their own shape: as JSON inside a string it got them wrong.
    caption_objects = llm_name == "local" and model == models.FIBO2
    schema = fibo2_prompt.versions_schema(bool(image_jpegs)) if caption_objects else VERSIONS_SCHEMA
    best, title, problem = [], None, None
    for attempt in range(1, PROMPT_ATTEMPTS + 1):
        correction = f"\n\n    Your last reply came back with {problem}. Fix that." if problem else ""
        if llm_name == "local":
            reply = llm._ask(llm_name, instructions + correction, Versions, schema, [*image_jpegs, *seen], refiner=refiner)
        else:
            reply = llm._ask(llm_name, instructions + correction, Versions, schema, [*image_jpegs, *seen])
        try:
            versions = Versions.model_validate_json(fibo2_prompt.as_text(reply) if caption_objects else reply)
        except ValidationError as e:
            problem = f"an unreadable reply ({e.error_count()} errors)"
        except ValueError:  # Not JSON at all, caught turning its captions into text
            problem = "an unreadable reply (not JSON)"
        else:
            _log_round(llm_name, refiner, versions.versions, _words(words, len(image_jpegs), compose, model),
                       _kind(len(image_jpegs), compose, model))
            usable = _usable(versions.versions, tidy)
            # Extra ones were paid for and do no harm, so they're only left out.
            if len(usable) >= count:
                return versions.title.strip() or "Untitled", usable[:count]
            # Within 10% short (18 or 19 of 20) is close enough: asking again costs more than the missing few.
            if len(usable) >= count - count // 10:
                print(f"   ⚠️ {len(usable)} different prompts instead of {count}: close enough, going on with them.")
                return versions.title.strip() or "Untitled", usable
            if len(usable) > len(best):
                best, title = usable, versions.title.strip() or "Untitled"
            problem = f"{len(usable)} different prompts instead of {count}"
        print(f"   ⚠️ The prompts came back with {problem} (attempt {attempt}/{PROMPT_ATTEMPTS}).")
    if best:
        print(f"   ⚠️ Going on with the {len(best)} it did write, rather than paying for more attempts.")
        return title, best
    raise RuntimeError(f"Could not get usable prompts: {problem}.")


def token_estimate(count, images=0, model=None, compose=False, transparent=False, variety=variety_rules.DEFAULT,
                   vary=(), keep=(), words=WORDS, brief="", seen=0, llm_name=None, local_model=None, visual=None):
    """
    What writing {count} prompts should take in tokens, before it starts, as write_prompts plans it: each prompt's
    (as the LLM's replies have measured, else guessed), all written together, how many requests, and the largest
    request's context (the instructions, images, what the rounds before it wrote, and its reply), which is what has to
    fit the local model's 16k.
    """
    measured = _measured(llm_name, local_model, images, compose, model)
    instructions = _instructions(brief, ROUND_SIZE, images, model, compose, transparent, variety, vary, keep, words, seen)
    instructions += visuals.paragraph(visual, "image")
    asked_words = _words(words, images, compose, model)
    rounds, size, _, _ = _plan_rounds(count, asked_words, images + seen, llm_name, measured, instructions, per_word_of(model))
    each = prompt_tokens(asked_words, measured=measured, per_word=per_word_of(model))
    # The last round is the largest: it is also told every title before it (about 6 tokens each) and shown one prompt.
    before = count - min(size, count) if rounds > 1 else 0
    return {"each": each, "written": each * count, "rounds": rounds,
            "context": _input_tokens(instructions, images + seen, before, each) + size * each,
            **({"measured": measured} if measured else {})}
