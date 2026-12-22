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

A small update to 0.17.1, for Linux.

- **The Linux AppImage is back.** 0.17.1 came without one: GitHub's Linux
  build stopped at one of the new tests for dragging. The fault was in the
  test, not in the app, and on Windows nothing changes.

**The two fixes for dragging from 0.17.1** come with it:

- **A drag no longer sticks to the pointer (Windows).** When the mouse
  button came up in the very moment a drag started, as in a quick flick on
  a card, the card stayed on the pointer and the next click dropped it
  instead of clicking. On My Avatar Remote that click could remove a
  control. Such a drag now ends by itself. This covers every drag in the
  app: My Avatar Remote, the Friends list and the Shockers page.
- **Moving a category up works where you let go.** On My Avatar Remote, a
  category dragged up onto another and let go on its preview stayed where
  it was. It now lands where the preview shows.

**Coming from 0.16?** 0.17.0 brought the DG-Lab Coyote 3.0 as a beta (test
carefully) and the change to the GNU AGPL v3:
[the 0.17.0 notes](https://github.com/Blise518B/OscGoesPurrr/releases/tag/v0.17.0).

More on the website: https://blise518b.github.io/OscGoesPurrr/
