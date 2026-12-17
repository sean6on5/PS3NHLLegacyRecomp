"""[NHL local patch #375] Sean's PS3 EBOOT team-cap patches, built into the lifted code as a setting.

    python -I tools/nhl_teamcaps.py            apply (after nhl_hooks.py, the last lift step)
    python -I tools/nhl_teamcaps.py --check    report only; exit 1 if a site is not applied
    python -I tools/nhl_teamcaps.py --undo     put the game's constants back (before re-running
                                               nhl_t32_extract.py on an existing lift)
    python -I tools/nhl_teamcaps.py --read-eboot <EBOOT.BIN or .elf>
                                               print the team counts a modded EBOOT has at the sites,
                                               as nhl_settings.ini lines

On the PS3 the mod changes 1E (30, the stock NHL team count) to its own team count (215 = D7) in
a decrypted 1.01 EBOOT:

  sort   0x1171DF, 0x1171EB, 0x117203 (file) = cmpwi at 0x1271DC, 0x1271E8, 0x127200: the team-list
         comparator func_0012716C (LOCAL_PATCHES #329 trace, 11-28) puts ids below 30 first, sorted
         by city, and every other id after them. With the cap at 215 every team up to id 214 joins
         the alphabetical NHL group (Seattle, Vegas and other teams in the all-star slots).
         Puck Peak's 32-team patch changes the same three compares to 32 (func_0012716C_t32).
  crowd  0x1597A7F, 0x1597FEB (file) = li r4,30 at 0x15A7A7C, 0x15A7FE8: the team count passed to the
         crowd texture pick; teams at or above it read crowd 998. With the cap, custom crowds work
         for every team id below it.
  hats   0x159B49F (file) = li r4,30 at 0x15AB49C: the same pick for the hat-trick hats'
         prop_team_<id> textures. Not in the mod's EBOOT; off unless team_cap_hats is set.

A static recompile has no EBOOT bytes to patch at run time, so this pass turns each of those
constants in the lifted C into nhl_teamcap_value(<game's value>, <kind>) (nhl/port/nhl_teamcaps.cpp),
which returns the game's value unless [game] team_cap_sort / team_cap_crowd / team_cap_hats in
nhl_settings.ini (launcher: GAME PATCH > Team caps) set a larger one. Off, the game runs exactly
as before. The 32-team copy (nhl/port/nhl_t32_funcs.cpp) gets the same call around its 32.

How a site is found: the EBOOT (bin/EBOOT_v101.elf) is disassembled from the start of the lifted
function to the site. The site's instruction must be the expected one (else: another EBOOT, stop),
and it is the N-th instruction of that exact shape in its function; the N-th lifted line of that
shape is the one changed. The pass checks that the function has as many such lines as the EBOOT
has such instructions, so a lift that dropped or merged one stops the pass instead of changing the
wrong line. Works on the text as nhl_ppu_flags.py leaves it (a compare may be fused into its branch).
"""
import glob
import os
import re
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
WORK = os.path.normpath(os.path.join(HERE, '..'))
PORT = os.path.join(WORK, 'nhl', 'port')
RECOMP = os.environ.get('NHL_RECOMP_DIR') or os.path.join(PORT, 'recompiled')
T32_FILE = os.path.join(PORT, 'nhl_t32_funcs.cpp')
T32_PATCH = os.path.join(WORK, 'nhl', 't32', 't32_patch.json')
ELF = os.path.join(WORK, 'bin', 'EBOOT_v101.elf')
TEXT_BASE = 0x10000          # 1.01 EBOOT: file offset + 0x10000 = guest address (first PT_LOAD)

KIND = {'sort': 0, 'crowd': 1, 'hats': 2}
# (guest address, kind, the 1.01 game's word)
SITES = [
    (0x001271DC, 'sort', 0x2C85001E),    # cmpwi cr1, r5, 30   first team's id
    (0x001271E8, 'sort', 0x2C05001E),    # cmpwi r5, 30        second team's id
    (0x00127200, 'sort', 0x2C05001E),    # cmpwi r5, 30        second team's id (other branch)
    (0x015A7A7C, 'crowd', 0x3880001E),   # li r4, 30           crowd texture pick
    (0x015A7FE8, 'crowd', 0x3880001E),   # li r4, 30           crowd texture pick (second loader)
    (0x015AB49C, 'hats', 0x3880001E),    # li r4, 30           hat-trick hat texture pick
]
MARK = '[NHL-TEAMCAPS]'
DECL = 'extern "C" int nhl_teamcap_value(int game_value, int kind);   /* %s nhl_teamcaps.cpp */' % MARK
HEAD = re.compile(r'^(?:static )?void func_([0-9A-F]{8})(_t32)?\(ppu_context\* ctx\) \{')
CALL = re.compile(r'nhl_teamcap_value\((0x[0-9A-F]+|\d+), (\d)\)')
# The first version called it nhl_team_cap, the #333 more-teams variable's name (a compile error in
# nhl_t32_funcs.cpp). Lines with that call are renamed as they are found.
OLD_CALL = re.compile(r'\bnhl_team_cap\((0x[0-9A-F]+|\d+), (\d)\)')
OLD_DECL = 'extern "C" int nhl_team_cap(int game_value, int kind);   /* %s nhl_teamcaps.cpp */' % MARK


def imm_c(v):
    """The lifter's C spelling of an immediate (ppu_lifter._imm)."""
    return '0x%X' % v if v > 9 else str(v)


def decode(word):
    """(shape, imm) for the two instruction forms the sites use, else None.
    shape: ('cmpwi', rA) or ('li', rD). The CR field is left out: a fused compare no longer names it."""
    op, rt, ra, imm = word >> 26, word >> 21 & 31, word >> 16 & 31, word & 0xFFFF
    if imm & 0x8000:
        imm -= 0x10000
    if op == 11 and not (rt & 1):                  # cmpi with L = 0: cmpwi crF, rA, SIMM
        return ('cmpwi', ra), imm
    if op == 14 and ra == 0:                       # addi rD, 0, SIMM = li
        return ('li', rt), imm
    return None


def line_matcher(shape, imm):
    """Regex for the lifted line of one instruction of this shape and immediate (raw or fused)."""
    kind, r = shape
    if kind == 'li':
        return re.compile(r'^\s*ctx->gpr\[%d\] = \(int64_t\)\(int32_t\)\(%s\);' % (r, re.escape(imm_c(imm))))
    return re.compile(r'\(int32_t\)ctx->gpr\[%d\]\)?;?.*\(int64_t\)%s(?![0-9A-Fa-fx])' % (r, re.escape(imm_c(imm))))


def replace_in(line, shape, imm, kind):
    lit = imm_c(imm)
    call = 'nhl_teamcap_value(%s, %d)' % (lit, KIND[kind])
    if shape[0] == 'li':
        old = '(int64_t)(int32_t)(%s);' % lit
        new = '(int64_t)(int32_t)(%s);' % call
    else:
        old = '(int64_t)%s' % lit
        new = '(int64_t)%s' % call
    assert line.count(old) == 1, line
    return line.replace(old, new)


def load_t32_words():
    import json
    if not os.path.exists(T32_PATCH):
        return {}
    return {a: new for a, _old, new in json.load(open(T32_PATCH))['writes']}


def read_funcs(path):
    with open(path, 'r', encoding='latin-1', newline='') as f:
        text = f.read()
    eol = '\r\n' if '\r\n' in text else '\n'
    return text.split(eol), eol


def function_starts():
    """Sorted guest start addresses of every stock lifted function."""
    starts = set()
    for p in glob.glob(os.path.join(RECOMP, 'ppu_recomp_[0-9]*.cpp')):
        with open(p, 'r', encoding='latin-1') as f:
            for ln in f:
                if ln.startswith(('void func_', 'static void func_')):
                    m = HEAD.match(ln)
                    if m and not m.group(2):
                        starts.add(int(m.group(1), 16))
    return sorted(starts)


def body_range(lines, name):
    """(first, last) line index of `void name(ppu_context* ctx) {` .. its closing brace, or None."""
    head = 'void %s(ppu_context* ctx) {' % name
    for i, ln in enumerate(lines):
        if ln.startswith(head) or ln.startswith('static ' + head):
            end = next(j for j in range(i + 1, len(lines)) if lines[j] == '}')
            return i, end
    return None


def plan(elf, starts, t32_words):
    """[(func name, t32?, [(site, kind, shape, imm, index, total in EBOOT)])] grouped by function."""
    import bisect
    def word(a, words=None):
        if words and a in words:
            return words[a]
        return struct.unpack_from('>I', elf, a - TEXT_BASE)[0]
    groups = {}
    for site, kind, game_word in SITES:
        got = word(site)
        if got != game_word:
            sys.exit('nhl_teamcaps: 0x%08X holds 0x%08X, not the 1.01 game\'s 0x%08X: bin/EBOOT_v101.elf is not '
                     'the stock 1.01 EBOOT (decrypt the official update, not a modded EBOOT)' % (site, got, game_word))
        k = bisect.bisect_right(starts, site) - 1
        if k < 0:
            sys.exit('nhl_teamcaps: no lifted function holds 0x%08X' % site)
        start = starts[k]
        end = starts[k + 1] if k + 1 < len(starts) else site + 4
        for t32 in (False, True):
            words = t32_words if t32 else None
            shape, imm = decode(word(site, words))
            index = sum(1 for a in range(start, site, 4) if decode(word(a, words)) == (shape, imm))
            total = sum(1 for a in range(start, end, 4) if decode(word(a, words)) == (shape, imm))
            groups.setdefault(('func_%08X' % start, t32), []).append((site, kind, shape, imm, index, total))
    return groups


def apply_file(path, groups, t32, mode):
    """mode: 'apply' | 'check' | 'undo'. Returns (done, missing, errors)."""
    lines, eol = read_funcs(path)
    done = missing = errors = 0
    changed = False
    for (name, is_t32), sites in sorted(groups.items()):
        if is_t32 != t32:
            continue
        fname = name + ('_t32' if t32 else '')
        rng = body_range(lines, fname)
        if rng is None:
            if t32:
                continue          # the 32-team patch does not change this function: no copy
            print('  %s: FUNCTION NOT FOUND' % fname)
            errors += len(sites)
            continue
        s, e = rng
        for i in (range(max(0, s - 2), e) if mode != 'check' else ()):   # a tree patched by the first version (old name, #375 fix)
            if OLD_CALL.search(lines[i]):
                lines[i] = OLD_CALL.sub(r'nhl_teamcap_value(\1, \2)', lines[i])
                changed = True
            elif lines[i] == OLD_DECL:
                lines[i] = DECL
                changed = True
        for site, kind, shape, imm, index, total in sites:
            tag = '%s 0x%08X (%s)' % (fname, site, kind)
            call = 'nhl_teamcap_value(%s, %d)' % (imm_c(imm), KIND[kind])
            plain = line_matcher(shape, imm)
            patched = re.compile(plain.pattern.replace(re.escape(imm_c(imm)), re.escape(call)))
            hits = [i for i in range(s, e) if plain.search(lines[i]) or patched.search(lines[i])]
            if len(hits) != total:
                print('  %s: %d lifted lines of this shape, the EBOOT has %d instructions; nothing changed'
                      % (tag, len(hits), total))
                errors += 1
                continue
            i = hits[index]
            is_done = call in lines[i]
            if mode == 'check':
                print('  %s: %s' % (tag, 'present' if is_done else 'MISSING'))
                done += is_done
                missing += not is_done
            elif mode == 'undo':
                if is_done:
                    lines[i] = lines[i].replace(call, imm_c(imm))
                    changed = True
                done += 1
            elif is_done:
                print('  %s: present' % tag)
                done += 1
            else:
                lines[i] = replace_in(lines[i], shape, imm, kind)
                changed = True
                print('  %s: applied' % tag)
                done += 1
        if mode == 'apply':
            s = body_range(lines, fname)[0]
            if not (s > 0 and lines[s - 1] == DECL) and any(CALL.search(l) for l in lines[s:e]):
                lines.insert(s, DECL)
                changed = True
    if mode == 'undo':
        if any(l == DECL for l in lines):
            lines = [l for l in lines if l != DECL]
            changed = True
    if changed:
        with open(path, 'w', encoding='latin-1', newline='') as f:
            f.write(eol.join(lines))
    return done, missing, errors


def eboot_elf(data):
    """The ELF image of an EBOOT: a plain ELF, or a fake-signed (debug, key revision 0x8000) SELF as
    RPCS3 and modding tools write a modded EBOOT. A retail (encrypted) SELF: None."""
    if data[:4] == b'\x7fELF':
        return data
    if data[:4] != b'SCE\0' or struct.unpack_from('>H', data, 8)[0] != 0x8000:
        return None
    import zlib
    q = lambda o: struct.unpack_from('>Q', data, o)[0]
    ehdr, phdr, secinfo = q(0x30), q(0x38), q(0x48)
    phnum = struct.unpack_from('>H', data, ehdr + 0x38)[0]
    out = bytearray(data[ehdr:ehdr + 0x40])
    for i in range(phnum):
        off, size, comp, _u, _enc = struct.unpack_from('>QQIII', data, secinfo + i * 0x20)
        p_offset, p_filesz = struct.unpack_from('>QQ', data, phdr + i * 0x38 + 8)[0], \
            struct.unpack_from('>Q', data, phdr + i * 0x38 + 0x20)[0]
        if not size or not p_filesz:
            continue
        seg = data[off:off + size]
        if comp == 2:
            seg = zlib.decompress(seg)
        if len(out) < p_offset + len(seg):
            out += bytes(p_offset + len(seg) - len(out))
        out[p_offset:p_offset + len(seg)] = seg
    return bytes(out)


def read_eboot(path):
    elf = eboot_elf(open(path, 'rb').read())
    if elf is None:
        sys.exit('%s: an encrypted retail EBOOT. Use the decrypted (or fake-signed) modded EBOOT.' % path)
    vals = {}
    for site, kind, game_word in SITES:
        w = struct.unpack_from('>I', elf, site - TEXT_BASE)[0]
        if (w & 0xFFFF0000) != (game_word & 0xFFFF0000):
            sys.exit('%s: 0x%08X holds 0x%08X, not the instruction of the 1.01 EBOOT (another version?)'
                     % (path, site, w))
        vals.setdefault(kind, set()).add(w & 0xFFFF)
        print('  %-5s file 0x%07X: %d%s' % (kind, site - TEXT_BASE + 3, w & 0xFFFF,
                                           '' if w & 0xFFFF != 30 else ' (the game\'s own 30)'))
    print('\nnhl_settings.ini, [game]:')
    for kind in ('sort', 'crowd', 'hats'):
        v = max(vals[kind])
        if len(vals[kind]) > 1:
            print('; %s sites differ (%s); using the largest' % (kind, sorted(vals[kind])))
        print('team_cap_%s = %d' % (kind, 0 if v == 30 else v))


def main():
    if '--read-eboot' in sys.argv:
        return read_eboot(sys.argv[sys.argv.index('--read-eboot') + 1])
    mode = 'check' if '--check' in sys.argv else 'undo' if '--undo' in sys.argv else 'apply'
    if not os.path.exists(ELF):
        sys.exit('nhl_teamcaps: bin/EBOOT_v101.elf not found (BUILDING.md stage 2)')
    elf = open(ELF, 'rb').read()
    groups = plan(elf, function_starts(), load_t32_words())
    tot = [0, 0, 0]
    files = sorted(glob.glob(os.path.join(RECOMP, 'ppu_recomp_[0-9]*.cpp')))
    stock = {k: v for k, v in groups.items() if not k[1]}
    for path in files:
        with open(path, 'r', encoding='latin-1') as f:
            text = f.read()
        here = {k: v for k, v in stock.items() if ('void %s(ppu_context* ctx) {' % k[0]) in text}
        if not here:
            continue
        r = apply_file(path, here, False, mode)
        tot = [a + b for a, b in zip(tot, r)]
        for k in here:
            stock.pop(k)
    for (name, _t), sites in stock.items():
        print('  %s: FUNCTION NOT FOUND' % name)
        tot[2] += len(sites)
    if os.path.exists(T32_FILE):
        r = apply_file(T32_FILE, groups, True, mode)
        tot = [a + b for a, b in zip(tot, r)]
    print('  TEAMCAPS: %d %s, %d missing, %d failed' % (tot[0], 'restored' if mode == 'undo' else 'present/applied',
                                                         tot[1], tot[2]))
    sys.exit(0 if not tot[1] and not tot[2] else 1)


if __name__ == '__main__':
    main()
