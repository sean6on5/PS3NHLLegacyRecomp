/*
 * [NHL local patch #382] Broadcast Look: matches shown as a TV of their time would have shown them,
 * and its row on the game's own Visual Settings page.
 *
 * Picture. The renderer's last blit (sc_blit, rsx_d3d12_backend.c) asks look_now which shader to use
 * for each frame (rsx_broadcast_look.h). It covers the whole picture, scorebug included. A look only
 * counts while a match is loaded, which includes its pause menu: the play-by-play object at
 * [0x022222F8] has its match context module (+0xC), the same test as the Commentary Team row's (#381).
 *
 * Menu. A setting is a 0x20-byte descriptor in the table 0x01A99808 (see #380 / #381 for the layout);
 * func_00197698 answers a page's rows from 0x023143B4, per page 47 modes x {u32 list, u32 count}.
 * Visual Settings is page 4, five different lists. Descriptor 94 (BRIGHTNESS, id 134) is a leftover on
 * no page: it becomes the row, under the score clock's, and hooks [NHL-LOOKSET] / [NHL-LOOKGET] answer
 * for its id in the game's set / get (func_0018DDA8, func_0018F6C0). The choice counts at once, in the
 * pause menu too, and is kept in broadcast_look.txt in the user folder. F10 steps through the same
 * setting.
 */
#include "ppu_recomp.h"
#include <atomic>
#include <cstdint>
#include <cstdio>
#include <cstring>

extern "C" uint8_t* vm_base;
extern "C" int nhl_loc_teams;                       /* nhl_roster.cpp: the text hook asks the port first */
extern "C" int (*g_present_look_hook)(void);        /* rsx_d3d12_backend.c, render thread */
extern "C" void (*g_present_look_key_hook)(void);   /* same file, window thread */

namespace {

struct Text { const char* key; const char* text; };
const int kLooks = 4;
const char* const kName[kLooks] = { "off", "70s", "80s", "00s" };   /* = RSX_LOOK_*, and broadcast_look.txt */
const char kRowKey[] = "NHLV_LOOK";
const char* const kOption[kLooks] = { "NHLV_LOOK_OFF", "NHLV_LOOK_70S", "NHLV_LOOK_80S", "NHLV_LOOK_00S" };
const Text kText[] = {
    { kRowKey, "Broadcast Look" },
    { "NHLV_LOOK_Desc", "Shows your games the way a TV of the time would have. Menus outside of a game are not changed." },
    { "NHLV_LOOK_OFF", "Off" },
    { "NHLV_LOOK_70S", "70s and Earlier" },
    { "NHLV_LOOK_80S", "80s and 90s" },
    { "NHLV_LOOK_00S", "00s" },
};

const uint32_t kSpeech = 0x022222F8u;
const uint32_t kDesc = 0x01A99808u, kPages = 0x023143B4u;
const uint32_t kModes = 47, kPageBytes = kModes * 8, kVisualPage = 4;
const uint32_t kClockRow = 49, kRow = 94, kRowId = 134, kMaxRows = 30;
/* Guest memory of our own, after the announcers' (#381, 0x78000000..0x79200000). */
const uint32_t kOwn = 0x79400000u, kOwnLists = kOwn + 0x1000u, kListBytes = 0x80u;
const int kMaxLists = 8;

std::atomic<int> g_look{0};

uint32_t rd32(uint32_t a) { const uint8_t* p = vm_base + a; return (uint32_t)p[0] << 24 | (uint32_t)p[1] << 16 | (uint32_t)p[2] << 8 | p[3]; }
void wr32(uint32_t a, uint32_t v) { uint8_t* p = vm_base + a; p[0] = (uint8_t)(v >> 24); p[1] = (uint8_t)(v >> 16); p[2] = (uint8_t)(v >> 8); p[3] = (uint8_t)v; }

bool in_match()
{
    const uint32_t speech = rd32(kSpeech);
    return speech >= 0x10000u && speech < 0xC0000000u && rd32(speech + 0xC) != 0;
}

int look_now()
{
    const int look = g_look.load(std::memory_order_relaxed);
    const int now = look && in_match() ? look : 0;
    static int last = 0;
    if (now != last) {
        printf("[look] %s\n", now ? kName[now] : look ? "no match loaded, plain picture" : "off");
        fflush(stdout);
        last = now;
    }
    return now;
}

void choose(int look, const char* how)
{
    if (g_look.exchange(look) == look) return;
    printf("[look] Broadcast Look = %s (%s)\n", kName[look], how);
    fflush(stdout);
    FILE* f = fopen("broadcast_look.txt", "w");
    if (!f) { printf("[look] cannot write broadcast_look.txt, the choice lasts until the game closes\n"); return; }
    fprintf(f, "%s\n", kName[look]);
    fclose(f);
}

void next_look() { choose((g_look.load() + 1) % kLooks, "F10"); }

/* Descriptor 94 becomes the row. False when the table is not the 1.01 game's. */
bool descriptor()
{
    const uint32_t d = kDesc + kRow * 0x20, name = rd32(d + 4);
    if (rd32(d) != kRowId || !name || strcmp((const char*)vm_base + name, "BRIGHTNESS") != 0
        || rd32(kDesc + kClockRow * 0x20) != 115) return false;
    uint32_t at = kOwn + 0x100;
    const auto put = [&](const char* s) { const uint32_t a = at; memcpy(vm_base + a, s, strlen(s) + 1); at += 0x20; return a; };
    const uint32_t key = put(kRowKey);
    for (int i = 0; i < kLooks; i++) wr32(kOwn + 4 * (uint32_t)i, put(kOption[i]));
    const uint32_t v[8] = { kRowId, key, 3, 0, (uint32_t)kLooks - 1, 0, (uint32_t)kLooks, kOwn };
    for (uint32_t i = 0; i < 8; i++) wr32(d + i * 4, v[i]);
    nhl_loc_teams = 1;
    return true;
}

}  // namespace

/* Hook [NHL-LOOKROWS], entry of func_00197698 (a settings page's rows). The game fills the page table
 * before it asks; each of the page's lists gets one copy with the row in it. */
extern "C" void nhl_look_rows(uint32_t page)
{
    if (page != kVisualPage) return;
    static const bool ok = descriptor();
    static bool told = false;
    if (!told) {
        printf(ok ? "[look] Broadcast Look added to the Visual Settings page\n"
                  : "[look] settings table not the 1.01 game's, no Broadcast Look row (F10 still works)\n");
        fflush(stdout);
        told = true;
    }
    if (!ok) return;
    static uint32_t stock[kMaxLists];
    static int lists = 0;
    for (uint32_t mode = 0; mode < kModes; mode++) {
        const uint32_t slot = kPages + page * kPageBytes + mode * 8, list = rd32(slot), n = rd32(slot + 4);
        if (!list || !n || n >= kMaxRows || (list >= kOwnLists && list < kOwnLists + kMaxLists * kListBytes)) continue;
        int l = 0;
        while (l < lists && stock[l] != list) l++;
        if (l == kMaxLists) continue;
        const uint32_t own = kOwnLists + (uint32_t)l * kListBytes;
        if (l == lists) {
            bool clock = false;
            for (uint32_t i = 0; i < n; i++) clock |= rd32(list + i * 4) == kClockRow;
            if (!clock) continue;
            for (uint32_t i = 0, k = 0; i < n; i++) {
                const uint32_t row = rd32(list + i * 4);
                wr32(own + 4 * k++, row);
                if (row == kClockRow) wr32(own + 4 * k++, kRow);
            }
            stock[lists++] = list;
        }
        wr32(slot, own);
        wr32(slot + 4, n + 1);
    }
}

/* The row's text (nhl_loc_team_text, the port's side of the text lookup func_000D9EEC). 1 = answered. */
extern "C" int nhl_look_text(uint32_t out, const char* key, uint32_t size)
{
    if (!size || strncmp(key, "NHLV_", 5) != 0) return 0;
    for (const Text& t : kText) {
        if (strcmp(key, t.key) != 0) continue;
        size_t n = strlen(t.text);
        if (n > size - 1) n = size - 1;
        memcpy(vm_base + out, t.text, n);
        vm_base[out + n] = 0;
        return 1;
    }
    return 0;
}

/* Hooks [NHL-LOOKGET] / [NHL-LOOKSET], entries of func_0018F6C0(settings, set, id) and
 * func_0018DDA8(settings, set, id, value). Nonzero = answered. */
extern "C" int nhl_look_get(ppu_context* ctx)
{
    if ((uint32_t)ctx->gpr[5] != kRowId) return 0;
    ctx->gpr[3] = (uint64_t)g_look.load();
    return 1;
}

extern "C" int nhl_look_set(ppu_context* ctx)
{
    if ((uint32_t)ctx->gpr[5] != kRowId) return 0;
    const uint32_t v = (uint32_t)ctx->gpr[6];
    if (v < (uint32_t)kLooks) choose((int)v, "Visual Settings");
    return 1;
}

/* Boot, after nhl_config (which enters the user folder). */
extern "C" void nhl_look_boot(void)
{
    char s[16] = "";
    if (FILE* f = fopen("broadcast_look.txt", "r")) {
        if (fscanf(f, "%15s", s) != 1) s[0] = 0;
        fclose(f);
    }
    for (int i = 0; i < kLooks; i++) if (strcmp(s, kName[i]) == 0) g_look = i;
    g_present_look_hook = look_now;
    g_present_look_key_hook = next_look;
    printf("[look] Broadcast Look = %s\n", kName[g_look.load()]);
}
