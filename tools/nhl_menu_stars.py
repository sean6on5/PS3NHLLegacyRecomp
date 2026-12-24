"""Main menu with a rotating set of pictures, as NHL 12's star players, instead of the favourite team's studio
(LOCAL_PATCHES #379). Builds a mod for the launcher from your own game files and pictures; needs Pillow and numpy.

    python tools/nhl_menu_stars.py --game <folder> [--game <folder> ...] --images <folder> [options]

  --game      a folder that holds fe/ion/... : a mod's USRDIR or an export of the game. Give your own menu mod first
              and the export after it: each file is taken from the first folder that has it, so its art is kept.
  --images    the pictures (.png .jpg .webp .bmp), shown full screen: 16:9, 2048x1152 or larger is best.
  --backdrop  the picture behind them, seen while one fades to the next (default: black)
  --column    a picture for the top of the menu column (395x592), or "none" for an empty one. Default: the game's or
              your mod's own, artassets/playermenubackgrounds/<team>_0.big
  --shade     darken the left side for the menu text, 0 to 1 (default 0: the pictures are used as they are)
  --hold      seconds each picture stays (default 10)
  --video     a test: this .vp6 plays silently, in a loop, on the right of the menu over the backdrop, instead of the
              pictures (--images is not needed then)
  --bar       low (default): the bar at the bottom of every screen sits lower, so its honeycomb layer is off the
              screen. game: where the game has it
  --name      the mod's name (default "Main Menu Stars")
  --out       folder for <name>.zip (default: the current folder)

What it changes: game/background/nhlmainmenubackground.big (the script of the background: hides the studio, loads
artAssets/mainMenuStars/star_<n>.swf at random, fades and slowly zooms it) and, with --column only,
game/menus/mainmenuitems.big (the column's picture). external/ion_sports07/components/stdticker.big: the bar's height. To change the pictures later, run it again with another folder.
"""
import argparse
import io
import os
import struct
import sys
import zipfile

import numpy as np
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from nhl_apt import Apt, Code, Ins, Label, read_big, write_big  # noqa: E402

BACKGROUND = "fe/ion/game/background/nhlmainmenubackground.big"
MENU = "fe/ion/game/menus/mainmenuitems.big"
TEMPLATE = "fe/ion/artassets/playermenubackgrounds/0_0.big"      # an archive with one picture
STARS = "artAssets/mainMenuStars/"
# The bar at the bottom of every screen: its art starts at y 603 with the bar at its usual 604, and the honeycomb, its
# lowest layer, 73 below that. At this height the honeycomb is just past the bottom of the screen.
TICKER = "fe/ion/external/ion_sports07/components/stdticker.big"
BAR_Y = 604 + 720 - (603 + 73)
W, H = 1280, 720
CLIP = "fe/movies/ntsc/menuclip.vp6"
CLIP_BOX = 450, 100, 800                                         # on screen: left, top, width
# The game shows the background at 92% (measured in game: a 1280x720 picture left a border), so about 1391x783 of it
# is on screen. The pictures are drawn at this size, centred, with 2% to spare.
FIT = 1.11
# the studio's pieces: everything in the background but the picture's holder and the shadow behind the menu
STUDIO = ["mcIceTop", "mcIceBottom", "mcBlueBackgroundReflectionMask", "mcBlueBackgroundReflection", "mcTvComponent",
          "mcTvComponent2", "mcLights", "mcVideoLines", "mcWallOverlay", "mcWallOverlay2", "mcColorBottom",
          "mcTeamColorHighlight", "mcColorTop", "mcWallImageHolder", "mcNHLLogo", "mcFlareAnimation",
          "mcFlareAnimation2", "mcAtmosphere"] + ["mcWallSpotLight%d" % i for i in range(8)]


# ---- textures ----------------------------------------------------------------------------------------
def dxt1(im):
    """DXT1 blocks of an RGB picture (sides a multiple of 4): endpoints along each block's main colour axis."""
    a = np.asarray(im.convert("RGB"), np.uint8)
    h, w = a.shape[:2]
    out = []
    for y in range(0, h, 64):                                      # 16 block rows at a time
        s = a[y:y + 64]
        n = s.shape[0] // 4
        b = s.reshape(n, 4, w // 4, 4, 3).transpose(0, 2, 1, 3, 4).reshape(-1, 16, 3).astype(np.float32)
        mean = b.mean(1, keepdims=True)
        c = b - mean
        cov = np.einsum("nij,nik->njk", c, c)
        axis = np.abs(c).max(1) + 1e-3
        for _ in range(6):
            axis = np.einsum("njk,nk->nj", cov, axis) + 1e-6
            axis /= np.linalg.norm(axis, axis=1, keepdims=True)
        t = np.einsum("nij,nj->ni", c, axis)
        lo, hi = t.min(1, keepdims=True), t.max(1, keepdims=True)
        inset = (hi - lo) / 32
        ends = [np.clip(mean[:, 0] + axis * v, 0, 255) for v in (hi - inset, lo + inset)]
        q = [np.rint(e * np.array([31, 63, 31]) / 255).astype(np.uint32) for e in ends]
        c0, c1 = [(e[:, 0] << 11) | (e[:, 1] << 5) | e[:, 2] for e in q]
        c0, c1 = np.maximum(c0, c1), np.minimum(c0, c1)
        same = c0 == c1

        def rgb(v):
            return np.stack([(v >> 11) * 255 / 31, ((v >> 5) & 63) * 255 / 63, (v & 31) * 255 / 31], -1).astype(np.float32)

        p0, p1 = rgb(c0), rgb(c1)
        pal = np.stack([p0, p1, (2 * p0 + p1) / 3, (p0 + 2 * p1) / 3], 1)
        idx = ((b[:, :, None] - pal[:, None]) ** 2).sum(-1).argmin(-1).astype(np.uint32)
        idx[same] = 0                                               # equal endpoints mean the 3-colour mode
        bits = (idx << (2 * np.arange(16, dtype=np.uint32))).sum(1).astype(np.uint32)
        rec = np.empty(len(b), [("a", "<u2"), ("b", "<u2"), ("i", "<u4")])
        rec["a"], rec["b"], rec["i"] = c0, c1, bits
        out.append(rec.tobytes())
    return b"".join(out)


def dds(im, w, h):
    im = im.convert("RGB").resize((w, h), Image.LANCZOS)
    head = bytearray(128)
    struct.pack_into("<4s7I", head, 0, b"DDS ", 124, 0x81007, h, w, w * h // 2, 0, 1)
    struct.pack_into("<II4s", head, 76, 32, 4, b"DXT1")
    struct.pack_into("<I", head, 108, 0x1000)
    return bytes(head) + dxt1(im)


def dds_clear():
    """A see-through 32x32 picture (DXT5)."""
    head = bytearray(128)
    struct.pack_into("<4s7I", head, 0, b"DDS ", 124, 0x81007, 32, 32, 1024, 0, 1)
    struct.pack_into("<II4s", head, 76, 32, 4, b"DXT5")
    struct.pack_into("<I", head, 108, 0x1000)
    return bytes(head) + bytes(1024)


def dds_rgba(im, w, h):
    """DXT5 with the picture's transparency: DXT1 colours after a plain 8-step alpha block."""
    im = im.convert("RGBA").resize((w, h), Image.LANCZOS)
    a = np.asarray(im)[..., 3].reshape(h // 4, 4, w // 4, 4).transpose(0, 2, 1, 3).reshape(-1, 16).astype(np.float32)
    # endpoints 255 and 0: codes 0 = 255, 1 = 0, 2..7 = 6/7 .. 1/7
    step = np.rint(a * 7 / 255).astype(np.uint64)
    code = np.array([1, 7, 6, 5, 4, 3, 2, 0], np.uint64)[step]
    v = (code << (3 * np.arange(16, dtype=np.uint64))).sum(1, dtype=np.uint64)
    col = np.frombuffer(dxt1(im), np.uint8).reshape(-1, 8)
    alpha = np.zeros((len(a), 8), np.uint8)
    alpha[:, 0] = 255
    alpha[:, 2:] = v.astype("<u8").view(np.uint8).reshape(-1, 8)[:, :6]
    head = bytearray(dds_clear()[:128])
    struct.pack_into("<3I", head, 12, h, w, w * h)
    return bytes(head) + np.concatenate([alpha, col], 1).tobytes()


def quad(template, x0, y0, x1, y1, tw, th, texture=None):
    """The template's one-picture geometry as the rectangle x0,y0-x1,y1 showing a whole tw x th texture."""
    g = bytearray(template)
    if len(g) != 288 or struct.unpack_from(">I", g, 0x58)[0] != 2:
        raise SystemExit("%s: not the expected one-picture geometry" % TEMPLATE)
    if texture is not None:
        struct.pack_into(">I", g, 0x34, texture)
    a, d = tw / (x1 - x0), th / (y1 - y0)
    struct.pack_into(">6f", g, 0x40, a, 0, 0, d, -x0 * a, -y0 * d)    # shape position -> texel
    for i, (x, y) in enumerate([(x0, y1), (x0, y0), (x1, y0), (x1, y0), (x1, y1), (x0, y1)]):
        struct.pack_into(">2f", g, 0x60 + 32 * i, x, y)
    return bytes(g)


def picture_big(template, texture, w, h, tw, th):
    """A one-picture movie of w x h, as the game's playermenubackgrounds files."""
    out = []
    for name, data in template:
        if name == "0":
            data = bytearray(data)
            if struct.unpack_from(">II", data, 0x40)[0] != 395 or struct.unpack_from(">f", data, 0x8C)[0] != 395:
                raise SystemExit("%s: not the expected one-picture movie" % TEMPLATE)
            struct.pack_into(">II", data, 0x40, w, h)
            struct.pack_into(">4f", data, 0x84, 0, 0, w, h)
        elif name == "2":
            data = texture
        elif name == "3":
            data = quad(data, 0, 0, w, h, tw, th)
        out.append((name, bytes(data)))
    return write_big(out)


# ---- scripts -------------------------------------------------------------------------------------------
def walk(code):
    for i in code:
        yield code, i
        if i.body is not None:
            yield from walk(i.body)


def patch_background(entries, geometry, backdrop, count, hold, clip=None):
    e = dict(entries)
    apt = Apt(e["0"], e["1"])
    # the class: the script that names _UpdateFavouriteTeamTreatment
    for ptr, _ in apt.script_items():
        at = apt.u(ptr)
        code = apt.parse(at)
        head = next((i for i in code if i.op == 0x88), None)
        if head is None:
            continue
        pool = [apt.u(head.args[1] + 4 * k) for k in range(head.args[0])]
        names = [apt.strings.get(p) for p in pool]
        if "_UpdateFavouriteTeamTreatment" in names and "mcPlayerBackground" in names:
            break
    else:
        raise SystemExit("%s: the background's script was not found" % BACKGROUND)
    if "_StarLoad" in names:
        raise SystemExit("%s: already patched; give the unpatched file" % BACKGROUND)
    if apt.emit(code, at) != bytes(apt.d[at:code[-1].end]):
        raise SystemExit("%s: the script does not re-emit unchanged" % BACKGROUND)
    c = Code(apt, pool)
    this, glob = c.reg(1), c.reg(2)
    pic = c.get(this, "mcPlayerBackground")

    # Loading the favourite team's art: Reg 6 | PushOne | Reg 1 | .mcPlayerBackground | CallMethodNamedPop setImage
    def named(i, ops, text):
        return i.op in ops and i.args[0] < len(names) and names[i.args[0]] == text

    hits = [(lst, lst.index(i)) for lst, i in walk(code) if named(i, (0xB2,), "setImage")]
    hits = [(lst, n) for lst, n in hits if named(lst[n - 1], (0xAF,), "mcPlayerBackground") and lst[n - 3].op == 0x5A]
    if len(hits) != 1:
        raise SystemExit("%s: the favourite team's picture is not loaded where expected" % BACKGROUND)
    lst, n = hits[0]
    lst[n - 4:n + 1] = c.call(this, "_StarStart", pop=True)

    # The new methods go before the class's _StartFlareAnimation, in the same list of definitions.
    where = [(l, l.index(i)) for l, i in walk(code)
             if i.op == 0x8E and l[l.index(i) - 1].op in (0xA2, 0xA3) and l[l.index(i) - 2].op == 0xB9
             and names[l[l.index(i) - 1].args[0]] == "_StartFlareAnimation"]
    # a header without parameters and with r1 = this, r2 = _global
    header = next(i for _, i in walk(code) if i.op == 0x8E and not i.args[1] and i.args[2] == 0x00040129)
    if len(where) != 1:
        raise SystemExit("%s: the class is not laid out as expected" % BACKGROUND)
    lst, n = where[0]

    def kill(prop):
        return c.call(c.get(glob, "gAnimator"), "KillAnimation", pic, c.const(prop), pop=True)

    def animate(prop, dest, frames, easing, then=None, delay=0):
        cb = c.op("PushNull") if then is None else c.call(
            c.get(c.var("cafe"), "utility", "Delegate"), "Create", this, c.get(this, then))
        return kill(prop) + c.call(c.get(glob, "gAnimator"), "Animate", pic, c.const(prop), c.num(dest), c.num(frames),
                                   c.const(easing), cb, c.num(delay), pop=True)

    rand = c.call(c.var("Math"), "random")
    skip = Label()
    frames = int(round(hold * 60))
    zoom = 0.05                                                    # over the picture's whole time on screen
    x, y = -10 - W / 2 * (FIT - 1), -H / 2 * (FIT - 1)             # the background sits at x = 10
    small, big = round(100 * FIT), round(100 * (FIT + zoom))
    bodies = {
        # The studio out of sight, then the first picture (or the next one, when the menu is refreshed).
        "_StarStart": sum((c.set(c.get(this, m), "_visible", c.op("PushFalse")) for m in STUDIO), [])
        + c.get(this, "mStarBusy") + [Ins(0x9D, [0], target=skip)]
        + animate("_alpha", 0, 20, "linear", "_StarLoad") + [skip],
        # Any picture but the one just shown: (index + 1 + floor(random * (count - 1))) % count
        "_StarLoad": c.set(this, "mStarBusy", c.op("PushTrue"))
        + c.set(this, "mStarIndex", c.get(this, "mStarIndex") + c.num(1) + c.op("Add2")
                + c.call(c.var("Math"), "floor", rand + c.num(max(count - 1, 1)) + c.op("Mul")) + c.op("Add2")
                + c.num(count) + c.op("Mod"))
        + c.call(pic, "setImage", c.const(STARS + "star_") + c.get(this, "mStarIndex") + c.op("ToString") + c.op("Add2")
                 + c.const(".swf") + c.op("Add2"),
                 c.call(c.get(c.var("cafe"), "utility", "Delegate"), "Create", this, c.get(this, "_StarShow")), pop=True),
        "_StarShow": c.set(this, "mStarBusy", c.op("PushFalse"))
        + sum((kill(p) + c.set(pic, p, c.num(v)) for p, v in (("_xscale", small), ("_yscale", small), ("_x", round(x)), ("_y", round(y)))), [])
        + sum((animate(p, v, frames + 90, "linear") for p, v in (
            ("_xscale", big), ("_yscale", big),
            ("_x", round(x - W / 2 * zoom)))), [])              # from the top edge, so no head is cut off
        + animate("_alpha", 100, 40, "linear", "_StarHold"),
        "_StarHold": animate("_alpha", 0, 30, "linear", "_StarLoad", frames),
    }
    if clip:
        bodies = video_methods(c, this, glob, *clip)
        stop = c.get(this, "mcMenuBlob") + c.const("onEnterFrame") + c.op("Delete") + c.op("Pop") \
            + c.call(this, "_VideoStop", pop=True)
        found = [i for l, i in walk(code) if i.op == 0x8E and l[l.index(i) - 1].op in (0xA2, 0xA3)
                 and l[l.index(i) - 1].args[0] < len(names) and names[l[l.index(i) - 1].args[0]] == "Shutdown"]
        if len(found) != 1 or not found[0].args[2] & 1:                # r1 = this
            raise SystemExit("%s: Shutdown is not laid out as expected" % BACKGROUND)
        found[0].body[:0] = stop
        flags = c.set(c.reg(2), "mVideoOn", c.op("PushFalse"))
    else:
        flags = []
    added = flags + c.set(c.reg(2), "mStarIndex", c.num(0)) + c.set(c.reg(2), "mStarBusy", c.op("PushFalse"))
    for name, body in bodies.items():
        added = added + c.method(header, name, body)
    lst[n - 2:n - 2] = added

    # The constants the script uses are listed in Apt Data; the longer list goes to its end, then the script.
    head.args = [len(pool), apt.append(struct.pack(">%dI" % len(pool), *pool))]
    base = (len(apt.d) + 3) & ~3
    blob = apt.emit(code, base)
    struct.pack_into(">I", apt.d, ptr, apt.append(blob))
    check = apt.parse(base)
    if apt.emit(check, base) != blob:
        raise SystemExit("%s: the new script does not read back" % BACKGROUND)

    # Display list: the holder where the picture goes, unseen until one is loaded; the pieces without a name, and the
    # logo's flash (which the script keeps blinking), out of the screen.
    wall = None
    for i in range(1, apt.movie()["chars"]):
        at = apt.char(i)
        if not at or apt.u(at) != 5:
            continue
        for q in sum(apt.frame_items(at), []):
            if apt.u(q) != 3:
                continue
            name = apt.s(apt.u(q + 52))
            if name == "mcPlayerBackground":
                struct.pack_into(">2f", apt.d, q + 32, x, y)
                struct.pack_into(">I", apt.d, q + 40, 0x00FFFFFF)
                stage = i
            elif name == "mcWall":
                wall, wx, wy = apt.u(q + 12), apt.f(q + 32), apt.f(q + 36)
    for q in sum(apt.frame_items(apt.char(stage)), []):
        if apt.u(q) == 3 and apt.s(apt.u(q + 52)) in ("", "mcNHLLogoFlash"):
            struct.pack_into(">f", apt.d, q + 36, 5000.0)

    # The wall becomes the backdrop: one rectangle with one of its six textures, the other five are dropped to 32x32.
    shape = next(apt.u(q + 12) for q in sum(apt.frame_items(apt.char(wall)), []) if apt.u(q) == 3)
    geom = apt.u(apt.char(shape) + 32) + 1                         # entry N belongs to character N - 1
    textures = wall_textures(e[str(geom)])
    # the whole screen, from the wall's own place inside the background
    box = x - wx, y - wy, x - wx + W * FIT, y - wy + H * FIT
    e[str(geom)] = quad(geometry, *box, 1024, 512, textures[0])
    struct.pack_into(">4f", apt.d, apt.char(shape) + 16, *box)
    for i, t in enumerate(textures):
        e[str(t + 1)] = dds(backdrop, 1024, 512) if i == 0 else dds_clear()
    e["0"], e["1"] = bytes(apt.d), apt.const_bytes()
    return [(name, e[name]) for name, _ in entries]


def video_methods(c, this, glob, w, h):
    """A looping clip on the menu's own TV (mcTvComponent), which holds the game's movie player (MoviePlayer)."""
    tv = c.get(this, "mcTvComponent")
    holder = c.get(tv, "mcVideoContentPlaceHolder")
    player = c.get(holder, "mcMenuClip", "mcMoviePlayer")
    other, same, off, made, idle = Label(), Label(), Label(), Label(), Label()
    left, top, width = CLIP_BOX
    show = 0.92                                                    # the background's size on screen, about its middle
    scale = width / show / w
    # the player sits at (21 + 2, 14 + 3) inside the TV; the background sits at x = 10
    x = (left - W / 2) / show + W / 2 - 10 - 23 * scale
    y = (top - H / 2) / show + H / 2 - 17 * scale
    place = {"_x": round(x), "_y": round(y), "_z": 0, "_xscale": round(100 * scale), "_yscale": round(100 * scale)}
    return {
        "_StarStart": sum((c.set(c.get(this, m), "_visible", c.op("PushFalse")) for m in STUDIO), [])
        + c.set(c.get(this, "mcMenuBlob"), "onEnterFrame", c.call(
            c.get(c.var("cafe"), "utility", "Delegate"), "Create", this, c.get(this, "_VideoTick"))),
        # every frame: plays only while the menu is up and its background is the one in front
        "_VideoTick": this + c.const("mVideoWant")
        + c.get(glob, "EA_ZONE", "gMainMenu", "mIsShowing") + c.op("PushTrue") + c.op("Equals2")
        + c.op("Dup") + c.op("Not") + [Ins(0x9D, [0], target=other)] + c.op("Pop")
        + c.call(c.get(glob, "gMTM"), "GetCurrentFace") + c.get(glob, "BACKGROUND", "MENU_FACE") + c.op("Equals2")
        + [other] + c.op("SetMember")
        + c.get(this, "mVideoWant") + c.get(this, "mVideoOn") + c.op("Equals2") + [Ins(0x9D, [0], target=same)]
        + c.get(this, "mVideoWant") + c.op("Not") + [Ins(0x9D, [0], target=off)]
        + c.call(this, "_VideoPlay", pop=True) + [Ins(0x99, [0], target=same)]
        + [off] + c.call(this, "_VideoStop", pop=True)
        + [same] + c.set(tv, "_visible", c.get(this, "mVideoOn"))
        # the TV's own content (the next game's logos) fades itself in and out: keep it out of the way
        + c.set(holder, "_alpha", c.num(100))
        + sum((c.set(part, "_visible", c.op("PushFalse")) for part in (
            c.get(holder, "mcInstance"), c.get(tv, "mcDynamicMessageContent"), c.get(tv, "mcTvShine"))), []),
        "_VideoPlay": c.get(holder, "mcMenuClip") + c.op("PushUndefined") + c.op("Equals2") + c.op("Not")
        + [Ins(0x9D, [0], target=made)]
        + c.call(holder, "attachMovie", c.const("mcMovieContent"), c.const("mcMenuClip"), c.num(20), pop=True)
        + [made]
        + sum((c.set(tv, k, c.num(v)) for k, v in place.items()), [])
        + c.call(player, "SetLooping", c.op("PushTrue"), pop=True)
        + c.call(player, "SetMute", c.op("PushTrue"), pop=True)
        + c.call(player, "SetSize", c.num(w), c.num(h), pop=True)
        + c.call(player, "Play", c.const(CLIP), c.op("PushNull"), pop=True)
        + c.set(this, "mVideoOn", c.op("PushTrue")),
        "_VideoStop": c.get(this, "mVideoOn") + c.op("Not") + [Ins(0x9D, [0], target=idle)]
        + c.call(player, "Stop", pop=True) + c.set(this, "mVideoOn", c.op("PushFalse")) + [idle],
    }


def patch_ticker(entries):
    """The bar, wherever a layout puts it, no higher than BAR_Y: mcBody._y = Math.max(BAR_Y, mCurrentLayout.tickerY)."""
    e = dict(entries)
    apt = Apt(e["0"], e["1"])
    hits = []
    for ptr, _ in apt.script_items():
        at = apt.u(ptr)
        code = apt.parse(at)
        head = next((i for i in code if i.op == 0x88), None)
        if head is None:
            continue
        pool = [apt.u(head.args[1] + 4 * k) for k in range(head.args[0])]
        names = [apt.strings.get(p) for p in pool]
        for lst, i in walk(code):
            if i.op == 0xAF and i.args[0] < len(names) and names[i.args[0]] == "tickerY":
                hits.append((ptr, at, code, head, pool, lst, lst.index(i)))
    if len(hits) != 1:
        raise SystemExit("%s: the bar's height is not set where expected" % TICKER)
    ptr, at, code, head, pool, lst, n = hits[0]
    if apt.emit(code, at) != bytes(apt.d[at:code[-1].end]):
        raise SystemExit("%s: the script does not re-emit unchanged" % TICKER)
    c = Code(apt, pool)
    lst[n - 1:n + 1] = c.call(c.var("Math"), "max", c.num(BAR_Y), lst[n - 1:n + 1])
    head.args = [len(pool), apt.append(struct.pack(">%dI" % len(pool), *pool))]
    base = (len(apt.d) + 3) & ~3
    blob = apt.emit(code, base)
    struct.pack_into(">I", apt.d, ptr, apt.append(blob))
    if apt.emit(apt.parse(base), base) != blob:
        raise SystemExit("%s: the new script does not read back" % TICKER)
    e["0"], e["1"] = bytes(apt.d), apt.const_bytes()
    return [(name, e[name]) for name, _ in entries]


def wall_textures(geometry):
    """The image characters a geometry entry draws with."""
    n, out = struct.unpack_from(">I", geometry, 4)[0], []
    for i in range(n):
        at = struct.unpack_from(">I", geometry, 0x0C + 4 * i)[0]
        out.append(struct.unpack_from(">I", geometry, at + 0x24)[0])
    return list(dict.fromkeys(out))


def patch_menu(entries):
    """The column's picture: always artAssets/mainMenuStars/column.swf."""
    e = dict(entries)
    apt = Apt(e["0"], e["1"])
    done = 0
    for ptr, _ in apt.script_items():
        code = apt.parse(apt.u(ptr))
        pool = []
        for lst, i in walk(code):
            if i.op == 0x88:
                pool = [apt.u(i.args[1] + 4 * k) for k in range(i.args[0])]
                head = i
            if i.op == 0xA3 and apt.strings.get(pool[i.args[0]]) == "artAssets/playerMenuBackgrounds/":
                k = lst.index(i)
                # 'folder' | Reg id | ToString | Add2 | '_0.swf' | Add2
                part = lst[k:k + 6]
                if [p.op for p in part] != [0xA3, 0xB9, 0x4B, 0x47, 0xA3, 0x47]:
                    raise SystemExit("%s: the column's picture is not chosen as expected" % MENU)
                c = Code(apt, pool)
                lst[k:k + 6] = c.const(STARS + "column.swf")
                done += 1
                old = ptr, code, head, c.pool
    if done != 1:
        raise SystemExit("%s: the column's picture was not found" % MENU)
    ptr, code, head, pool = old
    head.args = [len(pool), apt.append(struct.pack(">%dI" % len(pool), *pool))]
    base = (len(apt.d) + 3) & ~3
    struct.pack_into(">I", apt.d, ptr, apt.append(apt.emit(code, base)))
    e["0"], e["1"] = bytes(apt.d), apt.const_bytes()
    return [(name, e[name]) for name, _ in entries]


# ---- main ------------------------------------------------------------------------------------------------
def cover(im, w, h):
    """The middle of the picture at w:h."""
    im = im.convert("RGB")
    s = max(w / im.width, h / im.height)
    cw, ch = w / s, h / s
    x, y = (im.width - cw) / 2, (im.height - ch) / 2
    return im.resize((w, h), Image.LANCZOS, (x, y, x + cw, y + ch))


def shade(im, amount):
    if not amount:
        return im
    x = np.linspace(0, 1, im.width, dtype=np.float32)
    k = 1 - amount * np.clip((0.55 - x) / 0.35, 0, 1)
    return Image.fromarray((np.asarray(im, np.float32) * k[None, :, None]).astype(np.uint8))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--game", action="append", required=True)
    ap.add_argument("--images")
    ap.add_argument("--video")
    ap.add_argument("--backdrop")
    ap.add_argument("--column")
    ap.add_argument("--shade", type=float, default=0)
    ap.add_argument("--hold", type=float, default=10)
    ap.add_argument("--bar", choices=("low", "game"), default="low")
    ap.add_argument("--name", default="Main Menu Stars")
    ap.add_argument("--out", default=".")
    a = ap.parse_args()

    def source(rel):
        for g in a.game:
            p = os.path.join(g, *rel.split("/"))
            if os.path.isfile(p):
                print("%s: from %s" % (rel, g))
                return read_big(p)
        raise SystemExit("%s: not in any --game folder" % rel)

    if not a.images and not a.video:
        ap.error("give --images or --video")
    pics = [] if a.video else sorted(f for f in os.listdir(a.images) if f.lower().endswith((".png", ".jpg", ".jpeg", ".webp", ".bmp")))
    if not pics and not a.video:
        raise SystemExit("no pictures in %s" % a.images)
    if not 0 < a.hold <= 300:
        raise SystemExit("--hold: 1 to 300 seconds")
    clip = None
    if a.video:
        with open(a.video, "rb") as f:
            video = f.read()
        if video[:4] != b"MVhd" or video[8:12] != b"vp60":
            raise SystemExit("%s: not a VP6 movie of the game's kind" % a.video)
        clip = struct.unpack_from("<2H", video, 12)
    template = source(TEMPLATE)
    geometry = dict(template)["3"]
    backdrop = cover(Image.open(a.backdrop), W, H) if a.backdrop else Image.new("RGB", (W, H))
    files = {
        BACKGROUND: write_big(patch_background(source(BACKGROUND), geometry, shade(backdrop, a.shade), len(pics), a.hold, clip))}
    if a.video:
        files[CLIP] = video
    if a.bar == "low":
        files[TICKER] = write_big(patch_ticker(source(TICKER)))
    if a.column:
        files[MENU] = write_big(patch_menu(source(MENU)))
        if a.column == "none":
            files["fe/ion/artassets/mainmenustars/column.big"] = picture_big(template, dds_clear(), 395, 592, 32, 32)
        else:
            files["fe/ion/artassets/mainmenustars/column.big"] = picture_big(
                template, dds_rgba(Image.open(a.column), 512, 1024), 395, 592, 512, 1024)
    for i, f in enumerate(pics):
        im = shade(cover(Image.open(os.path.join(a.images, f)), 2048, 1152), a.shade)
        files["fe/ion/artassets/mainmenustars/star_%d.big" % i] = picture_big(template, dds(im, 2048, 1024), W, H, 2048, 1024)
        print("star_%d = %s" % (i, f))
    os.makedirs(a.out, exist_ok=True)
    path = os.path.join(a.out, a.name + ".zip")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for rel, data in files.items():
            z.writestr("%s/USRDIR/%s" % (a.name, rel), data)
    print("%s: %d pictures, %.1f MB" % (path, len(pics), os.path.getsize(path) / 1e6))


if __name__ == "__main__":
    main()
