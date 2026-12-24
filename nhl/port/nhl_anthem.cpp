/* [NHL local patch #386] Anthems by team name: the home country of a team, from a mod's list.
 *
 * The pregame anthem is the music event IntroNationalAnthem with the parameter
 * music_home_team_country. func_00685008 takes it from the home team's record (u16 +0x5E, attribute
 * 0x2D), which func_00217928 fills with the answer of func_0021711C(this, team data): a switch over
 * the stock art ids (team data u16 +0). A roster that puts other teams on those art ids gets the
 * country of the team that used to be there, and an id the switch does not know ends as Austria.
 * One other reader, func_006A3330 (crowd sounds), gets the corrected country as well.
 *
 * A mod may ship USRDIR/anthems/anthems.ini:
 *   [anthems]
 *   Edmonton = Canada
 *   Soviet Union = Russia
 *   1991 Pittsburgh Penguins = UnitedStates
 * The left side is text to find in the team's name, as whole words, upper or lower case alike. The
 * longest match wins, so a full team name beats its city. The name is the roster's own, so teams
 * that are added, renamed or moved to another slot need no change here. A team that nothing matches,
 * a created team (they have their own table), and every team without the file keep the game's answer.
 *
 * Team data (func_001276A0): u16 +0 art id, char[0x32] +0x12 fullname, char[0x28] +0x5C shortname,
 * u8 +0xA0 created team. */
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <string>
#include <utility>
#include <vector>

extern "C" uint8_t* vm_base;
extern "C" void ps3_fs_translate(const char* guest, char* out, size_t cap);

namespace {

/* The game's own order (music_eventsubscr.bin). */
const char* const kCountry[] = {
    "Austria", "Belarus", "Canada", "CzechRepublic", "Denmark", "Finland", "France", "Germany", "Italy",
    "Japan", "Kazakhstan", "Latvia", "Norway", "Poland", "Russia", "Slovakia", "Sweden", "Switzerland",
    "UnitedKingdom", "Ukraine", "UnitedStates",
};

std::string trim(const std::string& s)
{
    const size_t a = s.find_first_not_of(" \t\r\n"), b = s.find_last_not_of(" \t\r\n");
    return a == std::string::npos ? std::string() : s.substr(a, b - a + 1);
}

std::string lower(std::string s)
{
    for (char& c : s) if (c >= 'A' && c <= 'Z') c += 32;
    return s;
}

/* A country's name, spaces allowed ("United States"). -1 = not one the game has an anthem slot for. */
int country_id(const std::string& name)
{
    std::string n;
    for (char c : lower(name)) if (c != ' ' && c != '\t') n += c;
    if (n == "usa") n = "unitedstates";
    for (int i = 0; i < (int)(sizeof kCountry / sizeof *kCountry); i++) if (n == lower(kCountry[i])) return i;
    return -1;
}

typedef std::vector<std::pair<std::string, int>> List;   /* text to find, lower case -> country */

List read_list()
{
    List out;
    char host[1024] = "";
    ps3_fs_translate("/dev_hdd0/game/BLUS31540/USRDIR/anthems/anthems.ini", host, sizeof host);
    FILE* f = fopen(host, "rb");
    if (!f) return out;
    char line[512];
    bool first = true, in = false;
    while (fgets(line, sizeof line, f)) {
        std::string l = line;
        if (first && l.compare(0, 3, "\xEF\xBB\xBF") == 0) l.erase(0, 3);
        first = false;
        l = trim(l.substr(0, l.find_first_of(";#")));
        if (l.empty()) continue;
        if (l[0] == '[') { in = lower(l) == "[anthems]"; continue; }
        const size_t eq = l.find('=');
        const std::string key = lower(trim(l.substr(0, eq)));
        const int c = eq == std::string::npos ? -1 : country_id(l.substr(eq + 1));
        if (!in || key.empty() || c < 0) printf("[anthem] anthems.ini: line skipped: %s\n", l.c_str());
        else out.push_back({ key, c });
    }
    fclose(f);
    printf("[anthem] anthems.ini: %zu name(s)\n", out.size());
    fflush(stdout);
    return out;
}

/* Part of a word: letters, digits and every byte of a UTF-8 letter. */
bool word(char c) { return (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || (c & 0x80); }

bool has_words(const std::string& name, const std::string& key)
{
    for (size_t at = name.find(key); at != std::string::npos; at = name.find(key, at + 1)) {
        const size_t end = at + key.size();
        if ((at == 0 || !word(name[at - 1]) || !word(key.front())) &&
            (end == name.size() || !word(name[end]) || !word(key.back()))) return true;
    }
    return false;
}

std::string guest_str(uint32_t a, size_t cap)
{
    const char* p = (const char*)vm_base + a;
    return std::string(p, strnlen(p, cap));
}

}  // namespace

/* Hook [NHL-ANTHEM], entry of func_0021711C: the country of a team, -1 = the game's own answer. */
extern "C" int nhl_anthem_country(uint32_t team)
{
    static const List list = read_list();
    if (list.empty() || vm_base[team + 0xA0]) return -1;
    const std::string name = guest_str(team + 0x12, 0x32);
    int found = -1;
    size_t best = 0;
    for (const std::string& n : { lower(name), lower(guest_str(team + 0x5C, 0x28)) }) {
        for (const auto& e : list)
            if (e.first.size() > best && has_words(n, e.first)) { best = e.first.size(); found = e.second; }
        if (found >= 0) break;
    }
    if (found >= 0) printf("[anthem] %s: %s\n", name.c_str(), kCountry[found]);
    else printf("[anthem] %s: not in anthems.ini, the game's own choice by art id\n", name.c_str());
    fflush(stdout);
    return found;
}
