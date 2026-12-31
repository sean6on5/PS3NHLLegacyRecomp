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
 * The online modes (their list has descriptor 206) keep the game's rows.
 *
 * [#385] Rules by decade. A mod may ship USRDIR/rules/rules.ini, the two rules per home league (and,
 * over that, per home team), for mods whose leagues are decades:
 *   [leagues]                                  [teams]
 *   0 = two_line off, trapezoid on             252 = two_line on
 *   3 = two_line on, trapezoid off
 * With that file both rows read By Decade / On / Off, saved as 0 / 1 / 2. 0 is what every profile,
 * Season and rules preset already holds by default. By Decade follows the file; a league it does not
 * list keeps the game's own answer (no two-line pass, trapezoid by rink). Without the file nothing
 * changes. The three readers of rule 5 go through nhl_two_line_rule, because to the game any value
 * but 0 is on.
 *
 * [#386] The same file sets offside and icing: "offside off|on|delayed", "icing off|on|no_touch|hybrid".
 * By Decade takes the value of the NHL default, which every profile and Season already holds: offside 2
 * (Delayed) and icing 3 (Hybrid). The fixed choices move to new values, 3 = Delayed and 4 = Hybrid.
 * All reads of rules 3 and 4 in a match go through nhl_offside_rule / nhl_icing_rule, which turn the
 * new values back into the game's.
 * Home team: match object [0x0222FF14], record [+0x7C], u16 +4 = team id, u16 +0x5A = league
 * (func_003626C0, as nhl_broadcast.cpp). */
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <map>
#include <string>

extern "C" uint8_t* vm_base;
extern "C" uint32_t ppu_hle_inject_base;
extern "C" void ps3_fs_translate(const char* guest, char* out, size_t cap);
extern "C" int nhl_loc_teams;   /* nhl_roster.cpp: the text hook asks the port first */

namespace {

const uint32_t kDesc = 0x01A99808u, kPages = 0x023143B4u;
const uint32_t kModes = 47, kPageBytes = kModes * 8, kRulesPage = 2;
const uint32_t kOffsides = 11, kIcing = 12, kTwoLine = 13, kTrapezoid = 97, kOnlineOnly = 206;
const uint32_t kRuleTrapezoid = 11;
const uint32_t kMaxRows = 30;   /* the longest stock Rules list has 19 */

/* Guest memory of our own, after the #332 / #335 tables. */
const uint32_t kOwn = 0x00141800u;       /* + 0 name key, + 0x20 key of option 0, + 0x40 / 0x50 / 0x60 option keys */
const uint32_t kOwnLists = 0x00141900u;  /* kModes lists of kMaxRows + 2 words */

const char kTrapKey[] = "NHLP_TRAPEZOID", kByRinkKey[] = "NHLP_BY_RINK", kByDecadeKey[] = "NHLP_BY_DECADE";

struct Text { const char* key; const char* text; };
const Text kText[] = {
    { "TWOLINESOFFSIDE", "Two Line Pass" },
    { "TWOLINESOFFSIDE_Desc", "Stop play when a pass from behind the blue line crosses the center red line. The NHL dropped this rule in 2005." },
    { kTrapKey, "Trapezoid" },
    { "NHLP_TRAPEZOID_Desc", "Penalize goalies who play the puck behind the goal line outside the trapezoid. By Rink: on for NHL rinks, off for international rinks." },
    { kByRinkKey, "By Rink" },
    { kByDecadeKey, "By Decade" },
};
/* The help texts with a rules.ini. */
const Text kDecadeText[] = {
    { "TWOLINESOFFSIDE_Desc", "Stop play when a pass from behind the blue line crosses the center red line. By Decade: the rule of the home team's era." },
    { "NHLP_TRAPEZOID_Desc", "Penalize goalies who play the puck behind the goal line outside the trapezoid. By Decade: the rule of the home team's era." },
};

const Text kOffsideText = { "Offsides_Desc", "Stop play when an attacker enters the zone before the puck. Delayed: play goes on if the attackers leave the zone. By Decade: the rule of the home team's era." };
const Text kIcingText = { "Icing_Desc", "Stop play when the puck is shot from behind the center red line past the other team's goal line. By Decade: the rule of the home team's era." };

uint32_t rd32(uint32_t a) { const uint8_t* p = vm_base + a; return (uint32_t)p[0] << 24 | (uint32_t)p[1] << 16 | (uint32_t)p[2] << 8 | p[3]; }
void wr32(uint32_t a, uint32_t v) { uint8_t* p = vm_base + a; p[0] = (uint8_t)(v >> 24); p[1] = (uint8_t)(v >> 16); p[2] = (uint8_t)(v >> 8); p[3] = (uint8_t)v; }
bool str_is(uint32_t a, const char* s) { return a && strcmp((const char*)vm_base + a, s) == 0; }

/* 0 off, 1 on, offside 2 delayed, icing 2 no-touch / 3 hybrid; -1 not given */
struct Era { int two_line = -1, trapezoid = -1, offside = -1, icing = -1; };
struct Eras { std::map<unsigned, Era> leagues, teams; };

std::string trim(const std::string& s)
{
    const size_t a = s.find_first_not_of(" \t\r\n"), b = s.find_last_not_of(" \t\r\n");
    return a == std::string::npos ? std::string() : s.substr(a, b - a + 1);
}

/* "two_line on, trapezoid off, offside delayed, icing hybrid", each part optional. */
bool parse_era(std::string v, Era& e)
{
    v += ',';
    for (size_t at = 0, end; (end = v.find(',', at)) != std::string::npos; at = end + 1) {
        const std::string part = trim(v.substr(at, end - at));
        if (part.empty()) continue;
        const size_t sp = part.find_first_of(" \t");
        const std::string name = part.substr(0, sp), val = sp == std::string::npos ? "" : trim(part.substr(sp));
        const int v2 = val == "off" ? 0 : val == "on" ? 1 : -1;
        if (name == "two_line") e.two_line = v2;
        else if (name == "trapezoid") e.trapezoid = v2;
        else if (name == "offside") e.offside = val == "delayed" ? 2 : v2;
        else if (name == "icing") e.icing = val == "no_touch" ? 2 : val == "hybrid" ? 3 : v2;
        else return false;
        if (v2 < 0 && !(name == "offside" && e.offside == 2) && !(name == "icing" && e.icing >= 2)) return false;
    }
    return e.two_line >= 0 || e.trapezoid >= 0 || e.offside >= 0 || e.icing >= 0;
}

Eras read_eras()
{
    Eras out;
    char host[1024] = "";
    ps3_fs_translate("/dev_hdd0/game/BLUS31540/USRDIR/rules/rules.ini", host, sizeof host);
    FILE* f = fopen(host, "rb");
    if (!f) return out;
    std::map<unsigned, Era>* sec = nullptr;
    char line[512];
    bool first = true;
    while (fgets(line, sizeof line, f)) {
        std::string l = line;
        if (first && l.compare(0, 3, "\xEF\xBB\xBF") == 0) l.erase(0, 3);
        first = false;
        l = trim(l.substr(0, l.find_first_of(";#")));
        for (char& c : l) if (c >= 'A' && c <= 'Z') c += 32;
        if (l.empty()) continue;
        if (l[0] == '[') { sec = l == "[leagues]" ? &out.leagues : l == "[teams]" ? &out.teams : nullptr; continue; }
        const size_t eq = l.find('=');
        const std::string key = trim(l.substr(0, eq));
        char* end = nullptr;
        const unsigned long id = strtoul(key.c_str(), &end, 10);
        Era e;
        if (!sec || key.empty() || key[0] < '0' || key[0] > '9' || *end || id > 0xFFFFu || eq == std::string::npos || !parse_era(l.substr(eq + 1), e))
            printf("[rules] rules.ini: line skipped: %s\n", l.c_str());
        else (*sec)[(unsigned)id] = e;
    }
    fclose(f);
    printf("[rules] rules.ini: %zu league(s), %zu team(s)\n", out.leagues.size(), out.teams.size());
    fflush(stdout);
    return out;
}

const Eras& eras()
{
    static const Eras e = read_eras();
    return e;
}
bool gives(int Era::*rule)
{
    for (const auto* m : { &eras().leagues, &eras().teams })
        for (const auto& e : *m) if (e.second.*rule >= 0) return true;
    return false;
}
bool by_decade() { return !eras().leagues.empty() || !eras().teams.empty(); }

bool guest_ptr(uint32_t a) { return a >= 0x10000u && a < 0xF0000000u; }

/* The home team's rules from rules.ini, a team's own line first. */
Era home_era()
{
    Era e;
    if (!by_decade()) return e;
    const uint32_t match = rd32(0x0222FF14u);
    const uint32_t home = guest_ptr(match) ? rd32(match + 0x7C) : 0;
    if (!guest_ptr(home)) return e;
    const unsigned team = rd32(home + 4) >> 16, league = rd32(home + 0x5A) >> 16;
    const auto l = eras().leagues.find(league);
    if (l != eras().leagues.end()) e = l->second;
    const auto t = eras().teams.find(team);
    if (t != eras().teams.end()) {
        for (int Era::*rule : { &Era::two_line, &Era::trapezoid, &Era::offside, &Era::icing })
            if (t->second.*rule >= 0) e.*rule = t->second.*rule;
    }
    return e;
}

/* A stock row whose option `at` becomes By Decade; that option's own name moves to a new last value. */
void decade_row(uint32_t row, uint32_t at, uint32_t count, uint32_t list)
{
    const uint32_t d = kDesc + row * 0x20, keys = rd32(d + 0x1C);
    if (rd32(d + 0x18) != count) return;
    for (uint32_t i = 0; i < count; i++) wr32(list + i * 4, i == at ? ppu_hle_inject_base + kOwn + 0x20 : rd32(keys + i * 4));
    wr32(list + count * 4, rd32(keys + at * 4));
    wr32(d + 0x10, count);
    wr32(d + 0x18, count + 1);
    wr32(d + 0x1C, list);
}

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
    if (by_decade()) memcpy(vm_base + own + 0x20, kByDecadeKey, sizeof kByDecadeKey);
    else memcpy(vm_base + own + 0x20, kByRinkKey, sizeof kByRinkKey);
    wr32(opts, own + 0x20);           /* 0 */
    wr32(opts + 4, rd32(onoff + 4));  /* 1 */
    wr32(opts + 8, rd32(onoff));      /* 2 */
    const uint32_t d[8] = { 9 + kRuleTrapezoid, own, 3, 0, 2, 0, 3, opts };
    for (uint32_t i = 0; i < 8; i++) wr32(trap + i * 4, d[i]);
    if (by_decade()) {   /* Two Line Pass gets the same three choices */
        wr32(two + 0x10, 2);
        wr32(two + 0x18, 3);
        wr32(two + 0x1C, opts);
    }
    if (gives(&Era::offside)) decade_row(kOffsides, 2, 3, own + 0x50);
    if (gives(&Era::icing)) decade_row(kIcing, 3, 4, own + 0x60);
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
    if (!size || (strncmp(key, "TWOLINES", 8) != 0 && strncmp(key, "NHLP_", 5) != 0 &&
                  strcmp(key, kOffsideText.key) != 0 && strcmp(key, kIcingText.key) != 0)) return 0;
    const char* text = nullptr;
    for (const Text& t : kText) if (strcmp(key, t.key) == 0) text = t.text;
    if (by_decade()) for (const Text& t : kDecadeText) if (strcmp(key, t.key) == 0) text = t.text;
    if (strcmp(key, kOffsideText.key) == 0 && gives(&Era::offside)) text = kOffsideText.text;
    if (strcmp(key, kIcingText.key) == 0 && gives(&Era::icing)) text = kIcingText.text;
    if (!text) return 0;
    size_t n = strlen(text);
    if (n > size - 1) n = size - 1;
    memcpy(vm_base + out, text, n);
    vm_base[out + n] = 0;
    return 1;
}

/* Hook [NHL-TRAPEZOID], entry of func_0139BDEC ("is the trapezoid in force"): 1 / 0 = the setting's
 * answer, -1 = the game's own check. On still needs what the call itself needs: the restricted-zone
 * tunable (0x024D18D5) and penalties on (rule 1). */
extern "C" int nhl_trapezoid_rule(void)
{
    const uint32_t rules = rd32(0x024D9C2Cu);
    if (!rules) return -1;
    const uint32_t choice = rd32(rules + kRuleTrapezoid * 4);
    const int on = choice == 1 ? 1 : choice == 2 ? 0 : home_era().trapezoid;
    if (on <= 0) return on;
    return vm_base[0x024D18D5u] != 0 && rd32(rules + 4) != 0;
}

/* For the painted lines (nhl_ice_cover.cpp, #391): 1 = the rule is chosen Off, or By Decade in a decade
 * without it; 0 = it is not; -1 = no match. */
extern "C" int nhl_trapezoid_chosen_off(void)
{
    const uint32_t rules = rd32(0x024D9C2Cu);
    if (!guest_ptr(rules)) return -1;
    const uint32_t choice = rd32(rules + kRuleTrapezoid * 4);
    if (choice > 2) return -1;
    return choice == 2 || (choice == 0 && home_era().trapezoid == 0);
}

/* Hooks [NHL-TWOLINE], after the three reads of rule 5 in a match (func_01398F28 the call,
 * func_019DAE5C the AI's condition, func_0118B968 a pass choice): the choice -> 1 on, 0 off. */
extern "C" uint32_t nhl_two_line_rule(uint32_t choice)
{
    if (choice == 1) return 1;
    return choice == 0 && home_era().two_line == 1;
}

/* Hooks [NHL-OFFSIDE] and [NHL-ICING], after every read of rules 3 and 4 in a match: the choice -> the
 * game's own value (offside 0 off, 1 on, 2 delayed; icing 0 off, 1 on, 2 no-touch, 3 hybrid). */
extern "C" uint32_t nhl_offside_rule(uint32_t choice)
{
    if (choice != 2) return choice == 3 ? 2 : choice;
    const int e = home_era().offside;
    return e >= 0 ? (uint32_t)e : 2;
}

extern "C" uint32_t nhl_icing_rule(uint32_t choice)
{
    if (choice != 3) return choice == 4 ? 3 : choice;
    const int e = home_era().icing;
    return e >= 0 ? (uint32_t)e : 3;
}
