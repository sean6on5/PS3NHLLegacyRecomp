/*
 * [NHL local patch #377] Broadcast themes: the match overlays (the scorebug first) picked by the
 * home team's league.
 *
 * A mod ships one folder per theme plus a map, staged by the launcher like any mod file:
 *   USRDIR/broadcast/broadcast.ini
 *   USRDIR/broadcast/<theme>/fe/ion/game/overlays/overlay_0.big     (0 = the scorebug)
 *
 *   [leagues]                [teams]            ; a team id wins over its league
 *   22 = 1970s               252 = 1980s
 *   23 = 1980s
 *
 * The game opens fe/ion/game/overlays/<file> loose (/dev_hdd1, then /dev_hdd0/game/<id>/USRDIR)
 * while a match loads, before it falls back to cacheoverlay.big. Those opens go to the theme's file
 * when the theme has one; everything else loads as before.
 *
 * The home team, as the game reads it itself (0x003626C0): match object [0x0222FF14], home team
 * record [+0x7C], in it u16 +4 = team id and u16 +0x5A = league (func_00217928 fills attribute 0x2B).
 *
 * Shots on goal (#388): the game sends its scorebug names, scores and the clock, but no shots. For a theme
 * whose broadcast.ini says so, nhl_broadcast_scores() adds them to the two score texts: "2" becomes
 * "2|14". The theme's overlay_0 splits the text; every other scorebug keeps getting the plain score.
 *
 *   [scorebug]
 *   2010s = shots
 *
 * Setting: [game] broadcast_theme / NHL_BROADCAST_THEME = auto (default: by league), off, or a
 * theme's name (that theme in every match).
 */
#include <atomic>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <map>
#include <set>
#include <string>

extern "C" uint8_t* vm_base;
extern "C" int (*ps3_fs_guest_override)(const char* guest, char* out, size_t cap);
extern "C" void ps3_fs_translate(const char* guest, char* out, size_t cap);

namespace {
namespace fs = std::filesystem;

constexpr uint32_t kMatchObj = 0x0222FF14u;
constexpr char kOverlays[] = "fe/ion/game/overlays/";

std::string g_root;                                       /* host path of USRDIR/broadcast */
std::string g_forced;                                     /* one theme for every match, or empty */
std::map<unsigned, std::string> g_leagues, g_teams;       /* id -> theme, lower case */
std::map<std::string, std::map<std::string, std::string>> g_files;   /* theme -> guest-relative path -> host path */
std::set<std::string> g_shots;                             /* themes whose scorebug takes "goals|shots" */
std::atomic<bool> g_send_shots{false};                    /* the scorebug loaded last is one of them */
int (*g_next)(const char*, char*, size_t) = nullptr;      /* the override that was there before */

std::string lower(std::string s)
{
    for (char& c : s) if (c >= 'A' && c <= 'Z') c += 32;
    return s;
}

std::string trim(const std::string& s)
{
    const size_t a = s.find_first_not_of(" \t\r\n"), b = s.find_last_not_of(" \t\r\n");
    return a == std::string::npos ? std::string() : s.substr(a, b - a + 1);
}

uint32_t be32(uint32_t a) { const uint8_t* p = vm_base + a; return (uint32_t)p[0] << 24 | p[1] << 16 | p[2] << 8 | p[3]; }
uint32_t be16(uint32_t a) { const uint8_t* p = vm_base + a; return (uint32_t)p[0] << 8 | p[1]; }
bool guest_ptr(uint32_t a) { return a >= 0x10000u && a < 0xF0000000u; }

bool home_team(unsigned& team, unsigned& league)
{
    const uint32_t match = be32(kMatchObj);
    if (!guest_ptr(match)) return false;
    const uint32_t rec = be32(match + 0x7C);
    if (!guest_ptr(rec)) return false;
    team = be16(rec + 4);
    league = be16(rec + 0x5A);
    return true;
}

void read_map(const fs::path& file)
{
    FILE* f = fopen(file.string().c_str(), "rb");
    if (!f) return;
    std::string sec;
    char line[512];
    bool first = true;
    while (fgets(line, sizeof line, f)) {
        std::string l = line;
        if (first && l.compare(0, 3, "\xEF\xBB\xBF") == 0) l.erase(0, 3);
        first = false;
        l = trim(l.substr(0, l.find_first_of(";#")));
        if (l.empty()) continue;
        if (l[0] == '[') { sec = lower(trim(l.substr(1, l.find(']') - 1))); continue; }
        const size_t eq = l.find('=');
        const std::string key = trim(l.substr(0, eq)), val = eq == std::string::npos ? "" : lower(trim(l.substr(eq + 1)));
        if (sec == "scorebug" && !key.empty() && val == "shots") { g_shots.insert(lower(key)); continue; }
        char* end = nullptr;
        const unsigned long id = strtoul(key.c_str(), &end, 10);
        const bool league = sec == "leagues", team = sec == "teams";
        if ((!league && !team) || key.empty() || *end || val.empty() || id > (league ? 31u : 1023u)) {
            printf("[broadcast] broadcast.ini: line skipped: %s\n", l.c_str());
            continue;
        }
        if (!g_files.count(val)) printf("[broadcast] broadcast.ini: %s %lu wants theme '%s', which has no overlay files\n", league ? "league" : "team", id, val.c_str());
        (league ? g_leagues : g_teams)[(unsigned)id] = val;
    }
    fclose(f);
}

/* "fe/ion/game/overlays/<file>" of a guest path the game tries for a loose overlay, or "". */
std::string overlay_rel(const char* guest)
{
    const char* rel = nullptr;
    if (strncmp(guest, "/dev_hdd1/", 10) == 0) rel = guest + 10;
    else if (strncmp(guest, "/dev_hdd0/game/", 15) == 0) {
        rel = strstr(guest + 15, "/USRDIR/");
        if (rel) rel += 8;
    }
    if (!rel) return "";
    const std::string r = lower(rel);
    return r.compare(0, sizeof kOverlays - 1, kOverlays) == 0 ? r : std::string();
}

int broadcast_override(const char* guest, char* out, size_t cap)
{
    const std::string rel = overlay_rel(guest);
    if (!rel.empty()) {
        unsigned team = 0, league = 0;
        const bool known = home_team(team, league);
        std::string theme = g_forced;
        if (theme.empty() && known) {
            const auto t = g_teams.find(team);
            const auto l = g_leagues.find(league);
            theme = t != g_teams.end() ? t->second : l != g_leagues.end() ? l->second : std::string();
        }
        const auto files = g_files.find(theme);
        const std::string* host = nullptr;
        if (files != g_files.end()) {
            const auto f = files->second.find(rel);
            if (f != files->second.end()) host = &f->second;
        }
        if (rel == "fe/ion/game/overlays/overlay_0.big") g_send_shots = host && g_shots.count(theme);
        /* The scorebug's line is always logged (once per load: the hdd1 try comes first): it shows
         * what each match picked, and whether a second match reads the file again. */
        if (host || (rel == "fe/ion/game/overlays/overlay_0.big" && strncmp(guest, "/dev_hdd1/", 10) == 0)) {
            char who[64] = "home team not known yet";
            if (known) snprintf(who, sizeof who, "home team %u, league %u", team, league);
            printf("[broadcast] %s: %s -> %s\n", rel.c_str() + sizeof kOverlays - 1, who, host ? theme.c_str() : "the game's own");
            fflush(stdout);
        }
        if (host) { snprintf(out, cap, "%s", host->c_str()); return 1; }
    }
    return g_next ? g_next(guest, out, cap) : 0;
}

}  // namespace

/* [NHL-SCOREBUG] in func_001716C0, right after it printed the two scores (loc_00171B88): home text at
 * `data` + 0x76, away text at + 0xB6, 64 bytes each. The game sends them to the overlay whenever they differ
 * from what it sent last. Shots on goal: match object, team stats [+0x90] home / [+0x94] away, u16 +0x1E. */
extern "C" void nhl_broadcast_scores(uint32_t data)
{
    if (!g_send_shots) return;
    const uint32_t match = be32(kMatchObj);
    if (!guest_ptr(match)) return;
    for (int side = 0; side < 2; side++) {
        const uint32_t stats = be32(match + 0x90 + 4 * side);
        if (!guest_ptr(stats)) continue;
        char* text = (char*)vm_base + data + (side ? 0xB6 : 0x76);
        const size_t n = strnlen(text, 64);
        if (n == 0 || n > 16 || memchr(text, '|', n)) continue;
        snprintf(text + n, 64 - n, "|%u", be16(stats + 0x1E));
    }
}

/* Boot, after everything else that sets ps3_fs_guest_override. */
extern "C" void nhl_broadcast_boot(void)
{
    const char* e = getenv("NHL_BROADCAST_THEME");
    const std::string set = lower(trim(e ? e : ""));
    if (set == "off") { printf("[broadcast] themes off\n"); return; }

    char host[1024];
    ps3_fs_translate("/dev_hdd0/game/BLUS31540/USRDIR/broadcast", host, sizeof host);
    std::error_code ec;
    if (!fs::is_directory(host, ec)) return;
    g_root = host;
    for (fs::directory_iterator it(g_root, ec), end; !ec && it != end; it.increment(ec)) {
        std::error_code e2;
        if (!it->is_directory(e2)) continue;
        const std::string theme = lower(it->path().filename().string());
        for (fs::directory_iterator f(it->path() / kOverlays, e2), fend; !e2 && f != fend; f.increment(e2)) {
            std::error_code e3;
            if (!f->is_regular_file(e3)) continue;
            std::string p = f->path().string();
            for (char& c : p) if (c == '\\') c = '/';
            g_files[theme][kOverlays + lower(f->path().filename().string())] = p;
        }
    }
    if (g_files.empty()) { printf("[broadcast] %s has no theme with overlay files\n", g_root.c_str()); return; }
    read_map(fs::path(g_root) / "broadcast.ini");
    if (!set.empty() && set != "auto") {
        if (g_files.count(set)) g_forced = set;
        else printf("[broadcast] broadcast_theme = %s: no such theme, going by league\n", set.c_str());
    }
    g_next = ps3_fs_guest_override;
    ps3_fs_guest_override = broadcast_override;
    std::string names;
    for (const auto& t : g_files) names += (names.empty() ? "" : ", ") + t.first;
    printf("[broadcast] themes: %s | %zu league(s), %zu team(s) mapped | %s\n", names.c_str(), g_leagues.size(), g_teams.size(),
           g_forced.empty() ? "picked by the home team's league" : ("always " + g_forced).c_str());
}
