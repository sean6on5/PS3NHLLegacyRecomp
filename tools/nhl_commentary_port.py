"""Port NHL 14's commentary (Gary Thorne / Bill Clement) into NHL Legacy as a mod folder.

  python tools/nhl_commentary_port.py --nhl14 <NHL 14 export> --legacy <NHL Legacy export> --out <mod folder>
                                      [--sbs <pbp_eng_samples.sbs>] [--no-audio]

Both exports are folders with audio/ and db/ as unpacked from the games' own archives. The result is
<mod folder>/USRDIR/audio/... for the launcher's mods list. No game data is part of this script.

Copying NHL 14's files over as they are nearly works, because the engine, the file formats and the
game-state variables the scripts read are the same. What differs, and what this fixes:

  1. Triggers. The game looks up "trigger_HIT" etc. by name AND a 16-bit id that depends on the
     parameter list (Csis lookup, 00A5EDAC: the file id may differ, name + id may not). Legacy added
     or renamed parameters in 15 triggers (goal, hit, pass, carry, ...), so their ids changed and
     NHL 14's versions are never found. Every change appends or renames in place, so NHL 14's
     definition still reads its own values from the front: giving it Legacy's id is enough.
  2. Player names. Ids from 30000 up are a surname list numbered alphabetically per game, so the same
     number is another name in each. The name lines are re-keyed to Legacy's numbers by surname.
  3. Penalty types. Legacy dropped four "broke / knocked stick away" bits and moved the later ones.
  4. pbp_eng_keywords.bin (new in Legacy) refers to Legacy's own sample numbers: replaced by a table
     that matches no sample.
  5. A few AHL / OHL team ids were handed to a relocated team: those lines are dropped.
  6. The Nordiques and the Whalers of mods use the sound ids of the Remparts and the Wolf Pack, Vegas has none: see
     nhl_commentary_historic.py. Needs libspeex; --keep-remparts leaves this out.

NHL 14 also keeps its announcers quieter than Legacy does. --as-shipped leaves that alone; otherwise:

  7. Waits. Both games have most of the same contexts, and Legacy shortened many of their waits and
     dropped many once-per-game limits. NHL 14's contexts get Legacy's value where it is shorter, and
     the waits its scripts put on whole groups of lines (carries, hits, poke checks) come down too.
  8. Lines that were recorded and set up but switched off (condition "_FALSE") are switched on where
     their other conditions describe the moment, or where Legacy switched them on.
"""
import argparse
import bisect
import csv
import difflib
import os
import shutil
import struct
import sys
import unicodedata
from collections import defaultdict

from nhl_commentary_historic import nhl14_names

SPEECH = ["pbp_eng_" + n for n in ("acmedata.bin", "acmemoduledef.xml", "acmevents.bin", "graffitidata.bin",
          "repetitionpools.bin", "samples.sbr", "sentencedata.bin", "speecheventdef.csi",
          "speecheventsubscr.bin", "speechmoduledef.xml")]
CONTEXT = ["pbp_eng_" + n for n in ("contexteventdef.csi", "contexteventsubscr.bin", "contextgasscript.gas",
           "contextmoduledef.xml", "contexts.bin")]
P_TEAMS = (1, 3, 4, 67, 68)     # team_ID, team_home, team_away, playoff_(non_)focus_team
P_PLAYER, P_PENALTY, P_SHOT = 2, 16, 22
SURNAMES = 30000                # first id of the surname list
NEVER = (0x0019001F, 0x40000000)    # enum constant (bit 30) no penalty type uses
STICK_SCRIPTS = ("penalty_type_slash_broke_stick", "penalty_type_slash_dropped_stick",
                 "penalty_type_hook_broke_stick", "penalty_type_hook_dropped_stick")

# waits kept by a script, in seconds: NHL 14's -> ours (Legacy's own values, but for the player stats)
GROUP_WAITS = {"+Group_Carry_mute_for_4_minutes": (120, 3), "+Group_C_Hits_mute_for_6_minutes": (360, 120),
               "+_Context_mute_poke_check": (15, 5), "+_timer_breakaway_mute": (5, 3),
               "not_after_other_pbp_context": (75, 4.5), "+Group_Stats_mute_for_3_minutes": (180, 120)}
# (trigger, speech event) of switched-off contexts to use -> the condition that takes _FALSE's place
SWITCH_ON = {("CARRY", "CARRY_OZ_ALONG_BLUELINE"): None,
             ("PASS", "PASS_LOW_OZ_AZ_GENERIC"): None, ("PASS", "PASS_TO_PLAYER_OZ_DOWN_LOW"): None,
             ("PASS", "PLY_STAT_2_FIGHTING_MAJORS"): None,
             ("MISS", "PT_2MAN_CHANCE_MULTIPLE_NO_GOALS"): None, ("MISS", "PT_2MAN_CHANCE_MULTIPLE_SCORED"): None,
             ("GOALIE_COVERS_UP", "PT_2MAN_CHANCE_MULTIPLE_NO_GOALS"): None,
             ("GOALIE_COVERS_UP", "PT_2MAN_CHANCE_MULTIPLE_SCORED"): None,
             ("FACEOFF_SETUP", "FIGHT_EFFECT_WAS_WINNING_STILL_WINNING"): None,
             ("FACEOFF_SETUP", "FIGHT_EFFECT_WAS_LOSING_NOW_WINNING"): None,
             ("GOAL_REPLAY", "GOAL_REPLAY_5_HOLE"): None, ("GOAL_REPLAY", "GOAL_REPLAY_PWR_FWD_SLOT"): None,
             ("GOAL_REPLAY", "GOAL_REPLAY_FROM_CROSS_ICE_PASS"): "pass_cross_ice_pass_OZ",
             ("STORYTELLING", "INJURY_NIS_BACK_TO_DRESSING_ROOM"): None,
             ("STORYTELLING", "INJURY_NIS_BACK_TO_DRESSING_ROOM_ARM"): None,
             ("STORYTELLING", "INJURY_NIS_BACK_TO_DRESSING_ROOM_BODY"): None,
             ("STORYTELLING", "INJURY_NIS_BACK_TO_DRESSING_ROOM_LOWER_BODY"): None,
             ("STORYTELLING", "INJURY_NIS_BACK_TO_DRESSING_ROOM_WRIST"): None}


def u16(d, o):
    return struct.unpack_from(">H", d, o)[0]


def u32(d, o):
    return struct.unpack_from(">I", d, o)[0]


def cstr(d, o):
    return bytes(d[o:d.index(b"\0", o)]).decode("latin-1")


def need(ok, what):
    if not ok:
        sys.exit("error: " + what)


# ---- event tables (.csi = names + ids, *eventsubscr.bin = the same with parameters) ------------------
def csi_entries(d):
    need(d[:4] == b"MOIR", "not a .csi event table")
    return {cstr(d, u32(d, 0x4C + 24 * i)): 0x4C + 24 * i for i in range(u16(d, 10))}


def subscr(d):
    """name -> (record offset, [parameter names]); parameter id -> (name, {value: label})"""
    need(d[:4] == b"EVT0", "not an event subscription table")
    n, m, t_ev, t_par = struct.unpack_from(">4I", d, 0x14)
    params = {}
    for i in range(m):
        o = u32(d, t_par + 4 * i)
        _, pid, count, _, tab = struct.unpack_from(">5I", d, o)
        labels = {}
        for k in range(count):
            e = u32(d, tab + 4 * k)
            labels[u32(d, e + 4)] = cstr(d, e + 8)
        params[pid] = (cstr(d, o + 20), labels)
    events = {}
    for i in range(n):
        o = u32(d, t_ev + 4 * i)
        k = u32(d, o + 4)
        ids = struct.unpack_from(f">{k}I", d, o + 72)
        events[cstr(d, o + 72 + 4 * k)] = (o, [params[p][0] if p in params else str(p) for p in ids])
    return events, params


def port_triggers(files, leg):
    """Give NHL 14's triggers the ids Legacy looks them up by. Returns the names changed."""
    cdef, csub, ctx = (files["pbp_eng_" + n] for n in ("contexteventdef.csi", "contexteventsubscr.bin", "contexts.bin"))
    names14, names_l = csi_entries(cdef), csi_entries(leg["pbp_eng_contexteventdef.csi"])
    ev14, _ = subscr(csub)
    ev_l, _ = subscr(leg["pbp_eng_contexteventsubscr.bin"])
    uid = u16(cdef, 0x10)
    changed, remap = [], {}
    for name in sorted(ev14.keys() & ev_l.keys()):
        a, b = (u16(t, e[name] + 4) for t, e in ((cdef, names14), (leg["pbp_eng_contexteventdef.csi"], names_l)))
        if a == b:
            continue
        pa, pb = ev14[name][1], ev_l[name][1]
        # same length = renamed parameters; longer = appended ones. Anything else would shift values.
        renamed = {"AI_player_ID": "AI_hitter_ID"}
        front = [p.lower() for p in pb[:len(pa)]]
        need([renamed.get(p, p).lower() if q != p.lower() else q for p, q in zip(pa, front)] == front and len(pb) >= len(pa),
             f"{name}: Legacy's parameters do not start with NHL 14's ({pa} / {pb})")
        remap[uid << 16 | a] = uid << 16 | b
        struct.pack_into(">H", cdef, names14[name] + 4, b)
        o = ev14[name][0] + 20
        need(u32(csub, o) == uid << 16 | a, f"{name}: ids of the two event tables differ")
        struct.pack_into(">I", csub, o, uid << 16 | b)
        changed.append(name)
    for o in range(0, len(ctx) - 3, 4):     # contexts that raise a trigger themselves
        v = u32(ctx, o)
        if v in remap:
            struct.pack_into(">I", ctx, o, remap[v])
    return changed


# ---- scripts -----------------------------------------------------------------------------------------
def port_scripts(files):
    """Legacy has no broken / dropped stick penalties: their checks must not match the reused bits."""
    ctx, gas = files["pbp_eng_contexts.bin"], files["pbp_eng_contextgasscript.gas"]
    s, t = u32(ctx, 0x28), u32(ctx, 0x2C)
    n = u32(gas, 0x24)
    off = sorted(set(u32(gas, 0x28 + 4 * i) for i in range(n))) + [len(gas)]
    at = {}
    p = s
    for name in bytes(ctx[s:t]).split(b"\0"):
        at[p - s] = name.decode("latin-1")
        p += len(name) + 1
    todo = {}
    for o in range(0x30, s - 15, 4):    # {argument count, arguments, script, name}
        c, a, i, nm = struct.unpack_from(">4I", ctx, o)
        if c == 1 and o < s and a < s and i < n and at.get(nm) in STICK_SCRIPTS:
            todo.setdefault(at[nm], set()).add(i)
    need(set(todo) == set(STICK_SCRIPTS) and all(len(v) == 1 for v in todo.values()), f"stick penalty scripts not found ({todo})")
    for name, ids in todo.items():
        o = u32(gas, 0x28 + 4 * ids.pop())
        end = off[bisect.bisect_right(off, o)]
        hits = [x for x in range(o, end - 11, 4) if u32(gas, x) == 0xFFFF008C and u32(gas, x + 4) >> 16 == 0x19
                and u32(gas, x + 8) in (1 << 23, 1 << 24, 1 << 25, 1 << 26)]
        need(len(hits) == 1, f"{name}: unexpected script")
        struct.pack_into(">2I", gas, hits[0] + 4, *NEVER)


def text(d, o):
    """like cstr, for the last string of a file, which has no terminator"""
    e = d.find(b"\0", o)
    return bytes(d[o:e if e >= 0 else len(d)]).decode("latin-1")


# ---- graffitidata.bin: (parameter, value, kind) -> sample numbers ------------------------------------
class Graffiti:
    """Header 0x1C, then buckets {count, offset}, entries {parameter, value, kind, offset}, sample
    lists {count, numbers}; offsets count from 0x1C. Bucket = FNV-1 over the three words (009D4954)."""

    def __init__(self, d):
        need(d[:4] == b"GRF0", "not a graffiti table")
        self.head, self.n, self.map = bytes(d[:0x1C]), u32(d, 0x14), {}
        for i in range(self.n):
            c, o = struct.unpack_from(">2I", d, 0x1C + 8 * i)
            for k in range(c):
                p, v, m, so = struct.unpack_from(">4I", d, 0x1C + o + 16 * k)
                need(self.bucket((p, v, m)) == i, "graffiti hash differs from the game's")
                cnt = u32(d, 0x1C + so)
                self.map[p, v, m] = struct.unpack_from(f">{cnt}I", d, 0x20 + so)

    def bucket(self, key):
        h = 0x811C9DC5
        for w in key:
            h = (h * 0x01000193 & 0xFFFFFFFF) ^ w
        return h % self.n

    def pack(self):
        buckets = [[] for _ in range(self.n)]
        for key in self.map:
            buckets[self.bucket(key)].append(key)
        ent_at = 8 * self.n
        lst_at = ent_at + 16 * len(self.map)
        tab, ent, lst = bytearray(), bytearray(), bytearray()
        for keys in buckets:
            tab += struct.pack(">2I", len(keys), ent_at + len(ent) if keys else 0xFFFFFFFF)
            for key in keys:
                ent += struct.pack(">4I", *key, lst_at + len(lst))
                v = self.map[key]
                lst += struct.pack(f">{len(v) + 1}I", len(v), *v)
        return self.head + bytes(tab + ent + lst)


def port_penalties(g):
    # Legacy's bits 23-28: interference (goalie), slash by goalie, roughing by goalie, clipping, hit to head, kneeing
    old = {k: g.map.pop(k) for k in [k for k in g.map if k[0] == P_PENALTY and k[1] >= 1 << 23]}
    for (p, v, m), s in old.items():
        if v >= 1 << 27:
            g.map[p, v >> 4, m] = s
    generic = {m: s for (p, v, m), s in g.map.items() if p == P_PENALTY and v == 1 << 15}
    for m, s in generic.items():
        for b in (26, 27, 28):
            g.map[P_PENALTY, 1 << b, m] = s


# ---- contexts ------------------------------------------------------------------------------------------
class Context:
    """A record of contexts.bin: +8 condition count, +16 wait (seconds, unit), +32 trigger name, +36 speech
    event, +48 list of conditions {argument count, arguments, script, name}, +56 name."""

    def __init__(self, d, o):
        self.d, self.o = d, o
        self.words, triggers = u32(d, 0x28), u32(d, 0x2C)
        self.trigger = text(d, triggers + u32(d, o + 32))[8:]
        self.name, self.event = text(d, u32(d, o + 56)), ""
        e = u32(d, o + 36)
        if e != 0xFFFFFFFF:
            self.event = text(d, u32(d, e + 32))

    def conditions(self):
        """name -> address of the condition"""
        at = u32(self.d, self.o + 48)
        return {text(self.d, self.words + u32(self.d, c + 12)): c
                for c in (u32(self.d, at + 4 * k) for k in range(self.d[self.o + 8]))}

    def swap(self, name, other=None):
        """drop a condition, or put another one (its address) in its place"""
        at, c = u32(self.d, self.o + 48), self.conditions()[name]
        keep = [u32(self.d, at + 4 * k) for k in range(self.d[self.o + 8])]
        keep = [other if x == c else x for x in keep if x != c or other]
        struct.pack_into(f">{len(keep)}I", self.d, at, *keep)
        self.d[self.o + 8] = len(keep)

    def wait(self):
        """seconds, or None where the wait is of another kind"""
        return u16(self.d, self.o + 16) if u16(self.d, self.o + 18) == 1 else None


def contexts(d):
    n = u32(d, 0x10)
    table = next((o for o in range(0x30, len(d) - 8, 4) if not u32(d, o) and u32(d, o + 4) == o + 8 * n), 0)
    need(table, "contexts.bin: context table not found")
    return [Context(d, u32(d, table + 8 * i + 4)) for i in range(n)]


def fill_silence(files, leg_ctx):
    """Points 6 and 7 above. Returns what was done, counted."""
    d, gas, done = files["pbp_eng_contexts.bin"], files["pbp_eng_contextgasscript.gas"], defaultdict(int)
    all14, theirs = contexts(d), defaultdict(list)
    for c in contexts(leg_ctx):
        theirs[c.trigger, c.event, c.name].append(c)
    todo = dict(SWITCH_ON)
    for c in all14:
        has = c.conditions()
        same = theirs.get((c.trigger, c.event, c.name), [])
        if len(same) == 1:
            a, b = c.wait(), same[0].wait()
            if a and b and b < a:
                struct.pack_into(">H", d, c.o + 16, b)
                done["waits shortened"] += 1
            if "+_Context_RUN_ONCE" in has and "+_Context_RUN_ONCE" not in same[0].conditions() and a:
                c.swap("+_Context_RUN_ONCE")
                done["once-per-game limits lifted"] += 1
        key = c.trigger, c.event
        if "_FALSE" in has and key in SWITCH_ON:
            instead = SWITCH_ON[key]
            other = instead and next((k.conditions()[instead] for k in all14
                                      if k.trigger == c.trigger and instead in k.conditions()), None)
            need(other or not instead, f"{c.event}: no condition {instead}")
            c.swap("_FALSE", other)
            todo.pop(key, None)
            done["switched-off lines switched on"] += 1
    need(not todo, f"contexts not found: {todo}")

    n = u32(gas, 0x24)
    off = sorted(set(u32(gas, 0x28 + 4 * i) for i in range(n))) + [len(gas)]
    scripts = defaultdict(set)
    for c in all14:
        for name, at in c.conditions().items():
            if name in GROUP_WAITS:
                scripts[name].add(u32(d, at + 8))
    for name, (was, now) in GROUP_WAITS.items():
        need(len(scripts[name]) == 1, f"script {name} not found")
        o = u32(gas, 0x28 + 4 * scripts[name].pop())
        end = off[bisect.bisect_right(off, o)]
        hits = [x for x in range(o, end - 11, 4)        # integer constant, in 1/60 s
                if u32(gas, x) == 0xFFFF0190 and not u32(gas, x + 4) and u32(gas, x + 8) == was * 60]
        need(hits, f"{name}: unexpected script")
        for x in hits:
            struct.pack_into(">I", gas, x + 8, int(now * 60))
        done["group waits shortened"] += 1
    return dict(done)


# ---- names ---------------------------------------------------------------------------------------------
class Tdb:
    """The parts of nhlng.db needed here (EA TDB v8, big endian; fields by their short names)."""

    def __init__(self, path):
        d = self.d = open(path, "rb").read()
        need(d[:2] == b"DB", path + ": not a game database")
        n = u32(d, 0x10)
        self.tabs = {}
        for t in range(n):
            h = 0x18 + 8 * n + u32(d, 0x1C + 8 * t)
            nf = d[h + 0x1C]
            fields = {}
            for j in range(nf):
                f = h + 0x28 + 16 * j
                fields[d[f + 8:f + 12].decode("latin-1")] = u32(d, f + 4), u32(d, f + 12)
            self.tabs[d[0x18 + 8 * t:0x1C + 8 * t].decode("latin-1")] = (h + 0x28 + 16 * nf, u32(d, h + 8), u16(d, h + 0x16), fields)

    def rows(self, table, ints, strs=()):
        r0, size, count, fields = self.tabs[table]
        for r in range(count):
            rec = self.d[r0 + r * size:r0 + (r + 1) * size]
            out = []
            for f in ints:
                bit, width = fields[f]
                out.append(int.from_bytes(rec, "big") >> (8 * size - bit - width) & (1 << width) - 1)
            for f in strs:
                bit, width = fields[f]
                raw = rec[bit >> 3:(bit + width) >> 3].split(b"\0")[0]
                try:
                    out.append(raw.decode("utf-8"))
                except UnicodeDecodeError:
                    out.append(raw.decode("latin-1"))
            yield out


def norm(name):
    return "".join(c for c in unicodedata.normalize("NFKD", name).lower() if c.isalnum())


class Names:
    def __init__(self, path):
        db = Tdb(path)
        self.list, self.show = {}, {}       # surname -> id of the surname list
        for aid, first, name in db.rows("ewGB", ("Nzao", "iEzo"), ("syIv",)):
            if aid and not first and norm(name):
                self.list.setdefault(norm(name), aid)
                self.show.setdefault(norm(name), name)
        self.of = defaultdict(set)          # id -> surnames of the players (and the list) that use it
        self.players = []
        for aid, first, last in db.rows("cPbu", ("Nzao",), ("PedH", "RMbQ")):
            if aid and norm(last):
                self.of[aid].add(norm(last))
                self.players.append((aid, norm(last)))
        for name, aid in self.list.items():
            self.of[aid].add(name)
        self.teams = defaultdict(set)
        for aid, league, name in db.rows("ttOk", ("Nzao", "jjMx"), ("JkmY",)):
            self.teams[aid].add("".join(c for c in name if c not in "\u00ae\u2122"))


def alike(a, b):
    return any(difflib.SequenceMatcher(None, x, y).ratio() >= 0.6 or x in y or y in x for x in a for y in b)


def port_players(g, n14, leg, leg_ids):
    """Re-key the player name lines to Legacy's ids. Returns (report, surnames Legacy has no id for)."""
    old = {(v, m): g.map.pop((p, v, m)) for p, v, m in [k for k in g.map if k[0] == P_PLAYER]}
    kinds = sorted({m for _, m in old})
    has = {v for v, _ in old}
    by_name = {n: i for n, i in n14.list.items() if i in has}
    single = defaultdict(set)               # surnames only recorded for one player's own id
    for aid, names in n14.of.items():
        if aid in has and aid < SURNAMES:
            for n in names:
                single[n].add(aid)
    for n, ids in single.items():
        if n not in by_name and len(ids) == 1:
            by_name[n] = min(ids)

    src, how = {}, defaultdict(int)
    for x in sorted(has | set(leg.of)):
        a, b = n14.of.get(x, set()), leg.of.get(x, set())
        if x < SURNAMES and x in has and (not a or not b or a & b or alike(a, b)):
            src[x] = x                      # a player's own id: the same person in both games
            how["kept"] += 1
            continue
        found = sorted(by_name[n] for n in b if n in by_name)
        if found:
            src[x] = found[0]
            how["matched by surname"] += 1
        elif x in has:
            how["dropped (another name in Legacy, or unused)"] += 1
    used = set(src) | set(leg.of) | leg_ids
    have_names = {n for x in src for n in leg.of.get(x, ())}
    extra, free = [], 40000
    for n in sorted(by_name):               # lines for surnames Legacy never numbered: usable from a roster edit
        if n in have_names or n not in n14.list:
            continue
        while free in used:
            free += 1
        src[free] = by_name[n]
        extra.append((n14.show[n], free))
        used.add(free)
    for x, y in src.items():
        for m in kinds:
            if (y, m) in old:
                g.map[P_PLAYER, x, m] = old[y, m]
    how["added for new surnames"] = len(extra)
    return dict(how), extra, src


def port_teams(g, n14, leg):
    gone = []
    for x, names in sorted(leg.teams.items()):
        old = n14.teams.get(x, set())
        # another club under the same id: only a shared word in the name ("Heat", "Coyotes") keeps the lines
        words = [{w for t in s for w in t.lower().split()} for s in (old, names)]
        if x and old and not words[0] & words[1] and not alike({norm(t) for t in old}, {norm(t) for t in names}):
            keys = [k for k in g.map if k[0] in P_TEAMS and k[1] == x]
            for k in keys:
                del g.map[k]
            if keys:
                gone.append((x, "/".join(sorted(old)), "/".join(sorted(names))))
    return gone


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--nhl14", required=True, help="NHL 14 export folder (has audio/ and db/)")
    ap.add_argument("--legacy", required=True, help="unmodified NHL Legacy export folder")
    ap.add_argument("--out", required=True, help="mod folder to create")
    ap.add_argument("--team", nargs="?", const="thorne", metavar="NAME",
                    help="write USRDIR/commentary/NAME/audio (default %(const)s), for the game's Commentary Team "
                         "setting, instead of replacing the game's own announcers")
    ap.add_argument("--sbs", help="NHL 14's pbp_eng_samples.sbs, when it is not in the export")
    ap.add_argument("--as-shipped", action="store_true", help="keep NHL 14's own waits and switched-off lines")
    ap.add_argument("--keep-remparts", action="store_true", help="do not rename teams 431 and 164 to Quebec and the Whalers, nor name 511 the Knights")
    ap.add_argument("--no-audio", action="store_true", help="skip copying the (1.1 GB) .sbs")
    a = ap.parse_args()

    def load(root, sub, name):
        p = os.path.join(root, "audio", sub, name)
        need(os.path.isfile(p), p + " not found")
        return bytearray(open(p, "rb").read())

    sbs = a.sbs or os.path.join(a.nhl14, "audio", "speech", "pbp_eng_samples.sbs")
    need(a.no_audio and a.keep_remparts or os.path.isfile(sbs), sbs + " not found (--sbs)")
    files = {n: load(a.nhl14, "speech", n) for n in SPEECH}
    files.update({n: load(a.nhl14, "context", n) for n in CONTEXT})
    leg = {n: load(a.legacy, "context", n) for n in ("pbp_eng_contexteventdef.csi", "pbp_eng_contexteventsubscr.bin")}
    n14, nleg = (Names(os.path.join(r, "db", "nhlng.db")) for r in (a.nhl14, a.legacy))

    trig = port_triggers(files, leg)
    print(f"triggers given Legacy's id: {len(trig)}\n  " + ", ".join(t[8:] for t in trig))
    port_scripts(files)
    if not a.as_shipped:
        done = fill_silence(files, load(a.legacy, "context", "pbp_eng_contexts.bin"))
        print("less silence: " + ", ".join(f"{v} {k}" for k, v in done.items()))

    g = Graffiti(files["pbp_eng_graffitidata.bin"])
    g_leg = Graffiti(load(a.legacy, "speech", "pbp_eng_graffitidata.bin"))
    port_penalties(g)
    _, par = subscr(load(a.legacy, "speech", "pbp_eng_speecheventsubscr.bin"))
    shots = {label: v for v, label in par[P_SHOT][1].items()}
    for m in {k[2] for k in g.map if k[0] == P_SHOT}:       # Legacy's slap pass: the generic shot lines
        if (P_SHOT, shots["GENERIC"], m) in g.map:
            g.map.setdefault((P_SHOT, shots["SLAP_PASS"], m), g.map[P_SHOT, shots["GENERIC"], m])
    leg_ids = {v for p, v, _ in g_leg.map if p == P_PLAYER}
    how, extra, src = port_players(g, n14, nleg, leg_ids)
    print("player name ids: " + ", ".join(f"{v} {k}" for k, v in how.items()))
    say = lambda ids: sum(x in ids for x, _ in nleg.players)
    print(f"  Legacy roster players with a spoken name: {say(src)} of {len(nleg.players)} (Legacy's own announcers: {say(leg_ids)})")
    more = b""
    if not a.keep_remparts:         # before port_teams: that drops the Plymouth Whalers
        files["pbp_eng_samples.sbr"], more = nhl14_names(g, files["pbp_eng_samples.sbr"], sbs)
        print("the Remparts are Quebec now, the Wolf Pack the Whalers, Vegas the Knights")
    for x, was, now in port_teams(g, n14, nleg):
        print(f"team id {x}: lines for {was} dropped (now {now})")
    files["pbp_eng_graffitidata.bin"] = g.pack()
    kw = load(a.legacy, "speech", "pbp_eng_keywords.bin")
    files["pbp_eng_keywords.bin"] = bytes(kw[:0x10]) + struct.pack(">5I", 2, 0x7FFFFFFE, 1, 0x7FFFFFFF, 1)

    out = os.path.join(a.out, "USRDIR", *(["commentary", a.team] if a.team else []), "audio")
    for sub in ("speech", "context"):
        os.makedirs(os.path.join(out, sub), exist_ok=True)
    for name, d in files.items():
        with open(os.path.join(out, "context" if name in CONTEXT else "speech", name), "wb") as f:
            f.write(d)
    with open(os.path.join(a.out, "extra_surnames.csv"), "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(("surname", "audioid"))
        w.writerows(extra)
    if not a.no_audio:
        shutil.copyfile(sbs, os.path.join(out, "speech", "pbp_eng_samples.sbs"))
        with open(os.path.join(out, "speech", "pbp_eng_samples.sbs"), "ab") as f:
            f.write(more)
    print("wrote " + a.out)


if __name__ == "__main__":
    main()
