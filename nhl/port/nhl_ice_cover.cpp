/* [NHL local patch #391] No painted trapezoid on NHL ice when the trapezoid rule is off.
 *
 * The rink's lines, trapezoid included, are part of each team's 2048x4096 DXT3 or DXT5 ice texture
 * (rendering/icesurface/centerlogo_<team>_cm.rpsgl). A mod may ship USRDIR/rules/trapezoid_cover.dds, a
 * DXT5 picture of the same size with mips: clear everywhere except ice-coloured patches over the
 * trapezoid's lines. It is laid over the copy of the ice that goes to the graphics card; the game's
 * memory and the files stay as they are.
 *
 * When: NHL rink (0x024D4ED0 = 0, the value the trapezoid check func_0139BDEC reads) and the rule chosen
 * Off, or By Decade in a decade without it (nhl_rules.cpp). The answer is asked for at every frame's first
 * bind of such a texture, and the ice is uploaded again when it changes. Outside a match the ice keeps
 * what it had. A texture that does not look like the ice under the patches is left alone.
 * Without the file nothing changes. NHL_ICE_COVER=0 = off. */
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <vector>

extern "C" uint8_t* vm_base;
extern "C" void ps3_fs_translate(const char* guest, char* out, size_t cap);
extern "C" int nhl_trapezoid_chosen_off(void);   /* nhl_rules.cpp */
/* rsx_d3d12_backend.c */
extern "C" int (*g_tex_cover_want)(uint32_t w, uint32_t h, uint32_t fmt);
extern "C" int (*g_tex_cover_apply)(uint32_t level, uint32_t w, uint32_t h, const uint8_t* src, uint8_t* dst, uint32_t pitch);

namespace {

struct Block { uint32_t at; bool full; uint8_t b[16]; };   /* at = block index, row by row */
struct Cover { uint32_t w = 0, h = 0; std::vector<std::vector<Block>> levels; };

void colours(const uint8_t* b, int out[16][3])
{
    int p[4][3];
    for (int e = 0; e < 2; e++) {
        const int c = b[8 + e * 2] | b[9 + e * 2] << 8;
        p[e][0] = ((c >> 11) * 255 + 15) / 31;
        p[e][1] = ((c >> 5 & 63) * 255 + 31) / 63;
        p[e][2] = ((c & 31) * 255 + 15) / 31;
    }
    for (int k = 0; k < 3; k++) { p[2][k] = (2 * p[0][k] + p[1][k]) / 3; p[3][k] = (p[0][k] + 2 * p[1][k]) / 3; }
    for (int i = 0; i < 16; i++) memcpy(out[i], p[b[12 + i / 4] >> (i % 4 * 2) & 3], sizeof out[i]);
}

void alphas(const uint8_t* b, int out[16])
{
    int a[8] = { b[0], b[1] };
    if (a[0] > a[1]) for (int i = 1; i < 7; i++) a[i + 1] = ((7 - i) * a[0] + i * a[1]) / 7;
    else {
        for (int i = 1; i < 5; i++) a[i + 1] = ((5 - i) * a[0] + i * a[1]) / 5;
        a[6] = 0; a[7] = 255;
    }
    uint64_t bits = 0;
    for (int i = 0; i < 6; i++) bits |= (uint64_t)b[2 + i] << (i * 8);
    for (int i = 0; i < 16; i++) out[i] = a[bits >> (i * 3) & 7];
}

int dist(const int* a, const int* b) { int d = 0; for (int k = 0; k < 3; k++) d += (a[k] - b[k]) * (a[k] - b[k]); return d; }

/* The colour half of a DXT5 block: the two pixels furthest apart as its ends. */
void encode(const int px[16][3], uint8_t* b)
{
    int e0 = 0, e1 = 0, most = -1;
    for (int i = 0; i < 16; i++) for (int j = i; j < 16; j++) { const int d = dist(px[i], px[j]); if (d > most) { most = d; e0 = i; e1 = j; } }
    const int ends[2] = { e0, e1 };
    for (int e = 0; e < 2; e++) {
        const int* p = px[ends[e]];
        const int c = (p[0] * 31 + 127) / 255 << 11 | (p[1] * 63 + 127) / 255 << 5 | (p[2] * 31 + 127) / 255;
        b[8 + e * 2] = (uint8_t)c;
        b[9 + e * 2] = (uint8_t)(c >> 8);
    }
    b[12] = 0xE4; b[13] = b[14] = b[15] = 0;   /* the first four pixels show the block's four colours */
    int pal[16][3];
    colours(b, pal);
    uint32_t bits = 0;
    for (int i = 0; i < 16; i++) {
        int best = 0;
        for (int k = 1; k < 4; k++) if (dist(px[i], pal[k]) < dist(px[i], pal[best])) best = k;
        bits |= (uint32_t)best << (i * 2);
    }
    for (int i = 0; i < 4; i++) b[12 + i] = (uint8_t)(bits >> (i * 8));
}

Cover read_cover()
{
    Cover c;
    const char* e = getenv("NHL_ICE_COVER");
    if (e && *e == '0') return c;
    char host[1024] = "";
    ps3_fs_translate("/dev_hdd0/game/BLUS31540/USRDIR/rules/trapezoid_cover.dds", host, sizeof host);
    FILE* f = fopen(host, "rb");
    if (!f) return c;
    uint8_t hd[128];
    const auto le = [&](int at) { return (uint32_t)hd[at] | (uint32_t)hd[at + 1] << 8 | (uint32_t)hd[at + 2] << 16 | (uint32_t)hd[at + 3] << 24; };
    size_t blocks = 0;
    if (fread(hd, 1, sizeof hd, f) == sizeof hd && memcmp(hd, "DDS ", 4) == 0 && memcmp(hd + 84, "DXT5", 4) == 0 &&
        le(12) == 4096 && le(16) == 2048) {
        const uint32_t mips = le(28) ? le(28) : 1;
        std::vector<uint8_t> data;
        for (uint32_t l = 0, w = 2048, h = 4096; l < mips && w >= 4 && h >= 4; l++, w /= 2, h /= 2) {
            data.resize((size_t)w * h);
            if (fread(data.data(), 1, data.size(), f) != data.size()) break;
            c.levels.emplace_back();
            for (uint32_t i = 0; i < data.size() / 16; i++) {
                int a[16], none = 0, full = 0;
                alphas(&data[i * 16], a);
                for (int v : a) { none += v == 0; full += v == 255; }
                if (none == 16) continue;
                Block b;
                b.at = i;
                b.full = full == 16;
                memcpy(b.b, &data[i * 16], 16);
                c.levels.back().push_back(b);
                blocks++;
            }
        }
        if (blocks) { c.w = 2048; c.h = 4096; }
    }
    fclose(f);
    if (c.w) printf("[icecover] trapezoid_cover.dds: %zu level(s), %zu block(s)\n", c.levels.size(), blocks);
    else printf("[icecover] trapezoid_cover.dds not used: it must be a 2048x4096 DXT5 .dds with something on it\n");
    fflush(stdout);
    return c;
}

const Cover& cover()
{
    static const Cover c = read_cover();
    return c;
}

/* Is this the ice the patches were made for? Most of what they hide is ice of their own colour. */
bool is_ice(const std::vector<Block>& level, const uint8_t* src)
{
    int near_ = 0, all = 0;
    for (const Block& b : level) {
        if (!b.full) continue;
        int a[16][3], o[16][3];
        colours(src + (size_t)b.at * 16, a);
        colours(b.b, o);
        for (int i = 0; i < 16; i++) {
            bool ok = true;
            for (int k = 0; k < 3; k++) ok &= abs(a[i][k] - o[i][k]) < 24;
            near_ += ok;
            all++;
        }
    }
    return all && near_ * 4 >= all * 3;   /* 0.90 or more on the mod's 68 rinks */
}

/* 1 = cover, 0 = plain, -1 = not such a texture, or not known now. */
int want(uint32_t w, uint32_t h, uint32_t fmt)
{
    const uint32_t f = fmt & 0x9F;   /* 0x87 DXT3 (the mod's rinks), 0x88 DXT5: the colour half is the same */
    if (w != 2048 || h != 4096 || (f != 0x87 && f != 0x88) || !cover().w) return -1;
    const int off = nhl_trapezoid_chosen_off();
    if (off <= 0) return off;
    const uint8_t* rink = vm_base + 0x024D4ED0u;
    return !(rink[0] | rink[1] | rink[2] | rink[3]);
}

/* Lay one level over dst, where src has already been copied. 0 = not the ice: leave the other levels too. */
int apply(uint32_t level, uint32_t w, uint32_t h, const uint8_t* src, uint8_t* dst, uint32_t pitch)
{
    const Cover& c = cover();
    if (level >= c.levels.size() || w != c.w >> level || h != c.h >> level) return 1;
    if (level == 0) {
        const bool ice = is_ice(c.levels[0], src);
        printf("[icecover] trapezoid %s\n", ice ? "covered" : "not covered: a 2048x4096 texture that is not the ice");
        fflush(stdout);
        if (!ice) return 0;
    }
    const uint32_t per_row = w / 4;
    for (const Block& b : c.levels[level]) {
        const uint8_t* s = src + (size_t)b.at * 16;
        uint8_t* d = dst + (size_t)(b.at / per_row) * pitch + (size_t)(b.at % per_row) * 16;
        if (b.full) { memcpy(d + 8, b.b + 8, 8); continue; }   /* the ice keeps its own alpha */
        int px[16][3], o[16][3], a[16];
        colours(s, px);
        colours(b.b, o);
        alphas(b.b, a);
        for (int i = 0; i < 16; i++) for (int k = 0; k < 3; k++) px[i][k] = (o[i][k] * a[i] + px[i][k] * (255 - a[i]) + 127) / 255;
        uint8_t out[16];
        encode(px, out);
        memcpy(d + 8, out + 8, 8);
    }
    return 1;
}

const bool hooked = (g_tex_cover_want = &want, g_tex_cover_apply = &apply, true);

}  // namespace
