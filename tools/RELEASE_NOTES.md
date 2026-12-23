## Install

**Windows:** download **[OscGoesPurrr-Windows.exe](https://github.com/Blise518B/OscGoesPurrr/releases/latest/download/OscGoesPurrr-Windows.exe)**
below and run it. That's the whole install — one file, no setup wizard, no
Python, no separate Intiface Central. Windows will show a blue "Windows
protected your PC" box the first time, because the exe isn't code-signed (a
certificate costs a few hundred a year). Click **More info → Run anyway**.

**Linux (x86_64):** download **[OscGoesPurrr-Linux-x86_64.AppImage](https://github.com/Blise518B/OscGoesPurrr/releases/latest/download/OscGoesPurrr-Linux-x86_64.AppImage)**
below, make it executable (`chmod +x`, or *Allow executing* in its
Properties) and run it. It's built by GitHub a few minutes after this release
appears.

**Your avatar's menu (optional):** **[OscGoesPurrr-VRCFury.unitypackage](https://github.com/Blise518B/OscGoesPurrr/releases/latest/download/OscGoesPurrr-VRCFury.unitypackage)**
below puts OGP's controls into your avatar's own menu: strength, Off, Sleep,
modes, Avatar Remote's toggles and radials, and a Friends submenu to drive
whoever you picked in OGP. Import it into your avatar's Unity project (it
needs VRCFury), drag one of its three prefabs onto your avatar and upload.
[Setup guide](https://github.com/Blise518B/OscGoesPurrr/blob/main/docs/VRCHAT_MENU.md).
**It hasn't changed since 0.15.0:** if you imported that one, there's
nothing to do — the new Height box goes into one of the Avatar Remote
radials it already has.

Already running an older version? Don't download anything — it'll offer the
update itself at launch.

## What's new

<!-- Replace this section before each release. Keep it short and concrete:
     what changed, and what a user would notice. -->

A bug-fix update.

- **Toys with two motors no longer run behind.** On a busy Bluetooth link, a
  toy like the Lovense Gemini could keep buzzing up to a minute after a long
  touch had ended: OGP sent more commands than the link could carry, and
  Windows queued the rest. Each toy now gets only what its link can take. A
  stop is never held back, and a touch still starts at once. Very small
  changes in strength are smoothed out a little.
- **Looking for toys waits while one buzzes.** The search OGP does by itself
  takes Bluetooth time too, so it now waits for a pause (five minutes at
  most). *Scan now* still looks right away, and a toy that dropped out is
  still searched for.
- **Session recordings can have a size limit.** Settings → Sessions → *Keep
  at most*: the oldest recordings are deleted once the folder reaches it. It
  is off by default. Recordings are also far smaller now, since a motor that
  doesn't change is no longer written down.

**From 0.17.1 and 0.17.2:** two fixes for dragging, and the Linux AppImage is
back: [the 0.17.2 notes](https://github.com/Blise518B/OscGoesPurrr/releases/tag/v0.17.2).

**Coming from 0.16?** 0.17.0 brought the DG-Lab Coyote 3.0 as a beta (test
carefully) and the change to the GNU AGPL v3:
[the 0.17.0 notes](https://github.com/Blise518B/OscGoesPurrr/releases/tag/v0.17.0).

More on the website: https://blise518b.github.io/OscGoesPurrr/
