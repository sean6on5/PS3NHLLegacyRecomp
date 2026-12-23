"""EA Apt (the Flash-like menu / overlay format in fe/ion/**/*.big): disassembler and script patcher (LOCAL_PATCHES #379).

    python tools/nhl_apt.py dis <file.big> [out.txt]     characters, display lists and scripts
    python tools/nhl_apt.py check <file.big> [...]       re-emit every script and compare (the patcher's self-test)

A .big holds "0" (Apt Data: characters, display lists, scripts), "1" (Apt constant: the script constants) and, for
character N, an entry named N with its texture (DDS) or geometry. Entry names in the archive are the character ids
in hex-free decimal; "sg1" / "sg2" are empty markers. Everything is big-endian except the BIGF total size and the DDS.
Pointers are offsets into Apt Data (or into the constant file for its strings). Reads Apt Data 1:5 to 1:8.

The scripts are ActionScript 2 bytecode with EA's extra opcodes. Branches are relative, everything else that points
is absolute, so a script can be re-emitted at the end of Apt Data with code added; only the display list item that
starts it is changed.
"""
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

OPS = {
    0x00: "End", 0x04: "NextFrame", 0x05: "PrevFrame", 0x06: "Play", 0x07: "Stop", 0x09: "StopSounds", 0x0A: "Add",
    0x0B: "Sub", 0x0C: "Mul", 0x0D: "Div", 0x0E: "Equals", 0x0F: "Less", 0x10: "And", 0x11: "Or", 0x12: "Not",
    0x13: "StringEq", 0x17: "Pop", 0x18: "ToInt", 0x1C: "GetVar", 0x1D: "SetVar", 0x21: "StrCat", 0x22: "GetProp",
    0x23: "SetProp", 0x24: "CloneSprite", 0x25: "RemoveSprite", 0x26: "Trace", 0x2A: "Throw", 0x2B: "Cast",
    0x2C: "Implements", 0x30: "Random", 0x34: "GetTime", 0x3A: "Delete", 0x3B: "Delete2", 0x3C: "DefineLocal",
    0x3D: "CallFunc", 0x3E: "Return", 0x3F: "Mod", 0x40: "NewObject", 0x41: "Var", 0x42: "InitArray",
    0x43: "InitObject", 0x44: "TypeOf", 0x45: "TargetPath", 0x46: "Enumerate", 0x47: "Add2", 0x48: "Less2",
    0x49: "Equals2", 0x4A: "ToNumber", 0x4B: "ToString", 0x4C: "Dup", 0x4D: "Swap", 0x4E: "GetMember",
    0x4F: "SetMember", 0x50: "Inc", 0x51: "Dec", 0x52: "CallMethod", 0x53: "NewMethod", 0x54: "InstanceOf",
    0x55: "Enumerate2", 0x59: "PushZero", 0x5A: "PushOne", 0x5B: "CallFuncPop", 0x5C: "CallFunc2Pop",
    0x5D: "CallMethodPop", 0x5E: "CallMethodSetVar", 0x60: "BitAnd", 0x61: "BitOr", 0x62: "BitXor", 0x63: "Shl", 0x64: "Shr", 0x65: "UShr",
    0x66: "StrictEq", 0x67: "Greater", 0x68: "StringGreater", 0x69: "Extends", 0x70: "PushThis", 0x71: "PushGlobal", 0x72: "SetZeroVar",
    0x73: "PushTrue", 0x74: "PushFalse", 0x75: "PushNull", 0x76: "PushUndefined", 0x9A: "GetURL2"}
POOL8 = {0xA2: "PushConst", 0xAE: "PushVar", 0xAF: "GetNamed", 0xB0: "CallNamedPop", 0xB1: "CallNamed",
         0xB2: "CallMethodNamedPop", 0xB3: "CallMethodNamed"}
STRPTR = {0xA1: "PushString", 0xA4: "GetStringVar", 0xA5: "GetStringMember", 0xA6: "SetStringVar",
          0xA7: "SetStringMember", 0x8B: "SetTarget", 0x8C: "GotoLabel"}
BRANCH = {0x99: "Jump", 0x9D: "JumpIfTrue", 0xB8: "JumpIfFalse"}
WORD = {0x87: "StoreReg", 0x81: "GotoFrame", 0x9F: "GotoExpr", 0x94: "With"}
LONG = {0xB4: "Float", 0xB7: "Long"}      # four bytes straight after the opcode, not aligned


# ---- the archive -----------------------------------------------------------------------------------
def read_big(path):
    """[(name, data)], RefPack entries unpacked."""
    from nhl_teampack_logos import refpack_decode
    with open(path, "rb") as f:
        b = f.read()
    if b[:4] != b"BIGF":
        raise ValueError("%s is not a BIGF archive" % path)
    count, p, out = struct.unpack_from(">I", b, 8)[0], 16, []
    for _ in range(count):
        off, size = struct.unpack_from(">II", b, p)
        e = b.index(b"\0", p + 8)
        d = b[off:off + size]
        out.append((b[p + 8:e].decode("latin-1"), refpack_decode(d) if d[1:2] == b"\xfb" and d[0] in (0x10, 0x11) else d))
        p = e + 1
    return out


def write_big(entries, compress=()):
    """A BIGF archive laid out as the game's: data from 0x40-aligned offsets. `compress`: names to RefPack."""
    from nhl_teampack_logos import refpack_compress
    entries = [(n, refpack_compress(d) if n in compress else d) for n, d in entries]
    table = 16 + sum(9 + len(n) for n, _ in entries)
    head, body, at = b"", bytearray(), (table + 63) & ~63
    first = at
    for name, d in entries:
        head += struct.pack(">II", first + len(body), len(d)) + name.encode("latin-1") + b"\0"
        body += d
        # an empty marker entry takes a slot of its own, as in the game's files
        body += b"\0" * (64 if not d else -len(d) % 64)
    out = bytearray(b"BIGF" + struct.pack("<I", first + len(body)) + struct.pack(">II", len(entries), table) + head)
    out += b"\0" * (first - len(out))
    return bytes(out + body)


# ---- scripts -----------------------------------------------------------------------------------------
class Ins:
    """One instruction. `args` are the raw words / bytes after the opcode, `body` the instructions of a function."""
    __slots__ = ("at", "op", "args", "target", "body", "end")

    def __init__(self, op, args=(), at=None, target=None, body=None, end=None):
        self.op, self.args, self.at, self.target, self.body, self.end = op, list(args), at, target, body, end


class Apt:
    def __init__(self, data, const):
        self.d, self.c = bytearray(data), const
        self.entry, n, table = struct.unpack_from(">III", const, 20)
        self.items = [struct.unpack_from(">II", const, table + 8 * i) for i in range(n)]
        self.strings = {i: self._cstr(const, v) for i, (t, v) in enumerate(self.items) if t == 1}
        self.added = []

    @staticmethod
    def _cstr(b, o):
        return bytes(b[o:b.index(b"\0", o)]).decode("latin-1")

    def u(self, o):
        return struct.unpack_from(">I", self.d, o)[0]

    def f(self, o):
        return struct.unpack_from(">f", self.d, o)[0]

    def s(self, o):
        return self._cstr(self.d, o) if o else ""

    # -- constants
    def const_id(self, text):
        for i, t in self.strings.items():
            if t == text:
                return i
        i = len(self.items) + len(self.added)
        self.added.append(text)
        self.strings[i] = text
        return i

    def const_bytes(self):
        """The constant file with the added strings: the item table grows, so the string offsets move with it."""
        if not self.added:
            return bytes(self.c)
        table = struct.unpack_from(">I", self.c, 28)[0]
        old_end, grow = table + 8 * len(self.items), 8 * len(self.added)
        tail = bytearray(self.c[old_end:])
        new = []
        for t in self.added:
            tail += b"\0" * (-len(tail) % 4)
            new.append((1, old_end + grow + len(tail)))
            tail += t.encode("latin-1") + b"\0"
        tail += b"\0" * (-len(tail) % 4)
        out = bytearray(self.c[:table])
        struct.pack_into(">I", out, 24, len(self.items) + len(new))
        for t, v in [(t, v + grow if t == 1 else v) for t, v in self.items] + new:
            out += struct.pack(">II", t, v)
        return bytes(out + tail)

    # -- decode
    def parse(self, o, end=None):
        """The instructions from o up to End (a script) or `end` (a function body)."""
        out = []
        while end is None or o < end:
            at, op = o, self.d[o]
            o += 1
            words = {**{k: 1 for k in list(BRANCH) + list(STRPTR) + list(WORD)}, 0x88: 2, 0x96: 2, 0x83: 2}.get(op)
            ins = Ins(op, at=at)
            if words:
                o = (o + 3) & ~3
                ins.args = [self.u(o + 4 * i) for i in range(words)]
                o += 4 * words
                if op in BRANCH:
                    ins.target = o + struct.unpack(">i", struct.pack(">I", ins.args[0]))[0]
            elif op in POOL8 or op in (0xB5, 0xB9):
                ins.args = [self.d[o]]
                o += 1
            elif op in (0xA3, 0xB6):
                ins.args = [struct.unpack_from(">H", self.d, o)[0]]
                o += 2
            elif op in (0x9B, 0x8E):
                # name, parameter count, (registers and flags,) parameters, body size, two words the game fills in
                o = (o + 3) & ~3
                k = 7 if op == 0x8E else 6
                ins.args = [self.u(o + 4 * i) for i in range(k)]
                o += 4 * k
                size = ins.args[k - 3]
                ins.body = self.parse(o, o + size)
                if ins.body and ins.body[-1].end != o + size:
                    raise ValueError("function at %05x does not end at %05x" % (at, o + size))
                o += size
            elif op in LONG:
                ins.args = [self.u(o)]
                o += 4
            elif op not in OPS:
                raise ValueError("unknown opcode %02x at %05x" % (op, at))
            ins.end = o
            out.append(ins)
            if op == 0 and end is None:
                break
        return out

    # -- encode
    def emit(self, code, base):
        """The bytes of `code` placed at `base`. Branch targets are the old addresses or Label objects."""
        where, fix, out = {}, [], bytearray()

        def put(lst):
            for i in lst:
                if isinstance(i, Label):
                    where[i] = base + len(out)
                    continue
                if i.at is not None:
                    where[i.at] = base + len(out)
                out.append(i.op)
                aligned = i.op in BRANCH or i.op in STRPTR or i.op in WORD or i.op in (0x88, 0x96, 0x83, 0x9B, 0x8E)
                if aligned:
                    out.extend(b"\0" * (-(base + len(out)) % 4))
                    at = len(out)
                    out.extend(b"".join(struct.pack(">I", a & 0xFFFFFFFF) for a in i.args))
                    if i.op in BRANCH:
                        fix.append((at, i.target))
                    if i.body is not None:
                        start = len(out)
                        put(i.body)
                        struct.pack_into(">I", out, start - 12, len(out) - start)
                        if i.end is not None:
                            where[("end", i.end)] = base + len(out)
                elif i.op in (0xA3, 0xB6):
                    out.extend(struct.pack(">H", i.args[0]))
                elif i.op in LONG:
                    out.extend(struct.pack(">I", i.args[0] & 0xFFFFFFFF))
                else:
                    out.extend(bytes(i.args))
                if i.at is not None:
                    where.setdefault(i.end, base + len(out))

        put(code)
        for at, target in fix:
            struct.pack_into(">i", out, at, where[target] - (base + at + 4))
        return bytes(out)

    def append(self, blob):
        self.d += b"\0" * (-len(self.d) % 4)
        at = len(self.d)
        self.d += blob
        self.d += b"\0" * (-len(self.d) % 4)
        return at

    # -- walking
    def movie(self):
        e = self.entry
        return dict(frames=self.u(e + 16), frame_table=self.u(e + 20), chars=self.u(e + 28), char_table=self.u(e + 32),
                    width=self.u(e + 36), height=self.u(e + 40), imports=self.u(e + 48), import_table=self.u(e + 52),
                    exports=self.u(e + 56), export_table=self.u(e + 60))

    def char(self, i):
        return self.u(self.movie()["char_table"] + 4 * i)

    def frame_items(self, at):
        """Display list item addresses of every frame of the sprite / movie character at `at`."""
        n, t = self.u(at + 16), self.u(at + 20)
        return [[self.u(self.u(t + 8 * k + 4) + 4 * j) for j in range(self.u(t + 8 * k))] for k in range(n)]

    def script_items(self):
        """[(address of the pointer to a script, description)]"""
        m, out = self.movie(), []
        for i in range(m["chars"]):
            at = self.entry if i == 0 else self.char(i)
            if not at or self.u(at) not in (5, 9):
                continue
            for k, items in enumerate(self.frame_items(at)):
                for q in items:
                    t = self.u(q)
                    if t == 1:
                        out.append((q + 4, "character %d frame %d" % (i, k + 1)))
                    elif t == 8:
                        out.append((q + 8, "init of sprite %d" % self.u(q + 4)))
        return out

    # -- listing
    def listing(self, code, pool=(), depth=1):
        out = []
        for i in code:
            c = lambda n: (repr(self.strings[pool[n]]) if pool[n] in self.strings else "item %d" % pool[n]) if n < len(pool) else "pool[%d]" % n
            if i.op == 0x88:
                pool = [self.u(i.args[1] + 4 * k) for k in range(i.args[0])]
                t = "ConstPool %d" % i.args[0]
            elif i.op == 0x96:
                ids = [self.u(i.args[1] + 4 * k) for k in range(i.args[0])]
                t = "Push " + ", ".join(repr(self.strings.get(x, self.items[x] if x < len(self.items) else x)) for x in ids)
            elif i.op in POOL8:
                t = "%s %s" % (POOL8[i.op], c(i.args[0]))
            elif i.op == 0xA3:
                t = "PushConst " + c(i.args[0])
            elif i.op in STRPTR:
                t = "%s %r" % (STRPTR[i.op], self.s(i.args[0]))
            elif i.op in BRANCH:
                t = "%s ->%05x" % (BRANCH[i.op], i.target)
            elif i.op == 0xB4:
                t = "Float %g" % struct.unpack(">f", struct.pack(">I", i.args[0]))
            elif i.op == 0xB7:
                t = "Long %d" % struct.unpack(">i", struct.pack(">I", i.args[0]))
            elif i.op in WORD:
                t = "%s %d" % (WORD[i.op], i.args[0])
            elif i.op in (0xB5, 0xB6, 0xB9):
                t = "%s %d" % ({0xB5: "Byte", 0xB6: "Short", 0xB9: "Reg"}[i.op], i.args[0])
            elif i.op == 0x83:
                t = "GetURL %r %r" % (self.s(i.args[0]), self.s(i.args[1]))
            elif i.op == 0x9B:
                t = "function %s(%s)" % (self.s(i.args[0]), ", ".join(self.s(self.u(i.args[2] + 4 * k)) for k in range(i.args[1])))
            elif i.op == 0x8E:
                t = "function2 %s(%s) registers=%d flags=%04x" % (
                    self.s(i.args[0]), ", ".join("r%d:%s" % (self.u(i.args[3] + 8 * k), self.s(self.u(i.args[3] + 8 * k + 4)))
                                                 for k in range(i.args[1])), i.args[2] >> 16, i.args[2] & 0xFFFF)
            else:
                t = OPS[i.op]
            out.append("%s %s%s" % ("%05x" % i.at if i.at is not None else "     ", "  " * depth, t))
            if i.body is not None:
                out += self.listing(i.body, pool, depth + 1)
        return out

    def dump(self):
        m, out = self.movie(), []
        out.append("movie %dx%d, %d characters" % (m["width"], m["height"], m["chars"]))
        for i in range(m["imports"]):
            p = m["import_table"] + 16 * i
            out.append("import %d = %s :: %s" % (self.u(p + 8), self.s(self.u(p)), self.s(self.u(p + 4))))
        for i in range(m["exports"]):
            p = m["export_table"] + 8 * i
            out.append("export %s = %d" % (self.s(self.u(p)), self.u(p + 4)))
        for i in list(range(1, m["chars"])) + [0]:
            at = self.entry if i == 0 else self.char(i)
            if not at:
                continue
            t = self.u(at)
            name = {1: "shape", 2: "text", 3: "font", 4: "button", 5: "sprite", 7: "image", 9: "movie"}.get(t, "type %d" % t)
            if t == 1:
                name += " bounds %s" % [round(self.f(at + 16 + 4 * j), 1) for j in range(4)]
            out.append("character %d: %s @%x" % (i, name, at))
            if t not in (5, 9):
                continue
            for k, items in enumerate(self.frame_items(at)):
                if items:
                    out.append("  frame %d" % (k + 1))
                for q in items:
                    t = self.u(q)
                    if t in (1, 8):
                        out.append("  %s @%x" % ("action" if t == 1 else "init of sprite %d" % self.u(q + 4), q))
                        out += self.listing(self.parse(self.u(q + (4 if t == 1 else 8))))
                    elif t == 2:
                        out.append("  label %r" % self.s(self.u(q + 4)))
                    elif t == 3:
                        out.append("  place @%x depth %d character %d matrix %s multiply %08x add %08x name %r" % (
                            q, self.u(q + 8), struct.unpack_from(">i", self.d, q + 12)[0],
                            [round(self.f(q + 16 + 4 * j), 3) for j in range(6)], self.u(q + 40), self.u(q + 44), self.s(self.u(q + 52))))
                    elif t == 4:
                        out.append("  remove depth %d" % self.u(q + 4))
                    elif t == 5:
                        out.append("  background %08x" % self.u(q + 4))
        return out


class Label:
    """A branch target inside added code."""


class Code:
    """Builds added script code against a constant pool (list of constant ids, extended as needed)."""

    def __init__(self, apt, pool):
        self.apt, self.pool = apt, pool

    def _pool(self, text):
        c = self.apt.const_id(text)
        if c not in self.pool:
            self.pool.append(c)
        return self.pool.index(c)

    def op(self, name):
        return [Ins(next(k for k, v in OPS.items() if v == name))]

    def const(self, text):
        n = self._pool(text)
        return [Ins(0xA2, [n]) if n < 256 else Ins(0xA3, [n])]

    def num(self, v):
        if isinstance(v, float):
            return [Ins(0xB4, [struct.unpack(">I", struct.pack(">f", v))[0]])]
        if v in (0, 1):
            return self.op("PushOne" if v else "PushZero")
        if 0 < v < 256:
            return [Ins(0xB5, [v])]
        if -32768 <= v < 32768:
            return [Ins(0xB6, [v & 0xFFFF])]
        return [Ins(0xB7, [v])]

    def reg(self, n):
        return [Ins(0xB9, [n])]

    def store(self, n):
        return [Ins(0x87, [n])]

    def var(self, name):
        return self.const(name) + self.op("GetVar")

    def get(self, obj, *names):
        for n in names:
            obj = obj + self.const(n) + self.op("GetMember")
        return obj

    def set(self, obj, name, value):
        return obj + self.const(name) + value + self.op("SetMember")

    def call(self, obj, method, *args, pop=False):
        """obj.method(args): the arguments go on the stack last to first, then their count."""
        out = []
        for a in reversed(args):
            out = out + a
        return out + self.num(len(args)) + obj + self.const(method) + self.op("CallMethodPop" if pop else "CallMethod")

    def method(self, header, name, body, prototype=2):
        """prototype.name = function () { body }. `header`: a function2 without parameters to copy the setup from."""
        if header.op != 0x8E or header.args[1]:
            raise ValueError("the header function must take no parameters")
        return self.reg(prototype) + self.const(name) + [Ins(0x8E, header.args, body=body)] + self.op("SetMember")


def main():
    if len(sys.argv) < 3 or sys.argv[1] not in ("dis", "check"):
        sys.exit(__doc__)
    if sys.argv[1] == "dis":
        e = dict(read_big(sys.argv[2]))
        text = "\n".join(Apt(e["0"], e["1"]).dump()) + "\n"
        if len(sys.argv) > 3:
            with open(sys.argv[3], "w", encoding="utf-8") as f:
                f.write(text)
        else:
            sys.stdout.write(text)
        return
    bad = 0
    for path in sys.argv[2:]:
        e = dict(read_big(path))
        a = Apt(e["0"], e["1"])
        n = 0
        for ptr, what in a.script_items():
            at = a.u(ptr)
            try:
                code = a.parse(at)
            except ValueError as x:
                print("%s: %s: %s" % (path, what, x))
                bad += 1
                continue
            if a.emit(code, at) != bytes(a.d[at:code[-1].end]):
                print("%s: %s: differs when re-emitted" % (path, what))
                bad += 1
            n += 1
        print("%s: %d scripts" % (path, n))
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
