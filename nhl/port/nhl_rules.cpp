/* [NHL local patch #380] Two rows for the game's own Rules page: Two Line Pass and Trapezoid.
 *
 * Settings screen. A setting is a 0x20-byte descriptor in the table 0x01A99808 (+0 id, +4 name text
 * key, +8 type (3 = option list), +0xC min, +0x10 max, +0x14 default, +0x18 option count, +0x1C
 * option text keys). func_00197698(this, mode, page, out) answers a page's rows from the table
 * 0x023143B4: per page 47 game modes x {u32 list, u32 count}, lists of descriptor indices. The
 * screen builds whatever rows it is given; a name's help text is the key + "_Desc".
 *
 * Ids 9..27 are the 19 match rules (index = id - 9). The profile keeps them as bytes, a Season save
 * and the running match (pointer at 0x024D9C2C) as words, always copied as a whole.
 *   Two Line Pass  rule 5, descriptor 13: complete in the game (func_01399A18 arms it on the pass,
 *                  func_01399470 stops play, the AI reads it), but on no page's list, and its text
 *                  is missing from the language files.
 *   Trapezoid      had no setting: func_0139BDEC, the one check in front of the goalie's restricted
 *                  zone (delay-of-game call and goalie AI), wants NHL referees, an NHL rink and
 *                  penalties on. Rule 11 ("hero") is saved with the others and nothing reads it, so
 *                  it holds the choice: 0 = the game's own check, 1 = on, 2 = off. Its descriptor is
 *                  97, a leftover with id -1 that is on no page.
 * The online modes (their list has descriptor 206) keep the game's rows. */
#include <cstdint>
#include <cstdio>
#include <cstring>

extern "C" uint8_t* vm_base;
extern "C" uint32_t ppu_hle_inject_base;
extern "C" int nhl_loc_teams;   /* nhl_roster.cpp: the text hook asks the port first */

namespace {

const uint32_t kDesc = 0x01A99808u, kPages = 0x023143B4u;
const uint32_t kModes = 47, kPageBytes = kModes * 8, kRulesPage = 2;
const uint32_t kIcing = 12, kTwoLine = 13, kTrapezoid = 97, kOnlineOnly = 206;
const uint32_t kRuleTrapezoid = 11;
const uint32_t kMaxRows = 30;   /* the longest stock Rules list has 19 */

/* Guest memory of our own, after the #332 / #335 tables. */
const uint32_t kOwn = 0x00141800u;       /* + 0 name key, + 0x20 "by rink" key, + 0x40 option keys */
const uint32_t kOwnLists = 0x00141900u;  /* kModes lists of kMaxRows + 2 words */

const char kTrapKey[] = "NHLP_TRAPEZOID", kByRinkKey[] = "NHLP_BY_RINK";

struct Text { const char* key; const char* text; };
const Text kText[] = {
    { "TWOLINESOFFSIDE", "Two Line Pass" },
    { "TWOLINESOFFSIDE_Desc", "Stop play when a pass from behind the blue line crosses the center red line. The NHL dropped this rule in 2005." },
    { kTrapKey, "Trapezoid" },
    { "NHLP_TRAPEZOID_Desc", "Penalize goalies who play the puck behind the goal line outside the trapezoid. By Rink: on for NHL rinks, off for international rinks." },
    { kByRinkKey, "By Rink" },
};

uint32_t rd32(uint32_t a) { const uint8_t* p = vm_base + a; return (uint32_t)p[0] << 24 | (uint32_t)p[1] << 16 | (uint32_t)p[2] << 8 | p[3]; }
void wr32(uint32_t a, uint32_t v) { uint8_t* p = vm_base + a; p[0] = (uint8_t)(v >> 24); p[1] = (uint8_t)(v >> 16); p[2] = (uint8_t)(v >> 8); p[3] = (uint8_t)v; }
bool str_is(uint32_t a, const char* s) { return a && strcmp((const char*)vm_base + a, s) == 0; }

/* Descriptor 97 becomes the Trapezoid row. False when the table is not the 1.01 game's. */
bool descriptor()
{
    const uint32_t two = kDesc + kTwoLine * 0x20, trap = kDesc + kTrapezoid * 0x20;
    const uint32_t onoff = rd32(two + 0x1C);   /* OFF, ON */
    if (!ppu_hle_inject_base || !str_is(rd32(two + 4), "TWOLINESOFFSIDE") || rd32(trap) != 0xFFFFFFFFu ||
        !str_is(rd32(trap + 4), "SHOOTING_CONTROL_TOGGLE") || !str_is(rd32(onoff), "OFF") || !str_is(rd32(onoff + 4), "ON"))
        return false;
    const uint32_t own = ppu_hle_inject_base + kOwn, opts = own + 0x40;
    memcpy(vm_base + own, kTrapKey, sizeof kTrapKey);
    memcpy(vm_base + own + 0x20, kByRinkKey, sizeof kByRinkKey);
    wr32(opts, own + 0x20);           /* 0 */
    wr32(opts + 4, rd32(onoff + 4));  /* 1 */
    wr32(opts + 8, rd32(onoff));      /* 2 */
    const uint32_t d[8] = { 9 + kRuleTrapezoid, own, 3, 0, 2, 0, 3, opts };
    for (uint32_t i = 0; i < 8; i++) wr32(trap + i * 4, d[i]);
    nhl_loc_teams = 1;
    return true;
}

/* The profile's settings (0x021D0048): 25 blocks of 0x290 bytes, each with 7 sets of the 19 rules
 * as bytes. Nothing ever set rule 11, so an old profile could hold anything there. */
void clean_profile()
{
    const uint32_t mgr = rd32(0x021D0048u);
    if (!mgr) return;
    for (uint32_t block = 0; block < 25; block++)
        for (uint32_t set = 0; set < 7; set++) {
            uint8_t& v = vm_base[mgr + 0x32 + block * 0x290 + set * 19 + kRuleTrapezoid];
            if (v > 2) v = 0;
        }
}

}  // namespace

/* Hook [NHL-RULEROWS], entry of func_00197698: adds the rows after Icing. The game fills the table
 * when the settings screen's object is made, so each call looks at the lists it finds. */
extern "C" void nhl_rules_rows(uint32_t page)
{
    static const bool ok = descriptor();
    static bool told = false;
    if (page != kRulesPage) return;
    if (!ok) {
        if (!told) printf("[rules] settings table not the 1.01 game's, rows left as they are\n");
        told = true;
        return;
    }
    clean_profile();
    int modes = 0;
    for (uint32_t mode = 0; mode < kModes; mode++) {
        const uint32_t slot = kPages + page * kPageBytes + mode * 8;
        const uint32_t list = rd32(slot), n = rd32(slot + 4);
        const uint32_t own = ppu_hle_inject_base + kOwnLists + mode * (kMaxRows + 2) * 4;
        if (!list || list == own || !n || n > kMaxRows) continue;
        bool icing = false, skip = false;
        for (uint32_t i = 0; i < n; i++) {
            const uint32_t row = rd32(list + i * 4);
            icing |= row == kIcing;
            skip |= row == kTwoLine || row == kTrapezoid || row == kOnlineOnly;
        }
        if (!icing || skip) continue;
        uint32_t k = 0;
        for (uint32_t i = 0; i < n; i++) {
            const uint32_t row = rd32(list + i * 4);
            wr32(own + 4 * k++, row);
            if (row != kIcing) continue;
            wr32(own + 4 * k++, kTwoLine);
            wr32(own + 4 * k++, kTrapezoid);
        }
        wr32(slot, own);
        wr32(slot + 4, k);
        modes++;
    }
    if (modes) { printf("[rules] Two Line Pass and Trapezoid added to the Rules page of %d mode(s)\n", modes); fflush(stdout); }
}

/* The rows' text (nhl_loc_team_text, the port's side of the text lookup func_000D9EEC). 1 = answered. */
extern "C" int nhl_rules_text(uint32_t out, const char* key, uint32_t size)
{
    if (!size || (strncmp(key, "TWOLINES", 8) != 0 && strncmp(key, "NHLP_", 5) != 0)) return 0;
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

/* Hook [NHL-TRAPEZOID], entry of func_0139BDEC ("is the trapezoid in force"): 1 / 0 = the setting's
 * answer, -1 = the game's own check. On still needs what the call itself needs: the restricted-zone
 * tunable (0x024D18D5) and penalties on (rule 1). */
extern "C" int nhl_trapezoid_rule(void)
{
    const uint32_t rules = rd32(0x024D9C2Cu);
    if (!rules) return -1;
    switch (rd32(rules + kRuleTrapezoid * 4)) {
    case 1:  return vm_base[0x024D18D5u] != 0 && rd32(rules + 4) != 0;
    case 2:  return 0;
    default: return -1;
    }
}
