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

### DG-Lab Coyote e-stim — a beta: test carefully

The DG-Lab Coyote 3.0 joins this edition as a **beta**. It is new and only
a few people have tried it, so test carefully, start at a low strength, and
tell us what you find on
[GitHub](https://github.com/Blise518B/OscGoesPurrr/issues). It's off until
you switch it on in **Settings → Features**.

- **One or two Coyotes, straight over Bluetooth.** No DG-Lab app; close it
  or disconnect it first. Press Connect on the Coyote page and pick yours
  from the ones found: OGP never takes a Coyote by itself, so it can't end
  up driving somebody else's. Each is remembered in its slot.
- **A big Stop at the top.** It stays there while you scroll. It sets every
  strength back to 0 and keeps it there until you press Resume, even after a
  restart. Home's Coyote switch does the same.
- **The strength is the Coyote's own.** Set it with the wheel or the page's
  − and +. Your avatar only decides how much of it plays, so a touch is never
  stronger than you set it. Every connection starts at 0, and nothing plays
  until the Coyote has said so.
- **Played from your avatar.** Each channel plays from any number of
  parameters (a contact, a PhysBone, a toggle), each a Float or a Bool with
  its own settings. A Bool plays while it is on, or as a pulse of a length
  you choose. The strongest one plays.
- **A test that plays only while held.** It sits apart from the settings.
  Hold it and turn the strength up slowly until it is the most you ever
  want.
- **Safety.** Off, the sidebar's strength, VRChat going silent and the
  Coyote's own anti-stuck all hold it back. If OGP stops sending, the Coyote
  goes quiet within half a second. Never place the pads so the current
  crosses your chest.

Also new: OscGoesPurrr is now under the GNU AGPL v3 or any later version
(releases up to 0.16.2 were MIT).

**Coming from 0.15?** 0.16.0 brought a Toys page, a switch per action on
each shocker, friends tied to their VRChat accounts, a guided tour, Ctrl+Z
and a [user guide](https://blise518b.github.io/OscGoesPurrr/guide/):
[the 0.16.0 notes](https://github.com/Blise518B/OscGoesPurrr/releases/tag/v0.16.0).

More on the website: https://blise518b.github.io/OscGoesPurrr/
