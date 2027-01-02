/* [NHL local patch #389, #428] Pregame intro by league, team or arena: the team run out, the anthem or
 * none, from a mod's list.
 *
 * The game has two pregame intros. func_014640AC answers "anthem?" for the scenes (condition 0x66 of
 * nis/scripts.bin) and the crowd's pose (func_010C4608), func_006DF478 for the sound. Both hold the same
 * fixed list: yes when the home team's league is 2..8. Some game modes force one intro before the
 * league is looked at (both functions); that stays.
 *
 * A mod may ship USRDIR/intros/intros.ini, for mods whose leagues are decades (as rules.ini, #385):
 *   [leagues]                [teams]                [arenas]
 *   2 = runout               252 = anthem           145 = skip
 *   3 = anthem
 * An arena's line wins over the home team's, a team's over its league's. What it does not list, and
 * everything without the file, keeps the game's own answer.
 * An arena's id is the number in its model's file name, rendering/stadium/stadium_<id>_container_0.rpsgl.
 *
 * skip: func_013FB754 starts the scene script with the id in r4. func_013FFE4C calls it for the intro, with
 * 0x28 (usual), 0x29 (banner raising), 0x2A or 0x2B (Winter Classic). It is left at its entry, as it does
 * itself when it has no script: the match, in state STORYTELLER with no scene running, goes on to PRE_FACEOFF.
 *
 * Match object [0x0222FF14]: home record [+0x7C], u16 +4 = team id, u16 +0x5A = league (func_003626C0, as
 * #377); arena record [+0x2C], u16 +0x60 = id (func_01546878, which names the model file). */
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <map>
#include <string>

extern "C" uint8_t* vm_base;
extern "C" void ps3_fs_translate(const char* guest, char* out, size_t cap);

namespace {

enum Intro { kGame, kRunOut, kAnthem, kSkip };   /* kGame = not listed */

const uint32_t kRunOutLeague = 0, kAnthemLeague = 2;   /* stock leagues with that intro */

std::string trim(const std::string& s)
{
    const size_t a = s.find_first_not_of(" \t\r\n"), b = s.find_last_not_of(" \t\r\n");
    return a == std::string::npos ? std::string() : s.substr(a, b - a + 1);
}

typedef std::map<unsigned, Intro> List;
struct Intros { List leagues, teams, arenas; };

Intros read_intros()
{
    Intros out;
    char host[1024] = "";
    ps3_fs_translate("/dev_hdd0/game/BLUS31540/USRDIR/intros/intros.ini", host, sizeof host);
    FILE* f = fopen(host, "rb");
    if (!f) return out;
    List* sec = nullptr;
    char line[512];
    bool first = true;
    while (fgets(line, sizeof line, f)) {
        std::string l = line;
        if (first && l.compare(0, 3, "\xEF\xBB\xBF") == 0) l.erase(0, 3);
        first = false;
        l = trim(l.substr(0, l.find_first_of(";#")));
        for (char& c : l) if (c >= 'A' && c <= 'Z') c += 32;
        if (l.empty()) continue;
        if (l[0] == '[') { sec = l == "[leagues]" ? &out.leagues : l == "[teams]" ? &out.teams : l == "[arenas]" ? &out.arenas : nullptr; continue; }
        const size_t eq = l.find('=');
        const std::string key = trim(l.substr(0, eq)), val = eq == std::string::npos ? "" : trim(l.substr(eq + 1));
        const Intro intro = val == "anthem" ? kAnthem : val == "runout" ? kRunOut : val == "skip" ? kSkip : kGame;
        char* end = nullptr;
        const unsigned long id = strtoul(key.c_str(), &end, 10);
        if (!sec || key.empty() || key[0] < '0' || key[0] > '9' || *end || id > 0xFFFFu || intro == kGame)
            printf("[intro] intros.ini: line skipped: %s\n", l.c_str());
        else (*sec)[(unsigned)id] = intro;
    }
    fclose(f);
    printf("[intro] intros.ini: %zu league(s), %zu team(s), %zu arena(s)\n", out.leagues.size(), out.teams.size(), out.arenas.size());
    fflush(stdout);
    return out;
}

uint32_t rd32(uint32_t a) { const uint8_t* p = vm_base + a; return (uint32_t)p[0] << 24 | (uint32_t)p[1] << 16 | (uint32_t)p[2] << 8 | p[3]; }
uint32_t rd16(uint32_t a) { return rd32(a) >> 16; }
bool guest_ptr(uint32_t a) { return a >= 0x10000u && a < 0xF0000000u; }

Intro find(const List& list, uint32_t id)
{
    const auto i = list.find(id);
    return i == list.end() ? kGame : i->second;
}

const uint32_t kNone = 0xFFFFFFFFu;
struct Match { uint32_t arena = kNone, team = kNone, league = kNone; };

Match current_match()
{
    Match m;
    const uint32_t match = rd32(0x0222FF14u);
    if (!guest_ptr(match)) return m;
    const uint32_t arena = rd32(match + 0x2C), home = rd32(match + 0x7C);
    if (guest_ptr(arena)) m.arena = rd16(arena + 0x60);
    if (guest_ptr(home)) { m.team = rd16(home + 4); m.league = rd16(home + 0x5A); }
    return m;
}

Intro wanted(const Match& m)
{
    static const Intros in = read_intros();
    Intro i = find(in.arenas, m.arena);
    if (i == kGame) i = find(in.teams, m.team);
    if (i == kGame) i = find(in.leagues, m.league);
    return i;
}

}  // namespace

/* Hooks [NHL-INTRO], after both reads of the home team's league: the league the game's list should
 * see, one that has the wanted intro. With no intro there is no anthem either. */
extern "C" uint32_t nhl_intro_league(uint32_t league)
{
    Match m = current_match();
    m.league = league;
    const Intro i = wanted(m);
    return i == kGame ? league : i == kAnthem ? kAnthemLeague : kRunOutLeague;
}

/* Hook [NHL-INTROSKIP], entry of func_013FB754 (start scene script): 1 = do not start it. */
extern "C" int nhl_intro_skip(uint32_t script)
{
    if (script < 0x28u || script > 0x2Bu) return 0;
    const Match m = current_match();
    const Intro i = wanted(m);
    static const char* const kName[] = { "the game's own", "run out", "anthem", "skipped" };
    printf("[intro] arena %d, home team %d, league %d: %s\n", (int)m.arena, (int)m.team, (int)m.league, kName[i]);
    fflush(stdout);
    return i == kSkip;
}
