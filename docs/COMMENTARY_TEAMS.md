# Commentary teams

The game's own Audio Settings page has a **Commentary Team** row as soon as a mod brings extra announcers:

| Option | Files |
|---|---|
| Doc Emrick, Ed Olczyk, & Ray Ferraro | the game's own |
| Gary Thorne & Bill Clement (NHL 14) | `USRDIR/commentary/thorne/` |
| Bob Cole & Harry Neale (NHL 2K8) | `USRDIR/commentary/cole/` |
| Random | one of the above, picked for every game |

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

## By home team

`commentary_team = home` is known to the game but not on the list yet. It will pick the team from the home team's era;
until then it plays the game's own team. `home` in `commentary_team.txt` puts it on the list for testing. The place to
fill in is `team_for_home()` in `nhl/port/nhl_commentary.cpp`.
