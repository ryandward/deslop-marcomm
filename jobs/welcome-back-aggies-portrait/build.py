"""Welcome Back, Aggies! animated portrait video, 1080 x 1350, built from
source/request.md.

The request: three photos, each 1080 x 450, stack into three rows. The top
one slides in from the left, the middle one from the right and the bottom one
from the left. They hold, then fade out together to show solid Aggie Crimson.
"Welcome", "Back," and "Aggies!" then fade in from top to bottom in a white
script, stacked and centered, and the piece holds before it loops. About 7
seconds.

Choices we made:
  - Kaushan Script for the words. It's the toolkit's one script face, and
    BRAND.md still lists it as waiting on MarComm to confirm.
  - "a transparent fade from the top of the area to the bottom" is the three
    words fading in one after another, top first.
  - no logo and no tagline. The first build added the white NMSU logo setup
    under the words, and on 2026-12-14 the artist asked for the logo and the
    slogan to be removed. The words are the only thing on the crimson.
  - "centered" is measured on the letters themselves. Kaushan Script leans
    right of its own widths, so centering the lines the usual way left the
    words about 30 px right of the middle.
  - the crimson is behind the photos from the first frame, so the fade shows
    it rather than bringing it in.
  - a GIF as well as the MP4. An MP4 can't make itself loop, since the player
    decides that, and on 2026-12-14 the artist asked for a GIF so it loops
    wherever it's shown. Both run from an empty crimson screen to a held last
    frame. The GIF is 25 frames a second in 256 colors, and far larger.
  - the copy is exactly as sent: no misspellings fixed.

Two readings of the brief, both confirmed on 2026-12-14: it calls the last
word both "Aggies!" and "Aggie!", and we built "Aggies!"; and it names
"Image_01.jpg" and "Image_02.jpg" where the files are Image_1.jpg and
Image_2.jpg.
"""

from __future__ import annotations

from pathlib import Path as FilePath

from nmsu.brand import AGGIE_CRIMSON, KAUSHAN_SCRIPT, WHITE_SANDS, Medium, Paint, Style
from nmsu.export import publish
from nmsu.layout import Edge, FadeIn, FadeOut, Group, Image, Motion, Rect, SlideIn, Text, center_ink

HERE = FilePath(__file__).resolve().parent
SOURCE = HERE / "source"

# ---------------------------------------------------------------- content ----

WORDS = ["Welcome", "Back,", "Aggies!"]
# Top row, middle row, bottom row, and the edge each one slides in from.
PHOTOS = [("Image_1.jpg", Edge.LEFT), ("Image_2.jpg", Edge.RIGHT), ("Image_3.jpg", Edge.LEFT)]

# ----------------------------------------------------------------- styles ----
# One size in one style.

WORD_STYLE = Style(KAUSHAN_SCRIPT, 210, 226, Paint(WHITE_SANDS))

# ----------------------------------------------------------------- layout ----

W, H = 1080, 1350
ROW_H = 450

# ----------------------------------------------------------------- timing ----
# Seconds. Each photo starts before the one above it has stopped.

SECONDS = 7.0
SLIDE, SLIDE_EVERY = 0.7, 0.5
PHOTOS_LEAVE, LEAVING = 2.9, 0.8        # the photos hold for a little over a second first
WORDS_ARRIVE, WORD_FADE, WORD_EVERY = 4.0, 0.5, 0.4


def build() -> list[Group]:
    field = Rect("Crimson field", 0, 0, W, H, fill=Paint(AGGIE_CRIMSON))

    photos = [
        Group(f"Photo {i + 1}", [Image(f"Photo {i + 1}", SOURCE / name, 0, i * ROW_H, W, ROW_H)], layer=True,
              entrance=SlideIn(i * SLIDE_EVERY, SLIDE, edge), exit=FadeOut(PHOTOS_LEAVE, LEAVING))
        for i, (name, edge) in enumerate(PHOTOS)
    ]

    # Each word is a layer of its own so it can fade in on its own. The
    # letters of each are centered across the screen, and the stack of them
    # is centered down it.
    texts = [Text(word, [word], W / 2, i * WORD_STYLE.leading, WORD_STYLE, W - 160) for i, word in enumerate(WORDS)]
    center_ink(texts, W / 2, H / 2)
    words = [
        Group(text.name.strip(",!"), [text], layer=True, entrance=FadeIn(WORDS_ARRIVE + i * WORD_EVERY, WORD_FADE))
        for i, text in enumerate(texts)
    ]

    return [Group("Crimson", [field], layer=True), *photos, *words]


if __name__ == "__main__":
    publish(build(), width=W, height=H, out_dir=HERE / "out", stem="Welcome_Back_Aggies_Portrait",
            title="Welcome Back, Aggies! animated portrait video", medium=Medium.SCREEN,
            motion=Motion(SECONDS, gif_fps=25))
