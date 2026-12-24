/* [NHL local patch #389] Pregame intro by league: the team run out or the anthem, from a mod's list.
 *
 * The game has two pregame intros. func_014640AC answers "anthem?" for the scenes (condition 0x66 of
 * nis/scripts.bin and the pregame flow func_010C4608), func_006DF478 for the sound. Both hold the same
 * fixed list: yes when the home team's league is 2..8. Some game modes force one intro before the
 * league is looked at (both functions); that stays.
 *
 * A mod may ship USRDIR/intros/intros.ini, the intro per home league (and, over that, per home team),
 * for mods whose leagues are decades (as rules.ini, #385):
 *   [leagues]                [teams]
 *   2 = runout               252 = anthem
 *   3 = anthem
 * A league it does not list, and everything without the file, keeps the game's own answer.
 * Home team: match object [0x0222FF14], record [+0x7C], u16 +4 = team id, u16 +0x5A = league
 * (func_003626C0, as #377). */
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <map>
#include <string>

extern "C" uint8_t* vm_base;
extern "C" void ps3_fs_translate(const char* guest, char* out, size_t cap);

namespace {

const uint32_t kRunOutLeague = 0, kAnthemLeague = 2;   /* stock leagues with that intro */

std::string trim(const std::string& s)
{
    const size_t a = s.find_first_not_of(" \t\r\n"), b = s.find_last_not_of(" \t\r\n");
    return a == std::string::npos ? std::string() : s.substr(a, b - a + 1);
}

struct Intros { std::map<unsigned, bool> leagues, teams; };   /* id -> anthem */

Intros read_intros()
{
    Intros out;
    char host[1024] = "";
    ps3_fs_translate("/dev_hdd0/game/BLUS31540/USRDIR/intros/intros.ini", host, sizeof host);
    FILE* f = fopen(host, "rb");
    if (!f) return out;
    std::map<unsigned, bool>* sec = nullptr;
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
        const std::string key = trim(l.substr(0, eq)), val = eq == std::string::npos ? "" : trim(l.substr(eq + 1));
        char* end = nullptr;
        const unsigned long id = strtoul(key.c_str(), &end, 10);
        if (!sec || key.empty() || key[0] < '0' || key[0] > '9' || *end || id > 0xFFFFu || (val != "anthem" && val != "runout"))
            printf("[intro] intros.ini: line skipped: %s\n", l.c_str());
        else (*sec)[(unsigned)id] = val == "anthem";
    }
    fclose(f);
    printf("[intro] intros.ini: %zu league(s), %zu team(s)\n", out.leagues.size(), out.teams.size());
    fflush(stdout);
    return out;
}

uint32_t rd32(uint32_t a) { const uint8_t* p = vm_base + a; return (uint32_t)p[0] << 24 | (uint32_t)p[1] << 16 | (uint32_t)p[2] << 8 | p[3]; }
bool guest_ptr(uint32_t a) { return a >= 0x10000u && a < 0xF0000000u; }

}  // namespace

/* Hooks [NHL-INTRO], after both reads of the home team's league: the league the game's list should
 * see, one that has the wanted intro. */
extern "C" uint32_t nhl_intro_league(uint32_t league)
{
    static const Intros in = read_intros();
    const auto l = in.leagues.find(league);
    int anthem = l == in.leagues.end() ? -1 : l->second;
    if (!in.teams.empty()) {
        const uint32_t match = rd32(0x0222FF14u);
        const uint32_t home = guest_ptr(match) ? rd32(match + 0x7C) : 0;
        const auto t = guest_ptr(home) ? in.teams.find(rd32(home + 4) >> 16) : in.teams.end();
        if (t != in.teams.end()) anthem = t->second;
    }
    return anthem < 0 ? league : anthem ? kAnthemLeague : kRunOutLeague;
}
