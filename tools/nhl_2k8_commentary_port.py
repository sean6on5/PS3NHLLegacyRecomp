"""Build a commentary mod for NHL Legacy from NHL 2K8's announcers (Bob Cole and Harry Neale).

  python tools/nhl_2k8_commentary_port.py --nhl2k8 <NHL 2K8 (Xbox 360) folder> --legacy <NHL Legacy export>
                                          --out <mod folder> [--cache <folder>] [--ffmpeg <ffmpeg>]
                                          [--seconds N] [--check]

<NHL 2K8 folder> holds the archive files 0A..0H; <NHL Legacy export> has audio/ and db/ as unpacked from
the game's own archives. Needs numpy and an ffmpeg with the xma1 decoder. The result is
<mod folder>/USRDIR/audio/... for the launcher's mods list. No game data is part of this script.

2K8 is another engine, so unlike NHL 14's files (nhl_commentary_port.py) nothing can be copied over. Kept
from Legacy are its triggers and scripts, which decide what is worth saying; a few contexts change, see
OPENING_FACEOFFS and PLAYOFF_SIGNOFF. Replaced is what a speech event answers with: the map file lists 2K8's
lines for each event, and this script writes

  sentencedata.bin   event -> sentences, a sentence -> phrases with their parameters
  graffitidata.bin   phrase / player / team / period / score / penalty -> sample numbers
  samples.sbr, .sbs  the clips, XMA -> EA XAS (32 kHz mono)

Converted clips are kept in the cache folder, so a run that was stopped (--seconds) goes on where it was.
"""
import argparse
import os
import re
import struct
import subprocess
import sys
import time
import zlib
from collections import Counter, defaultdict
from fnmatch import fnmatchcase
from multiprocessing import Pool

import numpy as np

from nhl_commentary_port import CONTEXT, SPEECH, SURNAMES, Graffiti, Names, Tdb, cstr, need, norm, subscr, u16, u32

SECTOR = 0x800
RATE = 32000
P_PHRASE, P_PLAYER, P_TEAM, P_HOME, P_AWAY, P_SCORE = 298, 2, 1, 3, 4, 64
BANKS = ("lines", "lines_ps", "lines_ts", "players", "teams")
# archive entries whose path is not known: hash, offset of the packed block
NAMES_CSV = (0x1996089D, 84)
ROSTERS = ((0x480FAE44, 264), (0xEF3B5373, 84))
ANY_TEAM = 99       # lines_ts: the wording without a team

# 2K8 team id -> nickname, for the clubs that are matched by name (minor leagues)
NICKNAMES = {301: "Admirals", 303: "Bears", 307: "Chiefs", 308: "Condors", 309: "Crunch", 311: "Falcons", 315: "Gulls",
             320: "Monarchs", 321: "Moose", 323: "Phantoms", 324: "Rampage", 333: "Wolves"}
# Mods give the Quebec Nordiques and the Hartford Whalers the sound ids of the Remparts and the Wolf Pack. 2K8 has
# "the Nordiques" among its historic teams, but neither Whalers nor Hartford (so no "Wolf Pack" above): "Hartford" is put
# together from two surnames.
HISTORIC = {431: 100, 511: 406}      # .. and "the Knights" for Vegas
# Legacy team id -> parts (surname, begin, end) of the plain deliveries, in seconds
SPLICED = {164: (("hart", 0, 0.298), ("crawford", 0.252, None))}
# Legacy team id -> 2K8 team id: the NHL (St. Louis and San Jose are swapped) and the nations
NHL = {i: i for i in range(30)} | {24: 25, 25: 24}
NATIONS = {34: 34, 35: 35, 36: 36, 37: 37, 38: 48, 39: 38, 40: 39, 41: 40, 46: 41, 49: 42, 50: 43, 51: 44, 52: 45, 53: 46, 54: 47}
WINNIPEG, JETS, ARIZONA = 1, 107, 22    # 2K8 has Atlanta at 1, and Phoenix at 22
PLAIN_NAME = 7310
# line groups that may speak a first name: only for the very same player
FULL_NAME = {7000, 7190, 7450, 7451, 7470, 7471, 7480}
# Legacy announces only the first period before its face-off. Three of its contexts for face-offs that are
# switched off (condition _FALSE) get these conditions instead, and thereby call the other periods. The priority
# is that of the first period's call. An overtime does not have to start at 20:00, so it goes by "once a game".
OPENING_FACEOFFS = {"PP_SETUP_1SHOT_PER_NO_GOALS": ("Time_pregame", "Period_2nd", "clock_stopped"),
                    "Fight_Effect_Was_Winning_Still_Winning": ("Time_pregame", "Period_3rd", "clock_stopped"),
                    "Fight_Effect_Was_Losing_Now_Winning": ("Period_any_OT", "+_Context_RUN_ONCE", "clock_stopped")}
OPENING_PRIORITY = 400
# 2K8 signs off a playoff night with a line about the round and the game. Legacy's sign-off does not know them, but
# the context that sums up a playoff game at the final horn does. The two swap their events, and the latter is
# switched off. The generic sign-offs have priority 200 as well, so the playoff ones move ahead of them.
PLAYOFF_SIGNOFF, PLAYOFF_SUMMARY = "Gameover_Signoff_Playoff", "Playoff_Extro_NHL_Gary_Solo"
SIGNOFF_PRIORITY = {PLAYOFF_SIGNOFF: 201, "Gameover_Signoff_Stanley_Cup": 202}

# Repetition pools of our own. A pool of type TIM0 remembers {clips} for {seconds}; the engine takes the clip that was
# used the longest ago, and in mode 1 it does not take one again at all while the pool remembers it: the next sentence
# has its turn, or nobody says anything. Legacy's pool 1, the only one for the events it has no lines for, holds 300
# clips, names included, and lets everything come back.
STORY, SCORES, LINES = 24, 25, 26       # number: name, mode, clips, seconds
POOLS = {STORY: ("Port_Once_A_Game", 1, 600, 3600.0), SCORES: ("Port_Score_Lines", 1, 60, 600.0),
         LINES: ("Port_Lines", 0, 600, 3600.0)}
STORY_SECONDS = 3       # a phrase whose clips are this long on average is a story, not a call of the play
SCORE_GROUPS = re.compile(r"T61[0-4]\d(/99)?|(6\d|7\d|8[0-6]|20025|20026|30211|30212)([.!*].*)?"
                          r"|\{period FIRST_PERIOD=[678]\d.*")
# events that must not fall silent, however often they come: they keep Legacy's pools, or get LINES
MUST_SPEAK = re.compile(r"GOAL_(SCORED|SOUT|REVIEW)|NO_GOAL|PENALTY(?!_C_)|PERIOD_(END|O|\d_)|GAMEOVER|SIGNOFF|INTRO|FIGHT_START|CUP_"
                        r"|(M_|C_)?(PP|PK)_?SET|SAVE(?!_COVERS_C_)|SHOOTOUT|SOUT|INJURY|GOALIE_PULL|STOPPAGE|FACEOFF")


# ---- NHL 2K8's archive -------------------------------------------------------------------------------
class Archive:
    """Files 0A..0H are one long volume of 0x800-byte sectors; entries {CRC-32 of the upper-case path, sector, count}."""

    def __init__(self, root):
        first = os.path.join(root, "0A")
        need(os.path.isfile(first), first + " not found")
        with open(first, "rb") as f:
            head = f.read(0x80000)
        need(u32(head, 0) == 0xAA00B3BF, "not an NHL 2K8 archive")
        self.parts = [(os.path.join(root, "0" + "ABCDEFGH"[i]), u32(head, 0x18 + 16 * i) * SECTOR) for i in range(8)]
        self.files = {h: (s, n) for h, s, n in struct.iter_unpack(">3I", head[0x98:0x98 + 12 * u32(head, 0x10)])}

    def read(self, sector, offset, size):
        pos, out = sector * SECTOR + offset, b""
        for path, length in self.parts:
            if pos < length and size:
                with open(path, "rb") as f:
                    f.seek(pos)
                    d = f.read(min(size, length - pos))
                out += d
                size -= len(d)
                pos = length
            pos -= length
        need(not size, "read past the end of the NHL 2K8 archive")
        return out

    def find(self, path):
        h = zlib.crc32(path.upper().encode())
        need(h in self.files, path + " is not in the NHL 2K8 archive")
        return self.files[h]

    def unpack(self, entry, offset=None):
        sector, count = entry
        d = self.read(sector, 0, count * SECTOR)
        return unlz(d, d.index(b"\x0E\x48\x37\xC3") if offset is None else offset)


def unlz(d, o):
    magic, size, _, _, bits = struct.unpack_from(">5I", d, o)
    need(magic == 0x0E4837C3, "unknown compression in the NHL 2K8 archive")
    p, out, mask = o + 20, bytearray(), (1 << bits) - 1
    while len(out) < size:
        flags = d[p]
        p += 1
        for i in range(8):
            if len(out) >= size:
                break
            if flags >> i & 1:
                v = u16(d, p)
                p += 2
                back = v & mask
                for _ in range((v >> bits) + 3):
                    out.append(out[-back])
            else:
                out.append(d[p])
                p += 1
    return bytes(out)


class Index:
    """<bank>index.iff: line group -> clips. Sections A (consecutive clips) and B hold groups with one or two
    halves (calm, excited), section C groups whose clips stand for values: scores, teams, name deliveries."""

    def __init__(self, d):
        arr = lambda o, n: struct.unpack_from(f">{n}H", d, o)
        a, b, c, vals = (4 + 4 * i + u32(d, 4 + 4 * i) - 1 for i in range(4))
        self.halves, self.valued, clip = {}, {}, 0
        for i in range(d[0x14]):
            p = a + 12 * i
            n, mask = arr(p + 4, 2)
            for g in arr(p + u32(d, p) - 1, n):
                self.halves[g] = self.split(clip, [1] * d[p + 8])
                clip += d[p + 8]
        for i in range(d[0x15]):
            p = b + 16 * i
            ids, counts, (n, mask), k = p + u32(d, p) - 1, p + 4 + u32(d, p + 4) - 1, arr(p + 8, 2), d[p + 12]
            for j, (g, start) in enumerate(zip(arr(ids, n), arr(ids + 2 * n, n))):
                self.halves[g] = self.split(start, d[counts + k * j:counts + k * (j + 1)])
        for i in range(d[0x16]):
            p = c + 16 * i
            ids, lists, (mask, n), k = p + u32(d, p) - 1, p + 4 + u32(d, p + 4) - 1, arr(p + 8, 2), d[p + 12]
            for j, (g, start) in enumerate(zip(arr(ids, n), arr(ids + 2 * n, n))):
                o = vals + 2 * u16(d, lists + 2 * j * k)
                self.valued[g] = start, arr(o + 2, u16(d, o))

    @staticmethod
    def split(start, counts):
        out = []
        for n in counts:
            out.append(tuple(range(start, start + n)))
            start += n
        return out


def subject_index(d):
    """lines_psindex / lines_tsindex: {group, player or team, clips, 0}, clips one after the other."""
    out, clip = defaultdict(dict), 0
    for g, who, n, _ in struct.iter_unpack(">4I", d[4:4 + 16 * u32(d, 0)]):
        out[g][who] = tuple(range(clip, clip + n))
        clip += n
    return out


def bank_table(d):
    """<bank>.iff -> [(seconds, offset, size)] in <bank>.bin. A clip's length stands in the entry after its own."""
    t = [struct.unpack_from(">fI", d, 0x58 + 8 * i) for i in range(u32(d, 0x40) + 1)]
    return [(b[0], a[1], b[1] - a[1]) for a, b in zip(t, t[1:])]


def roster(d):
    """Player id -> (first, last) name. Records are bit-packed; the id is a 14-bit field 1,011 bits before the first name."""
    out = {}
    for m in re.finditer(rb"(?=([A-Z][A-Za-z.' -]{0,15}\0+)([A-Z][A-Za-z.' \-]{1,20}\0{4,}))", d):
        p = m.start()
        if len(m[1]) == 16 and p >= 128:
            pid = int.from_bytes(d[p - 127:p - 124], "big") >> 5 & 0x3FFF
            if 0 < pid < 3000:
                out[pid] = tuple(x.strip(b"\0 ").decode() for x in m.groups())
    return out


class Source:
    def __init__(self, root):
        self.arc = Archive(root)
        load = lambda n: self.arc.unpack(self.arc.find(f"AUDIO/{n}.IFF"))
        self.table = {b: bank_table(load(b)) for b in BANKS}
        self.lines, self.names, self.nick = (Index(load(n + "index")) for n in ("lines", "players", "teams"))
        self.by_player, self.by_team = (subject_index(load(n + "index")) for n in ("lines_ps", "lines_ts"))
        for bank, idx in (("lines_ps", self.by_player), ("lines_ts", self.by_team)):
            need(sum(len(c) for g in idx.values() for c in g.values()) == len(self.table[bank]), bank + ": clip count differs from its index")
        self.surname = {}
        for line in self.arc.unpack(self.arc.files[NAMES_CSV[0]], NAMES_CSV[1]).decode("latin-1").split("\r\n"):
            f = line.split(",")
            if f[0].endswith("*") and norm(f[1]) and int(f[0][:-1]) in self.names.valued:     # the others have no clips
                self.surname.setdefault(norm(f[1]), int(f[0][:-1]))
        self.roster = {}
        for h, o in ROSTERS:
            self.roster.update(roster(self.arc.unpack(self.arc.files[h], o)))


# ---- audio ---------------------------------------------------------------------------------------------
C1, C2 = (0, 240, 460, 392), (0, 0, -208, -220)     # predictor pairs, 1/256


def xas_encode(pcm):
    """EA XAS v1, one channel: int16 samples -> 76 bytes per 128 samples. Each 32-sample group stores its
    first two samples, so all groups are encoded side by side."""
    n = (len(pcm) + 127) // 128 * 4
    x = np.zeros(n * 32, np.int32)
    x[:len(pcm)] = pcm
    x = x.reshape(n, 32)
    head = np.clip((x[:, :2] + 8) & ~15, -32768, 32752)
    best = np.full(n, np.inf)
    out_f, out_s = np.zeros(n, np.int32), np.zeros(n, np.int32)
    out_q = np.zeros((n, 30), np.int32)
    for f in range(4):
        res = np.abs(x[:, 2:] - ((x[:, 1:-1] * C1[f] + x[:, :-2] * C2[f]) >> 8)).max(1)
        fit = 12 - np.clip(np.ceil(np.log2(np.maximum(res, 1) / 7.0)), 0, 12).astype(np.int32)
        for d in (0, 1):
            s = np.minimum(fit + d, 12)
            a, b, step = head[:, 1], head[:, 0], (1 << (20 - s))
            q, err = np.empty((n, 30), np.int32), np.zeros(n)
            for i in range(30):
                pred = a * C1[f] + b * C2[f]
                v = np.clip((((x[:, i + 2] << 8) - pred) + (step >> 1)) // step, -8, 7)
                b, a = a, np.clip((v * step + pred + 128) >> 8, -32768, 32767)
                q[:, i] = v
                err += (a - x[:, i + 2]).astype(np.float64) ** 2
            m = err < best
            best[m], out_f[m], out_s[m], out_q[m] = err[m], f, s[m], q[m]
    frames = np.zeros((n // 4, 76), np.uint8)
    h = np.stack([(head[:, 0] & 0xFFF0) | out_f, (head[:, 1] & 0xFFF0) | out_s], 1).astype("<u2")
    frames[:, :16] = h.reshape(-1, 8).view(np.uint8).reshape(-1, 16)
    b = ((out_q[:, 0::2] & 15) << 4 | (out_q[:, 1::2] & 15)).astype(np.uint8)
    frames[:, 16:] = b.reshape(-1, 4, 15).transpose(0, 2, 1).reshape(-1, 60)
    return frames.tobytes()


BLOCK = 6400        # samples in one stream block, as in the game's own speech bank


def sps(pcm):
    """int16 samples -> one entry of a .sbs: header block, data blocks, end block, padded to 16 bytes."""
    out = struct.pack(">4I", 0x4800000C, 0x14 << 24 | RATE, 0x40000000 | len(pcm), 0)[:12]
    data = xas_encode(pcm)
    for i in range(0, len(pcm), BLOCK):
        d = data[i // 128 * 76:(i + BLOCK) // 128 * 76]
        out += struct.pack(">2I", 0x44000000 | len(d) + 8, min(BLOCK, len(pcm) - i)) + d
    out += b"\x45\0\0\x04"
    return out + bytes(-len(out) % 16)


PACKET, PAYLOAD = 2048, 2048 * 8 - 32      # XMA packet in bytes, and the bits behind its header


def realign(xma):
    """ffmpeg loses 0.3 s where a frame starts right at the start of a later packet. Moves all frames on by a
    few bits, so that none does. The packet header holds, below the 4-bit sequence number, where its first
    frame starts (15 bits from bit 11 up)."""
    first = [u32(xma, o) >> 11 & 0x7FFF for o in range(0, len(xma), PACKET)]
    if len(xma) % PACKET or 0 not in first[1:]:
        return xma
    total = PAYLOAD * len(first)
    bits = int.from_bytes(b"".join(xma[o + 4:o + PACKET] for o in range(0, len(xma), PACKET)), "big")
    starts, end = [], first[0]
    while end + 15 <= total:
        size = bits >> (total - end - 15) & 0x7FFF
        if size == 0x7FFF or size < 15:
            break
        starts.append(end)
        end += size
    shift = next(n for n in range(64, PAYLOAD, 64) if all((p + n) % PAYLOAD for p in starts))
    packets = len(first) + 1
    data = (bits << (PAYLOAD * packets - total - shift)).to_bytes(PAYLOAD // 8 * packets, "big")
    out = b""
    for i in range(packets):
        if i and end + shift <= PAYLOAD * i:
            break
        at = next((p + shift - PAYLOAD * i for p in starts if p + shift >= PAYLOAD * i), 0x7FFF)
        head = u32(xma, min(i, len(first) - 1) * PACKET) & 0x0C0007FF | (i & 15) << 28 | min(at, 0x7FFF) << 11
        out += struct.pack(">I", head) + data[PAYLOAD // 8 * i:PAYLOAD // 8 * (i + 1)]
    return out


def decode_xma(xma, seconds, ffmpeg):
    xma = realign(xma)
    fmt = struct.pack("<HHHHHBB4I2BH", 0x165, 16, 0x10D6, 0, 1, 0, 3, 0, 44100, 0, 0, 0, 1, 1)
    riff = b"WAVEfmt " + struct.pack("<I", len(fmt)) + fmt + b"data" + struct.pack("<I", len(xma)) + xma
    r = subprocess.run([ffmpeg, "-v", "error", "-i", "-", "-ac", "1", "-ar", str(RATE), "-f", "s16le", "-"],
                       input=b"RIFF" + struct.pack("<I", len(riff)) + riff, capture_output=True)
    pcm = np.frombuffer(r.stdout[:len(r.stdout) & ~1], "<i2")[:round((seconds + 0.03) * RATE)]
    if len(pcm) < seconds / 2 * RATE:
        raise RuntimeError("ffmpeg gave no audio: " + r.stderr.decode(errors="replace")[:200])
    return pcm


def part(pcm, begin, end):
    """The samples between two times, with 10 ms ramps where the clip was cut."""
    a, b = round(begin * RATE), min(round(end * RATE), len(pcm))
    out, ramp = pcm[a:b].astype(np.float32), np.linspace(0, 1, RATE // 100, dtype=np.float32)
    if a:
        out[:len(ramp)] *= ramp
    if b < len(pcm):
        out[-len(ramp):] *= ramp[::-1]
    return out.astype(np.int16)


def convert(job):
    path, arc, start, clips, ffmpeg = job
    out, short = [], 0
    for sec, *source in clips:
        if len(source) == 2:
            pcm = decode_xma(arc.read(start, *source), sec, ffmpeg)
        else:
            pcm = np.concatenate([part(decode_xma(arc.read(start, o, n), whole, ffmpeg), begin, end)
                                  for o, n, begin, end, whole in zip(*[iter(source)] * 5)])
        short += len(pcm) < (sec - 0.05) * RATE
        out.append(sps(pcm))
    with open(path + ".tmp", "wb") as f:
        f.write(struct.pack(f">{len(out) + 1}I", len(out), *map(len, out)) + b"".join(out))
    os.replace(path + ".tmp", path)
    return short


def convert_all(src, used, cache, ffmpeg, seconds):
    """Converts the clips [(bank, number)] in chunks; returns the chunk files, or None when time ran out."""
    t0, step = time.time(), 64
    jobs, chunks = [], []
    starts = {b: src.arc.find(f"AUDIO/{b}.BIN")[0] for b in BANKS}
    os.makedirs(cache, exist_ok=True)
    by_bank = defaultdict(set)
    for b, c in used:
        by_bank[b].add(c // step)
    for b in BANKS:
        for k in sorted(by_bank[b]):
            clips = [c for c in range(k * step, min((k + 1) * step, len(src.table[b]))) if (b, c) in used]
            cuts = [src.table[b][c] for c in clips if len(src.table[b][c]) > 3]
            key = zlib.crc32(repr((clips, RATE, BLOCK, 2, *cuts)).encode())
            path = os.path.join(cache, f"{b}_{k:04d}_{key:08x}.xas")
            chunks.append((path, [(b, c) for c in clips]))
            if not os.path.exists(path):
                jobs.append((path, src.arc, starts[b], [src.table[b][c] for c in clips], ffmpeg))
    print(f"audio: {len(used)} clips, {len(jobs)} of {len(chunks)} chunks to convert")
    if jobs:
        with Pool() as pool:
            short = 0
            for i, n in enumerate(pool.imap_unordered(convert, jobs), 1):
                short += n
                if seconds and time.time() - t0 > seconds and i < len(jobs):
                    pool.terminate()
                    print(f"stopped after {i} chunks, {len(jobs) - i} left: run again to go on")
                    return None
        print(f"{short} clips came out shorter than 2K8 says")
    return chunks


def read_chunk(path):
    with open(path, "rb") as f:
        d = f.read()
    n = u32(d, 0)
    o = 4 + 4 * n
    for size in struct.unpack_from(f">{n}I", d, 4):
        yield d[o:o + size]
        o += size


# ---- the map: event -> sentences -----------------------------------------------------------------------
class Phrase:
    """clips: {parameter values: clips}; params: the parameters behind them, by name."""

    def __init__(self, key, params, clips):
        self.key, self.params, self.clips = key, params, {v: c for v, c in clips.items() if c}


class Phrases:
    def __init__(self, src, names, firsts, params):
        self.src, self.sets, self.cache = src, {}, {}
        self.value = {name: {label: v for v, label in labels.items()} for name, labels in params.values()}
        self.roster_ids = defaultdict(set)
        for pid, (first, last) in src.roster.items():
            self.roster_ids[norm(last)].add(pid)
            self.roster_ids[norm(first), norm(last)].add(pid)
        self.surnames, self.firsts = names.of, firsts
        self.team = dict(NHL) | NATIONS | HISTORIC
        for tid, shown in names.teams.items():
            for theirs, nick in NICKNAMES.items():
                if tid not in self.team and any(t.lower().endswith(nick.lower()) for t in shown):
                    self.team[tid] = theirs

    def group(self, token):
        """'460', '460!', '460*', '20280.2', '105.0-2', '305.0[1.78-]', '1-9', '@goal', comma lists -> clips"""
        out = []
        for t in token.split(","):
            m = re.fullmatch(r"(@\w+)([!*]?)|(\d+)(?:-(\d+))?(:h)?([!*]?)|(\d+)\.(\d+)(?:-(\d+)|\[([\d.]*)-([\d.]*)\])?", t)
            need(m, f"map: '{t}' is not a line group")
            if m[1]:
                need(m[1] in self.sets, f"map: {m[1]} is not defined")
                out += self.group(",".join(x if x[-1] in "!*" else x + m[2] for x in self.sets[m[1]].split(",")))
                continue
            if m[7]:
                flat = sum(self.src.lines.halves.get(int(m[7]), ()), ())
                lo, hi = int(m[8]), int(m[9] or m[8])
                need(lo <= hi < len(flat), f"map: group {t} does not exist")
                out += flat[lo:hi + 1] if m[10] is None else [self.cut(flat[lo], float(m[10] or 0), float(m[11] or 0))]
                continue
            lo, hi = int(m[3]), int(m[4] or m[3])
            ids = [g for g in range(lo, hi + 1) if g in self.src.lines.halves and not (m[5] and g & 1)]
            need(ids, f"map: line group {t} does not exist")
            for g in ids:
                h = self.src.lines.halves[g]
                # halves: calm, excited; either may be missing
                pick = sum(h, ()) if m[6] == "*" or len(h) == 1 else h[1] or h[0] if m[6] else h[0] or h[1]
                out += pick
        return tuple(sorted(set(out)))

    def cut(self, clip, begin, end):
        """A part of a clip becomes a clip of its own: {seconds, offset, size, begin, end, seconds of the whole}."""
        table = self.src.table["lines"]
        whole, offset, size = table[clip]
        end = end or whole
        need(begin < end <= whole, f"map: line clip {clip} has no part {begin}-{end}")
        entry = end - begin, offset, size, begin, end, whole
        if entry not in table:
            table.append(entry)
        return table.index(entry)

    def splice(self, parts):
        """Parts of surnames in one clip: {seconds, then offset, size, begin, end, seconds of the whole for each}."""
        entry = []
        for name, begin, end in parts:
            start, kinds = self.src.names.valued[self.src.surname[name]]
            whole, offset, size = self.src.table["players"][start + kinds.index(1)]
            entry += offset, size, begin, end or whole, whole
        entry = sum(e - b for b, e in zip(entry[2::5], entry[3::5])), *entry
        table = self.src.table["players"]
        if entry not in table:
            table.append(entry)
        return "players", table.index(entry)

    def names(self, delivery):
        out = {}
        for pid, last in self.surnames.items():
            for n in sorted(last):
                start, kinds = self.src.names.valued.get(self.src.surname.get(n), (0, ()))
                if delivery in kinds:
                    out[pid,] = (("players", start + kinds.index(delivery)),)
                    break
            else:
                if delivery == 1:       # names only found among the lines recorded per player
                    out[pid,] = self.get(f"S{PLAIN_NAME}").clips.get((pid,), ())
        return Phrase(f"P{delivery}", ("player_ID",), out)

    def said_by_name(self, g):
        need(g in self.src.by_player, f"map: S{g} does not exist")
        out = {}
        for pid, last in self.surnames.items():
            ids = set()
            for n in last:
                keys = [(f, n) for f in self.firsts.get(pid, ())] if g in FULL_NAME else [n]
                for k in keys:
                    ids |= self.roster_ids.get(k, set())
            out[pid,] = tuple(("lines_ps", c) for i in sorted(ids) for c in self.src.by_player[g].get(i, ()))
        return Phrase(f"S{g}", ("player_ID",), out)

    def said_by_team(self, g, anybody):
        need(g in self.src.by_team, f"map: T{g} does not exist")
        clips = lambda t: tuple(("lines_ts", c) for c in self.src.by_team[g].get(t, ()))
        if anybody:
            return Phrase(f"T{g}/99", (), {(): clips(ANY_TEAM)})
        return Phrase(f"T{g}", ("team_ID",), {(t,): clips(o) for t, o in NHL.items() if t not in (WINNIPEG, ARIZONA)})

    def nickname(self, delivery):
        out = {}
        for tid, theirs in (self.team | {WINNIPEG: JETS}).items():
            start, kinds = self.src.nick.valued.get(theirs, (0, ()))
            if delivery in kinds:
                out[tid,] = (("teams", start + kinds.index(delivery)),)
        if delivery == 1:
            out |= {(tid,): (self.splice(parts),) for tid, parts in SPLICED.items()}
        return Phrase(f"K{delivery}", ("team_ID",), out)

    def score(self):
        out, one = {}, sum(self.src.lines.halves[8001], ())     # 8001: "1 to 1" .. "15 to 1" as a plain group
        for lo in range(10):
            start, highs = (one[0], tuple(range(1, len(one) + 1))) if lo == 1 else self.src.lines.valued[8000 + lo]
            for i, hi in enumerate(highs):
                if hi < 10:
                    out[hi * 10 + lo,] = (("lines", start + i),)
        return out

    def scoreless(self):
        """0-0 by period: "No score here in the first" and so on"""
        out = {}
        for g, label in ((9401, "FIRST_PERIOD"), (9402, "SECOND_PERIOD"), (9403, "THIRD_PERIOD")):
            out[0, self.value["period"][label]] = self.line(g)
        return Phrase("SCORELESS", ("recap_score", "period"), out)

    def rivalry(self):
        out = {}
        for t in self.sets["@rivalries"].split(","):
            g, i = map(int, t.split("."))
            start, visitors = self.src.lines.valued[g]
            pair = [next(k for k, v in NHL.items() if v == x) for x in ((g - 22001) // 10, visitors[i])]
            out[tuple(pair)] = (("lines", start + i),)
        return Phrase("RIVALRY", ("team_home", "team_away"), out)

    def playoff_intro(self):
        """1630 + 10 * (0 west, 1 east, 2 west, ..) + game - 1 for three rounds, 1690 + game - 1 for the final"""
        out, rounds, sides = {}, self.value["part1_playoff_round"], self.value["part1_conference"]
        for game in range(1, 8):
            for side, conference in enumerate(("WESTERN_CONFERENCE", "EASTERN_CONFERENCE")):
                for r in range(3):
                    out[rounds[f"ROUND_{r + 1}"], 10 * game + 7, sides[conference]] = self.line(1629 + 20 * r + 10 * side + game)
            for conference in ("WESTERN_CONFERENCE", "EASTERN_CONFERENCE", "GENERIC_CONFERENCE"):
                out[rounds["ROUND_4"], 10 * game + 7, sides[conference]] = self.line(1689 + game)
        return Phrase("PLAYOFF_INTRO", ("part1_playoff_round", "part1_game_X_of_X", "part1_conference"), out)

    def playoff_signoff(self):
        """1530, 1550, 1570, 1590 for the rounds: + games played - 1 while the series goes on, + 6 for its end
        in seven games, + 7, 8, 9 in four, five, six. The series stands as it is after tonight's game."""
        out, rounds, series = {}, self.value["ft_playoff_round"], self.value["ft_series_position"]
        for r in range(4):
            for label, position in series.items():
                m = re.fullmatch(r"(?:UP|DOWN|TIED)_(\d)_(\d)", label)
                if m:
                    games = int(m[1]) + int(m[2])
                    add = games - 1 if "4" not in m.groups() else {7: 6, 4: 7, 5: 8, 6: 9}[games]
                    out[rounds[f"ROUND_{r + 1}"], 10 * games + 7, position] = self.line(1530 + 20 * r + add)
        return Phrase("PLAYOFF_SIGNOFF", ("ft_playoff_round", "ft_game_X_of_X", "ft_series_position"), out)

    def line(self, g):
        return tuple(("lines", c) for c in self.group(f"{g}*"))

    def by_value(self, token):
        name, _, rest = token[1:-1].strip().partition(" ")
        need(name in self.value, f"map: parameter {name} does not exist")
        out, other = {}, None
        for part in rest.split("|"):
            label, _, g = part.strip().partition("=")
            clips = tuple(("lines", c) for c in self.group(g))
            if label == "*":
                other = clips
            else:
                need(label in self.value[name], f"map: {name} has no value {label}")
                out[self.value[name][label],] = clips
        if other:
            for v in self.value[name].values():
                if v:
                    out.setdefault((v,), other)
        return Phrase(token, (name,), out)

    def get(self, token):
        if token not in self.cache:
            m = re.fullmatch(r"([PSTK])(\d+)(/99)?", token)
            if m:
                n = int(m[2])
                p = {"P": self.names, "S": self.said_by_name, "K": self.nickname}[m[1]](n) if m[1] != "T" else self.said_by_team(n, m[3])
            elif token == "SCORE":
                p = Phrase(token, ("recap_score",), self.score())
            elif token == "SCORE+":
                p = Phrase(token, ("recap_score",), {v: c for v, c in self.score().items() if v != (0,)})
            elif token == "SCORELESS":
                p = self.scoreless()
            elif token == "RIVALRY":
                p = self.rivalry()
            elif token == "PLAYOFF_INTRO":
                p = self.playoff_intro()
            elif token == "PLAYOFF_SIGNOFF":
                p = self.playoff_signoff()
            elif token == "_":
                p = Phrase("_", (), {(): (("silence", 0),)})
            elif token[0] == "{":
                p = self.by_value(token)
            else:
                p = Phrase(token, (), {(): tuple(("lines", c) for c in self.group(token))})
            need(p.clips, f"map: '{token}' has no clips")
            self.cache[token] = p
        return self.cache[token]

    def sentence(self, text):
        """One written sentence -> [[phrase]]; a pair 10840~10892 stands for many."""
        words = re.findall(r"\{[^}]*\}|\S+", text)
        m = re.fullmatch(r"(\d+)~(\d+)", words[0]) if len(words) == 1 else None
        if m:
            have = self.src.lines.halves
            pairs = [g for g in range(int(m[1]), int(m[2]) + 1, 2) if g in have and g + 1 in have]
            need(pairs, f"map: {text} does not exist")
            return [[self.get(f"{g}*"), self.get(f"{g + 1}*")] for g in pairs]
        return [[self.get(w) for w in words]]


def read_map(path, phrases, events, spoken):
    """event -> [(priority, [phrase])]; spoken: the events Legacy has lines for, all that a pattern without + reaches"""
    rules = []
    for no, line in enumerate(open(path, encoding="utf-8"), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        left, eq, right = line.partition(" = ")
        need(eq, f"map line {no}: no ' = '")
        if left.startswith("@"):
            phrases.sets[left.strip()] = right.strip().replace(" ", "")
        else:
            rules.append((no, left.split(), right.strip()))
    out, hit = {}, set()
    for name in events:
        for no, patterns, right in rules:
            fits = [p for p in patterns if fnmatchcase(name, p.lstrip("+")) and (name in spoken or p[0] == "+")]
            if not fits:
                continue
            hit |= {(no, p) for p in fits}
            first, _, second = right.partition(" // ")
            sentences = [(1, s) for t in first.split(" ; ") for s in phrases.sentence(t.strip())]
            if second:
                sentences += [(2, s) for t in second.split(" ; ") for s in phrases.sentence(t.strip())]
            else:       # a T line without a named team is a fallback of its own
                for t in first.split(" ; "):
                    m = re.fullmatch(r"(T\d+)( \d[\d.,]*)?", t.strip())
                    if m and ANY_TEAM in phrases.src.by_team[int(m[1][1:])]:
                        sentences += [(2, s) for s in phrases.sentence(m[1] + "/99" + (m[2] or ""))]
            have = set(events[name])
            for _, s in sentences:
                for p in s:
                    need(set(p.params) <= have, f"map line {no}: {name} has no {', '.join(p.params)} for {p.key}")
            out[name] = sentences
            break
    for no, patterns, _ in rules:
        for p in patterns:
            if (no, p) not in hit:
                print(f"map line {no}: {p} fits no event (or an earlier rule took it)")
    return out


# ---- Legacy's files --------------------------------------------------------------------------------------
def fnv(name):
    h = 0x811C9DC5
    for c in name.encode():
        h = (h * 0x01000193 & 0xFFFFFFFF) ^ c
    return h


class Sentences:
    """sentencedata.bin: buckets by FNV-1 of the event name -> events -> sentences -> words."""

    def __init__(self, d):
        need(d[:8] == b"SPC0PS30", "not a sentence table")
        self.head, self.n = bytes(d[:0x18]), u32(d, 0x10)
        self.events = {}
        for i in range(self.n):
            c, o = struct.unpack_from(">2I", d, 0x18 + 8 * i)
            for k in range(c):
                e = u32(d, o + 8 * k + 4)
                ns = u32(d, e)
                name = cstr(d, e + 8 + 4 * ns)
                need(fnv(name) % self.n == i, "sentence hash differs from the game's")
                self.events[name] = [self.read(d, s) for s in struct.unpack_from(f">{ns}I", d, e + 8)]

    @staticmethod
    def read(d, o):
        sid, weight, priority, nw = struct.unpack_from(">4I", d, o)
        words = []
        for q in struct.unpack_from(f">{nw}I", d, o + 16):
            words.append((d[q], [struct.unpack_from(">3I", d, q + 4 + 12 * j) for j in range(d[q + 2])]))
        return priority, words

    def pack(self):
        buckets = [[] for _ in range(self.n)]
        for name in self.events:
            buckets[fnv(name) % self.n].append(name)
        out = bytearray(self.head) + bytes(8 * self.n)
        sid = 1
        for i, names in enumerate(buckets):
            struct.pack_into(">2I", out, 0x18 + 8 * i, len(names), len(out) if names else 0xFFFFFFFF)
            at = len(out)
            out += bytes(8 * len(names))
            for k, name in enumerate(names):
                struct.pack_into(">2I", out, at + 8 * k, 0, len(out))
                sentences = self.events[name]
                e = len(out)
                raw = name.encode() + b"\0"
                out += struct.pack(">2I", len(sentences), 0) + bytes(4 * len(sentences)) + raw + bytes(-len(raw) % 4)
                for j, (priority, words) in enumerate(sentences):
                    struct.pack_into(">I", out, e + 8 + 4 * j, len(out))
                    s = len(out)
                    out += struct.pack(">4I", sid, 100, priority, len(words)) + bytes(4 * len(words))
                    sid += 1
                    for w, (pool, params) in enumerate(words):
                        struct.pack_into(">I", out, s + 16 + 4 * w, len(out))
                        out += bytes((pool, 0, len(params), 0)) + b"".join(struct.pack(">3I", *p) for p in params)
        return bytes(out)


FIXED = 0x02FFFFFF


def from_event(i):
    """A word parameter taken from the event's parameter i."""
    return 0x01000000 | i << 16 | (i + 1 if i else 1) << 8 | i


def pool_for(event, phrase, seconds, pool):
    """The repetition pool of a phrase; pool: the one Legacy uses for this event, or 1."""
    if phrase.key[0] in "PK_":      # names and pauses
        return 1
    if not MUST_SPEAK.match(event):
        if SCORE_GROUPS.fullmatch(phrase.key):
            return SCORES
        clips = [c for cs in phrase.clips.values() for c in cs]
        if sum(map(seconds, clips)) >= STORY_SECONDS * len(clips):
            return STORY
    return LINES if pool == 1 else pool


def add_pools(d):
    """repetitionpools.bin with POOLS. Header, count at +0x10, {number, offset} from +0x18 on, the records behind.
    TIM0 record: number, mode, clips, 0, seconds, 0 x 5, name."""
    need(d[:8] == b"REP0PS30" and u32(d, 0x1C) == 0x18 + 8 * u32(d, 0x10), "not a table of repetition pools")
    n, shift = u32(d, 0x10), 8 * len(POOLS)
    table = [(u32(d, 0x18 + 8 * i), u32(d, 0x1C + 8 * i) + shift) for i in range(n)]
    body = d[0x18 + 8 * n:]
    for number, (name, mode, clips, seconds) in POOLS.items():
        need(all(number != i for i, _ in table), f"repetition pool {number} is taken")
        table.append((number, 0x18 + 8 * n + shift + len(body)))
        name = name.encode() + bytes(4 - len(name) % 4)
        body += b"TIM0" + struct.pack(">4If5I", number, mode, clips, 0, seconds, *[0] * 5) + name
    return d[:0x10] + struct.pack(">I", len(table)) + d[0x14:0x18] + b"".join(struct.pack(">2I", *x) for x in table) + body


def build(mapped, events, legacy, param_id, sample, seconds):
    """-> (event -> sentences, graffiti map); seconds: clip -> its length"""
    number, graffiti, out = {}, defaultdict(set), {}
    for name, sentences in mapped.items():
        # the repetition pool Legacy uses for this kind of event; 1 is the general one (names, pauses)
        pools = Counter(pool for _, words in legacy.get(name, ()) for pool, _ in words if pool != 1)
        pool = pools.most_common(1)[0][0] if pools else 1
        rows = []
        for priority, phrases in sentences:
            words = []
            for p in phrases:
                v = number.setdefault(p.key, 1000 + len(number))
                kind = 1 + len(p.params)
                params = [(FIXED, P_PHRASE, v)]
                params += [(from_event(events[name].index(q)), param_id[q], 0xFFFFFFFF) for q in p.params]
                words.append((pool_for(name, p, seconds, pool), params))
                for values, clips in p.clips.items():
                    ids = [sample[c] for c in clips]
                    graffiti[P_PHRASE, v, kind].update(ids)
                    for q, x in zip(p.params, values):
                        graffiti[param_id[q], x, kind].update(ids)
            rows.append((priority, words))
        out[name] = rows
    return out, {k: tuple(sorted(v)) for k, v in graffiti.items()}


def rebuild_contexts(d):
    """contexts.bin with OPENING_FACEOFFS and PLAYOFF_SIGNOFF put into effect.

    A table {number, record} stands right before the first record. Record: [1] priority, [2] conditions << 24 |
    groups << 16 | probability, [9] speech event, [12] list of conditions, [13] list of groups, [14] name. Condition: arguments,
    their list, script, name. The conditions used here have no arguments."""
    need(d[:8] == b"CTX0PS30", "not a context table")
    d, count, words = bytearray(d), u32(d, 0x10), u32(d, 0x28)
    table = next((o for o in range(0x30, len(d) - 8, 4) if not u32(d, o) and u32(d, o + 4) == o + 8 * count), None)
    need(table, "contexts.bin: no table of contexts")
    records = [u32(d, table + 8 * i + 4) for i in range(count)]
    found, scripts = {}, {}
    for o in records:
        listed = u32(d, o + 48)
        conditions = [u32(d, listed + 4 * k) for k in range(d[o + 8])]
        found.setdefault(cstr(d, u32(d, o + 56)), (o, conditions))
        for c in conditions:
            if not u32(d, c):
                scripts.setdefault(cstr(d, words + u32(d, c + 12)), bytes(d[c:c + 16]))
    for name, wanted in OPENING_FACEOFFS.items():
        need(name in found and all(w in scripts for w in wanted), f"contexts.bin: {name} or its conditions not found")
        o, conditions = found[name]
        need(len(conditions) >= len(wanted) and bytes(d[conditions[0]:conditions[0] + 16]) == scripts["_FALSE"],
             f"contexts.bin: {name} is not the switched off context expected")
        for c, w in zip(conditions, wanted):
            d[c:c + 16] = scripts[w]
        struct.pack_into(">I", d, o + 4, OPENING_PRIORITY)
        d[o + 8], d[o + 9] = len(wanted), 0         # in no group, so that nothing else counts as said
        struct.pack_into(">I", d, o + 52, 0xFFFFFFFF)
    need(all(n in found for n in (*SIGNOFF_PRIORITY, PLAYOFF_SUMMARY)), "contexts.bin: no playoff sign-off found")
    for name, priority in SIGNOFF_PRIORITY.items():
        struct.pack_into(">I", d, found[name][0] + 4, priority)
    (a, _), (b, conditions) = found[PLAYOFF_SIGNOFF], found[PLAYOFF_SUMMARY]
    d[a + 36:a + 40], d[b + 36:b + 40] = d[b + 36:b + 40], d[a + 36:a + 40]
    need(not u32(d, conditions[0]), "contexts.bin: the first condition of the playoff summary has arguments")
    d[conditions[0]:conditions[0] + 16] = scripts["_FALSE"]
    return bytes(d)


def pack_sbr(head, sizes):
    """sizes: {sample number: bytes in the .sbs}, in the order of the .sbs. -> .sbr"""
    n = len(sizes)
    recs = 0xB6 + 10 * n
    table = recs + 6 * n
    out = bytearray(head[:0xB6])
    struct.pack_into(">I", out, 0x1C, n)
    offs, o = {}, 16
    for sid, size in sizes.items():
        offs[sid] = o
        o += size
    order = sorted(sizes)
    out += b"".join(struct.pack(">IHI", sid, 1, recs + 6 * i) for i, sid in enumerate(order))
    out += b"".join(struct.pack(">HI", 0, table + 4 * i) for i in range(n))
    out += struct.pack(f">{n}I", *(offs[sid] for sid in order))
    return bytes(out)


def check(out, events, mapped):
    """Reads the finished files back the way the game does and tries every event."""
    p = lambda n: os.path.join(out, "pbp_eng_" + n)
    load = lambda n: open(p(n), "rb").read()
    sen, g, sbr = Sentences(load("sentencedata.bin")), Graffiti(load("graffitidata.bin")), load("samples.sbr")
    need(set(sen.events) == set(mapped), "check: events differ")
    n = u32(sbr, 0x1C)
    where = {}
    for i in range(n):
        sid, _, rec = struct.unpack_from(">IHI", sbr, 0xB6 + 10 * i)
        where[sid] = u32(sbr, u32(sbr, rec + 2))
    size = os.path.getsize(p("samples.sbs"))
    with open(p("samples.sbs"), "rb") as f:
        for o in where.values():
            f.seek(o)
            h = f.read(8)
            need(h[:4] == b"\x48\0\0\x0C" and h[4] == 0x14 and o < size, f"check: no clip at {o:#x}")
    seen = set()
    for name, sentences in sen.events.items():
        need(any(priority == 1 for priority, _ in sentences), f"check: {name} has no first choice")
        for _, words in sentences:
            for _, params in words:
                kind = len(params)
                base = set(g.map[params[0][1], params[0][2], kind])
                need(base and base <= where.keys(), f"check: {name} names clips that do not exist")
                reach = base
                for how, pid, _ in params[1:]:
                    i = how >> 16 & 0xFF
                    need(how == from_event(i) and i < len(events[name]), f"check: {name}: wrong parameter")
                    reach = reach & set().union(*(v for k, v in g.map.items() if k[0] == pid and k[2] == kind))
                need(reach == base, f"check: {name}: clips no parameter value reaches")
                seen |= base
    print(f"check: {len(sen.events)} events, {n} clips, {len(seen)} of them reachable, .sbs {size / 1e6:.0f} MB")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--nhl2k8", required=True, help="NHL 2K8 (Xbox 360) folder with the files 0A..0H")
    ap.add_argument("--legacy", required=True, help="unmodified NHL Legacy export folder (audio/ and db/)")
    ap.add_argument("--out", required=True, help="mod folder to create")
    ap.add_argument("--team", nargs="?", const="cole", metavar="NAME",
                    help="write USRDIR/commentary/NAME/audio (default %(const)s), for the game's Commentary Team "
                         "setting, instead of replacing the game's own announcers")
    ap.add_argument("--map", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "nhl_2k8_commentary_map.txt"))
    ap.add_argument("--cache", help="folder for converted clips (default: <out>_cache)")
    ap.add_argument("--ffmpeg", default="ffmpeg")
    ap.add_argument("--seconds", type=float, default=0, help="stop converting audio after this time; run again to go on")
    ap.add_argument("--check", action="store_true", help="only report what the map covers, write nothing")
    a = ap.parse_args()

    def legacy(sub, name):
        path = os.path.join(a.legacy, "audio", sub, name)
        need(os.path.isfile(path), path + " not found")
        with open(path, "rb") as f:
            return f.read()

    src = Source(a.nhl2k8)
    db = os.path.join(a.legacy, "db", "nhlng.db")
    names, firsts = Names(db), defaultdict(set)
    for pid, first, _ in Tdb(db).rows("cPbu", ("Nzao",), ("PedH", "RMbQ")):
        if pid < SURNAMES:
            firsts[pid].add(norm(first))
    raw_events, params = subscr(legacy("speech", "pbp_eng_speecheventsubscr.bin"))
    events = {n: ps for n, (_, ps) in raw_events.items()}
    param_id = {name: pid for pid, (name, _) in params.items()}
    sen = Sentences(legacy("speech", "pbp_eng_sentencedata.bin"))
    phrases = Phrases(src, names, firsts, params)
    mapped = read_map(a.map, phrases, events, set(sen.events))
    extra = len(mapped.keys() - sen.events.keys())
    print(f"events with a line: {len(mapped) - extra} of the {len(sen.events)} Legacy speaks, and {extra} more")
    spoken = {v for (v,) in phrases.get("P1").clips}
    print(f"players with a spoken name: {sum(x in spoken for x, _ in names.players)} of {len(names.players)}")

    used = {c for ss in mapped.values() for _, s in ss for p in s for cs in p.clips.values() for c in cs}
    order = [("silence", 0)] + sorted(used - {("silence", 0)}, key=lambda c: (BANKS.index(c[0]), c[1]))
    sample = {c: 1000 + i for i, c in enumerate(order)}
    print(f"length of the clips: {sum(src.table[b][c][0] for b, c in order[1:]) / 3600:.1f} hours")
    if a.check:
        return
    chunks = convert_all(src, set(order[1:]), a.cache or a.out.rstrip("/\\") + "_cache", a.ffmpeg, a.seconds)
    if chunks is None:
        sys.exit(3)

    out = os.path.join(a.out, "USRDIR", *(["commentary", a.team] if a.team else []), "audio")
    for sub in ("speech", "context"):
        os.makedirs(os.path.join(out, sub), exist_ok=True)
    sizes = {}
    with open(os.path.join(out, "speech", "pbp_eng_samples.sbs"), "wb") as f:
        f.write(b"SBKS" + bytes(12))
        d = sps(np.zeros(RATE // 4, np.int16))
        f.write(d)
        sizes[sample["silence", 0]] = len(d)
        for path, clips in chunks:
            for c, d in zip(clips, read_chunk(path)):
                f.write(d)
                sizes[sample[c]] = len(d)

    files = {n: legacy("context", n) for n in CONTEXT}
    files.update({n: legacy("speech", n) for n in SPEECH})
    g = Graffiti(files["pbp_eng_graffitidata.bin"])
    legacy_events = sen.events
    sen.events, g.map = build(mapped, events, legacy_events, param_id, sample, lambda c: src.table[c[0]][c[1]][0] if c[0] in src.table else 0)
    files["pbp_eng_repetitionpools.bin"] = add_pools(files["pbp_eng_repetitionpools.bin"])
    files["pbp_eng_contexts.bin"] = rebuild_contexts(files["pbp_eng_contexts.bin"])
    files["pbp_eng_sentencedata.bin"] = sen.pack()
    files["pbp_eng_graffitidata.bin"] = g.pack()
    files["pbp_eng_samples.sbr"] = pack_sbr(files["pbp_eng_samples.sbr"], sizes)
    # keywords.bin names Legacy's own samples: replaced by a table that matches none
    kw = legacy("speech", "pbp_eng_keywords.bin")
    files["pbp_eng_keywords.bin"] = kw[:0x10] + struct.pack(">5I", 2, 0x7FFFFFFE, 1, 0x7FFFFFFF, 1)
    for name, d in files.items():
        with open(os.path.join(out, "context" if name in CONTEXT else "speech", name), "wb") as f:
            f.write(d)
    check(os.path.join(out, "speech"), events, mapped)
    print("wrote " + a.out)


if __name__ == "__main__":
    main()
