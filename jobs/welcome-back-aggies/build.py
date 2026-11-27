"""Welcome Back Aggies! animated screen, 1920 x 1080, built from source/request.md.

The request: a white page, then the photo slides in from the left and stops
centered; "Welcome Back" in a crimson bold athletic serif slides in above the
students' heads; then "Aggies!" in a crimson script slides in below it.

Choices we made:
  - Graduate for "Welcome Back" (a free collegiate slab serif, whose lowercase
    is small caps) and Kaushan Script for "Aggies!". Both are new to the
    toolkit and recorded in BRAND.md for MarComm to confirm. Neither is the
    Athletics department's own lettering, which is a protected mark.
  - both words carry a white halo. Above their heads the photo is trees, and
    the right half is nearly black, where crimson alone measures about 1.1:1.
  - the crimson NMSU logo fades in last, in the white margin beside the
    photo. The brief doesn't ask for it, but a standalone piece needs the
    logo and the full university name.
  - a 10 second MP4: about 4.5 seconds of entrances, then it holds.
  - the copy is exactly as sent.
"""

from __future__ import annotations

from pathlib import Path as FilePath

from nmsu.brand import AGGIE_CRIMSON, GRADUATE, KAUSHAN_SCRIPT, LOGO_SETUP_CRIMSON, WHITE_SANDS, Medium, Paint, Style
from nmsu.export import publish
from nmsu.layout import FadeIn, Group, Image, Logo, Motion, SlideIn, Text, cap_height

HERE = FilePath(__file__).resolve().parent
PHOTO = HERE / "source" / "NMSU_FirstDayFall2025_082025-12.jpg"

# ---------------------------------------------------------------- content ----

WELCOME = "Welcome Back"
AGGIES = "Aggies!"

# ----------------------------------------------------------------- styles ----
# Two sizes in two styles (Graduate and Kaushan Script), both with a halo.

C = Paint(AGGIE_CRIMSON)
HALO = Paint(WHITE_SANDS)

WELCOME_STYLE = Style(GRADUATE, 96, 110, C, halo=HALO)
AGGIES_STYLE = Style(KAUSHAN_SCRIPT, 132, 150, C, halo=HALO)

# ----------------------------------------------------------------- layout ----

W, H = 1920, 1080
PHOTO_H = 1000
PHOTO_ASPECT = 2400 / 1775


def build() -> list[Group]:
    photo_w = PHOTO_H * PHOTO_ASPECT
    photo = Image("First day of fall 2025", PHOTO, (W - photo_w) / 2, (H - PHOTO_H) / 2, photo_w, PHOTO_H)

    # The two words sit over the trees above the students' heads, centered
    # on the photo.
    welcome_y = photo.y + 28 + cap_height(WELCOME_STYLE)
    aggies_y = welcome_y + 24 + cap_height(AGGIES_STYLE)
    welcome = Text("Welcome Back", [WELCOME], W / 2, welcome_y, WELCOME_STYLE, photo_w)
    aggies = Text("Aggies!", [AGGIES], W / 2, aggies_y, AGGIES_STYLE, photo_w)

    # The logo sits in the white margin right of the photo, level with its
    # bottom edge.
    logo_h = 140
    logo = Logo("NMSU logo", LOGO_SETUP_CRIMSON, 0, photo.y + PHOTO_H - logo_h, logo_h)
    logo.x = (photo.x + photo_w + W) / 2 - logo.w / 2

    return [
        Group("Photo", [photo], layer=True, entrance=SlideIn(0.5, 1.2)),
        Group("Welcome Back", [welcome], layer=True, entrance=SlideIn(1.9, 0.9)),
        Group("Aggies", [aggies], layer=True, entrance=SlideIn(2.9, 0.9)),
        Group("Logo", [logo], layer=True, entrance=FadeIn(4.0, 0.8)),
    ]


if __name__ == "__main__":
    publish(build(), width=W, height=H, out_dir=HERE / "out", stem="Welcome_Back_Aggies",
            title="Welcome Back Aggies! animated screen", medium=Medium.SCREEN, motion=Motion(10))
