# Broadcast themes: a scorebug per league

A mod can ship several scorebugs. The port picks one as each match loads, by the league of the home
team.

```
<Your Mod>/
  USRDIR/
    broadcast/
      broadcast.ini                                      which league or team uses which theme
      1970s/fe/ion/game/overlays/overlay_0.big           a theme's scorebug
      1980s/fe/ion/game/overlays/overlay_0.big
```

```ini
[leagues]            ; league id 0-31 = theme folder
22 = 1970s
23 = 1980s

[teams]              ; optional: a team id wins over its league
252 = 1980s
```

- A theme can replace any file of `fe/ion/game/overlays/`: `overlay_0.big` is the scorebug,
  `overlay_34.big` the message box beside the clock. Files a theme doesn't have load as usual (from
  another mod, or the game).
- A league that isn't listed gets the normal scorebug.
- `[game] broadcast_theme` in `nhl_settings.ini`: `auto` (default, by league), `off`, or a theme's
  name to use it in every match. The launcher's GAME PATCH page has the on / off switch.
- After you edit a file in the mod folder, press PLAY in the launcher: the game reads the staged copy.
- The game log says what each match picked:
  `[broadcast] overlay_0.big: home team 12, league 0 -> 2020s`.

The overlays are the game's files, so don't commit them to this repository.
