/*
 * [NHL local patch #383] Stadium: a row on Play Now's Game Settings page that picks where the game is
 * played, any arena of the loaded roster, the outdoor ones too.
 *
 * Arenas. The game keeps the roster's exhibitionarena rows in memory: [0x0220805C] + 0x20 = array,
 * + 0x24 = count, 0x7C bytes each: u8 row number, then at +4 the 0x78-byte record a match uses (name[45],
 * city[40], ..., u16 art id at +0x68; the art id names the model, rendering/stadium/stadium_<art>).
 *
 * Match. func_0021B048 sets a match up. At loc_0021B750 it has just copied the home team's arena record to
 * r1 + 0x17C, the way func_0020D45C does it (memcpy from that array); hook [NHL-STADIUMPICK] copies the
 * chosen one over it. The four outdoor stadiums (art 700..703) also need the Winter Classic's game type
 * (game info attribute 7 = 0x15), which turns on its lighting, boards, crowd sound and commentary. The game
 * does exactly this itself a few lines on, for HUT's stadium items. The type stays in the match object, so
 * hook [NHL-STADIUMTYPE] at the function's entry puts a Play Now match back to 0 before it is set up again.
 *
 * Menu. Settings descriptors and page lists as in the other rows (#380..#382): page 0 with mode 0
 * (FROM_PLAY_NOW_FLOW) is Play Now's Game Settings. Descriptor 95 (CONTRAST, id 135) is a leftover on no
 * page; it becomes the row. Hooks [NHL-STADIUMROWS] / GET / SET / DEF answer for it. The choice is kept in
 * stadium.txt in the user folder, by art id, name and city, so it survives a roster change.
 */
#include "ppu_recomp.h"
#include <algorithm>
#include <cctype>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <map>
#include <string>
#include <tuple>
#include <vector>

extern "C" uint8_t* vm_base;
extern "C" int nhl_loc_teams;   /* nhl_roster.cpp: the text hook asks the port first */

namespace {

const uint32_t kDesc = 0x01A99808u, kPages = 0x023143B4u;
const uint32_t kModes = 47, kPageBytes = kModes * 8, kMaxRows = 30;
const uint32_t kPage = 0, kMode = 0, kPeriodRow = 3, kRow = 95, kRowId = 135;
const uint32_t kRoster = 0x0220805Cu, kGameMode = 0x021C0324u;
const uint32_t kArenaBytes = 0x7C, kRecordBytes = 0x78, kNameBytes = 45, kCityAt = 0x2D, kCityBytes = 40, kArtAt = 0x68;
const uint32_t kMaxArenas = 256;                      /* the row number is a byte */
const uint32_t kModePlayNow = 2, kModeClassicA = 60, kModeClassicB = 61;
const uint32_t kTypeExhibition = 0, kTypeOutdoor = 0x15, kTypeAt = 7 * 4;
/* Guest memory of our own, after the Broadcast Look row's (#382, 0x79400000): page list, option keys, strings. */
const uint32_t kOwn = 0x79500000u, kOwnList = kOwn, kOwnKeys = kOwn + 0x100u, kOwnText = kOwn + 0x800u, kKeyBytes = 16;

struct Arena {
    uint32_t art = 0;
    std::string name, city;
    bool operator==(const Arena& o) const { return art == o.art && name == o.name && city == o.city; }
};
struct Option { Arena arena; std::string label; };    /* option 0 is the home team's arena, no Arena */

std::vector<Option> g_options;
Arena g_choice;            /* art, name and city as in the roster; empty name = home team's arena */
bool g_loaded = false;

uint32_t rd16(uint32_t a) { const uint8_t* p = vm_base + a; return (uint32_t)p[0] << 8 | p[1]; }
uint32_t rd32(uint32_t a) { return rd16(a) << 16 | rd16(a + 2); }
void wr32(uint32_t a, uint32_t v) { uint8_t* p = vm_base + a; p[0] = (uint8_t)(v >> 24); p[1] = (uint8_t)(v >> 16); p[2] = (uint8_t)(v >> 8); p[3] = (uint8_t)v; }
bool guest(uint32_t a) { return a >= 0x10000u && a < 0xC0000000u; }
bool outdoor(uint32_t art) { return art >= 700 && art <= 703; }

std::string text_at(uint32_t a, uint32_t max)
{
    const char* s = (const char*)vm_base + a;
    return std::string(s, strnlen(s, max));
}

uint32_t game_mode()
{
    const uint32_t m = rd32(kGameMode);
    return guest(m) ? rd32(m) : 0xFFFFFFFFu;
}

/* f(record, arena) for each arena of the loaded roster, until it returns true. */
template <class F> bool each_arena(F f)
{
    const uint32_t roster = rd32(kRoster);
    if (!guest(roster)) return false;
    const uint32_t rows = rd32(roster + 0x20), n = rd32(roster + 0x24);
    if (!guest(rows) || n > kMaxArenas) return false;
    for (uint32_t i = 0; i < n; i++) {
        const uint32_t record = rows + i * kArenaBytes + 4;
        Arena a;
        a.name = text_at(record, kNameBytes);
        a.city = text_at(record + kCityAt, kCityBytes);
        a.art = rd16(record + kArtAt);
        if (!a.name.empty() && f(record, a)) return true;
    }
    return false;
}

void load_choice()
{
    if (g_loaded) return;
    g_loaded = true;
    FILE* f = fopen("stadium.txt", "r");
    if (!f) return;
    std::string line[3];
    char s[128];
    for (std::string& l : line) if (fgets(s, sizeof s, f)) { l = s; while (!l.empty() && (l.back() == '\n' || l.back() == '\r')) l.pop_back(); }
    fclose(f);
    if (line[1].empty()) return;
    g_choice.art = (uint32_t)strtoul(line[0].c_str(), nullptr, 10);
    g_choice.name = line[1];
    g_choice.city = line[2];
}

void choose(const Arena& a)
{
    if (g_choice == a) return;
    g_choice = a;
    FILE* f = fopen("stadium.txt", "w");
    if (!f) { printf("[stadium] cannot write stadium.txt, the choice lasts until the game closes\n"); fflush(stdout); return; }
    if (!a.name.empty()) fprintf(f, "%u\n%s\n%s\n", a.art, a.name.c_str(), a.city.c_str());
    fclose(f);
}

/* "$CzechRepublic" (a text key the roster uses for some cities) -> "Czech Republic" */
std::string plain(const std::string& s)
{
    if (s.empty() || s[0] != '$') return s;
    std::string r;
    for (size_t i = 1; i < s.size(); i++) {
        if (i > 1 && isupper((unsigned char)s[i]) && islower((unsigned char)s[i - 1])) r += ' ';
        r += s[i];
    }
    return r;
}

std::string lower(std::string s)
{
    for (char& c : s) if ((unsigned char)c < 0x80) c = (char)tolower((unsigned char)c);
    return s;
}

/* The row's options from the loaded roster: the home team's arena, the outdoor stadiums, the arenas with a
 * building of their own, then those that share a generic one; by name within each group. */
void build_options()
{
    std::vector<Arena> all;
    each_arena([&](uint32_t, const Arena& a) { if (std::find(all.begin(), all.end(), a) == all.end()) all.push_back(a); return false; });

    std::map<std::string, std::vector<std::string>> cities;   /* name -> its cities */
    std::map<uint32_t, int> shared;                            /* art -> arenas using it */
    for (const Arena& a : all) {
        std::vector<std::string>& c = cities[a.name];
        if (std::find(c.begin(), c.end(), a.city) == c.end()) c.push_back(a.city);
        shared[a.art]++;
    }
    std::vector<std::tuple<int, std::string, std::string, Arena>> order;
    for (const Arena& a : all) {
        std::string label = a.name;
        if (cities[a.name].size() > 1 && !a.city.empty()) label += ", " + plain(a.city);
        order.emplace_back(outdoor(a.art) ? 0 : shared[a.art] <= 3 ? 1 : 2, lower(label), label, a);
    }
    std::stable_sort(order.begin(), order.end(), [](const auto& x, const auto& y) {
        return std::tie(std::get<0>(x), std::get<1>(x)) < std::tie(std::get<0>(y), std::get<1>(y)); });

    g_options.assign(1, Option{ Arena(), "Home Team's Arena" });
    std::map<std::string, int> seen;
    for (const auto& o : order) {
        const Arena& a = std::get<3>(o);
        std::string label = std::get<2>(o);
        const int nth = ++seen[label];                         /* same arena, another building */
        if (nth > 1) label += " " + std::to_string(nth);
        if (outdoor(a.art)) label += " (Outdoor)";
        g_options.push_back(Option{ a, label });
    }
}

/* Descriptor 95 becomes the row. False when the table is not the 1.01 game's. */
bool descriptor_ok()
{
    const uint32_t d = kDesc + kRow * 0x20, name = rd32(d + 4);
    return rd32(d) == kRowId && guest(name) && strcmp((const char*)vm_base + name, "CONTRAST") == 0
        && rd32(kDesc + kPeriodRow * 0x20) == 27;
}

uint32_t put_text(uint32_t slot, const char* s)
{
    const uint32_t a = kOwnText + slot * kKeyBytes;
    memcpy(vm_base + a, s, strlen(s) + 1);
    return a;
}

void write_descriptor()
{
    const uint32_t n = (uint32_t)g_options.size(), d = kDesc + kRow * 0x20;
    char key[kKeyBytes];
    for (uint32_t i = 0; i < n; i++) {
        snprintf(key, sizeof key, "NHLS_%u", i);
        wr32(kOwnKeys + 4 * i, put_text(1 + i, key));
    }
    const uint32_t v[8] = { kRowId, put_text(0, "NHLS_ROW"), 3, 0, n - 1, 0, n, kOwnKeys };
    for (uint32_t i = 0; i < 8; i++) wr32(d + i * 4, v[i]);
}

uint32_t choice_index()
{
    load_choice();
    for (size_t i = 1; i < g_options.size(); i++) if (g_options[i].arena == g_choice) return (uint32_t)i;
    return 0;
}

}  // namespace

/* Hook [NHL-STADIUMROWS], entry of func_00197698 (a settings page's rows). The game's list for Play Now's
 * Game Settings gets one copy with the row under Period Length. The Winter Classic menu keeps its own. */
extern "C" void nhl_stadium_rows(uint32_t mode, uint32_t page)
{
    if (page != kPage || mode != kMode) return;
    static const bool ok = descriptor_ok();
    static uint32_t stock = 0, stock_n = 0;
    if (!ok) {
        static bool told = false;
        if (!told) { told = true; printf("[stadium] settings table not the 1.01 game's, no Stadium row\n"); fflush(stdout); }
        return;
    }
    const uint32_t slot = kPages + page * kPageBytes + mode * 8, list = rd32(slot), n = rd32(slot + 4);
    if (list != kOwnList) {
        if (!guest(list) || !n || n >= kMaxRows) return;
        stock = list;
        stock_n = n;
    }
    const uint32_t gm = game_mode();
    build_options();
    if (gm == kModeClassicA || gm == kModeClassicB || g_options.size() < 2) {
        wr32(slot, stock);
        wr32(slot + 4, stock_n);
        return;
    }
    write_descriptor();
    nhl_loc_teams = 1;
    uint32_t k = 0;
    bool placed = false;
    for (uint32_t i = 0; i < stock_n; i++) {
        const uint32_t row = rd32(stock + i * 4);
        wr32(kOwnList + 4 * k++, row);
        if (row == kPeriodRow) { wr32(kOwnList + 4 * k++, kRow); placed = true; }
    }
    if (!placed) wr32(kOwnList + 4 * k++, kRow);
    wr32(slot, kOwnList);
    wr32(slot + 4, k);
    static size_t told = 0;
    if (told != g_options.size()) {
        told = g_options.size();
        printf("[stadium] Stadium row: %zu arenas, choice %s (game mode %u)\n", told - 1, g_options[choice_index()].label.c_str(), gm);
        fflush(stdout);
    }
}

/* The row's text (nhl_loc_team_text, the port's side of the text lookup func_000D9EEC). 1 = answered. */
extern "C" int nhl_stadium_text(uint32_t out, const char* key, uint32_t size)
{
    if (!size || strncmp(key, "NHLS_", 5) != 0) return 0;
    std::string t;
    if (strcmp(key, "NHLS_ROW") == 0) t = "Stadium";
    else if (strcmp(key, "NHLS_ROW_Desc") == 0) t = "Choose where the game is played. Any two teams can play in any arena, or outdoors.";
    else {
        const size_t i = isdigit((unsigned char)key[5]) ? strtoul(key + 5, nullptr, 10) : g_options.size();
        if (i >= g_options.size()) return 0;
        t = g_options[i].label;
    }
    const size_t n = std::min<size_t>(t.size(), size - 1);
    memcpy(vm_base + out, t.data(), n);
    vm_base[out + n] = 0;
    return 1;
}

/* Hooks [NHL-STADIUMGET] / [NHL-STADIUMSET], entries of func_0018F6C0(settings, set, id) and
 * func_0018DDA8(settings, set, id, value). Nonzero = answered. */
extern "C" int nhl_stadium_get(ppu_context* ctx)
{
    if ((uint32_t)ctx->gpr[5] != kRowId) return 0;
    ctx->gpr[3] = choice_index();
    return 1;
}

extern "C" int nhl_stadium_set(ppu_context* ctx)
{
    if ((uint32_t)ctx->gpr[5] != kRowId) return 0;
    const uint32_t v = (uint32_t)ctx->gpr[6];
    load_choice();
    if (v < g_options.size()) choose(g_options[v].arena);
    return 1;
}

/* Hook [NHL-STADIUMDEF], entry of func_00193158(this, mode, row, out): a row's default, {0, value}. The
 * game's own answer here would be the old contrast setting's. */
extern "C" int nhl_stadium_default(ppu_context* ctx)
{
    if ((uint32_t)ctx->gpr[5] != kRow) return 0;
    wr32((uint32_t)ctx->gpr[6], 0);
    wr32((uint32_t)ctx->gpr[6] + 4, 0);
    return 1;
}

/* Hook [NHL-STADIUMTYPE], entry of func_0021B048 (r4 = match, r5 = set up the arena and teams too): Play
 * Now's own type again, whatever stadium the match was set up with before. Without r5 no arena is picked. */
extern "C" void nhl_stadium_type(uint32_t match, uint32_t full)
{
    if (!(full & 0xFF) || game_mode() != kModePlayNow || !guest(match)) return;
    const uint32_t info = rd32(match + 0x18);
    if (guest(info) && rd32(info + kTypeAt) == kTypeOutdoor) wr32(info + kTypeAt, kTypeExhibition);
}

/* Hook [NHL-STADIUMPICK], loc_0021B750 in func_0021B048: r1 + 0x17C = the arena's record, r1 + 0x118 = a copy
 * of the game info, r28 = game type, r22 = online or HUT, r24 = match. */
extern "C" void nhl_stadium_pick(ppu_context* ctx)
{
    const uint32_t type = (uint32_t)ctx->gpr[28], sp = (uint32_t)ctx->gpr[1];
    if ((uint32_t)ctx->gpr[22] || type != kTypeExhibition || game_mode() != kModePlayNow) return;
    load_choice();
    if (g_choice.name.empty()) return;
    const bool found = each_arena([&](uint32_t record, const Arena& a) {
        if (!(a == g_choice)) return false;
        memcpy(vm_base + sp + 0x17C, vm_base + record, kRecordBytes);
        return true;
    });
    if (found && outdoor(g_choice.art)) {
        const uint32_t info = rd32((uint32_t)ctx->gpr[24] + 0x18);
        if (guest(info)) wr32(info + kTypeAt, kTypeOutdoor);
        wr32(sp + 0x118 + kTypeAt, kTypeOutdoor);
    }
    if (found) printf("[stadium] match at %s (art %u)\n", g_choice.name.c_str(), g_choice.art);
    else printf("[stadium] %s is not in this roster, home team's arena\n", g_choice.name.c_str());
    fflush(stdout);
}
