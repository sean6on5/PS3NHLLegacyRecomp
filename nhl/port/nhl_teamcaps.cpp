/*
 * [NHL local patch #375] Team caps: Sean's PS3 EBOOT team-count patches as settings.
 *
 * tools/nhl_teamcaps.py turns the game's team count (30, or 32 in the 32-team copy) at these
 * sites of the lifted code into nhl_teamcap_value(<game's value>, <kind>):
 *   kind 0 sort   func_0012716C(_t32): the team-list comparator. Ids below the cap come first,
 *                 sorted by city; the rest after. A bigger cap pulls custom / all-star-slot teams
 *                 into the alphabetical NHL group.
 *   kind 1 crowd  func_015A7A68, func_015A7E18: the team count of the crowd texture pick. Teams at
 *                 or above it get crowd 998.
 *   kind 2 hats   func_015AA9F4: the same pick for the hat-trick hats (prop_team_<id> textures).
 *
 * Settings ([game] in nhl_settings.ini, or the environment; 0 or unset = the game's value):
 *   team_cap_sort  / NHL_TEAM_CAP_SORT
 *   team_cap_crowd / NHL_TEAM_CAP_CROWD
 *   team_cap_hats  / NHL_TEAM_CAP_HATS
 * A cap only ever raises the game's value (the 32-team copy keeps 32 under a smaller cap).
 * Read once, on first use (the game reaches these sites well after nhl_config has run).
 */
#include <cstdio>
#include <cstdlib>

namespace {

struct Caps {
    int v[3] = {0, 0, 0};
    Caps()
    {
        static const char* const env[3] = { "NHL_TEAM_CAP_SORT", "NHL_TEAM_CAP_CROWD", "NHL_TEAM_CAP_HATS" };
        bool any = false;
        for (int k = 0; k < 3; k++) {
            const char* s = getenv(env[k]);
            const int n = s ? atoi(s) : 0;
            v[k] = n < 0 ? 0 : n > 1024 ? 1024 : n;
            any |= v[k] != 0;
        }
        if (any)
            printf("[teamcaps] team caps: sort %d, crowd %d, hat-trick hats %d (0 = the game's own)\n", v[0], v[1], v[2]);
    }
};

const Caps& caps()
{
    static const Caps c;   /* thread-safe one-time init */
    return c;
}

}  // namespace

extern "C" int nhl_teamcap_value(int game_value, int kind)
{
    if (kind < 0 || kind > 2) return game_value;
    const int v = caps().v[kind];
    return v > game_value ? v : game_value;
}
