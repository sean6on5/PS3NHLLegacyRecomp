/*
 * [NHL local patch #382] Broadcast Look: matches shown as a TV of their time would have shown them.
 *
 * The renderer's last blit (sc_blit, rsx_d3d12_backend.c) asks nhl_look which shader to use for each
 * frame (rsx_broadcast_look.h). It covers the whole picture, scorebug included. Menus keep the plain
 * picture: a look only counts while a match is loaded, which includes its pause menu.
 *
 * Match loaded: the play-by-play object at [0x022222F8] has its match context module (+0xC), the same
 * test as the Commentary Team row's (#381). It is loaded and dropped with the match.
 *
 * Setting: [video] broadcast_look / NHL_BROADCAST_LOOK = off (default), 70s, 80s (also 90s) or 00s.
 * F10 in the game steps through them, until the game closes.
 */
#include <atomic>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>

extern "C" uint8_t* vm_base;
extern "C" int (*g_present_look_hook)(void);        /* rsx_d3d12_backend.c, render thread */
extern "C" void (*g_present_look_key_hook)(void);   /* same file, window thread */

namespace {

constexpr uint32_t kSpeech = 0x022222F8u;
const char* const kName[] = { "off", "70s", "80s / 90s", "00s" };   /* = RSX_LOOK_* */
constexpr int kCount = 4;

std::atomic<int> g_look{0};

uint32_t be32(uint32_t a) { const uint8_t* p = vm_base + a; return (uint32_t)p[0] << 24 | (uint32_t)p[1] << 16 | (uint32_t)p[2] << 8 | p[3]; }

bool in_match()
{
    const uint32_t speech = be32(kSpeech);
    return speech >= 0x10000u && speech < 0xC0000000u && be32(speech + 0xC) != 0;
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

void next_look()
{
    const int look = (g_look.load() + 1) % kCount;
    g_look = look;
    printf("[look] F10: Broadcast Look = %s\n", kName[look]);
    fflush(stdout);
}

}  // namespace

extern "C" void nhl_look_boot(void)
{
    const char* e = getenv("NHL_BROADCAST_LOOK");
    if (e && *e) {
        if (!strcmp(e, "70s")) g_look = 1;
        else if (!strcmp(e, "80s") || !strcmp(e, "90s")) g_look = 2;
        else if (!strcmp(e, "00s")) g_look = 3;
        else if (strcmp(e, "off") != 0) printf("[look] broadcast_look = %s: not off, 70s, 80s, 90s or 00s, using off\n", e);
    }
    g_present_look_hook = look_now;
    g_present_look_key_hook = next_look;
    printf("[look] Broadcast Look = %s (F10 changes it)\n", kName[g_look.load()]);
}
