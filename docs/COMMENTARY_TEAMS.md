# Commentary teams

The game's own Audio Settings page has a **Commentary Team** row as soon as a mod brings extra announcers:

| Option | Files |
|---|---|
| Doc Emrick, Ed Olczyk, & Ray Ferraro | the game's own |
| Gary Thorne & Bill Clement (NHL 14) | `USRDIR/commentary/thorne/` |
| Bob Cole & Harry Neale (NHL 2K8) | `USRDIR/commentary/cole/` |
| Random | one of the above, picked for every game |
| By Decade | by the home team's league, see below; only with a `commentary.ini` |

The choice counts from the next game on, no restart needed. The row is not there while a game is loaded. A team whose
folder is missing or not complete is not on the list. The choice is kept in `commentary_team.txt` in the user folder.

## The mod

One mod folder holds every team, side by side:

```
mods/<any name>/USRDIR/commentary/thorne/audio/speech/pbp_eng_*
mods/<any name>/USRDIR/commentary/thorne/audio/context/pbp_eng_*
mods/<any name>/USRDIR/commentary/cole/audio/...
```

The two port tools make these folders from your own copies of the games. Nothing from the games is in this repository.

```
python tools/nhl_commentary_port.py     --nhl14  <NHL 14 export> --legacy <NHL Legacy export> --out <mod folder> --team
python tools/nhl_2k8_commentary_port.py --nhl2k8 <NHL 2K8 files> --legacy <NHL Legacy export> --out <mod folder> --team
```

Without `--team` they replace the game's own announcers (`USRDIR/audio/...`) as before. Do not turn on a mod like that
together with this one: the first option would then be that mod's team.

## By decade

For mods whose leagues are decades, the mod can say who calls a home team's games, in `USRDIR/commentary/commentary.ini`:

```
[leagues]
0 = emrick                  ; 2020s
1 = emrick, cole            ; 2010s
2 = emrick, thorne          ; 2000s
3 = thorne, cole            ; 1990s
4 = cole                    ; 1980s
5 = emrick, thorne, cole    ; 1970s

[teams]
252 = cole
```

The number is the home team's league, or its team id under `[teams]`, which wins. With several teams on a line, one of
them is picked for every game. With this file the row has **By Decade** as its first choice, and that is the default
until something else is chosen. A league that is not listed, or whose teams are not installed, gets the game's own
announcers. Without the file there is no such choice and the default is the game's own team.
