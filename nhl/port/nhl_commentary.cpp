/* [NHL local patch #381] Commentary Team: a row on the game's own Audio Settings page that picks who
 * calls the game, and the swap of the announcers between two matches.
 *
 * A mod ships the extra teams side by side, staged by the launcher like any mod file:
 *   USRDIR/commentary/<team>/audio/speech/pbp_eng_*    USRDIR/commentary/<team>/audio/context/pbp_eng_*
 * with <team> = thorne or cole (kTeams). Emrick, Olczyk and Ferraro are the files the game finds by
 * itself. With no such folder nothing here does anything.
 *
 * Files. The game loads the play-by-play speech module (sample index, event definitions, sentences...)
 * once at boot (func_00658FAC) and the context files at every match load (func_00666738), all through
 * the audio framework's file loader: func_0066DE6C(loader, entry) loads the file named at entry +0x1C
 * and hands it over with func_009C8974, func_0066E404(loader, data) frees it. Hook [NHL-COMMLOAD] lets
 * the game load its own file, keeps a copy of the boot ones, and gives the entry the chosen team's
 * bytes in guest memory of our own. So a bigger team never needs more of the game's audio heap, and a
 * swap allocates nothing from it. Hook [NHL-COMMFREE] ignores frees of that memory.
 *
 * Swap. Hook [NHL-COMMMATCH] in func_00666738, after the last match's graffiti references are gone and
 * before the context files load: stop speech, remove the module, unload its files and event
 * definitions, then the boot's own loaders again. The arena announcer's module goes through the same
 * steps in the unmodified game after every match (func_0068D928, func_0068D598). Game code finds its
 * Csis events again by itself: a handle carries the definition's serial number, and a removed
 * definition's is -1.
 *
 * Menu. A setting is a 0x20-byte descriptor in the table 0x01A99808 (see nhl_rules.cpp for the layout).
 * Descriptor 98 (SCREEN_ANGLE, id 136) is a leftover on no page, and the game's own set / get
 * (func_0018DDA8, func_0018F6C0) do nothing with its id: it becomes the row, and hooks [NHL-COMMSET] /
 * [NHL-COMMGET] answer for it. The row leaves the page while a match is loaded. The choice is kept in
 * commentary_team.txt in the user folder.
 *
 * By Decade. A mod may ship USRDIR/commentary/commentary.ini, the teams per home league (and, over
 * that, per home team), for mods whose leagues are decades (as rules.ini, #385):
 *   [leagues]                [teams]
 *   0 = emrick               252 = cole
 *   1 = emrick, cole
 * With several teams on a line one of them is picked for every match. With that file the row gets By
 * Decade as its first choice, and it is the default. A league it does not list, and any team that is
 * not installed, leaves the game's own announcers. Without the file the default is the game's own.
 * Home team: match object [0x0222FF14], record [+0x7C], u16 +4 = team id, u16 +0x5A = league
 * (func_003626C0, as nhl_broadcast.cpp). */
#include "ppu_recomp.h"
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <map>
#include <random>
#include <string>
#include <vector>

extern "C" PPU_THREAD_LOCAL void (*g_trampoline_fn)(void*);
extern "C" uint8_t* vm_base;
extern "C" int nhl_loc_teams;   /* nhl_roster.cpp: the text hook asks the port first */
extern "C" int (*ps3_fs_guest_override)(const char* guest, char* out, size_t cap);
extern "C" void ps3_fs_translate(const char* guest, char* out, size_t cap);

namespace {
namespace fs = std::filesystem;
typedef std::vector<uint8_t> Bytes;

/* ---- the teams ---------------------------------------------------------------------------- */

struct Team { const char* name; const char* key; const char* text; };
const Team kTeams[] = {   /* 0 = the game's own */
    { "emrick", "NHLC_EMRICK", "Doc Emrick, Ed Olczyk, & Ray Ferraro" },
    { "thorne", "NHLC_THORNE", "Gary Thorne & Bill Clement" },
    { "cole",   "NHLC_COLE",   "Bob Cole & Harry Neale" },
};
const int kTeamCount = 3;
enum { kRandom = kTeamCount, kDecade, kChoices };   /* choices after the teams */
const char* const kChoiceName[kChoices] = { "emrick", "thorne", "cole", "random", "decade" };

struct Text { const char* key; const char* text; };
const Text kText[] = {
    { "NHLC_TEAM", "Commentary Team" },
    { "NHLC_TEAM_Desc", "Choose who calls your games. Random picks a team for every game. Can only be changed outside of a game." },
    { "NHLC_RANDOM", "Random" },
    { "NHLC_DECADE", "By Decade" },
};
const char kDecadeDesc[] = "Choose who calls your games. By Decade: announcers of the home team's era. Random picks a team for every game. Can only be changed outside of a game.";

/* ---- the files ---------------------------------------------------------------------------- */

struct File { const char* path; bool boot; uint32_t slot, room; };
/* Guest memory of our own: above sys_vm (0x60000000..0x70000000), below the HLE window at 0xBF000000.
 * Event definitions alternate between two slots, so the removed ones stay readable (serial -1) for
 * handles that still point at them. */
const uint32_t kOwn = 0x78000000u, kOwnEnd = 0x79200000u, kAltSlot = 0x00080000u;
const uint32_t kMenu = 0x78F00000u;   /* the row's strings, option list and page list */
const File kFiles[] = {
    { "audio/speech/pbp_eng_samples.sbr",             true,  0x78000000u, 0x00400000u },
    { "audio/speech/pbp_eng_graffitidata.bin",        true,  0x78400000u, 0x00300000u },
    { "audio/speech/pbp_eng_sentencedata.bin",        true,  0x78700000u, 0x00100000u },
    { "audio/speech/pbp_eng_keywords.bin",            true,  0x78800000u, 0x00100000u },
    { "audio/speech/pbp_eng_speecheventsubscr.bin",   true,  0x78900000u, 0x00100000u },
    { "audio/speech/pbp_eng_repetitionpools.bin",     true,  0x78A00000u, 0x00020000u },
    { "audio/speech/pbp_eng_speechmoduledef.xml",     true,  0x78A20000u, 0x00020000u },
    { "audio/speech/pbp_eng_speecheventdef.csi",      true,  0x78B00000u, kAltSlot },
    { "audio/context/pbp_eng_contexteventdef.csi",    true,  0x78C00000u, kAltSlot },
    { "audio/context/pbp_eng_contexts.bin",           false, 0x78D00000u, 0x00200000u },
    { "audio/context/pbp_eng_contextgasscript.gas",   false, 0x79000000u, 0x00200000u },
    { "audio/context/pbp_eng_contexteventsubscr.bin", false, 0x78A40000u, 0x00060000u },
    { "audio/speech/pbp_eng_acmevents.bin",           false, 0x78AA0000u, 0x00020000u },
    { "audio/speech/pbp_eng_acmedata.bin",            false, 0x78AC0000u, 0x00040000u },
};
const int kFileCount = (int)(sizeof kFiles / sizeof kFiles[0]);
const int kModuleDef = 6, kEventDefs = 7;   /* kFiles index; the .csi files follow each other */
const char kStream[] = "audio/speech/pbp_eng_samples.sbs";

bool    g_on = false;                 /* there is a team to choose */
bool    g_have[kTeamCount] = { true, false, false };
std::string g_dir[kTeamCount];        /* host path of USRDIR/commentary/<team> */
int     g_choice = kDecade;           /* the setting: a team, kRandom or kDecade */
int     g_team = 0;                   /* the team whose files are loaded */
bool    g_picked = false;             /* a random team was picked at boot for the first match */
bool    g_inner = false;              /* the game's own loader is running for us */
bool    g_pools = false;              /* the stream pools exist (made by the first module definition) */
bool    g_alt[2] = { false, false };  /* which slot the next event definitions go to */
Bytes   g_stock[kFileCount];          /* the game's own boot files, as they were before the game used them */
Bytes   g_bytes[kFileCount];          /* the loaded team's files (not for the game's own team) */
int (*g_next)(const char*, char*, size_t) = nullptr;

uint32_t rd32(uint32_t a) { const uint8_t* p = vm_base + a; return (uint32_t)p[0] << 24 | (uint32_t)p[1] << 16 | (uint32_t)p[2] << 8 | p[3]; }
void wr32(uint32_t a, uint32_t v) { uint8_t* p = vm_base + a; p[0] = (uint8_t)(v >> 24); p[1] = (uint8_t)(v >> 16); p[2] = (uint8_t)(v >> 8); p[3] = (uint8_t)v; }
bool str_is(uint32_t a, const char* s) { return a && strcmp((const char*)vm_base + a, s) == 0; }

std::string lower(std::string s)
{
    for (char& c : s) { if (c >= 'A' && c <= 'Z') c += 32; else if (c == '\\') c = '/'; }
    return s;
}

/* The game's name for a team's samples: its own path per team, so a stream still open on the last
 * team's file is never taken for this one's. */
std::string stream_name(int team)
{
    return team ? std::string("audio/speech/pbp_") + kTeams[team].name + "_samples.sbs" : std::string(kStream);
}

bool read_file(const std::string& path, Bytes& out)
{
    out.clear();
    FILE* f = fopen(path.c_str(), "rb");
    if (!f) return false;
    fseek(f, 0, SEEK_END);
    const long n = ftell(f);
    fseek(f, 0, SEEK_SET);
    if (n > 0) { out.resize((size_t)n); if (fread(out.data(), 1, out.size(), f) != out.size()) out.clear(); }
    fclose(f);
    return !out.empty();
}

/* All of a team's files, or false (and why) without touching what is loaded. */
bool read_team(int team, std::vector<Bytes>& files)
{
    files.assign(kFileCount, Bytes());
    if (!team) return true;
    for (int i = 0; i < kFileCount; i++) {
        const std::string p = g_dir[team] + "/" + kFiles[i].path;
        if (!read_file(p, files[i]) || files[i].size() >= kFiles[i].room) {
            printf("[commentary] %s: %s is missing, unreadable or too big\n", kTeams[team].name, p.c_str());
            fflush(stdout);
            return false;
        }
    }
    return true;
}

/* ---- by decade ---------------------------------------------------------------------------- */

struct Eras { std::map<unsigned, std::vector<int>> leagues, teams; } g_eras;   /* id -> teams to pick from */
bool by_decade() { return !g_eras.leagues.empty() || !g_eras.teams.empty(); }

std::string trim(const std::string& s)
{
    const size_t a = s.find_first_not_of(" \t\r\n"), b = s.find_last_not_of(" \t\r\n");
    return a == std::string::npos ? std::string() : s.substr(a, b - a + 1);
}

/* "emrick, cole". Empty = not a list of teams. */
std::vector<int> parse_teams(std::string v)
{
    std::vector<int> out;
    v += ',';
    for (size_t at = 0, end; (end = v.find(',', at)) != std::string::npos; at = end + 1) {
        const std::string name = trim(v.substr(at, end - at));
        int t = 0;
        while (t < kTeamCount && name != kTeams[t].name) t++;
        if (t == kTeamCount) return {};
        out.push_back(t);
    }
    return out;
}

void read_eras(const std::string& path)
{
    FILE* f = fopen(path.c_str(), "rb");
    if (!f) return;
    std::map<unsigned, std::vector<int>>* sec = nullptr;
    char line[512];
    bool first = true;
    while (fgets(line, sizeof line, f)) {
        std::string l = line;
        if (first && l.compare(0, 3, "\xEF\xBB\xBF") == 0) l.erase(0, 3);
        first = false;
        l = lower(trim(l.substr(0, l.find_first_of(";#"))));
        if (l.empty()) continue;
        if (l[0] == '[') { sec = l == "[leagues]" ? &g_eras.leagues : l == "[teams]" ? &g_eras.teams : nullptr; continue; }
        const size_t eq = l.find('=');
        const std::string key = trim(l.substr(0, eq));
        const std::vector<int> teams = eq == std::string::npos ? std::vector<int>() : parse_teams(l.substr(eq + 1));
        char* end = nullptr;
        const unsigned long id = strtoul(key.c_str(), &end, 10);
        if (!sec || key.empty() || key[0] < '0' || key[0] > '9' || *end || id > 0xFFFFu || teams.empty())
            printf("[commentary] commentary.ini: line skipped: %s\n", l.c_str());
        else (*sec)[(unsigned)id] = teams;
    }
    fclose(f);
    printf("[commentary] commentary.ini: %zu league(s), %zu team(s)\n", g_eras.leagues.size(), g_eras.teams.size());
}

/* The setting, with By Decade only where the mod has a commentary.ini. */
int choice() { return g_choice == kDecade && !by_decade() ? 0 : g_choice; }

/* One of the installed teams of a list; the game's own when there is none. */
int one_of(const std::vector<int>& teams)
{
    static std::mt19937 rng{std::random_device{}()};
    std::vector<int> have;
    for (int t : teams) if (g_have[t]) have.push_back(t);
    return have.empty() ? 0 : have[std::uniform_int_distribution<size_t>(0, have.size() - 1)(rng)];
}

bool guest_ptr(uint32_t a) { return a >= 0x10000u && a < 0xF0000000u; }

/* A team for the home team's era, its own line first. */
int team_for_home()
{
    const uint32_t match = rd32(0x0222FF14u);
    const uint32_t home = guest_ptr(match) ? rd32(match + 0x7C) : 0;
    if (!guest_ptr(home)) { printf("[commentary] by decade: no home team to read\n"); return 0; }
    const unsigned team = rd32(home + 4) >> 16, league = rd32(home + 0x5A) >> 16;
    const auto t = g_eras.teams.find(team);
    const auto l = g_eras.leagues.find(league);
    const int pick = t != g_eras.teams.end() ? one_of(t->second) : l != g_eras.leagues.end() ? one_of(l->second) : 0;
    printf("[commentary] by decade: home team %u, league %u -> %s\n", team, league, kTeams[pick].name);
    return pick;
}

/* The team for the match that loads now. */
int pick()
{
    const int c = choice();
    if (c == kDecade) return team_for_home();
    if (c == kRandom) return one_of({ 0, 1, 2 });
    return g_have[c] ? c : 0;
}

/* The speech module's definition for a team. The stream pools are the whole game's: a second
 * definition with them would make them again under streams in use, so only the first one has them. */
Bytes module_def(const Bytes& in, int team)
{
    std::string s((const char*)in.data(), in.size());
    const size_t a = s.find("<StreamPoolsConfig"), b = s.find("</StreamPoolsConfig>");
    if (g_pools && a != std::string::npos && b != std::string::npos && b > a) s.erase(a, b + 20 - a);
    if (team) {
        const size_t p = s.find(kStream);
        if (p == std::string::npos) printf("[commentary] %s: the module definition names no %s\n", kTeams[team].name, kStream);
        else s.replace(p, sizeof kStream - 1, stream_name(team));
    }
    g_pools = true;
    return Bytes(s.begin(), s.end());
}

int commentary_override(const char* guest, char* out, size_t cap)
{
    if (strncmp(guest, "/dev_hdd0/", 10) == 0 && strstr(guest, "_samples.sbs")) {
        const std::string g = lower(guest);
        for (int t = 1; t < kTeamCount; t++) {
            const std::string n = "/" + stream_name(t);
            if (!g_have[t] || g.size() < n.size() || g.compare(g.size() - n.size(), n.size(), n) != 0) continue;
            snprintf(out, cap, "%s/%s", g_dir[t].c_str(), kStream);
            return 1;
        }
    }
    return g_next ? g_next(guest, out, cap) : 0;
}

/* ---- calling the game --------------------------------------------------------------------- */

typedef void (*Guest)(ppu_context*);
uint32_t call(ppu_context* ctx, Guest fn, uint32_t r3 = 0, uint32_t r4 = 0, uint32_t r5 = 0, uint32_t r6 = 0, uint32_t r7 = 0, uint32_t r8 = 0)
{
    const uint32_t r[6] = { r3, r4, r5, r6, r7, r8 };
    for (int i = 0; i < 6; i++) ctx->gpr[3 + i] = (uint64_t)(int64_t)(int32_t)r[i];
    fn(ctx);
    while (g_trampoline_fn) { void (*t)(void*) = g_trampoline_fn; g_trampoline_fn = nullptr; t((void*)ctx); }
    return (uint32_t)ctx->gpr[3];
}

/* ---- the menu row ------------------------------------------------------------------------- */

const uint32_t kDesc = 0x01A99808u, kPages = 0x023143B4u;
const uint32_t kModes = 47, kPageBytes = kModes * 8, kAudioPage = 5;
const uint32_t kVolumeRow = 60, kRow = 98, kRowId = 136, kMaxRows = 30;
const uint32_t kSpeech = 0x022222F8u;   /* the play-by-play object: +0xC = the match's context module */

std::vector<int> g_options;             /* the row's options, as choices */

bool in_match() { const uint32_t o = rd32(kSpeech); return o && rd32(o + 0xC) != 0; }

/* Descriptor 98 becomes the row. False when the table is not the 1.01 game's. */
bool descriptor()
{
    const uint32_t d = kDesc + kRow * 0x20;
    if (rd32(d) != kRowId || !str_is(rd32(d + 4), "SCREEN_ANGLE") || rd32(kDesc + kVolumeRow * 0x20) != 128) return false;
    uint32_t at = kMenu + 0x200;
    const auto put = [&](const char* s) { const uint32_t a = at; memcpy(vm_base + a, s, strlen(s) + 1); at += 0x20; return a; };
    const uint32_t name = put("NHLC_TEAM"), keys = kMenu + 0x100;
    for (int c : { (int)kDecade, 0, 1, 2, (int)kRandom }) {
        if (c < kTeamCount ? !g_have[c] : c == kDecade && !by_decade()) continue;
        wr32(keys + 4 * (uint32_t)g_options.size(), put(c < kTeamCount ? kTeams[c].key : c == kRandom ? "NHLC_RANDOM" : "NHLC_DECADE"));
        g_options.push_back(c);
    }
    const uint32_t n = (uint32_t)g_options.size();
    const uint32_t v[8] = { kRowId, name, 3, 0, n - 1, 0, n, keys };
    for (uint32_t i = 0; i < 8; i++) wr32(d + i * 4, v[i]);
    nhl_loc_teams = 1;
    return true;
}

void save_choice()
{
    FILE* f = fopen("commentary_team.txt", "w");
    if (!f) { printf("[commentary] cannot write commentary_team.txt, the choice lasts until the game closes\n"); return; }
    fprintf(f, "%s\n", kChoiceName[g_choice]);
    fclose(f);
}

}  // namespace

/* Hook [NHL-COMMROWS], entry of func_00197698 (a settings page's rows): the row goes under Commentary
 * Volume, and away while a match is loaded. */
extern "C" void nhl_commentary_rows(uint32_t page)
{
    if (!g_on || page != kAudioPage) return;
    static const bool ok = descriptor();
    if (!ok) { static bool told = false; if (!told) printf("[commentary] settings table not the 1.01 game's, no Commentary Team row\n"); told = true; return; }
    static uint32_t stock = 0, stock_n = 0;   /* one list serves every mode */
    const bool hide = in_match();
    for (uint32_t mode = 0; mode < kModes; mode++) {
        const uint32_t slot = kPages + page * kPageBytes + mode * 8, list = rd32(slot), n = rd32(slot + 4);
        if (list == kMenu) {
            if (hide) { wr32(slot, stock); wr32(slot + 4, stock_n); }
            continue;
        }
        if (hide || !list || !n || n > kMaxRows || (stock && list != stock)) continue;
        if (!stock) {
            bool volume = false;
            for (uint32_t i = 0; i < n; i++) volume |= rd32(list + i * 4) == kVolumeRow;
            if (!volume) continue;
            for (uint32_t i = 0, k = 0; i < n; i++) {
                const uint32_t row = rd32(list + i * 4);
                wr32(kMenu + 4 * k++, row);
                if (row == kVolumeRow) wr32(kMenu + 4 * k++, kRow);
            }
            stock = list;
            stock_n = n;
            printf("[commentary] Commentary Team added to the Audio page\n");
            fflush(stdout);
        }
        wr32(slot, kMenu);
        wr32(slot + 4, stock_n + 1);
    }
}

/* The row's text (nhl_loc_team_text, the port's side of the text lookup func_000D9EEC). 1 = answered. */
extern "C" int nhl_commentary_text(uint32_t out, const char* key, uint32_t size)
{
    if (!size || strncmp(key, "NHLC_", 5) != 0) return 0;
    const char* text = nullptr;
    for (const Text& t : kText) if (strcmp(key, t.key) == 0) text = t.text;
    for (const Team& t : kTeams) if (strcmp(key, t.key) == 0) text = t.text;
    if (by_decade() && strcmp(key, "NHLC_TEAM_Desc") == 0) text = kDecadeDesc;
    if (!text) return 0;
    size_t n = strlen(text);
    if (n > size - 1) n = size - 1;
    memcpy(vm_base + out, text, n);
    vm_base[out + n] = 0;
    return 1;
}

/* Hooks [NHL-COMMGET] / [NHL-COMMSET], entries of func_0018F6C0(settings, set, id) and
 * func_0018DDA8(settings, set, id, value). Nonzero = answered. */
extern "C" int nhl_commentary_get(ppu_context* ctx)
{
    if (!g_on || (uint32_t)ctx->gpr[5] != kRowId) return 0;
    uint32_t v = 0;
    for (size_t i = 0; i < g_options.size(); i++) if (g_options[i] == choice()) v = (uint32_t)i;
    ctx->gpr[3] = v;
    return 1;
}

extern "C" int nhl_commentary_set(ppu_context* ctx)
{
    if (!g_on || (uint32_t)ctx->gpr[5] != kRowId) return 0;
    const uint32_t v = (uint32_t)ctx->gpr[6];
    if (v < g_options.size() && g_options[v] != g_choice) {
        g_choice = g_options[v];
        g_picked = false;
        save_choice();
        printf("[commentary] Commentary Team = %s, from the next match\n", kChoiceName[g_choice]);
        fflush(stdout);
    }
    return 1;
}

/* Hook [NHL-COMMLOAD], entry of func_0066DE6C(loader, entry). Nonzero = loaded. */
extern "C" int nhl_commentary_load(ppu_context* ctx)
{
    if (!g_on || g_inner) return 0;
    const uint32_t loader = (uint32_t)ctx->gpr[3], entry = (uint32_t)ctx->gpr[4], name = rd32(entry + 0x1C);
    if (!name || !strstr((const char*)vm_base + name, "pbp_eng_")) return 0;
    const std::string path = lower((const char*)vm_base + name);
    int f = -1;
    for (int i = 0; i < kFileCount; i++) if (path == kFiles[i].path) f = i;
    if (f < 0) return 0;

    const uint64_t lr = ctx->lr;
    if (g_stock[f].empty()) {
        g_inner = true;
        const uint32_t data = call(ctx, func_0066DE6C, loader, entry);
        g_inner = false;
        const uint32_t size = rd32(entry + 0x14);
        ctx->lr = lr;
        const bool usable = data && size && size < kFiles[f].room;
        if (!g_team && (!usable || !kFiles[f].boot)) {   /* the game's own, as it is */
            ctx->gpr[3] = data;
            return 1;
        }
        if (usable && kFiles[f].boot) g_stock[f].assign(vm_base + data, vm_base + data + size);
        if (data) call(ctx, func_0066E404, loader, data);
    }
    Bytes bytes = g_team ? g_bytes[f] : g_stock[f];
    if (f == kModuleDef) bytes = module_def(bytes, g_team);
    uint32_t to = kFiles[f].slot;
    if (f >= kEventDefs && f < kEventDefs + 2) {
        bool& alt = g_alt[f - kEventDefs];
        if (alt) to += kAltSlot;
        alt = !alt;
    }
    memcpy(vm_base + to, bytes.data(), bytes.size());
    vm_base[to + bytes.size()] = 0;
    call(ctx, func_009C8974, entry, to, (uint32_t)bytes.size());
    ctx->lr = lr;
    ctx->gpr[3] = to;
    return 1;
}

/* Hook [NHL-COMMFREE], entry of func_0066E404(loader, data). Nonzero = ours, nothing to free. */
extern "C" int nhl_commentary_free(uint32_t data)
{
    return g_on && data >= kOwn && data < kOwnEnd;
}

/* Hook [NHL-COMMMATCH] in func_00666738(speech), the match load of the play-by-play. */
extern "C" void nhl_commentary_match(ppu_context* ctx, uint32_t speech)
{
    if (!g_on) return;
    const int want = g_picked ? g_team : pick();
    g_picked = false;
    if (want == g_team) {
        printf("[commentary] match: %s (%s)\n", kTeams[g_team].name, kChoiceName[choice()]);
        fflush(stdout);
        return;
    }
    std::vector<Bytes> files;
    if (rd32(0x0231EB1Cu) >> 24 || !read_team(want, files)) {
        printf("[commentary] match: staying with %s\n", kTeams[g_team].name);
        fflush(stdout);
        return;
    }
    const uint64_t lr = ctx->lr;
    const uint32_t english = 0x01AF51F8u;
    /* the module's files: SampleBanks, EventSubscription, GraffitiData, KeywordsData, SentenceData, RepetitionPools */
    const uint32_t loaded[] = { 0x01AF5264u, 0x01AF51D8u, 0x01AF5200u, 0x01AF5218u, 0x01AF5230u, 0x01AF5248u };
    if (const uint32_t stream = rd32(speech + 4)) { ctx->fpr[1] = 0.0; call(ctx, func_00657D90, stream); }
    call(ctx, func_009CC434, call(ctx, func_009CB6C0), rd32(0x022222F4u));
    for (uint32_t a : loaded) if (call(ctx, func_009C8600, a)) call(ctx, func_009C8640, a);
    call(ctx, func_006591CC, speech);   /* the two event definitions */

    const int was = g_team;
    g_team = want;
    for (int i = 0; i < kFileCount; i++) g_bytes[i].swap(files[(size_t)i]);

    for (uint32_t a : { 0x01AF5298u, 0x01AF52B8u })
        if (const uint32_t defs = call(ctx, func_009C8238, a, english, 0xFFFFFFFFu, 0xFFFFFFFFu)) call(ctx, func_00A5F134, defs);
    call(ctx, func_00658A48, speech);   /* sample index and module */
    call(ctx, func_00658898, speech);   /* the module's data */
    call(ctx, func_009CCAC4, call(ctx, func_009CB6C0));
    ctx->lr = lr;
    printf("[commentary] match: %s -> %s (%s), module 0x%08X\n", kTeams[was].name, kTeams[g_team].name, kChoiceName[choice()], rd32(speech + 8));
    fflush(stdout);
}

/* Boot, after everything else that sets ps3_fs_guest_override. */
extern "C" void nhl_commentary_boot(void)
{
    char host[1024];
    ps3_fs_translate("/dev_hdd0/game/BLUS31540/USRDIR/commentary", host, sizeof host);
    std::string names = kTeams[0].name;
    for (int t = 1; t < kTeamCount; t++) {
        std::error_code ec;
        g_dir[t] = std::string(host) + "/" + kTeams[t].name;
        if (!fs::is_directory(g_dir[t], ec)) continue;
        const char* missing = nullptr;
        for (int i = 0; i < kFileCount && !missing; i++) {
            const uintmax_t n = fs::file_size(g_dir[t] + "/" + kFiles[i].path, ec);
            if (ec || !n || n >= kFiles[i].room) missing = kFiles[i].path;
        }
        if (!missing && !fs::is_regular_file(g_dir[t] + "/" + kStream, ec)) missing = kStream;
        if (missing) { printf("[commentary] %s left out: %s is missing or not usable\n", kTeams[t].name, missing); continue; }
        g_have[t] = g_on = true;
        names += std::string(", ") + kTeams[t].name;
    }
    if (!g_on) return;
    read_eras(std::string(host) + "/commentary.ini");
    if (FILE* f = fopen("commentary_team.txt", "r")) {
        char w[32] = "";
        if (fscanf(f, "%31s", w) == 1)
            for (int c = 0; c < kChoices; c++) if (lower(w) == kChoiceName[c] && (c >= kTeamCount || g_have[c])) g_choice = c;
        fclose(f);
    }
    std::vector<Bytes> files;
    g_team = choice() == kDecade ? 0 : pick();   /* no home team yet: the first match picks */
    if (!read_team(g_team, files)) { g_team = 0; files.assign(kFileCount, Bytes()); }
    for (int i = 0; i < kFileCount; i++) g_bytes[i].swap(files[(size_t)i]);
    g_picked = g_choice == kRandom;
    g_next = ps3_fs_guest_override;
    ps3_fs_guest_override = commentary_override;
    printf("[commentary] teams: %s | Commentary Team = %s, starting with %s\n", names.c_str(), kChoiceName[choice()], kTeams[g_team].name);
}
