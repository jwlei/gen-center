"""
Visual: the look you pick in the Generate form's Visual wizard, one card a step: style, framing, camera angle, lens and
focus, composition, lighting, and for a film the camera's movement. Each card is a few words. With your prompt as
written they go after it (appended); with an LLM writing the prompts, it's told them in one paragraph (paragraph) and
uses them in every version.

The form sends visual_<step>; the pipelines get them as --visual STEP=ID, repeatable. The wizard shows each card with a
picture of the same woman made in that look (sample_prompt), rendered by scripts/make_visual_samples.py into
panel/static/visuals/<family>/<step>-<id>.webp, a set for each model family (DEFAULT_SET). A card without one shows its
name alone.

A new card is one line in its step's table below, and its picture one run of the script.
"""

# The person every sample shows, half body, so the cards differ only in what they're for.
SUBJECT = ("a woman in her early thirties with shoulder-length dark wavy hair, wearing a charcoal wool coat over a cream "
           "knit sweater, standing on a quiet city street with shop fronts behind her")
# The same woman for a theme's sample: what she wears and where she is are the theme's to say.
SUBJECT_ALONE = "a woman in her early thirties with shoulder-length dark wavy hair"
# How the samples of framing, angle and lighting are shot, so only their own step changes from one to the next.
NEUTRAL_LENS = "50mm lens"
NEUTRAL_STYLE = f"Natural colour photograph, {NEUTRAL_LENS}, realistic detail"
NEUTRAL_FRAMING = "Half-body shot, from the waist up"
NEUTRAL_LIGHT = "soft overcast daylight"
SAMPLE_SEED = 20261123
SAMPLE_SIZE = (768, 1024)

# Style: (id, what its card says, its kind, the words the prompt gets). Kinds are the wizard's groups, in this order.
KINDS = ("Realistic", "Snapshot & amateur", "Photo", "Film", "Anime & manga", "Cartoon & animation", "Comics", "Painting",
         "Watercolour & ink", "Drawing", "Digital art", "3D", "Craft & material", "Print & poster", "Historic art",
         "Famous artists")
STYLES = (
    # Realistic: true to life, for a picture that should pass as real
    ("photoreal", "Photorealistic", "Realistic", "photorealistic, true-to-life detail, natural skin texture, realistic proportions and materials"),
    ("cinematic", "Cinematic", "Realistic", "cinematic realism, shot on a cinema camera with anamorphic lenses, film-grade colour, shallow depth of field, motivated light"),
    ("cinematic_moody", "Cinematic moody", "Realistic", "moody cinematic realism, low-key contrast, desaturated colour grade, atmospheric haze"),
    ("hyperreal", "Hyperreal", "Realistic", "hyperrealistic, razor-sharp micro detail, every pore and fibre visible, high dynamic range"),
    ("natural_realism", "Natural light realism", "Realistic", "natural realistic photograph, available light only, honest colours, no retouching"),
    ("raw_phone", "Raw phone photo", "Realistic", "unedited smartphone photo, casual framing, slight noise, everyday realism"),
    ("documentary_colour", "Colour documentary", "Realistic", "colour documentary photograph, candid and unstaged, journalistic realism"),
    ("commercial", "Commercial ad", "Realistic", "polished commercial advertising photograph, perfect lighting, crisp and aspirational"),
    ("verite", "Handheld realism", "Realistic", "handheld cinema-verite realism, natural movement blur, grounded and immediate"),
    ("analog_realism", "Analog realism", "Realistic", "realistic medium-format film photograph, rich tonal range, gentle grain, true colour"),
    # Snapshot & amateur: the everyday camera of a time, and pictures nobody posed for
    ("phone_2000s", "Early-2000s phone", "Snapshot & amateur", "photo from an early-2000s phone camera, VGA resolution, muddy colours, blown highlights, JPEG artefacts"),
    ("digicam", "2000s digicam", "Snapshot & amateur", "2000s compact digital camera photo, on-camera flash, slightly overexposed, crisp but cheap"),
    ("disposable", "Disposable camera", "Snapshot & amateur", "disposable film camera photo, harsh flash, soft focus, warm colour shift, grain"),
    ("webcam_2000s", "2000s webcam", "Snapshot & amateur", "low-resolution 2000s webcam still, washed-out colours, noisy and slightly blurred"),
    ("mirror_selfie_2006", "2006 mirror selfie", "Snapshot & amateur", "mid-2000s mirror selfie, camera flash flaring in the mirror, high angle, low-quality phone photo"),
    ("candid", "Candid", "Snapshot & amateur", "candid unposed photo, caught mid-moment, natural expression, not looking at the camera"),
    ("amateur", "Amateur", "Snapshot & amateur", "amateur photo, unremarkable framing, everyday setting, imperfect focus, real and unpolished"),
    ("early_smartphone", "Early smartphone", "Snapshot & amateur", "early-2010s smartphone photo, slightly soft, over-sharpened, punchy small-sensor colour"),
    ("filter_2012", "2012 photo filter", "Snapshot & amateur", "early-2010s photo-app filter, faded warm tones, heavy vignette, square-crop feel"),
    ("film_preset", "Film-preset photo", "Snapshot & amateur", "soft film-preset phone photo, lifted blacks, muted pastel tones, gentle grain"),
    ("tumblr_2014", "2014 Tumblr", "Snapshot & amateur", "mid-2010s Tumblr aesthetic photo, moody faded colours, soft grain, dreamy and grungy"),
    ("front_camera", "Front-camera selfie", "Snapshot & amateur", "front-facing phone camera selfie at arm's length, slight wide-angle distortion, smoothed skin"),
    ("video_call", "Video call", "Snapshot & amateur", "video-call screenshot, compressed low-resolution video, soft focus, lit by the screen"),
    ("cctv", "Security camera", "Snapshot & amateur", "security camera still, high angle, washed-out colour, timestamp overlay, low resolution"),
    ("paparazzi", "Paparazzi", "Snapshot & amateur", "paparazzi telephoto snapshot, caught off guard, harsh flash, grainy and urgent"),
    ("party_flash", "Party snapshot", "Snapshot & amateur", "night-out party snapshot, direct flash, red-eye glow, dark background, a little motion blur"),
    ("holiday_snap", "Holiday snap", "Snapshot & amateur", "tourist holiday snapshot, bright midday light, slightly tilted, everyday composition"),
    ("family_album", "90s family album", "Snapshot & amateur", "1990s family-album print, warm faded colour, soft focus, rounded print corners"),
    ("date_stamp", "Date-stamp film", "Snapshot & amateur", "point-and-shoot film photo with an orange date stamp in the corner, flash, grain"),
    ("photobooth", "Photobooth", "Snapshot & amateur", "photobooth strip frame, flat flash, plain curtain behind, slightly crooked"),
    ("action_cam", "Action camera", "Snapshot & amateur", "action-camera still, fisheye wide angle, crisp saturated colour, mounted close"),
    ("trail_cam", "Trail camera", "Snapshot & amateur", "trail-camera still, infrared night monochrome, timestamp bar, motion blur"),
    ("night_phone", "Night phone photo", "Snapshot & amateur", "low-light phone photo at night, heavy noise, smeared detail, mixed artificial light"),
    ("blurry_snap", "Blurry snapshot", "Snapshot & amateur", "accidental blurry snapshot, camera shake, tilted framing, a real moment"),
    ("id_photo", "ID photo", "Snapshot & amateur", "passport-style ID photo, flat frontal flash, plain backdrop, neutral expression"),
    ("laptop_webcam", "Laptop webcam", "Snapshot & amateur", "laptop webcam frame, wide angle from slightly below, screen glow, soft and noisy"),
    ("dashcam", "Dashcam", "Snapshot & amateur", "dashcam footage still, wide angle through a windscreen, timestamp, compressed video"),
    ("phone_video_frame", "Phone video frame", "Snapshot & amateur", "frame grabbed from a vertical phone video, compression blur, motion smear"),
    ("expired_film", "Expired film", "Snapshot & amateur", "photo on expired film, strong colour shifts, fogging, heavy grain"),
    ("scanned_print", "Scanned old print", "Snapshot & amateur", "scanned old photo print, dust and scratches, faded colour, paper texture"),
    # Photo
    ("editorial", "Fashion editorial", "Photo", "high-end fashion editorial photograph, magazine retouching, crisp detail, styled and polished"),
    ("portrait_85", "Cinematic portrait", "Photo", "cinematic portrait photograph, 85mm lens at f/1.4, creamy background bokeh, true-to-life skin"),
    ("street", "Street photo", "Photo", "candid street photograph, 35mm lens, natural grain, an unposed moment"),
    ("portra", "35mm Portra", "Photo", "35mm film photograph on Kodak Portra 400, warm natural skin tones, soft fine grain"),
    ("bw_documentary", "B&W documentary", "Photo", "black-and-white documentary photograph, Tri-X film grain, strong contrast"),
    ("hollywood_glamour", "1940s glamour", "Photo", "1940s Hollywood glamour studio portrait, black and white, sculpted butterfly lighting, soft-focus sheen"),
    ("polaroid", "Polaroid", "Photo", "instant Polaroid photo, faded washed-out colours, soft focus, slight chemical marks"),
    ("flash", "Flash snapshot", "Photo", "harsh direct on-camera flash snapshot, dark falloff behind, compact-camera look"),
    ("lomo", "Toy camera", "Photo", "lomography toy-camera photo, heavy vignette, light leaks, oversaturated colour"),
    ("infrared", "Infrared", "Photo", "infrared photograph, glowing white foliage, dark sky, dreamlike false colour"),
    ("tilt_shift", "Tilt-shift", "Photo", "tilt-shift photograph, a narrow band in focus, the scene looking like a miniature model"),
    ("long_exposure", "Long exposure", "Photo", "long-exposure photograph, streaks of moving light and motion blur around a still figure"),
    ("tintype", "Tintype", "Photo", "wet-plate tintype photograph, dark metallic tones, uneven edges, swirling lens blur"),
    ("daguerreotype", "Daguerreotype", "Photo", "19th-century daguerreotype, silvery monochrome, vignetted metal plate, long-exposure stillness"),
    # Film
    ("film_noir", "Film noir", "Film", "1940s film noir still, high-contrast black and white, hard shadows from venetian blinds"),
    ("technicolor", "Technicolor", "Film", "1950s Technicolor film still, rich saturated primaries, glossy studio glamour"),
    ("new_wave", "French New Wave", "Film", "1960s French New Wave film still, black and white, natural light, spontaneous handheld feel"),
    ("seventies", "70s cinema", "Film", "1970s film still, muted earthy colours, soft halation around highlights, heavy grain"),
    ("giallo", "Giallo", "Film", "1970s Italian giallo film still, lurid saturated reds and greens, stylised shadows"),
    ("blockbuster", "Blockbuster", "Film", "modern blockbuster film still, teal-and-orange colour grade, anamorphic lens flare, shallow depth of field"),
    ("neo_noir", "Neo-noir neon", "Film", "neo-noir film still, rain-slick streets, magenta and cyan neon reflections"),
    ("cyberpunk_film", "Cyberpunk film", "Film", "cyberpunk film still, dense futuristic city, holographic signs, smoky haze"),
    ("storybook_film", "Pastel symmetry", "Film", "pastel film still, perfectly centred symmetrical composition, storybook production design"),
    ("wuxia", "Wuxia epic", "Film", "wuxia martial-arts epic film still, flowing silk, misty bamboo, saturated jewel colours"),
    ("vhs", "VHS tape", "Film", "frame from VHS camcorder footage, scan lines, colour bleed, soft low-resolution video"),
    ("super8", "Super 8", "Film", "Super 8 home-movie frame, warm faded colour, flickering grain, soft rounded edges"),
    ("silent", "Silent film", "Film", "1920s silent-film frame, sepia toned, scratched and flickering, iris vignette"),
    # Anime & manga
    ("anime", "Modern anime", "Anime & manga", "modern anime key visual, clean cel shading, vibrant colours, detailed background"),
    ("anime_90s", "90s anime film", "Anime & manga", "hand-painted 1990s anime film still, soft painted backgrounds, gentle colours"),
    ("anime_80s", "80s anime OVA", "Anime & manga", "1980s anime OVA cel, hand-inked lines, airbrushed highlights, rich saturated shadows, film grain"),
    ("anime_70s", "70s anime", "Anime & manga", "1970s TV anime cel, simple flat colours, thick lines, painted watercolour backgrounds"),
    ("anime_sky", "Luminous anime", "Anime & manga", "hyper-detailed luminous anime film still, glowing skies, lens flares, photographic light on painted scenery"),
    ("shoujo", "Shoujo", "Anime & manga", "shoujo manga illustration, large sparkling eyes, flowers and screentone sparkles, soft pastel colours"),
    ("seinen", "Seinen dark", "Anime & manga", "gritty seinen anime style, realistic proportions, heavy shadows, desaturated colours"),
    ("chibi", "Chibi", "Anime & manga", "chibi anime style, tiny body and oversized head, cute simplified features, bright colours"),
    ("mecha", "Mecha anime", "Anime & manga", "mecha anime key art, hard-edged cel shading, dramatic speed lines, metallic highlights"),
    ("light_novel", "Light-novel cover", "Anime & manga", "light-novel cover illustration, polished digital anime painting, soft glow, detailed hair and fabric"),
    ("anime_watercolour", "Anime watercolour", "Anime & manga", "anime character painted in soft watercolour, delicate linework, washed pastel colour"),
    ("anime_tv", "TV anime screenshot", "Anime & manga", "TV anime screenshot, flat cel colours, simple shading, clean digital lines"),
    ("manga", "Manga", "Anime & manga", "black-and-white manga panel, screentone shading, crisp ink lines"),
    ("gekiga", "Gekiga", "Anime & manga", "gekiga manga, realistic dramatic ink brushwork, heavy blacks, cinematic panel"),
    ("magical_girl", "Magical girl", "Anime & manga", "magical-girl anime style, sparkling transformation effects, ribbons and stars, candy colours"),
    ("shounen", "Shounen action", "Anime & manga", "shounen action anime, bold dynamic poses, speed lines, intense energy effects"),
    ("josei", "Josei", "Anime & manga", "josei anime style, mature realistic proportions, elegant fashion, soft muted palette"),
    ("moe", "Moe slice of life", "Anime & manga", "moe slice-of-life anime, soft rounded features, warm pastel colours, cosy everyday scene"),
    ("sakuga", "Sakuga frame", "Anime & manga", "sakuga action frame, fluid exaggerated motion, smear frames, impact effects"),
    ("cyberpunk_anime", "Cyberpunk anime", "Anime & manga", "cyberpunk anime, neon city, holographic signs, detailed mechanical design, dark cel shading"),
    ("dark_fantasy_anime", "Dark fantasy anime", "Anime & manga", "dark fantasy anime, gothic armour, heavy shadows, blood-red and black palette"),
    ("gacha_splash", "Gacha splash art", "Anime & manga", "mobile gacha game splash art, ornate costume, glowing effects, ultra-polished anime rendering"),
    ("visual_novel", "Visual novel", "Anime & manga", "visual-novel CG, clean anime lineart, soft gradient shading, detailed background"),
    ("anime_3d", "3D anime", "Anime & manga", "cel-shaded 3D anime game render, toon outlines, bright stylised lighting"),
    ("genga", "Key-frame sketch", "Anime & manga", "rough anime key-frame sketch, coloured pencil construction lines, timing notes in the margin"),
    ("anime_pastel", "Pastel dream anime", "Anime & manga", "pastel dreamcore anime illustration, soft clouds, glowing haze, sugary colours"),
    ("city_pop", "City-pop anime", "Anime & manga", "1980s city-pop anime illustration, sunset gradients, glossy cars and palm trees, retro airbrush"),
    # Cartoon & animation
    ("rubber_hose", "1930s rubber hose", "Cartoon & animation", "1930s rubber-hose cartoon, black and white, bendy limbs, pie-cut eyes, film flicker"),
    ("classic_feature", "Classic hand-drawn", "Cartoon & animation", "classic hand-drawn feature-film animation, expressive character acting, lush painted backgrounds"),
    ("mid_century", "Mid-century limited", "Cartoon & animation", "1950s mid-century limited animation, angular stylised shapes, flat textured colour, minimal backgrounds"),
    ("saturday_morning", "80s Saturday cartoon", "Cartoon & animation", "1980s Saturday-morning cartoon, bold outlines, flat saturated colours, simple shading"),
    ("tv_cartoon", "Modern TV cartoon", "Cartoon & animation", "modern TV cartoon, thick even outlines, flat bright colours, simple geometric characters"),
    ("animated_sitcom", "Animated sitcom", "Cartoon & animation", "animated sitcom style, simple rounded characters, flat colours, clean outlines"),
    ("angular_2000s", "2000s angular", "Cartoon & animation", "early-2000s TV cartoon, angular exaggerated shapes, graphic backgrounds, punchy colour"),
    ("euro_animation", "Euro animation", "Cartoon & animation", "European animated feature, elegant hand-drawn lines, muted painterly colour, textured paper"),
    ("cartoon_3d", "Cel-shaded 3D", "Cartoon & animation", "cel-shaded 3D cartoon, toon outlines, flat-shaded colour, stylised proportions"),
    ("cutout_animation", "Cut-out animation", "Cartoon & animation", "paper cut-out animation, flat jointed paper figures, visible paper texture"),
    ("kawaii", "Kawaii mascot", "Cartoon & animation", "kawaii mascot style, round soft shapes, tiny face, pastel colours, thick outline"),
    ("caricature", "Caricature", "Cartoon & animation", "exaggerated caricature, oversized head and features, loose marker and ink"),
    ("comic_strip", "Newspaper strip", "Cartoon & animation", "newspaper comic strip, simple clean ink lines, flat colour, gag-panel staging"),
    ("graphic_noir_cartoon", "Graphic noir cartoon", "Cartoon & animation", "graphic noir animation, stark black shapes, a single red accent, angular silhouettes"),
    # Comics
    ("comic", "American comic", "Comics", "American comic-book panel, bold ink outlines, halftone dots, flat colours"),
    ("golden_age_comic", "Golden-age comic", "Comics", "1940s golden-age comic book, yellowed newsprint, coarse halftone, primary colours"),
    ("modern_comic", "Modern superhero", "Comics", "modern superhero comic art, dynamic anatomy, detailed inking, rendered digital colour"),
    ("noir_comic", "Noir comic", "Comics", "noir graphic novel, stark black and white, heavy solid blacks, splashes of a single colour"),
    ("ligne_claire", "Ligne claire", "Comics", "ligne claire European comic, uniform clean outlines, flat bright colours, no hatching"),
    ("bande_dessinee", "Painted bande dessinée", "Comics", "painted European bande dessinée, rich colour, detailed backgrounds, fine ink"),
    ("indie_graphic", "Indie graphic novel", "Comics", "indie graphic novel, loose expressive linework, limited muted palette"),
    ("webtoon", "Webtoon", "Comics", "vertical webtoon panel, clean digital lines, soft gradient shading, glossy colour"),
    # Painting
    ("oil_classical", "Old master oil", "Painting", "classical oil painting in the manner of the old masters, glazed layers, dark background, fine craquelure"),
    ("renaissance", "Renaissance", "Painting", "Italian Renaissance painting, balanced composition, soft sfumato, tempera and oil"),
    ("baroque", "Baroque chiaroscuro", "Painting", "Baroque painting, dramatic chiaroscuro, deep blacks and glowing golden flesh tones"),
    ("romanticism", "Romanticism", "Painting", "Romantic-era painting, sublime dramatic sky, emotional light, rich varnished colour"),
    ("pre_raphaelite", "Pre-Raphaelite", "Painting", "Pre-Raphaelite painting, jewel-bright colour, meticulous detail, flowing hair and drapery"),
    ("impressionist", "Impressionist", "Painting", "impressionist oil painting, loose broken brushstrokes, dappled light, vivid colour"),
    ("pointillism", "Pointillism", "Painting", "pointillist painting, built entirely from small dots of pure colour"),
    ("post_impressionist", "Swirling brushwork", "Painting", "post-impressionist painting, thick swirling directional brushstrokes, bold complementary colour"),
    ("expressionist", "Expressionist", "Painting", "expressionist painting, distorted forms, bold clashing colours, thick impasto"),
    ("cubism", "Cubism", "Painting", "cubist painting, fractured geometric planes, several viewpoints at once, muted ochres"),
    ("surrealism", "Surrealism", "Painting", "surrealist painting, dreamlike impossible scene, smooth precise rendering, long shadows"),
    ("art_deco_painting", "Art Deco painting", "Painting", "Art Deco painting, sleek stylised forms, metallic sheen, elegant geometric glamour"),
    ("abstract_expressionist", "Abstract expressionist", "Painting", "abstract expressionist painting, energetic gestural strokes and drips around the figure"),
    ("gouache", "Gouache", "Painting", "gouache painting, flat matte opaque colour, visible brush texture"),
    ("acrylic", "Bold acrylic", "Painting", "contemporary acrylic painting, bold saturated blocks of colour, confident brushwork"),
    ("pastel", "Soft pastel", "Painting", "soft pastel drawing on toned paper, chalky texture, gentle blending"),
    # Watercolour & ink
    ("watercolour", "Loose watercolour", "Watercolour & ink", "loose watercolour painting, soft bleeding washes, white paper showing through"),
    ("wet_on_wet", "Wet-on-wet", "Watercolour & ink", "dreamy wet-on-wet watercolour, colours blooming and bleeding into each other, soft edges"),
    ("detailed_watercolour", "Detailed watercolour", "Watercolour & ink", "detailed fine-art watercolour, precise layered glazes, crisp edges, delicate realism"),
    ("ink_and_wash", "Ink and wash sketch", "Watercolour & ink", "urban-sketch ink drawing with quick watercolour washes, lively loose lines"),
    ("splatter_watercolour", "Splatter watercolour", "Watercolour & ink", "expressive watercolour with paint splatters and drips, vivid colour fading to white"),
    ("indigo_wash", "Indigo wash", "Watercolour & ink", "monochrome indigo watercolour, tonal washes of a single blue"),
    ("watercolour_gold", "Watercolour and gold", "Watercolour & ink", "soft watercolour with gold-leaf accents, elegant and luminous"),
    ("storybook_watercolour", "Storybook watercolour", "Watercolour & ink", "storybook watercolour illustration, gentle pencil lines under warm washes"),
    ("ink_wash", "Ink wash", "Watercolour & ink", "East Asian ink-wash painting, expressive sumi brushwork, generous empty space"),
    ("gongbi", "Gongbi", "Watercolour & ink", "Chinese gongbi painting, meticulous fine outlines, delicate mineral colours on silk"),
    # Drawing
    ("pencil", "Pencil sketch", "Drawing", "graphite pencil sketch, cross-hatching, visible construction lines on white paper"),
    ("charcoal", "Charcoal", "Drawing", "charcoal drawing, smudged velvety blacks, bold gestural marks, kneaded-eraser highlights"),
    ("pen_ink", "Pen and ink", "Drawing", "fine-line pen-and-ink drawing, stippling and hatching, black ink on white"),
    ("coloured_pencil", "Coloured pencil", "Drawing", "coloured-pencil drawing, layered strokes, paper grain showing through"),
    ("ballpoint", "Ballpoint pen", "Drawing", "blue ballpoint-pen drawing, dense hatching, sketchbook page"),
    ("fashion_sketch", "Fashion sketch", "Drawing", "fashion illustration in markers, elongated figure, quick confident strokes, white space"),
    ("red_chalk", "Red chalk", "Drawing", "red chalk sanguine drawing on cream paper, old-master study"),
    ("blueprint", "Blueprint", "Drawing", "technical blueprint drawing, white lines on blue, measurements and construction lines"),
    # Digital art
    ("concept_art", "Concept art", "Digital art", "digital concept-art painting, painterly brushwork, cinematic matte-painting atmosphere"),
    ("digital_painting", "Digital painting", "Digital art", "semi-realistic digital painting, smooth rendering, dramatic rim light, polished finish"),
    ("fantasy_cover", "Fantasy cover", "Digital art", "epic fantasy book-cover painting, heroic pose, glowing magic, richly detailed"),
    ("retro_scifi", "Retro sci-fi", "Digital art", "1970s retro sci-fi paperback illustration, airbrushed chrome, cosmic colours"),
    ("cyberpunk_art", "Cyberpunk art", "Digital art", "cyberpunk digital illustration, neon magenta and cyan, glowing implants, rain"),
    ("pixel_art", "Pixel art", "Digital art", "16-bit pixel art, limited palette, crisp square pixels"),
    ("isometric", "Isometric", "Digital art", "isometric illustration, clean angled grid view, crisp shapes, soft shadows"),
    ("flat_vector", "Flat vector", "Digital art", "flat vector illustration, simple geometric shapes, clean gradients, no outlines"),
    ("lofi", "Lo-fi", "Digital art", "cosy lo-fi illustration, soft muted colours, warm lamplight, gentle grain"),
    ("vaporwave", "Vaporwave", "Digital art", "vaporwave aesthetic, pastel pink and teal, classical statues, retro computer graphics"),
    ("glitch", "Glitch art", "Digital art", "glitch art, RGB channel splits, pixel sorting, corrupted scan lines"),
    ("matte_painting", "Matte painting", "Digital art", "digital matte painting, vast photoreal environment, epic scale, atmospheric depth"),
    ("splash_art", "Game splash art", "Digital art", "video-game splash art, dramatic action pose, painterly rendering, particle effects"),
    ("speedpaint", "Speedpaint", "Digital art", "loose digital speedpaint, bold blocky brushstrokes, strong value structure"),
    ("digital_watercolour", "Digital watercolour", "Digital art", "digital watercolour illustration, clean soft washes, crisp line art"),
    ("neon_lineart", "Neon line art", "Digital art", "glowing neon line art on black, single continuous strokes, electric colours"),
    ("holographic", "Holographic", "Digital art", "holographic iridescent render, chrome and rainbow sheen, soft gradients"),
    ("dither", "1-bit dither", "Digital art", "1-bit dithered graphic, black-and-white dot patterns, retro computer screen"),
    ("y2k_aero", "Y2K glossy", "Digital art", "Y2K glossy aesthetic, bubbly chrome, aqua and lime gradients, lens sparkles"),
    ("steampunk", "Steampunk", "Digital art", "steampunk illustration, brass gears and pipes, Victorian costume, warm sepia light"),
    ("solarpunk", "Solarpunk", "Digital art", "solarpunk illustration, lush greenery on bright eco-architecture, hopeful sunlight"),
    ("dark_fantasy", "Dark fantasy", "Digital art", "grim dark-fantasy painting, gothic ruins, ominous fog, desaturated palette"),
    ("double_exposure", "Double exposure", "Digital art", "double-exposure artwork, a silhouette filled with a second scene, clean white background"),
    # 3D
    ("animated_3d", "3D animation", "3D", "stylised 3D animated-film render, soft subsurface skin, large expressive eyes"),
    ("cgi", "Photoreal CGI", "3D", "photoreal CGI render, ray-traced reflections, studio HDRI lighting"),
    ("game_cinematic", "Game cinematic", "3D", "real-time video-game cinematic render, detailed game-engine materials, volumetric fog"),
    ("ps1", "Low-res 90s 3D", "3D", "late-1990s console 3D graphics, low-polygon models, blurry low-resolution textures, wobbly pixels"),
    ("low_poly", "Low poly", "3D", "low-poly 3D render, faceted flat-shaded polygons, pastel palette"),
    ("vinyl_toy", "Vinyl toy", "3D", "collectible vinyl toy figure, glossy moulded plastic, product shot on a plinth"),
    ("marble", "Marble statue", "3D", "carved white marble statue, polished stone, museum lighting"),
    ("diorama", "Miniature diorama", "3D", "miniature diorama, tiny handmade figures and props, macro lens, shallow focus"),
    ("bronze", "Bronze sculpture", "3D", "cast bronze sculpture, dark green-brown patina, polished highlights"),
    ("voxel", "Voxel", "3D", "voxel art, built from small cubes, isometric 3D, bright clean colours"),
    # Craft & material
    ("claymation", "Claymation", "Craft & material", "claymation stop-motion figure, fingerprint-textured plasticine, miniature handmade set"),
    ("felt_puppet", "Felt puppet", "Craft & material", "felt stop-motion puppet, fuzzy wool fabric, stitched details, button eyes"),
    ("layered_paper", "Layered paper", "Craft & material", "layered cut-paper art, stacked paper shapes casting soft shadows"),
    ("origami", "Origami", "Craft & material", "folded origami paper figure, crisp creases, simple coloured paper"),
    ("knitted", "Knitted", "Craft & material", "knitted wool figure, chunky stitches, cosy yarn texture"),
    ("embroidery", "Embroidery", "Craft & material", "hand embroidery on linen, satin and chain stitches, raised thread texture"),
    ("mosaic", "Mosaic", "Craft & material", "Roman tile mosaic, small stone tesserae, grout lines, earthy colours"),
    ("stained_glass", "Stained glass", "Craft & material", "stained-glass window, black leaded outlines, jewel-toned glass, backlit glow"),
    ("toy_bricks", "Toy bricks", "Craft & material", "built from plastic toy bricks, studs on every piece, glossy primary colours"),
    ("sand_sculpture", "Sand sculpture", "Craft & material", "sculpted from wet sand on a beach, grainy texture, crisp carved edges"),
    # Print & poster
    ("risograph", "Risograph", "Print & poster", "risograph print, two overlapping inks, grainy misregistration, pink and teal"),
    ("pop_art", "Pop art", "Print & poster", "pop-art screenprint, bold flat colours, Ben-Day dots, thick black outlines"),
    ("woodcut", "Woodcut", "Print & poster", "woodcut print, bold carved lines, black ink on cream paper"),
    ("linocut", "Linocut", "Print & poster", "two-colour linocut print, chunky carved shapes, ink texture"),
    ("ukiyo_e", "Ukiyo-e", "Print & poster", "ukiyo-e woodblock print, flat areas of colour, fine outlines, washi paper texture"),
    ("art_nouveau", "Art Nouveau", "Print & poster", "Art Nouveau poster, flowing organic lines, ornamental floral border, muted golds"),
    ("art_deco_poster", "Art Deco poster", "Print & poster", "Art Deco travel poster, bold geometric shapes, streamlined forms, limited palette"),
    ("constructivist", "Constructivist", "Print & poster", "constructivist propaganda poster, red and black, diagonal geometry, bold graphic shapes"),
    ("swiss", "Swiss design", "Print & poster", "Swiss international-style poster, clean grid, flat shapes, minimal colour"),
    ("gig_poster", "Gig poster", "Print & poster", "screenprinted gig poster, limited inks, bold stylised illustration, paper texture"),
    ("synthwave", "Synthwave", "Print & poster", "1980s synthwave poster, neon grid, sunset gradient, chrome glow"),
    ("halftone", "Halftone duotone", "Print & poster", "duotone halftone print, coarse dot pattern, two inks"),
    # Historic art
    ("egyptian", "Egyptian wall", "Historic art", "ancient Egyptian wall painting, figure in profile, flat ochre and lapis colours"),
    ("greek_vase", "Greek vase", "Historic art", "ancient Greek black-figure pottery painting, black silhouettes on terracotta"),
    ("illuminated", "Illuminated manuscript", "Historic art", "medieval illuminated manuscript, gold leaf, ornate borders, flat vivid pigments"),
    ("byzantine", "Byzantine icon", "Historic art", "Byzantine icon painting, gold background, stylised solemn figure, egg tempera"),
    ("persian_miniature", "Persian miniature", "Historic art", "Persian miniature painting, intricate patterns, flat perspective, jewel colours"),
    ("tapestry", "Medieval tapestry", "Historic art", "woven medieval tapestry, wool threads, flat stylised figures, millefleurs background"),
    ("cave_painting", "Cave painting", "Historic art", "prehistoric cave painting, ochre and charcoal on rough rock"),
    # Famous artists: in the manner of one, their name and what marks their work, as a model knows one or the other. Only
    # artists no longer living.
    ("van_gogh", "Van Gogh", "Famous artists", "in the style of Vincent van Gogh, thick swirling impasto, vivid blues and yellows"),
    ("monet", "Monet", "Famous artists", "in the style of Claude Monet, soft broken brushstrokes, shimmering light, pastel haze"),
    ("klimt", "Klimt", "Famous artists", "in the style of Gustav Klimt, gold leaf, ornate mosaic patterns, flat decorative surfaces"),
    ("mucha", "Mucha", "Famous artists", "in the style of Alphonse Mucha, art nouveau, flowing hair, ornamental halo, soft pastels"),
    ("hokusai", "Hokusai", "Famous artists", "in the style of Katsushika Hokusai, ukiyo-e woodblock, bold outlines, Prussian blue"),
    ("rembrandt_artist", "Rembrandt", "Famous artists", "in the style of Rembrandt, rich chiaroscuro, warm browns, faces glowing out of darkness"),
    ("vermeer", "Vermeer", "Famous artists", "in the style of Johannes Vermeer, soft window light, quiet domestic calm, luminous detail"),
    ("caravaggio", "Caravaggio", "Famous artists", "in the style of Caravaggio, dramatic tenebrism, stark light out of black, gritty realism"),
    ("da_vinci", "Da Vinci", "Famous artists", "in the style of Leonardo da Vinci, sfumato, soft smoky modelling, Renaissance calm"),
    ("botticelli", "Botticelli", "Famous artists", "in the style of Sandro Botticelli, graceful linear figures, pale tempera, flowing drapery"),
    ("turner", "Turner", "Famous artists", "in the style of J. M. W. Turner, luminous atmospheric light, swirling mist, golden haze"),
    ("sargent", "Sargent", "Famous artists", "in the style of John Singer Sargent, bravura brushwork, elegant portraiture, confident loose strokes"),
    ("degas", "Degas", "Famous artists", "in the style of Edgar Degas, pastel strokes, off-centre viewpoint, soft studio light"),
    ("renoir", "Renoir", "Famous artists", "in the style of Pierre-Auguste Renoir, warm feathery brushwork, rosy dappled light"),
    ("cezanne", "Cézanne", "Famous artists", "in the style of Paul Cézanne, constructive brushstrokes, geometric planes, earthy palette"),
    ("gauguin", "Gauguin", "Famous artists", "in the style of Paul Gauguin, flat bold colour areas, dark outlines, tropical palette"),
    ("lautrec", "Toulouse-Lautrec", "Famous artists", "in the style of Henri de Toulouse-Lautrec, poster-like lines, cabaret colour, sketchy energy"),
    ("schiele", "Schiele", "Famous artists", "in the style of Egon Schiele, angular contorted figures, nervous contour lines, muted tones"),
    ("picasso", "Picasso", "Famous artists", "in the style of Pablo Picasso, cubist fragmented faces, several viewpoints at once"),
    ("matisse", "Matisse", "Famous artists", "in the style of Henri Matisse, fauvist pure colour, simplified forms, decorative patterns"),
    ("kandinsky", "Kandinsky", "Famous artists", "in the style of Wassily Kandinsky, abstract geometric shapes, vibrant colour rhythms"),
    ("mondrian", "Mondrian", "Famous artists", "in the style of Piet Mondrian, primary-colour grid, thick black lines, white planes"),
    ("dali", "Dalí", "Famous artists", "in the style of Salvador Dalí, melting surreal dreamscape, long shadows, precise rendering"),
    ("magritte", "Magritte", "Famous artists", "in the style of René Magritte, deadpan surrealism, clean sky blues, impossible juxtapositions"),
    ("kahlo", "Frida Kahlo", "Famous artists", "in the style of Frida Kahlo, folk-art portrait, flowers and foliage, vivid Mexican colour"),
    ("hopper", "Hopper", "Famous artists", "in the style of Edward Hopper, quiet lonely scenes, flat light, strong geometric shadows"),
    ("okeeffe", "O'Keeffe", "Famous artists", "in the style of Georgia O'Keeffe, magnified organic forms, smooth gradients, desert colours"),
    ("rockwell", "Rockwell", "Famous artists", "in the style of Norman Rockwell, warm narrative Americana illustration, detailed realism, gentle humour"),
    ("warhol", "Warhol", "Famous artists", "in the style of Andy Warhol, silkscreen pop portrait, flat neon colour blocks"),
    ("lichtenstein", "Lichtenstein", "Famous artists", "in the style of Roy Lichtenstein, comic-panel pop art, Ben-Day dots, bold outlines"),
    ("haring", "Keith Haring", "Famous artists", "in the style of Keith Haring, bold outlined dancing figures, energetic lines, flat bright colour"),
    ("basquiat", "Basquiat", "Famous artists", "in the style of Jean-Michel Basquiat, raw neo-expressionist marks, crowns, scrawled text"),
    ("hiroshige", "Hiroshige", "Famous artists", "in the style of Utagawa Hiroshige, woodblock landscape, gradient skies, slanting rain lines"),
    ("bosch", "Bosch", "Famous artists", "in the style of Hieronymus Bosch, teeming fantastical scene, strange creatures, minute detail"),
    ("bruegel", "Bruegel", "Famous artists", "in the style of Pieter Bruegel the Elder, crowded village scene, high viewpoint, earthy tones"),
    ("durer", "Dürer", "Famous artists", "in the style of Albrecht Dürer, fine engraving, dense precise hatching"),
    ("goya", "Goya", "Famous artists", "in the style of Francisco Goya, dark dramatic brushwork, brooding shadows"),
    ("waterhouse", "Waterhouse", "Famous artists", "in the style of John William Waterhouse, dreamy Pre-Raphaelite mythology, lush detail, jewel tones"),
    ("munch", "Munch", "Famous artists", "in the style of Edvard Munch, anguished swirling lines, expressive lurid colour"),
    ("seurat", "Seurat", "Famous artists", "in the style of Georges Seurat, pointillist dots, calm luminous afternoon light"),
    ("modigliani", "Modigliani", "Famous artists", "in the style of Amedeo Modigliani, elongated face and neck, almond eyes, warm ochres"),
    ("lempicka", "Lempicka", "Famous artists", "in the style of Tamara de Lempicka, art deco portrait, glossy metallic forms, bold geometry"),
    ("beardsley", "Beardsley", "Famous artists", "in the style of Aubrey Beardsley, black-and-white ink, elegant decadent lines, flat patterns"),
    ("rackham", "Rackham", "Famous artists", "in the style of Arthur Rackham, fairy-tale ink and wash, gnarled trees, muted sepia"),
    ("dore", "Doré", "Famous artists", "in the style of Gustave Doré, dramatic engraving, epic scale, dense hatching"),
    ("frazetta", "Frazetta", "Famous artists", "in the style of Frank Frazetta, muscular fantasy oil painting, dynamic action, dark background"),
    ("moebius", "Moebius", "Famous artists", "in the style of Moebius, clean ligne-claire science fiction, vast pastel desert vistas"),
    ("beksinski", "Beksiński", "Famous artists", "in the style of Zdzisław Beksiński, dystopian surreal decay, bone and fog, apocalyptic gothic"),
    ("giger", "Giger", "Famous artists", "in the style of H. R. Giger, biomechanical forms, airbrushed monochrome, alien flesh and machinery"),
    ("escher", "Escher", "Famous artists", "in the style of M. C. Escher, impossible geometry, tessellations, black-and-white lithograph"),
)
# Lighting: (id, what its card says, its kind, the words the prompt gets).
LIGHT_KINDS = ("Natural", "Studio", "Night & artificial", "Mood & effects")
LIGHTS = (
    ("window", "Soft window", "Natural", "soft window light from one side, gentle shadows"),
    ("golden_hour", "Golden hour", "Natural", "warm low golden-hour sunlight, long shadows"),
    ("sunset_backlight", "Sunset backlight", "Natural", "low sun directly behind, glowing warm halo and lens flare"),
    ("blue_hour", "Blue hour", "Natural", "cool blue-hour twilight, the first streetlights coming on"),
    ("overcast", "Overcast", "Natural", "soft even overcast daylight, no hard shadows"),
    ("noon", "Hard noon sun", "Natural", "hard midday sun straight above, crisp dark shadows"),
    ("dappled", "Dappled leaves", "Natural", "dappled sunlight through leaves, patches of light and shade"),
    ("foggy", "Fog", "Natural", "diffused light in thick fog, soft low contrast, fading background"),
    ("snow_bounce", "Snow bounce", "Natural", "bright cool light bouncing up from snow, clean and airy"),
    ("storm", "Stormy", "Natural", "dark stormy sky, dramatic break of light through the clouds"),
    ("moonlight", "Moonlight", "Natural", "cold pale moonlight at night, deep blue shadows"),
    ("studio", "Studio softbox", "Studio", "clean studio softbox lighting, plain backdrop"),
    ("high_key", "High key", "Studio", "bright high-key lighting, white background, almost no shadows"),
    ("low_key", "Low key", "Studio", "low-key lighting, mostly darkness, a single pool of light"),
    ("rembrandt", "Rembrandt", "Studio", "Rembrandt lighting, a small triangle of light on the shadowed cheek"),
    ("butterfly", "Butterfly", "Studio", "butterfly lighting from high in front, a small shadow under the nose, glamorous"),
    ("loop", "Loop", "Studio", "loop lighting, key light slightly to one side, soft modelling"),
    ("clamshell", "Clamshell beauty", "Studio", "clamshell beauty lighting, light above and fill below, flawless even skin"),
    ("split", "Split light", "Studio", "split lighting, half the face lit and half in shadow"),
    ("rim", "Rim light", "Studio", "strong backlight rimming the hair and shoulders in light"),
    ("ring_light", "Ring light", "Studio", "ring light straight on, circular catchlights in the eyes, shadowless"),
    ("gels", "Colour gels", "Studio", "two-colour gel lighting, red from one side and blue from the other"),
    ("silhouette", "Silhouette", "Studio", "silhouetted against a bright background, the figure dark"),
    ("neon", "Neon", "Night & artificial", "coloured neon light, magenta and cyan glow"),
    ("candle", "Candlelight", "Night & artificial", "warm flickering candlelight in darkness"),
    ("firelight", "Firelight", "Night & artificial", "orange firelight from a campfire, dancing shadows"),
    ("tungsten", "Warm lamps", "Night & artificial", "warm tungsten lamps in a dim room at night, cosy pools of light"),
    ("fluorescent", "Fluorescent", "Night & artificial", "flat greenish fluorescent overhead light, institutional feel"),
    ("sodium", "Sodium streetlight", "Night & artificial", "orange sodium streetlight at night, deep shadows around"),
    ("screen_glow", "Screen glow", "Night & artificial", "lit only by the cool blue glow of a screen in a dark room"),
    ("bare_bulb", "Bare bulb", "Night & artificial", "a single bare bulb overhead, harsh shadows, darkness around"),
    ("club", "Club lights", "Night & artificial", "nightclub lighting, coloured spotlights and strobe, haze"),
    ("headlights", "Headlights", "Night & artificial", "lit by car headlights at night, hard white beams"),
    ("god_rays", "Light rays", "Mood & effects", "volumetric light rays through haze"),
    ("blinds", "Window blinds", "Mood & effects", "hard light through venetian blinds, striped shadows"),
    ("spotlight", "Stage spotlight", "Mood & effects", "a single hard stage spotlight from above, black around"),
    ("underwater", "Underwater caustics", "Mood & effects", "rippling underwater caustic light patterns, blue-green tint"),
    ("projector", "Projected pattern", "Mood & effects", "a projector casting colourful patterns and light across the scene"),
    ("bioluminescent", "Bioluminescent", "Mood & effects", "soft bioluminescent glow in the dark, teal and violet"),
    ("dreamy_glow", "Dreamy glow", "Mood & effects", "soft dreamy bloom, glowing highlights, hazy diffusion"),
)
# Lens & focus: (id, what its card says, its kind, the words the prompt gets). Not framing: two close-ups through a 24mm
# and an 85mm look nothing alike.
LENS_KINDS = ("Focal length", "Focus & glass")
LENSES = (
    ("fisheye", "Fisheye", "Focal length", "fisheye lens, strongly curved barrel distortion, a very wide rounded view"),
    ("ultra_wide", "Ultra wide 14mm", "Focal length", "14mm ultra-wide lens, exaggerated perspective, stretched edges"),
    ("wide_24", "Wide 24mm", "Focal length", "24mm wide-angle lens, close and immersive, the setting wrapping around"),
    ("lens_35", "35mm", "Focal length", "35mm lens, natural reportage perspective, the setting in view"),
    ("normal_50", "Normal 50mm", "Focal length", "50mm lens, natural perspective close to the human eye"),
    ("lens_85", "Portrait 85mm", "Focal length", "85mm portrait lens, flattering compression, the background softly blurred"),
    ("telephoto", "Telephoto 200mm", "Focal length", "200mm telephoto lens, compressed perspective, the background stacked close behind"),
    ("macro", "Macro", "Focal length", "macro lens, extreme close focus on fine detail, paper-thin depth of field"),
    ("shallow", "Shallow focus", "Focus & glass", "wide-open aperture at f/1.2, razor-thin focus, creamy background bokeh"),
    ("deep_focus", "Deep focus", "Focus & glass", "deep focus at f/16, everything sharp from foreground to background"),
    ("anamorphic", "Anamorphic", "Focus & glass", "anamorphic lens, oval bokeh, horizontal blue lens flares, wide cinematic feel"),
    ("soft_focus", "Soft focus", "Focus & glass", "soft-focus diffusion filter, glowing highlights, a gentle dreamy haze"),
    ("vintage_glass", "Vintage glass", "Focus & glass", "vintage lens, swirling bokeh, soft corners, lower contrast"),
    ("tilt_shift_lens", "Tilt-shift", "Focus & glass", "tilt-shift lens, a narrow slanted plane of focus, the rest blurred"),
    ("split_diopter", "Split diopter", "Focus & glass", "split-diopter shot, something near and something far both sharp at once"),
)
# The other steps: (id, what its card says, the words the prompt gets).
# Subject: what the picture is of, the first step. Its words tell the kind of picture; it leaves out the steps that
# don't fit it (framing is how much of a figure shows), and its samples use its own subject where they're made
# (scripts/make_visual_samples.py --subject). (id, what its card says, the words the prompt gets, its sample's subject,
# its samples' framing, the steps it leaves out.)
SUBJECTS = (
    ("person", "Person", "a person as the main subject", None, None, ()),
    ("character", "Character", "a stylised character as the main subject, full of personality",
     "a fantasy adventurer in a hooded green cloak with a leather satchel, standing on a forest path", None, ()),
    ("two_people", "Two people", "two people together as the subject",
     "two people standing close together on a quiet city street, one in a charcoal coat and one in a camel trench coat",
     "Half-body shot of both, from the waist up", ()),
    ("animal", "Animal", "an animal as the main subject", "a red fox sitting in tall autumn grass", "The whole animal in view", ("framing",)),
    ("creature", "Creature", "a fantastical creature as the main subject", "a small green dragon perched on a mossy rock",
     "The whole creature in view", ("framing",)),
    ("landscape", "Landscape", "a landscape scene, the land and sky the subject",
     "a mountain valley with a winding river, pine forest and distant snowy peaks", "Wide view", ("framing",)),
    ("city", "City & architecture", "architecture and the city as the subject",
     "an old-town street of tall stone buildings with a clock tower at the end", "Wide view down the street", ("framing",)),
    ("interior", "Interior", "an interior space as the subject",
     "a cosy living room with a green sofa, bookshelves, plants and a large window", "Wide view of the room", ("framing",)),
    ("object", "Object & product", "a single object as the subject, with product-shot clarity",
     "a vintage leather-bound camera on a wooden table", "Close view of the object", ("framing",)),
    ("food", "Food & drink", "food and drink as the subject",
     "a steaming bowl of ramen with a soft egg, spring onions and chopsticks", "Close view of the dish", ("framing",)),
    ("vehicle", "Vehicle", "a vehicle as the main subject", "a classic red sports car parked on a coastal road",
     "The whole vehicle in view", ("framing",)),
    ("space", "Space & sci-fi", "space and science fiction as the subject",
     "a sleek spaceship drifting above a ringed planet, stars behind", "Wide view", ("framing",)),
    ("abstract", "Abstract & wallpaper", "abstract artwork, no figures or recognisable objects, only shape, colour and texture",
     "abstract flowing shapes and ribbons of colour", "Filling the whole frame", ("framing", "angle", "lens")),
    ("pattern", "Pattern & texture", "a seamless repeating pattern, evenly spread, no single focal point",
     "a seamless repeating pattern of leaves and flowers", "Filling the whole frame, flat and even",
     ("framing", "angle", "lens", "composition")),
)
DEFAULT_SUBJECT = "person"
SUBJECT_OF = {id_: (sample or SUBJECT, framing or NEUTRAL_FRAMING) for id_, _, _, sample, framing, _ in SUBJECTS}
SKIPS = {id_: skips for id_, *_, skips in SUBJECTS}
# Theme: the world it's in, or the aesthetic it lives by: its setting, what's worn and the air of it, whatever the style
# it's made in. (id, what its card says, its kind, the words the prompt gets.) Up to two, together.
THEME_KINDS = ("Worlds & genres", "Futures & punk", "Dark & strange", "Aesthetics", "Places & eras", "Nature & elements",
               "Pop & subculture")
THEMES = (
    ("sci_fi", "Sci-fi", "Worlds & genres", "science-fiction world, sleek technology, clean futuristic architecture, glowing interfaces"),
    ("space_opera", "Space opera", "Worlds & genres", "space-opera world, starships and alien skies, grand interstellar adventure"),
    ("fantasy", "Fantasy", "Worlds & genres", "fantasy world, enchanted forests, castles and quiet magic in the air"),
    ("high_fantasy", "High fantasy", "Worlds & genres", "high-fantasy world, ornate armour and robes, soaring spires, epic scale"),
    ("fairytale", "Fairytale", "Worlds & genres", "fairytale world, storybook cottages, enchanted woods, gentle wonder"),
    ("mythic", "Mythic", "Worlds & genres", "mythic world of gods and legends, ancient temples, divine light"),
    ("western", "Western", "Worlds & genres", "Wild West world, dusty frontier town, leather and denim, wide desert sky"),
    ("noir_world", "Hard-boiled noir", "Worlds & genres", "hard-boiled noir world, rain-wet city at night, trench coats and cigarette smoke"),
    ("superhero", "Superhero", "Worlds & genres", "superhero world, bold costumes, city skyline, heroic stakes"),
    ("post_apocalyptic", "Post-apocalyptic", "Worlds & genres", "post-apocalyptic world, overgrown ruins, scavenged gear, dust and silence"),
    ("dystopian", "Dystopian", "Worlds & genres", "dystopian world, oppressive concrete megastructures, surveillance, grey uniforms"),
    ("utopian", "Utopian", "Worlds & genres", "utopian world, bright clean cities woven with gardens, calm and harmony"),
    ("pirate", "Pirate", "Worlds & genres", "pirate world, tall ships and treasure, tricorn hats, salt-crusted rigging"),
    ("heist", "Heist", "Worlds & genres", "slick heist-thriller world, vaults and laser grids, sharp suits"),
    ("spy", "Spy thriller", "Worlds & genres", "Cold War spy-thriller world, rainy embassies, trench coats, secret dossiers"),
    ("military", "Military", "Worlds & genres", "modern military world, tactical gear, armoured vehicles, dust and radio chatter"),
    ("sword_sorcery", "Sword and sorcery", "Worlds & genres", "sword-and-sorcery world, barbarian warriors, sorcerers, savage ruins"),
    ("isekai", "Isekai", "Worlds & genres", "isekai fantasy world, adventurers' guild, RPG gear, floating status windows"),
    ("urban_fantasy", "Urban fantasy", "Worlds & genres", "urban-fantasy world, magic hidden in a modern city, glowing runes on brick"),
    ("mecha_world", "Mecha", "Worlds & genres", "giant-mecha world, towering robots, hangars and pilot suits"),
    ("alien_world", "Alien planet", "Worlds & genres", "alien planet, strange flora, twin suns, otherworldly rock"),
    ("cyberpunk_theme", "Cyberpunk", "Futures & punk", "cyberpunk world, neon megacity, street tech and implants, rain and holograms"),
    ("steampunk_theme", "Steampunk", "Futures & punk", "steampunk world, brass machinery and airships, Victorian dress with goggles"),
    ("solarpunk_theme", "Solarpunk", "Futures & punk", "solarpunk world, green rooftops and solar sails, hopeful eco-technology"),
    ("dieselpunk", "Dieselpunk", "Futures & punk", "dieselpunk world, riveted steel and smokestacks, 1940s styling, heavy machines"),
    ("biopunk", "Biopunk", "Futures & punk", "biopunk world, living organic technology, labs and glowing growths"),
    ("atompunk", "Atompunk", "Futures & punk", "atompunk world, 1950s atomic-age optimism, chrome rockets and space-age curves"),
    ("retro_futurism", "Retro-futurism", "Futures & punk", "retro-futurist world, the future as imagined in the 1960s, bubble domes and monorails"),
    ("cassette_futurism", "Cassette futurism", "Futures & punk", "cassette-futurist world, chunky analog consoles, CRT screens, beige hardware"),
    ("afrofuturism", "Afrofuturism", "Futures & punk", "Afrofuturist world, advanced technology woven with African patterns and regal style"),
    ("lunarpunk", "Lunarpunk", "Futures & punk", "lunarpunk world, night-time eco-futurism, bioluminescent gardens, moonlit mysticism"),
    ("clockpunk", "Clockpunk", "Futures & punk", "clockpunk world, Renaissance clockwork machines, gears of wood and bronze"),
    ("nanopunk", "Nanopunk", "Futures & punk", "nanopunk world, shimmering nanotech swarms, sleek liquid metal"),
    ("synthwave_future", "Synthwave future", "Futures & punk", "synthwave future, neon grid horizon, chrome cars, endless sunset"),
    ("gothic", "Gothic", "Dark & strange", "gothic world, cathedrals and candlelit halls, black lace and velvet"),
    ("horror", "Horror", "Dark & strange", "horror atmosphere, something wrong in the shadows, dread and decay"),
    ("cosmic_horror", "Cosmic horror", "Dark & strange", "cosmic-horror world, vast incomprehensible things beyond the sky, creeping madness"),
    ("dark_fantasy_theme", "Dark fantasy", "Dark & strange", "dark-fantasy world, cursed lands, grim armour, ominous ruins"),
    ("grimdark", "Grimdark", "Dark & strange", "grimdark world, endless war, mud and iron, bleak and brutal"),
    ("liminal", "Liminal space", "Dark & strange", "liminal space, empty transitional places, eerie fluorescent stillness"),
    ("occult", "Occult", "Dark & strange", "occult world, ritual candles, sigils and old grimoires, secret rites"),
    ("southern_gothic", "Southern gothic", "Dark & strange", "Southern-gothic world, decaying mansions, Spanish moss, humid unease"),
    ("vampire", "Vampire", "Dark & strange", "vampire gothic, moonlit castle, crimson velvet, pale candlelight"),
    ("witchy", "Witchy", "Dark & strange", "witchy world, drying herbs, cauldrons, crescent moons and crystals"),
    ("haunted", "Haunted", "Dark & strange", "haunted house, dust sheets over furniture, ghostly cold light"),
    ("weirdcore", "Weirdcore", "Dark & strange", "weirdcore, uncanny low-resolution nostalgia, odd empty places, unsettling calm"),
    ("dark_carnival", "Dark carnival", "Dark & strange", "creepy carnival, faded circus tents, flickering bulbs, eerie music in the air"),
    ("abyssal", "Abyssal", "Dark & strange", "deep-sea abyss, crushing darkness, strange bioluminescent things"),
    ("ethereal", "Ethereal", "Aesthetics", "ethereal aesthetic, weightless and luminous, soft veils of light, otherworldly grace"),
    ("dreamlike", "Dreamlike", "Aesthetics", "dreamlike aesthetic, soft impossible scenery, floating details, gentle unreality"),
    ("minimalist", "Minimalist", "Aesthetics", "minimalist aesthetic, few elements, clean lines, calm empty space"),
    ("maximalist", "Maximalist", "Aesthetics", "maximalist aesthetic, layered patterns, rich colour, every surface full"),
    ("cottagecore", "Cottagecore", "Aesthetics", "cottagecore aesthetic, rustic cottage, wildflowers, linen and baking bread"),
    ("fairycore", "Fairycore", "Aesthetics", "fairycore aesthetic, mossy glades, mushrooms, iridescent wings and dewdrops"),
    ("dark_academia", "Dark academia", "Aesthetics", "dark-academia aesthetic, old libraries, tweed and wool, candlelit study"),
    ("light_academia", "Light academia", "Aesthetics", "light-academia aesthetic, sunlit libraries, cream linen, poetry and old books"),
    ("old_money", "Old money", "Aesthetics", "old-money aesthetic, understated luxury, country estates, tailored neutrals"),
    ("urban_street", "Streetwear", "Aesthetics", "urban streetwear aesthetic, graffiti walls, sneakers and hoodies, city energy"),
    ("celestial", "Celestial", "Aesthetics", "celestial aesthetic, stars and moons, deep night blues, shimmering gold"),
    ("botanical", "Botanical", "Aesthetics", "botanical aesthetic, lush plants and flowers everywhere, greenhouse light"),
    ("nautical", "Nautical", "Aesthetics", "nautical aesthetic, sea air, ropes and sails, navy and white"),
    ("industrial", "Industrial", "Aesthetics", "industrial aesthetic, raw brick and steel, exposed pipes, warehouse light"),
    ("brutalist", "Brutalist", "Aesthetics", "brutalist aesthetic, massive raw concrete, stark geometric forms"),
    ("zen", "Zen", "Aesthetics", "zen aesthetic, raked gravel, bamboo and stone, quiet balance"),
    ("dreamcore", "Dreamcore", "Aesthetics", "dreamcore aesthetic, hazy pastel nostalgia, surreal half-remembered places"),
    ("boho", "Boho", "Aesthetics", "bohemian aesthetic, macramé and rugs, sun-faded textiles, plants and incense"),
    ("scandi", "Scandi hygge", "Aesthetics", "Scandinavian hygge aesthetic, pale wood, wool throws, candles and calm"),
    ("opulent", "Opulent", "Aesthetics", "opulent luxury aesthetic, marble and gold, couture, glittering chandeliers"),
    ("coastal", "Coastal summer", "Aesthetics", "coastal summer aesthetic, whitewashed walls, linen, sea breeze"),
    ("wabi_sabi", "Wabi-sabi", "Aesthetics", "wabi-sabi aesthetic, imperfect handmade textures, quiet weathered beauty"),
    ("y2k_theme", "Y2K pop", "Aesthetics", "Y2K pop aesthetic, glitter and metallics, baby pink, butterfly clips, flip phones"),
    ("monochrome_world", "Monochrome", "Aesthetics", "monochrome aesthetic, a world in one colour family, tone on tone"),
    ("ancient_egypt", "Ancient Egypt", "Places & eras", "ancient Egypt, sandstone temples, gold and lapis jewellery, linen robes"),
    ("antiquity", "Classical antiquity", "Places & eras", "classical Greece and Rome, marble columns, togas and laurel wreaths"),
    ("medieval", "Medieval", "Places & eras", "medieval world, stone castles, wool and leather clothing, torchlight"),
    ("viking", "Viking", "Places & eras", "Viking age, longships and fjords, furs, braids and carved wood"),
    ("feudal_japan", "Feudal Japan", "Places & eras", "feudal Japan, wooden temples, kimono and armour, cherry blossoms"),
    ("renaissance_court", "Renaissance court", "Places & eras", "Renaissance court, frescoed palaces, velvet and brocade, candlelight"),
    ("victorian", "Victorian", "Places & eras", "Victorian era, gaslit streets, corsets and top hats, ornate interiors"),
    ("roaring_twenties", "Roaring twenties", "Places & eras", "1920s jazz age, art deco ballrooms, beaded flapper dresses, champagne"),
    ("fifties_americana", "50s Americana", "Places & eras", "1950s Americana, diners and chrome cars, pastel colours, rock 'n' roll"),
    ("eighties", "80s retro", "Places & eras", "1980s retro, neon signs, big hair and shoulder pads, arcade glow"),
    ("nineties_grunge", "90s grunge", "Places & eras", "1990s grunge, flannel and band tees, messy rooms, film-camera grit"),
    ("prehistoric", "Prehistoric", "Places & eras", "prehistoric Stone Age, furs, cave fires, mammoths on the plain"),
    ("mesoamerican", "Mesoamerican", "Places & eras", "ancient Mesoamerica, stepped pyramids, jade and feathers, jungle stone"),
    ("arabian_nights", "Arabian Nights", "Places & eras", "Arabian Nights, domed palaces, brass lanterns, silk and spice markets"),
    ("belle_epoque", "Belle Époque", "Places & eras", "Belle Époque Paris, gaslit boulevards, cafés, elegant gowns and parasols"),
    ("forties", "1940s wartime", "Places & eras", "1940s wartime, victory rolls, tailored uniforms, swing-band dance halls"),
    ("sixties_mod", "60s mod", "Places & eras", "1960s mod, op-art patterns, mini dresses, scooters and bold geometry"),
    ("seventies_disco", "70s disco", "Places & eras", "1970s disco, mirror balls, sequins and flares, glowing dance floors"),
    ("underwater_world", "Underwater", "Nature & elements", "underwater world, coral and drifting light, bubbles, floating hair and fabric"),
    ("arctic", "Arctic", "Nature & elements", "arctic world, ice and snowfields, furs, pale blue cold"),
    ("desert_world", "Desert", "Nature & elements", "desert world, rolling dunes, wind-blown robes, blazing sun"),
    ("jungle", "Jungle", "Nature & elements", "jungle world, dense green canopy, vines, humid misty light"),
    ("volcanic", "Volcanic", "Nature & elements", "volcanic world, black rock, rivers of lava, ash in the air"),
    ("sky_islands", "Sky islands", "Nature & elements", "floating islands in the sky, waterfalls into clouds, endless air"),
    ("crystal_caves", "Crystal caves", "Nature & elements", "glowing crystal caves, prismatic light, quiet underground wonder"),
    ("rock_concert", "Rock concert", "Pop & subculture", "rock-concert world, stage lights and smoke, leather and sweat, roaring crowd"),
    ("rave", "Rave", "Pop & subculture", "rave world, lasers and strobes, neon body paint, pounding bass"),
    ("skate", "Skate", "Pop & subculture", "skate culture, concrete ramps, worn sneakers, sun-bleached streets"),
    ("hip_hop", "90s hip-hop", "Pop & subculture", "1990s hip-hop, gold chains, boomboxes, brick walls and block parties"),
    ("gamer", "Gamer", "Pop & subculture", "gaming den, RGB lights, headsets and glowing monitors"),
    ("festival", "Music festival", "Pop & subculture", "music festival, flower crowns, dusty fields, golden-hour stages"),
)
# Mood: what it feels like, said as what shows it (the light, the air, the colour), so a model can draw it.
MOODS = (
    ("serene", "Serene", "serene and calm mood, gentle stillness, soft quiet atmosphere"),
    ("joyful", "Joyful", "joyful upbeat mood, bright warm atmosphere, a sense of lightness"),
    ("romantic", "Romantic", "romantic mood, warm soft glow, intimate and tender atmosphere"),
    ("nostalgic", "Nostalgic", "nostalgic mood, faded warm tones, a wistful remembered feel"),
    ("melancholic", "Melancholic", "melancholic mood, muted cool tones, quiet and sombre"),
    ("lonely", "Lonely", "lonely mood, isolation, empty surroundings, cool distant atmosphere"),
    ("dreamy", "Dreamy", "dreamy ethereal mood, soft haze, floating and unreal"),
    ("whimsical", "Whimsical", "whimsical playful mood, bright and charming, a touch of magic"),
    ("mysterious", "Mysterious", "mysterious mood, deep shadows, things half hidden, quiet intrigue"),
    ("tense", "Tense", "tense suspenseful mood, hard contrast, a sense that something is about to happen"),
    ("ominous", "Ominous", "dark ominous mood, heavy shadows, foreboding atmosphere"),
    ("eerie", "Eerie", "eerie unsettling mood, cold sickly light, an uncanny stillness"),
    ("dramatic", "Epic", "epic dramatic mood, grand scale, heroic and powerful atmosphere"),
    ("energetic", "Energetic", "energetic vibrant mood, bold colour, movement and excitement"),
    ("cosy", "Cosy", "cosy snug mood, warm lamplight, soft textures, a safe tucked-in feeling"),
    ("hopeful", "Hopeful", "hopeful uplifting mood, first light breaking through, fresh and open"),
    ("elegant", "Elegant", "elegant refined mood, poised and graceful, understated luxury"),
    ("powerful", "Powerful", "powerful confident mood, strong stance, bold contrast, commanding presence"),
    ("gritty", "Gritty", "gritty raw mood, rough textures, grime and grain, harsh honest light"),
    ("chaotic", "Chaotic", "chaotic frenzied mood, clutter and movement, clashing colour"),
    ("surreal", "Surreal", "surreal dreamlike mood, uncanny details, logic slightly off"),
    ("gloomy", "Gloomy", "gloomy overcast mood, grey wet air, heavy and subdued"),
    ("festive", "Festive", "festive celebratory mood, sparkling lights, warm colour, joyful bustle"),
)
# Composition: where things sit in the frame, where framing is how close the camera is.
COMPOSITIONS = (
    ("thirds", "Rule of thirds", "rule-of-thirds composition, the subject off-centre on a third line"),
    ("centred", "Centred", "centred composition, the subject in the middle of the frame"),
    ("symmetry", "Symmetry", "strictly symmetrical composition, the scene mirrored left and right"),
    ("leading_lines", "Leading lines", "leading lines in the setting drawing the eye to the subject"),
    ("negative_space", "Negative space", "minimal composition with generous negative space, the subject small to one side"),
    ("frame_in_frame", "Frame in a frame", "seen through a doorway or window, a frame within the frame"),
    ("foreground", "Layered foreground", "blurred objects in the foreground, layered depth from front to back"),
    ("diagonal", "Diagonal", "dynamic diagonal composition, strong lines crossing the frame"),
    ("low_horizon", "Low horizon", "low horizon line, a large expanse of sky above"),
    ("fill_frame", "Fill the frame", "tightly filled frame, the subject cropped at the edges, no empty space"),
    ("reflection", "Reflection", "composed around a reflection in a mirror, window or water"),
    ("edge", "Edge of frame", "unconventional composition, the subject at the very edge of the frame"),
    ("golden_spiral", "Golden spiral", "golden-ratio spiral composition, the eye drawn round into the subject"),
    ("triangle", "Triangle", "triangular composition, the main shapes forming a stable triangle"),
    ("s_curve", "S-curve", "S-curve composition, a winding line leading through the frame"),
    ("repetition", "Repetition", "repeating shapes and rhythm across the frame"),
    ("pattern_break", "Pattern break", "a strong repeating pattern with the subject breaking it"),
    ("rule_of_odds", "Rule of odds", "an odd number of main elements, grouped in threes"),
    ("vanishing_point", "Vanishing point", "one-point perspective, lines converging to a vanishing point behind the subject"),
    ("lead_room", "Lead room", "lead room, the subject facing into open space in the frame"),
    ("flat_lay", "Flat lay", "top-down flat lay, things arranged neatly on a surface"),
    ("split_half", "Split in two", "split composition, two contrasting halves of the frame"),
)
FRAMINGS = (
    ("extreme_close_up", "Extreme close-up", "extreme close-up on the eyes and face"),
    ("close_up", "Close-up", "close-up of the head and face"),
    ("medium_close_up", "Medium close-up", "medium close-up, from the chest up"),
    ("head_shoulders", "Head and shoulders", "head-and-shoulders shot"),
    ("half_body", "Half body", "half-body shot, from the waist up"),
    ("cowboy", "Cowboy shot", "cowboy shot, from mid-thigh up"),
    ("three_quarter", "Three-quarter", "three-quarter shot, from the knees up"),
    ("lower_body", "Lower body", "lower-body shot, from the waist down"),
    ("detail", "Detail", "detail shot, a single part such as the hands or a texture filling the frame"),
    ("full_body", "Full body", "full-body shot, head to toe"),
    ("wide", "Wide", "wide shot, the subject small in the setting around them"),
    ("extreme_wide", "Extreme wide", "extreme wide establishing shot, a tiny figure in a vast scene"),
)
# Camera angle: (id, what its card says, its kind, the words the prompt gets). One of how high the camera is (an extreme
# angle is one of those) and one of which way the subject faces it, together (ONE_PER_KIND, SAME_SLOT).
ANGLE_KINDS = ("Height", "Extreme", "Facing")
ANGLES = (
    ("eye_level", "Eye level", "Height", "camera at eye level, looking straight on"),
    ("low", "Low angle", "Height", "low-angle shot, the camera below looking up"),
    ("high", "High angle", "Height", "high-angle shot, the camera above looking down"),
    ("hip_level", "Hip level", "Height", "camera at hip level, a grounded documentary feel"),
    ("overhead", "Overhead", "Height", "overhead bird's-eye view, straight down from above"),
    ("aerial", "Aerial", "Height", "aerial view from far above, the scene laid out below"),
    ("pov", "First person", "Height", "first-person point of view, seen through the viewer's own eyes"),
    ("dutch", "Dutch tilt", "Height", "Dutch angle, the camera tilted so the horizon slants"),
    ("worms_eye", "Worm's eye", "Extreme", "worm's-eye view from ground level, looking steeply up"),
    ("ground_up", "Ground looking up", "Extreme", "camera lying on the ground looking straight up, the subject towering overhead against the sky"),
    ("ankle", "Ankle height", "Extreme", "extreme low angle from ankle height, the subject looming large, strong perspective"),
    ("straight_down_close", "Straight down, close", "Extreme", "extreme high angle straight down from just above, the subject foreshortened"),
    ("glass_floor", "Through the floor", "Extreme", "seen from directly below through a glass floor, looking straight up"),
    ("upside_down", "Upside down", "Extreme", "upside-down inverted view, the scene hanging from the top of the frame"),
    ("pov_down", "Looking down, first person", "Extreme", "first-person view looking down at the viewer's own body and what is in front of it"),
    ("extreme_dutch", "Extreme tilt", "Extreme", "extreme Dutch angle, the camera tilted steeply, disorienting"),
    ("extreme_wide_low", "Fisheye from below", "Extreme", "fisheye lens from just below, exaggerated looming perspective, curved edges"),
    ("front", "Front", "Facing", "seen from the front, facing the camera"),
    ("three_quarter_front", "Three-quarter front", "Facing", "three-quarter view from the front, turned slightly away"),
    ("profile", "Side profile", "Facing", "seen from the side, in profile"),
    ("three_quarter_back", "Three-quarter back", "Facing", "three-quarter view from behind"),
    ("behind", "From behind", "Facing", "seen from behind, back to the camera"),
    ("looking_back", "Looking back", "Facing", "seen from behind, looking back over the shoulder at the camera"),
    ("over_shoulder", "Over the shoulder", "Facing", "over-the-shoulder shot from behind the subject"),
)
# A film's camera movement: no sample picture, a still can't show it.
MOTIONS = (
    ("static", "Locked off", "static locked-off camera on a tripod"),
    ("push_in", "Slow push-in", "slow push-in towards the subject"),
    ("pull_back", "Pull back", "slow pull back revealing the setting"),
    ("pan", "Pan", "smooth horizontal pan following the action"),
    ("tracking", "Tracking", "tracking shot moving alongside the subject"),
    ("follow", "Follow", "camera following close behind the subject"),
    ("orbit", "Orbit", "camera orbiting slowly around the subject"),
    ("crane_up", "Crane up", "crane shot rising up and away"),
    ("handheld", "Handheld", "handheld camera with natural shake"),
    ("drone", "Drone", "aerial drone shot gliding overhead"),
    ("dolly_zoom", "Dolly zoom", "dolly zoom, the background stretching while the subject stays the same size"),
)
# Each step: (its name in the form and flags, the wizard's heading, what the writer is told it is, its Variety chip
# (core.variety), which a Visual pick settles, or None, how many can be picked at once).
STEPS = (
    ("subject", "Subject", "kind of subject", None, 1),
    ("style", "Style", "style", "style", 3),
    ("theme", "Theme", "theme", None, 2),
    ("mood", "Mood", "mood", None, 1),
    # Light next to mood, which it carries most of; then the camera, from how much is in frame to where things sit.
    ("lighting", "Lighting", "lighting", "lighting", 1),
    ("framing", "Framing", "framing", "framing", 1),
    ("angle", "Camera angle", "camera angle", "camera", 2),
    ("lens", "Lens & focus", "lens and focus", None, 2),
    ("composition", "Composition", "composition", None, 1),
    ("motion", "Camera movement", "camera movement", None, 1),
)
# Its name in the wizard's indicator along the top, which scrolls sideways to the one shown.
SHORT = {"subject": "Subject", "style": "Style", "theme": "Theme", "mood": "Mood", "framing": "Frame", "angle": "Angle", "lens": "Lens", "composition": "Layout", "lighting": "Light",
         "motion": "Motion"}
# Only a film has camera movement.
SIDE_STEPS = {"image": ("subject", "style", "theme", "mood", "lighting", "framing", "angle", "lens", "composition"),
              "video": ("subject", "style", "theme", "mood", "lighting", "framing", "angle", "lens", "composition", "motion")}
CARDS = {
    "subject": {id_: (label, words) for id_, label, words, *_ in SUBJECTS},
    "style": {id_: (label, words) for id_, label, _, words in STYLES},
    "theme": {id_: (label, words) for id_, label, _, words in THEMES},
    "mood": {id_: (label, words) for id_, label, words in MOODS},
    "framing": {id_: (label, words) for id_, label, words in FRAMINGS},
    "angle": {id_: (label, words) for id_, label, _, words in ANGLES},
    "lens": {id_: (label, words) for id_, label, _, words in LENSES},
    "composition": {id_: (label, words) for id_, label, words in COMPOSITIONS},
    "lighting": {id_: (label, words) for id_, label, _, words in LIGHTS},
    "motion": {id_: (label, words) for id_, label, words in MOTIONS},
}
KIND_OF = {id_: kind for id_, _, kind, _ in STYLES}
# The steps whose cards come in kinds, each a folding header in the wizard: (the kinds in order, each card's kind).
STEP_KINDS = {"style": (KINDS, KIND_OF), "theme": (THEME_KINDS, {id_: kind for id_, _, kind, _ in THEMES}), "angle": (ANGLE_KINDS, {id_: kind for id_, _, kind, _ in ANGLES}), "lens": (LENS_KINDS, {id_: kind for id_, _, kind, _ in LENSES}),
              "lighting": (LIGHT_KINDS, {id_: kind for id_, _, kind, _ in LIGHTS})}
# The styles a photograph can be. Any other is drawn, painted or made, and a realism LoRA pulls it back towards a
# photo: the wizard dims those while one is on (REALISM_LORA, a pattern of its file name), still to be picked.
PHOTO_KINDS = ("Realistic", "Snapshot & amateur", "Photo", "Film")
REALISM_LORA = r"real"
# The samples are made with each model family's own workflow (scripts/make_visual_samples.py --workflow), each set in a
# folder of its own, panel/static/visuals/<family>/. The wizard shows the set of the workflow chosen, and this one's for
# a card the other has none of.
DEFAULT_SET = "krea2"
# The steps that take one card of each kind, together: a lens's focal length and how it focuses are two things, not a
# blend. Another of a kind already picked takes its place.
ONE_PER_KIND = ("lens", "angle")
# Kinds that are one choice together: an extreme angle is a height too, so it takes the place of one.
SAME_SLOT = {"Extreme": "Height"}
TOLD = {name: told for name, _, told, _, _ in STEPS}
MOST = {name: most for name, *_, most in STEPS}
ORDER = tuple(name for name, *_ in STEPS)


def picture_name(step, card, subject=None):
    """
    Its sample's file name in a set's folder: style-anime.webp with the person every sample shows, and
    style-anime~landscape.webp made with another subject (sample_prompt).
    """
    other = f"~{subject}" if subject and subject != DEFAULT_SUBJECT else ""
    return f"{step}-{card}{other}.webp"


def slot(step, card):
    """The choice a card of a one-of-each step (ONE_PER_KIND) fills: its kind, or the kind it stands in for."""
    kind = STEP_KINDS[step][1][card]
    return SAME_SLOT.get(kind, kind)


def form_names(step):
    """Its fields in the form, one a pick: visual_style, visual_style_2, visual_style_3."""
    return [f"visual_{step}"] + [f"visual_{step}_{n}" for n in range(2, MOST[step] + 1)]


def steps(side, sets=None):
    """
    The wizard's steps for the image or video side, as the page gets them: each its name, heading, chip, how many can be
    picked (most), its fields and its cards, a card {id, label, words, kind (where it has one), slot (a one-of-each
    step's), drawn (a style that isn't a photograph's), skips (a subject's steps it
    leaves out), made (its samples: {subject: the model families made for, DEFAULT_SET first})}; a step in kinds also
    its kinds, in order. sets: {family: the sample files made for it}.
    """
    sets = sets or {}
    families = sorted(sets, key=lambda family: (family != DEFAULT_SET, family))
    found = {}
    for family in families:
        for file in sets[family]:
            found.setdefault(file, []).append(family)
    out = []
    for name, heading, _, chip, most in STEPS:
        if name not in SIDE_STEPS[side]:
            continue
        kinds, kind_of = STEP_KINDS.get(name, ((), {}))
        cards = []
        for id_, (label, words) in CARDS[name].items():
            made = {subject: found[picture_name(name, id_, subject)] for subject in SKIPS
                    if picture_name(name, id_, subject) in found}
            cards.append({"id": id_, "label": label, "words": words, **({"kind": kind_of[id_]} if id_ in kind_of else {}),
                          **({"slot": slot(name, id_)} if name in ONE_PER_KIND else {}),
                          **({"drawn": True} if name == "style" and kind_of[id_] not in PHOTO_KINDS else {}),
                          **({"skips": list(SKIPS[id_])} if name == "subject" and SKIPS[id_] else {}),
                          **({"made": made} if made else {})})
        out.append({"name": name, "heading": heading, "short": SHORT[name], "chip": chip, "most": most, "fields": form_names(name),
                    **({"one_per_kind": True} if name in ONE_PER_KIND else {}),
                    "cards": cards, **({"kinds": list(kinds)} if kinds else {})})
    return out


def _ids(value):
    """A step's picks as a list, from a list, or one id, or ids joined by commas."""
    if isinstance(value, (list, tuple)):
        return [str(card) for card in value if card]
    return [card.strip() for card in str(value or "").split(",") if card.strip()]


def parse(values):
    """
    {step: [cards]} from --visual's STEP=ID values, a blend of styles as STEP=ID,ID, in step order. Raises ValueError
    for one it doesn't know, or more than its step takes.
    """
    chosen = {}
    for value in values or ():
        step, _, cards = str(value).partition("=")
        step = step.strip()
        if step not in CARDS:
            raise ValueError(f"'{step}' is not a Visual step: {', '.join(ORDER)}.")
        for card in _ids(cards):
            if card not in CARDS[step]:
                raise ValueError(f"'{card}' is not a {TOLD[step]} the Visual wizard has.")
            if card not in chosen.setdefault(step, []):
                chosen[step].append(card)
        if len(chosen.get(step, ())) > MOST[step]:
            raise ValueError(f"at most {MOST[step]} of {TOLD[step]}.")
        if _same_kind(step, chosen.get(step, ())):
            raise ValueError(f"one of each kind of {TOLD[step]}.")
    return {step: chosen[step] for step in ORDER if chosen.get(step)}


def _same_kind(step, cards):
    """True for a step that takes one of each kind (ONE_PER_KIND) given two of one."""
    if step not in ONE_PER_KIND:
        return False
    slots = [slot(step, card) for card in cards]
    return len(set(slots)) < len(slots)


def picked(chosen):
    """{step: [cards]} however it was given ({step: card} too), only the steps with a pick: nothing else goes on."""
    return {step: _ids(chosen[step]) for step in ORDER if chosen and _ids(chosen.get(step))}


# What an edit of a picture can take: a change to the whole picture's look. Its framing, angle, lens, layout and what
# it's of are the picture's own; an edit asked for them would redraw it as another (pipelines/image/planner.py
# _edit_rules keeps the composition and the subjects).
EDIT_STEPS = ("style", "theme", "mood", "lighting")


def for_edit(chosen):
    """The look an edit takes (EDIT_STEPS) of the one picked."""
    return {step: cards for step, cards in picked(chosen).items() if step in EDIT_STEPS}


def unvaried(vary, chosen):
    """
    The Variety chips still to vary once the look is chosen: one whose step is picked (a style, framing, angle or light)
    stays as picked, so the writer is never told both to vary it and to keep it.
    """
    settled = {chip for name, _, _, chip, _ in STEPS if chip and name in picked(chosen)}
    return [chip for chip in vary or () if chip not in settled]


def from_argv(argv):
    """{step: [cards]} from a run's arguments, {} without any. Ones it doesn't know are left out."""
    argv = list(argv or ())
    values = [argv[index + 1] for index, arg in enumerate(argv[:-1]) if arg == "--visual"]
    try:
        return parse(values)
    except ValueError:
        return {}


def flags_from_form(form, side):
    """
    (--visual flags, None) or (None, the problem) from the form's visual_<step> fields. A step left empty sends nothing,
    and so does one the subject leaves out.
    """
    flags = []
    subject = (form.get("visual_subject") or "").strip()
    for step in SIDE_STEPS[side]:
        if step in SKIPS.get(subject, ()):
            continue
        cards = []
        for name in form_names(step):
            card = (form.get(name) or "").strip()
            if not card or card in cards:
                continue
            if card not in CARDS[step]:
                return None, f"Unknown {TOLD[step]} in Visual."
            cards.append(card)
        if _same_kind(step, cards):
            return None, f"One of each kind of {TOLD[step]} in Visual."
        if cards:
            flags += ["--visual", f"{step}={','.join(cards)}"]
    return flags, None


def labels(chosen):
    """What a run's Visual says in its details: 'Film noir + Watercolour · Close-up'."""
    return " · ".join(" + ".join(CARDS[step][card][0] for card in cards) for step, cards in picked(chosen).items())


def _sentence(words):
    return words[:1].upper() + words[1:] + "."


def _words(step, cards):
    """What a step's picks say: one card's words, a blend of several styles, or one of each kind side by side."""
    said = [CARDS[step][card][1] for card in cards]
    if len(said) == 1:
        return said[0]
    return "; ".join(said) if step in ONE_PER_KIND else "a blend of " + "; and ".join(said)


def appended(prompt, chosen):
    """Your prompt as written, with the chosen look after it as a sentence a step. Unchanged without one."""
    chosen = picked(chosen)
    if not chosen:
        return prompt
    prompt = (prompt or "").rstrip()
    end = "" if not prompt or prompt[-1] in ".!?" else "."
    return f"{prompt}{end} " + " ".join(_sentence(_words(step, cards)) for step, cards in chosen.items())


def paragraph(chosen, side="image"):
    """
    What the prompt writer is told of the chosen look, as the last paragraph of its instructions ('' without one): to
    use it in every version, over anything else it was told about varying it. Only the steps picked are told.
    """
    chosen = picked(chosen)
    if not chosen:
        return ""
    things = "; ".join(f"{TOLD[step]}: {_words(step, cards)}" for step, cards in chosen.items())
    blend = (" Blend the styles into one coherent look rather than switching between them."
             if len(chosen.get("style", ())) > 1 else "")
    film = (" Open [Shot 1] with this style in place of the usual 'Live-action, cinematic'."
            if side == "video" and "style" in chosen else "")
    return (f"\n\n    The user chose the look in the Visual wizard. Use it in every version, worded naturally into the "
            f"prompt, and don't vary it. It comes before anything else you were told about these, what may vary and what "
            f"to carry over from an attached picture: {things}.{blend}{film}")


def sample_prompt(step, card, subject=DEFAULT_SUBJECT):
    """
    The prompt its card's picture is made from: the same subject (the woman, unless another is asked for), only this
    step changed from the neutral sample. A subject's own card shows that subject.
    """
    words = CARDS[step][card][1]
    who, neutral_framing = SUBJECT_OF[card if step == "subject" else subject]
    style = _sentence(words) if step == "style" else NEUTRAL_STYLE + "."
    if step == "lens":
        # Its own lens in place of the neutral one.
        style = NEUTRAL_STYLE.replace(NEUTRAL_LENS + ", ", "") + ". " + _sentence(words)
    framing = _sentence(words) if step == "framing" else neutral_framing + "."
    # A composition places the whole figure itself: the neutral half body would crop it to the same picture each time.
    framing = _sentence(words) if step == "composition" else framing
    angle = " " + _sentence(words) if step in ("angle", "mood", "theme") else ""
    if step == "theme" and subject == DEFAULT_SUBJECT:
        who = SUBJECT_ALONE
    light = _sentence(words) if step == "lighting" else _sentence(NEUTRAL_LIGHT)
    # A style brings its own light and colour, and a mood its own air: told a neutral light as well, a style would
    # drift back to a photograph and a mood to the same overcast day.
    light = "" if step in ("style", "mood", "theme") else " " + light
    return f"{style} {framing}{angle} {_sentence(who)}{light}"


# --- The LoRA step: not words for the prompt but the workflow's own LoRA, set on Save (panel/static/visual-wizard.js).
# Its cards are the LoRAs the chosen workflow offers, each shown as the neutral sample made with it at the bottom and
# top of its strength range (core/lora_hints.py), as lora-<key>@<strength>.webp in its model family's folder.
LORA_PREFIX = "lora-"
# Where a LoRA's range isn't known: about where most are made to be used.
LORA_FALLBACK = (0.5, 1.0)


def lora_strengths(name):
    """The strengths a LoRA's samples are made at: each end of both its ranges (its author's and ours), in order."""
    from core import lora_hints
    ends = {end for prefer in (lora_hints.AUTHOR, lora_hints.TESTED) for end in (lora_hints.bounds_of(name, prefer) or ())}
    return sorted(ends or LORA_FALLBACK)


def lora_picture(name, strength):
    """A LoRA's sample at a strength: lora-krea2_realism-v2@0.7.webp."""
    from core import lora_hints
    return f"{LORA_PREFIX}{lora_hints.key(name)}@{float(strength):g}.webp"


def lora_sample_prompt():
    """The neutral sample's prompt, so all a LoRA's picture shows is the LoRA."""
    return f"{NEUTRAL_STYLE}. {NEUTRAL_FRAMING}. {_sentence(SUBJECT)} {_sentence(NEUTRAL_LIGHT)}"


def lora_sets(sets):
    """
    {family: {LoRA key: [strengths made]}} from each family's sample files, for the wizard's LoRA cards.
    """
    out = {}
    for family, names in (sets or {}).items():
        for name in names:
            if name.startswith(LORA_PREFIX) and name.endswith(".webp") and "@" in name:
                key, _, strength = name[len(LORA_PREFIX):-len(".webp")].rpartition("@")
                try:
                    out.setdefault(family, {}).setdefault(key, []).append(float(strength))
                except ValueError:
                    continue
    return {family: {key: sorted(made) for key, made in keys.items()} for family, keys in out.items()}


def samples(subject=DEFAULT_SUBJECT):
    """
    (step, card, prompt) for every card with a picture to make, of the person or another subject: every step's but
    camera movement's (a still can't show it). Another subject's leave out the steps it skips, and the subjects' own
    cards, made once.
    """
    left_out = {"motion", *SKIPS[subject], *(() if subject == DEFAULT_SUBJECT else ("subject",))}
    return [(step, card, sample_prompt(step, card, subject)) for step in ORDER if step not in left_out for card in CARDS[step]]
