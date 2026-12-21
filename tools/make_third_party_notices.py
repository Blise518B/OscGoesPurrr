"""Generate THIRD_PARTY_NOTICES.md: every piece of other people's software
the Windows exe and the Linux AppImage carry, its license, and the notices
it asks us to pass on.

OscGoesPurrr's own code is under the GNU AGPL v3 or later, but the exe also bundles the
Python runtime, PySide6/Qt, the Python packages in requirements.txt (and
what they pull in), the Aldrich font and the Buttplug intiface-engine with
the Rust crates compiled into it. Each keeps its own license; several
(BSD, MIT, Apache, LGPL) require their notice to travel with the binary.
It also shows other makers' pictures (Lovense's toys, the shocker and suit
makers' logos: PICTURES), which stay theirs.
The file is bundled into both builds and shown from Help -> License.

Sources, all read locally:
  * the venv's installed package metadata (license + license files),
  * the engine checkout in _engine_build/buttplug (its LICENSE, plus
    `cargo tree` for the crates in intiface-engine's Windows and Linux
    builds), whose Cargo.lock is copied to tools/intiface-engine-Cargo.lock
    for the Linux build.

Run from the project root after changing requirements.txt or rebuilding
the engine:
    venv\\Scripts\\python.exe tools\\make_third_party_notices.py
"""

from __future__ import annotations

import hashlib
import importlib.metadata as md
import os
import re
import subprocess
import sys
from pathlib import Path

from packaging.requirements import Requirement

REPO = Path(__file__).resolve().parent.parent
OUT = REPO / "THIRD_PARTY_NOTICES.md"
ENGINE = REPO / "_engine_build" / "buttplug"
FONT_OFL = REPO / "src" / "Images" / "fonts" / "Aldrich-OFL.txt"
QT_LICENSES = "https://doc.qt.io/qt-6/licenses-used-in-qt.html"
OPENVR_HEADER = REPO / "src" / "steamvr_toy_driver" / "include" / "openvr_driver.h"
# OpenVR's license (BSD-3-Clause, Valve). The toy driver DLL is compiled
# against openvr_driver.h, so the notice travels with the exe.
OPENVR_LICENSE = """\
Copyright (c) 2015, Valve Corporation
All rights reserved.

Redistribution and use in source and binary forms, with or without modification,
are permitted provided that the following conditions are met:

1. Redistributions of source code must retain the above copyright notice, this
list of conditions and the following disclaimer.

2. Redistributions in binary form must reproduce the above copyright notice,
this list of conditions and the following disclaimer in the documentation and/or
other materials provided with the distribution.

3. Neither the name of the copyright holder nor the names of its contributors
may be used to endorse or promote products derived from this software without
specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS" AND
ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED
WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE FOR
ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES
(INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES;
LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON
ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT
(INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS
SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE."""

# Full, standard license texts, recognised by their opening line; each is
# printed once at the end instead of once per package that carries it.
STANDARD_TEXTS = (
    ("LGPL-3.0", "GNU LESSER GENERAL PUBLIC LICENSE", "Version 3"),
    ("LGPL-2.1", "GNU LESSER GENERAL PUBLIC LICENSE", "Version 2.1"),
    ("AGPL-3.0", "GNU AFFERO GENERAL PUBLIC LICENSE", "Version 3"),
    ("GPL-3.0", "GNU GENERAL PUBLIC LICENSE", "Version 3"),
    ("Apache-2.0", "Apache License", "Version 2.0"),
    ("MPL-2.0", "Mozilla Public License", "Version 2.0"),
)
TEXT_TITLES = {
    "LGPL-3.0": "GNU Lesser General Public License v3.0",
    "LGPL-2.1": "GNU Lesser General Public License v2.1",
    "AGPL-3.0": "GNU Affero General Public License v3.0",
    "GPL-3.0": "GNU General Public License v3.0 (the LGPL v3 builds on it)",
    "Apache-2.0": "Apache License 2.0",
    "MPL-2.0": "Mozilla Public License 2.0",
    "MIT": "MIT License",
}
MIT_TEXT = """\
Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE."""

# Not in requirements.txt, but PyInstaller's import analysis pulls them into
# the exe through other packages' optional imports (Pillow -> numpy, the
# setuptools runtime hook -> setuptools, packaging). List a built exe's
# third-party modules with PyInstaller's CArchiveReader/ZlibArchiveReader
# to re-check after a dependency change.
ALSO_BUNDLED = ("numpy", "packaging", "setuptools")

# Bundled only into the other platform's build: pip's markers decide what
# each build installs, and this script only sees the venv it runs in (the
# Windows one). Version from constraints.txt, license text from
# tools/licenses/. (distribution, license, source, platform)
OTHER_PLATFORM = (
    ("dbus-fast", "MIT", "https://github.com/Bluetooth-Devices/dbus-fast", "linux"),
)

# Pictures the app shows that aren't ours: the makers' own artwork, there
# only to say whose device a toy or a row is, and not under OscGoesPurrr's
# license. Every picture folder the builds bundle is here (the tests check
# src/Images and build_OGP.bat's --add-data folders). the_handy.png in the
# Lovense folders is our own drawing of The Handy, not Lovense's.
# (folder under src/, what it is, whose, source)
PICTURES = (
    ("Images/lovense_icons", "Lovense toy pictures (all but the_handy.png, our own drawing)",
     "Lovense", "https://www.lovense.com/"),
    ("Images/flat_lovense_icons", "Lovense toy pictures, flattened by "
     "tools/flatten_lovense_icons.py (all but the_handy.png)", "Lovense", "https://www.lovense.com/"),
    ("steamvr_toy_driver/icon_assets_64", "Lovense toy pictures at 64 px for SteamVR's device "
     "strip, Windows build (all but the_handy.png)", "Lovense", "https://www.lovense.com/"),
    ("Images/brand_icons", "PiShock, OpenShock, bHaptics and OWO logos (their site icons)",
     "PiShock, OpenShock, bHaptics and OWO",
     "https://pishock.com/ · https://openshock.org/ · https://www.bhaptics.com/ · https://owogame.com/"),
)

# Picture folders that are ours, under OscGoesPurrr's AGPL license like the
# code, named so the list of what the builds bundle is complete.
# (folder under src/, what it is)
OWN_PICTURES = (
    ("Images/suits", "the Suits page's cat girl, front and back -- drawn for OscGoesPurrr "
     "with ChatGPT's image generator, turned into line art by tools/make_suit_figure.py"),
)

# PySide6's wheels only carry a pointer to Qt's commercial terms; the
# license OscGoesPurrr uses them under is the LGPL v3.
QT_FAMILY = {"pyside6", "pyside6-essentials", "pyside6-addons", "shiboken6"}


def _key(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _standard_kind(text: str) -> str | None:
    head = " ".join(text.split()[:40])
    for kind, title, version in STANDARD_TEXTS:
        if title.lower() in head.lower() and version.lower() in head.lower():
            return kind
    return None


def _fence(text: str) -> str:
    return "```text\n" + text.strip("\n") + "\n```"


def python_packages() -> list[md.Distribution]:
    """requirements.txt, what it pulls in at runtime, and ALSO_BUNDLED."""
    roots = list(ALSO_BUNDLED)
    for line in (REPO / "requirements.txt").read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            roots.append(Requirement(line).name)
    seen: dict[str, md.Distribution] = {}
    stack = list(roots)
    while stack:
        name = stack.pop()
        if _key(name) in seen:
            continue
        try:
            dist = md.distribution(name)
        except md.PackageNotFoundError:
            sys.exit(f"{name} is not installed in this venv -- install requirements.txt first")
        seen[_key(name)] = dist
        for req in dist.requires or ():
            r = Requirement(req)
            if r.marker is None or r.marker.evaluate({"extra": ""}):
                stack.append(r.name)
    return sorted(seen.values(), key=lambda d: d.metadata["Name"].lower())


def _pinned(name: str) -> str:
    """The version constraints.txt pins `name` to, or "-"."""
    for line in (REPO / "constraints.txt").read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if "==" in line and _key(line.split("==", 1)[0]) == _key(name):
            return line.split("==", 1)[1].split(";", 1)[0].strip()
    return "-"


def _other_platform() -> list[tuple[str, str, str, str]]:
    """OTHER_PLATFORM entries this run can't see in its own venv."""
    return [(name, lic, src, plat) for name, lic, src, plat in OTHER_PLATFORM
            if not sys.platform.startswith(plat)]


def _license_of(dist: md.Distribution) -> str:
    if _key(dist.metadata["Name"]) in QT_FAMILY:
        return "LGPL-3.0-only"
    m = dist.metadata
    expr = m.get("License-Expression")
    if expr:
        return expr
    lic = (m.get("License") or "").strip()
    if lic and "\n" not in lic and len(lic) < 60:
        return lic
    classifiers = [c.split("::")[-1].strip() for c in m.get_all("Classifier") or ()
                   if c.startswith("License ::")]
    if classifiers:
        return ", ".join(classifiers)
    return lic.splitlines()[0][:60] if lic else "see notice"


def _source_of(dist: md.Distribution) -> str:
    m = dist.metadata
    urls = {}
    for entry in m.get_all("Project-URL") or ():
        label, _, url = entry.partition(",")
        urls[label.strip().lower()] = url.strip()
    for label in ("source", "source code", "repository", "code", "homepage", "home"):
        if label in urls:
            return urls[label]
    return m.get("Home-page") or f"https://pypi.org/project/{m['Name']}/"


# License texts for packages whose wheel ships none (the notice still has to
# travel with the exe): tools/licenses/<distribution name>.txt, copied from
# the package's source at the pinned version.
FALLBACK_LICENSES = REPO / "tools" / "licenses"


def _license_files(dist: md.Distribution) -> list[str]:
    texts = []
    for f in dist.files or ():
        p = str(f)
        if ".dist-info" not in p:
            continue
        if re.search(r"(licen[cs]e|copying|notice)", Path(p).name, re.I) or "/licenses/" in p.replace("\\", "/"):
            try:
                texts.append(Path(dist.locate_file(f)).read_text(encoding="utf-8", errors="replace"))
            except OSError:
                pass
    fallback = FALLBACK_LICENSES / f"{_key(dist.metadata['Name'])}.txt"
    if not texts and fallback.exists():
        texts.append(fallback.read_text(encoding="utf-8"))
    return texts


# The engine ships in both builds: the Windows exe and the Linux AppImage
# (tools/build_linux.sh). Each target pulls in a few crates of its own.
ENGINE_TARGETS = ("x86_64-pc-windows-msvc", "x86_64-unknown-linux-gnu")
# The Cargo.lock the engine was built with. Buttplug doesn't commit one, so
# the Linux build (in CI, from a fresh checkout) takes this copy to get the
# same crate versions as the Windows engine and as this notice.
ENGINE_LOCK_COPY = REPO / "tools" / "intiface-engine-Cargo.lock"


def rust_crates() -> list[tuple[str, str, str, bool]]:
    """(crate, version, license, part_of_buttplug) for intiface-engine's
    Windows and Linux builds. Crates from the Buttplug workspace itself are
    path dependencies; their license is the engine's own. A target whose
    crates aren't in the local cargo cache yet needs one `cargo fetch` in
    the engine checkout first."""
    out = "\n".join(subprocess.run(
        ["cargo", "tree", "--offline", "-p", "intiface-engine",
         "--target", target, "-e", "normal",
         "--prefix", "none", "--no-dedupe", "-f", "{p}|{l}"],
        cwd=ENGINE, capture_output=True, text=True, check=True).stdout
        for target in ENGINE_TARGETS)
    crates = set()
    for line in out.splitlines():
        if "|" not in line:
            continue
        pkg, lic = line.rsplit("|", 1)
        local = bool(re.search(r"\([A-Za-z]:[\\/]", pkg))
        pkg = re.sub(r"\s*\(.*\)\s*$", "", pkg).strip()   # drop local paths / git urls
        name, _, version = pkg.partition(" v")
        if name and name != "intiface-engine":
            crates.add((name, version, lic.strip() or "see crate", local))
    return sorted(crates)


def _mit_or_apache(expr: str) -> bool:
    """True when the crate can be taken under plain MIT or Apache-2.0."""
    if " AND " in expr:
        return False
    alts = re.split(r"\s+OR\s+|\s*/\s*", expr.replace("(", "").replace(")", ""))
    return any(a.strip() in ("MIT", "Apache-2.0") for a in alts)


def _crate_license_files(name: str, version: str, expr: str) -> list[str] | None:
    """The crate's own license/notice files from the local cargo registry,
    MIT's copy preferred when the crate offers MIT or Apache."""
    home = Path(os.environ.get("CARGO_HOME") or Path.home() / ".cargo")
    dirs = sorted((home / "registry" / "src").glob(f"*/{name}-{version}"))
    if not dirs:
        return None
    files = sorted(p for p in dirs[0].iterdir()
                   if p.is_file() and re.match(r"(licen[cs]e|copying|notice|copyright)", p.name, re.I))
    if _mit_or_apache(expr):
        mit = [p for p in files if "mit" in p.name.lower()]
        notice = [p for p in files if re.match(r"notice", p.name, re.I)]
        if mit:
            files = mit + notice
    return [p.read_text(encoding="utf-8", errors="replace") for p in files]


def engine_source() -> tuple[str, bool]:
    """The engine checkout's commit, and whether it has local changes."""
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ENGINE,
                          capture_output=True, text=True, check=True).stdout.strip()
    dirty = bool(subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"],
                                cwd=ENGINE, capture_output=True, text=True, check=True).stdout.strip())
    return head, dirty


def main() -> int:
    if not (ENGINE / "Cargo.toml").exists():
        print(f"engine checkout not found at {ENGINE} -- see tools/rebuild_intiface_engine.bat",
              file=sys.stderr)
        return 1

    engine_ver = re.search(r'^version\s*=\s*"([^"]+)"',
                           (ENGINE / "crates" / "intiface_engine" / "Cargo.toml")
                           .read_text(encoding="utf-8"), re.M).group(1)
    try:
        pyi_ver = md.version("pyinstaller")
    except md.PackageNotFoundError:
        pyi_ver = "-"
    py_ver = ".".join(map(str, sys.version_info[:3]))
    openvr_ver = "-"
    if OPENVR_HEADER.exists():
        hdr = OPENVR_HEADER.read_text(encoding="utf-8", errors="replace")
        parts = [re.search(rf"k_nSteamVRVersion{p}\s*=\s*(\d+)", hdr) for p in ("Major", "Minor", "Build")]
        if all(parts):
            openvr_ver = ".".join(m.group(1) for m in parts)
    dists = python_packages()
    crates = rust_crates()
    commit, dirty = engine_source()
    if dirty:
        print("warning: the engine checkout has local changes -- the notice says it is unmodified",
              file=sys.stderr)
    ENGINE_LOCK_COPY.write_bytes((ENGINE / "Cargo.lock").read_bytes())
    copyleft = sorted({(c, lic) for c, _, lic, local in crates
                       if not local and re.search(r"\bA?GPL", lic) and not _mit_or_apache(lic)})

    needed: dict[str, str] = {}          # standard texts to print at the end
    seen_text: dict[str, str] = {}       # hash -> first component carrying it
    rows = [
        ("Python", py_ver, "PSF-2.0", "https://www.python.org/"),
        ("intiface-engine (Buttplug)", engine_ver,
         "BSD-3-Clause" + "".join(f"; contains {c} under {lic}" for c, lic in copyleft),
         f"https://github.com/buttplugio/buttplug/tree/{commit}"),
        ("PyInstaller bootloader", pyi_ver, "GPL-2.0-or-later WITH Bootloader-exception",
         "https://github.com/pyinstaller/pyinstaller"),
        ("AppImage runtime (Linux AppImage)", "-",
         "MIT; contains libfuse (LGPL-2.1) and squashfuse (BSD-2-Clause)",
         "https://github.com/AppImage/type2-runtime"),
        ("Aldrich font", "-", "OFL-1.1", "https://fonts.google.com/specimen/Aldrich"),
        ("OpenVR driver header (SteamVR toy driver)", openvr_ver, "BSD-3-Clause",
         "https://github.com/ValveSoftware/openvr"),
    ]
    rows += [(d.metadata["Name"], d.version, _license_of(d), _source_of(d)) for d in dists]
    rows += [(f"{name} ({plat} build only)", _pinned(name), lic, src)
             for name, lic, src, plat in _other_platform()]
    for folder, what, whose, src in PICTURES:
        if not (REPO / "src" / folder).is_dir():
            print(f"warning: src/{folder} is gone -- take it out of PICTURES", file=sys.stderr)
        rows.append((what, "-", f"not under this license (© {whose})", src))

    notices: list[str] = []

    def add_notice(title: str, texts: list[str]):
        parts = []
        for text in texts:
            kind = _standard_kind(text)
            if kind:
                needed.setdefault(kind, text)
                parts.append(f"Licensed under the {TEXT_TITLES[kind]} -- full text below.")
                continue
            digest = hashlib.sha1(text.strip().encode()).hexdigest()
            if digest in seen_text:
                parts.append(f"Same notice as {seen_text[digest]}.")
                continue
            seen_text[digest] = title
            parts.append(_fence(text))
        if parts:
            notices.append(f"### {title}\n\n" + "\n\n".join(parts))

    py_license = Path(sys.base_prefix) / "LICENSE.txt"
    if py_license.exists():
        add_notice(f"Python {py_ver}", [py_license.read_text(encoding="utf-8", errors="replace")])
    add_notice(f"intiface-engine {engine_ver}", [(ENGINE / "LICENSE").read_text(encoding="utf-8")])
    add_notice("Aldrich font", [FONT_OFL.read_text(encoding="utf-8")])
    add_notice(f"OpenVR driver header {openvr_ver}", [OPENVR_LICENSE])
    for d in dists:
        name = d.metadata["Name"]
        if _key(name) in QT_FAMILY:
            notices.append(
                f"### {name} {d.version}\n\nUsed under the GNU Lesser General Public License "
                f"v3.0 -- full text below. Qt itself includes further third-party components, "
                f"listed at {QT_LICENSES}. OscGoesPurrr's source is public, so you can run it "
                f"against any compatible PySide6 build of your own (README -> Running from source).")
            continue
        add_notice(f"{name} {d.version}", _license_files(d))
    for name, _lic, _src, _plat in _other_platform():
        fallback = FALLBACK_LICENSES / f"{_key(name)}.txt"
        if fallback.exists():
            add_notice(f"{name} {_pinned(name)}", [fallback.read_text(encoding="utf-8")])

    # the Qt family and every LGPL v3 component need both GNU texts
    lgpl3 = [t for d in dists for t in _license_files(d) if _standard_kind(t) == "LGPL-3.0"]
    gpl3 = [t for d in dists for t in _license_files(d) if _standard_kind(t) == "GPL-3.0"]
    if lgpl3:
        needed.setdefault("LGPL-3.0", lgpl3[0])
    if gpl3:
        needed.setdefault("GPL-3.0", gpl3[0])
    if any("MIT" in lic for _, _, lic, _ in crates):
        needed.setdefault("MIT", MIT_TEXT)
    if any("Apache-2.0" in lic for _, _, lic, _ in crates) and "Apache-2.0" not in needed:
        print("warning: no Apache-2.0 text found among the Python packages", file=sys.stderr)

    # every third-party crate's own notice (the Buttplug workspace crates are
    # covered by the engine's LICENSE above)
    first_crate_notice = len(notices)
    missing = []
    for c, v, lic, local in crates:
        if local:
            continue
        texts = _crate_license_files(c, v, lic)
        if texts is None:
            missing.append(c)
        elif texts:
            add_notice(f"{c} {v} ({lic})", texts)
    crate_notices = notices[first_crate_notice:]
    del notices[first_crate_notice:]
    if missing:
        print(f"warning: no local source for {', '.join(missing)}", file=sys.stderr)

    lines = [
        "<!-- Generated by tools/make_third_party_notices.py: regenerate, don't edit. -->",
        "# Third-party notices",
        "",
        "OscGoesPurrr is under the [GNU AGPL v3](LICENSE) or any later version. It also includes these open-source",
        "projects, each under its own license. The Linux AppImage also carries a few",
        "system libraries; its copy of this file lists them at the end.",
        "",
        "## What the exe and the AppImage contain",
        "",
        "| Component | Version | License | Source |",
        "|---|---|---|---|",
    ]
    lines += [f"| {n} | {v} | {lic} | {src} |" for n, v, lic, src in rows]
    lines += [
        "",
        "## Source for intiface-engine",
        "",
        "The bundled `intiface-engine` is built, unmodified, from Buttplug commit",
        f"[`{commit[:12]}`](https://github.com/buttplugio/buttplug/tree/{commit})",
        "with the dependency versions in this repository's `tools/intiface-engine-Cargo.lock`:",
        "for Windows by `tools/rebuild_intiface_engine.bat`, for Linux by `tools/build_linux.sh`.",
        "Both only add compiler flags that strip build-machine paths. It runs as its own",
        "process next to OscGoesPurrr.",
        "",
        "OscGoesPurrr starts it with `src/intiface-engine/buttplug-device-config-v4.json`:",
        "that commit's device configuration with one change, made by",
        "`tools/make_engine_device_config.py`: Lovense toys are no longer looked for by the",
        "Nordic UART Service alone.",
    ]
    for c, lic in copyleft:
        lines += [
            "",
            f"It contains the `{c}` crate, licensed {lic}: that commit plus the build script",
            "are the complete corresponding source for the engine binary, and both stay",
            "publicly available at the links above.",
        ]
    lines += [
        "",
        "## Pictures of other makers' devices",
        "",
        "These pictures are shown only to say whose device a toy or a row is. They",
        "belong to their makers (artwork and trademarks) and are not covered by",
        "OscGoesPurrr's AGPL license:",
        "",
    ]
    lines += [f"- `{folder}/`: {what} -- {whose}, {src}"
              for folder, what, whose, src in PICTURES]
    lines += ["", "These picture folders are OscGoesPurrr's own, under its AGPL license:", ""]
    lines += [f"- `{folder}/`: {what}" for folder, what in OWN_PICTURES]
    lines += ["", "## Notices", ""]
    lines += ["\n\n".join(notices), ""]
    lines += [
        "## Rust crates inside intiface-engine",
        "",
        "intiface-engine is compiled with these crates. Where a crate offers a choice",
        "(`MIT OR Apache-2.0`), either applies. `buttplug*` crates are Buttplug's own and",
        "covered by the engine's license above; every other crate's notice follows the table.",
        "",
        "| Crate | Version | License |",
        "|---|---|---|",
    ]
    lines += [f"| {c} | {v} | {lic} |" for c, v, lic, _ in crates]
    lines += ["", "### Crate notices", ""]
    lines += ["\n\n".join(n.replace("### ", "#### ", 1) for n in crate_notices), ""]
    lines += ["", "## License texts", ""]
    for kind in ("LGPL-3.0", "GPL-3.0", "LGPL-2.1", "AGPL-3.0", "Apache-2.0", "MPL-2.0", "MIT"):
        if kind in needed:
            lines += [f"### {TEXT_TITLES[kind]}", "", _fence(needed[kind]), ""]

    OUT.write_text("\n".join(lines), encoding="utf-8", newline="\n")
    print(f"wrote {OUT.name}: {len(rows)} components, {len(crates)} crates, "
          f"{len(needed)} license texts")
    return 0


if __name__ == "__main__":
    sys.exit(main())
