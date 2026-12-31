"""The Quebec Nordiques, the Hartford Whalers and the Vegas Golden Knights in the commentary.

  python tools/nhl_commentary_historic.py --legacy <NHL Legacy export> --out <mod folder>

Mods that add the two teams give them the sound ids of the Quebec Remparts (431) and the Hartford Wolf Pack (164),
so the announcers call them that. This names them by their own name where one was recorded, by the city otherwise.
The Golden Knights (511) are younger than all three games and have no lines at all; they get those of other Knights:

               Legacy (Mike Emrick)       NHL 14 (Gary Thorne)               NHL 2K8 (Bob Cole)
  431 Quebec   "Quebec"                   "Quebec", cut out of the welcome   "the Nordiques"
  164 Hartford "Hartford"                 "the Whalers" (Plymouth, OHL)      "Hartford", from two surnames
  511 Vegas    "Las Vegas" and            "the Knights" (London, OHL)        "the Knights"
               "the Knights"

Run by itself, this writes the changed table for Legacy's own announcers to <mod folder>/USRDIR/audio/speech.
nhl_commentary_port.py and nhl_2k8_commentary_port.py take care of the other two. No game data is part of this script.
"""
import argparse
import ctypes
import ctypes.util
import os
import struct
import sys

import numpy as np

HARTFORD, QUEBEC, VEGAS, PLYMOUTH, LONDON = 164, 431, 511, 414, 407
TEAM, HOME, AWAY = 1, 3, 4      # team_ID, team_home, team_away
P_TEAMS = (1, 3, 4, 67, 68)     # .. and the playoff teams

# Legacy: phrases that name the city -> the same with the nickname
LEGACY_PHRASE, CITY_TO_NICKNAME = 298, {918: 922, 919: 923, 1691: 1692}
LAS_VEGAS, KNIGHTS = 1064, 2039     # names for created teams

# NHL 14: "between the Quebec Remparts", "and the Quebec Remparts", the same two for the Plymouth Whalers and the
# London Knights; what to keep of them, in milliseconds. The welcome says home team and away team, every other line only the name.
CUTS = {(QUEBEC, HOME): (QUEBEC, HOME, ((0, 362), (482, 855))), (QUEBEC, AWAY): (QUEBEC, AWAY, ((0, 218), (358, 770))),
        (HARTFORD, HOME): (PLYMOUTH, HOME, ((0, 655), (1035, 1600))),
        (HARTFORD, AWAY): (PLYMOUTH, AWAY, ((0, 325), (685, 1307))),
        (VEGAS, HOME): (LONDON, HOME, ((0, 485), (795, 1364))), (VEGAS, AWAY): (LONDON, AWAY, ((0, 322), (645, 1271)))}
NAMES = ((HOME, (482, 855)), (AWAY, (358, 770)))        # "Quebec", twice


def u32(d, o):
    return struct.unpack_from(">I", d, o)[0]


def need(ok, what):
    if not ok:
        sys.exit("error: " + what)


# ---- EA's Speex: 32 kHz ultra-wideband frames of 20 ms, each behind a byte with its size --------------------
RATE, FRAME, DELAY = 32000, 640, 509    # DELAY: samples encoder and decoder together lag behind
QUALITY, COMPLEXITY = 10, 10

def speex():
    name = ctypes.util.find_library("speex")
    need(name, "libspeex is needed to cut names out of NHL 14's lines")
    lib = ctypes.CDLL(name)
    for f in ("speex_lib_get_mode", "speex_encoder_init", "speex_decoder_init"):
        getattr(lib, f).restype = ctypes.c_void_p
    return lib, ctypes.c_void_p(lib.speex_lib_get_mode(2)), ctypes.create_string_buffer(256)


def decode(d):
    """.sbs entry -> int16 samples"""
    need(u32(d, 0) >> 24 == 0x48 and u32(d, 4) == 0x19000000 | RATE, "not one of NHL 14's speech clips")
    lib, mode, bits = speex()
    state, out, o = ctypes.c_void_p(lib.speex_decoder_init(mode)), [], 12
    lib.speex_bits_init(bits)
    while d[o] == 0x44:
        end, p = o + (u32(d, o) & 0xFFFFFF), o + 8
        while p < end:
            pcm = np.zeros(FRAME, np.int16)
            lib.speex_bits_read_from(bits, bytes(d[p + 1:p + 1 + d[p]]), d[p])
            need(lib.speex_decode_int(state, bits, pcm.ctypes.data_as(ctypes.c_void_p)) == 0, "damaged speech clip")
            out.append(pcm)
            p += 1 + d[p]
        o = end
    return np.concatenate(out)[DELAY:DELAY + (u32(d, 8) & 0x3FFFFFFF)]


def encode(pcm):
    """int16 samples -> .sbs entry: header, blocks of ten frames (eleven in the first), end block"""
    lib, mode, bits = speex()
    state = ctypes.c_void_p(lib.speex_encoder_init(mode))
    lib.speex_bits_init(bits)
    for request, value in ((4, QUALITY), (16, COMPLEXITY), (24, RATE)):     # SET_QUALITY, _COMPLEXITY, _SAMPLING_RATE
        lib.speex_encoder_ctl(state, request, ctypes.byref(ctypes.c_int(value)))
    n = -(-(len(pcm) + DELAY) // FRAME)
    padded, frames = np.zeros(n * FRAME, np.int16), []
    padded[:len(pcm)] = pcm
    for i in range(n):
        lib.speex_bits_reset(bits)
        lib.speex_encode_int(state, padded[i * FRAME:].ctypes.data_as(ctypes.c_void_p), bits)
        buf = ctypes.create_string_buffer(256)
        size = lib.speex_bits_write(bits, buf, 255)
        frames.append(bytes([size]) + buf.raw[:size])
    out, left, i = struct.pack(">3I", 0x4800000C, 0x19000000 | RATE, 0x40000000 | len(pcm)), len(pcm), 0
    while i < n:
        take = 10 + (i == 0)
        take += n - i == take + 1       # no block of a single frame at the end
        d = b"".join(frames[i:i + take])
        samples = min(left, take * FRAME - (0 if i else DELAY))
        out += struct.pack(">2I", 0x44000000 | len(d) + 8, samples) + d
        left, i = left - samples, i + take
    out += b"\x45\0\0\x04"
    return out + bytes(-len(out) % 16)


def splice(pcm, parts, fade=6):
    """Joins the parts [ms, ms) of a clip, with short ramps at the cuts."""
    out, n = np.zeros(0, np.float32), RATE * fade // 1000
    ramp = np.linspace(0, 1, n, dtype=np.float32)
    for a, b in parts:
        p = pcm[a * RATE // 1000:b * RATE // 1000].astype(np.float32)
        if a:
            p[:n] *= ramp
        p[-n:] *= ramp[::-1]
        out = np.concatenate([out[:-n], out[-n:] + p[:n], p[n:]]) if len(out) else p
    return np.clip(out, -32768, 32767).astype(np.int16)


# ---- the sample table --------------------------------------------------------------------------------------
def sample_offsets(sbr):
    """{sample number: offset in the .sbs}"""
    at = lambda i: u32(sbr, 0xB6 + 10 * i + 6)
    return {u32(sbr, 0xB6 + 10 * i): u32(sbr, u32(sbr, at(i) + 2)) for i in range(u32(sbr, 0x1C))}


def write_offsets(head, offsets):
    n, order, places = len(offsets), sorted(offsets), sorted(set(offsets.values()))     # many numbers share a clip
    recs = 0xB6 + 10 * n
    table, place = recs + 6 * len(places), {o: i for i, o in enumerate(places)}
    out = bytearray(head[:0xB6])
    struct.pack_into(">I", out, 0x1C, n)
    out += b"".join(struct.pack(">IHI", s, 1, recs + 6 * place[offsets[s]]) for s in order)
    out += b"".join(struct.pack(">HI", 0, table + 4 * i) for i in range(len(places)))
    return bytes(out + struct.pack(f">{len(places)}I", *places))


# ---- the two games -------------------------------------------------------------------------------------------
def legacy_names(g):
    """Legacy's graffiti map: the city takes the place of the nickname, which only the Remparts have."""
    done = {}
    for team in (QUEBEC, HARTFORD):
        mine = set(g.map[TEAM, team, 2])
        for city, nickname in CITY_TO_NICKNAME.items():
            said, called = (LEGACY_PHRASE, city, 2), (LEGACY_PHRASE, nickname, 2)
            clips, gone = mine & set(g.map[said]), mine & set(g.map[called])
            need(clips, f"team {team} has no clip for phrase {city}")
            mine -= gone
            g.map[called] = tuple(sorted(set(g.map[called]) - gone | clips))
            done[team] = done.get(team, 0) + len(gone)
        g.map[TEAM, team, 2] = tuple(sorted(mine))
    # each phrase only takes its own kind of name from these: "Las Vegas" where a city that ends in -s belongs
    nicknames = {c for n in CITY_TO_NICKNAME.values() for c in g.map[LEGACY_PHRASE, n, 2]}
    g.map[TEAM, VEGAS, 2] = tuple(sorted({*g.map[TEAM, LAS_VEGAS, 2], *nicknames & {*g.map[TEAM, KNIGHTS, 2], *g.map[TEAM, LONDON, 2]}}))
    return done


def nhl14_names(g, sbr, sbs):
    """NHL 14's graffiti map and .sbr; sbs: path of the .sbs. -> (.sbr, the bytes to put behind the .sbs)"""
    offsets, end, extra, cut = sample_offsets(sbr), os.path.getsize(sbs), b"", {}

    def add(pcm):
        nonlocal extra
        number = max(offsets) + 1
        offsets[number] = end + pad + len(extra)
        extra += encode(pcm)
        return number

    def clip(team, side):
        sample, = g.map[side, team, 2]
        with open(sbs, "rb") as f:
            f.seek(offsets[sample])
            return sample, decode(f.read(65536))

    pad = -end % 16
    source = {k: clip(*k) for k in {(t, side) for t, side, _ in CUTS.values()}}
    for (team, side), (theirs, _, parts) in CUTS.items():
        sample, pcm = source[theirs, side]
        cut[side, team] = sample, add(splice(pcm, parts))
    quebec = {add(splice(source[QUEBEC, side][1], (part,))) for side, part in NAMES}

    for p in (p for p in P_TEAMS if p not in (HOME, AWAY)):
        old = set(g.map[p, QUEBEC, 2])
        g.map[p, HARTFORD, 2] = g.map[p, PLYMOUTH, 2]
        g.map[p, VEGAS, 2] = g.map[p, LONDON, 2]
        g.map[p, QUEBEC, 2] = tuple(sorted(quebec))
        for k in [k for k in g.map if k[0] not in P_TEAMS and k[2] == 2 and old & set(g.map[k])]:
            g.map[k] = tuple(sorted(set(g.map[k]) - old | quebec))
    for (side, team), (sample, new) in cut.items():
        g.map[side, team, 2] = (new,)
        for k in [k for k in g.map if k[0] not in P_TEAMS and k[2] == 2 and sample in g.map[k]]:
            g.map[k] = tuple(sorted({*g.map[k], new}))
    return write_offsets(sbr, offsets), bytes(pad) + extra


def main():
    from nhl_commentary_port import Graffiti
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--legacy", required=True, help="unmodified NHL Legacy export folder (has audio/)")
    ap.add_argument("--out", required=True, help="mod folder to write to")
    a = ap.parse_args()
    name = "pbp_eng_graffitidata.bin"
    path = os.path.join(a.legacy, "audio", "speech", name)
    need(os.path.isfile(path), path + " not found")
    with open(path, "rb") as f:
        g = Graffiti(f.read())
    done = legacy_names(g)
    out = os.path.join(a.out, "USRDIR", "audio", "speech")
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, name), "wb") as f:
        f.write(g.pack())
    print("nickname clips replaced by the city: " + ", ".join(f"{n} of team {t}" for t, n in done.items()))
    print("wrote " + os.path.join(out, name))


if __name__ == "__main__":
    main()
