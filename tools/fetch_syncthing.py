"""Download the Syncthing that SaveFerry bundles, check it, and unpack the program.

    python tools/fetch_syncthing.py <platform> <dest-folder>
    platform: windows-amd64 | linux-amd64 | linux-arm64 | linux-arm | android

Android: Syncthing's own releases have no Android build, so the one Syncthing-Fork publishes
(libsyncthingnative.zip: the same Syncthing version built for Android, MPL-2.0) is used, with its
SHA-256 pinned here. It is unpacked as <dest>/<abi>/libsyncthing.so for the ABIs the app ships.

The version and every file's SHA-256 are pinned here (taken from Syncthing's signed
sha256sum.txt.asc for that release). A download that does not match is refused, so a build can
never ship anything but the exact official Syncthing. Writes <dest>/syncthing[.exe] and
<dest>/LICENSE-syncthing.txt.
"""
import hashlib
import io
import os
import sys
import tarfile
import urllib.request
import zipfile

VERSION = "v2.2.0"
ANDROID = {"release": "v2.2.0.1",             # Syncthing-Fork release carrying Syncthing v2.2.0
           "sha256": "487e2b00ac5b315735e8c036906f531bdcb3e97b083001f8ab10ce9ddace6b0a",
           "abis": ("arm64-v8a", "x86_64")}
SHA256 = {
    "windows-amd64": "b1d231de3656f3f0160f0cac88c6652da8e568827971a7b418b2c07de3184315",
    "linux-amd64": "7482a95771c7ac7adf1b59dd1c471ca11ab54387c35557a209d09a7b363dcda4",
    "linux-arm64": "b318c3e4952685cc339587a5039a704e5f6c74fe39dd734b5623306f83ae4a36",
    "linux-arm": "0a847131e3e4f7667c4b4850c92efd89956252173e6b10a8c214cd1fbf5a02aa",
}


def android(dest):
    url = ("https://github.com/Catfriend1/syncthing-android/releases/download/"
           f"{ANDROID['release']}/libsyncthingnative.zip")
    with urllib.request.urlopen(url, timeout=300) as r:
        data = r.read()
    got = hashlib.sha256(data).hexdigest()
    if got != ANDROID["sha256"]:
        sys.exit(f"REFUSED: libsyncthingnative.zip has SHA-256 {got}, expected {ANDROID['sha256']}")
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for abi in ANDROID["abis"]:
            os.makedirs(os.path.join(dest, abi), exist_ok=True)
            with open(os.path.join(dest, abi, "libsyncthing.so"), "wb") as fh:
                fh.write(z.read(f"{abi}/libsyncthingnative.so"))
    print(f"Syncthing {VERSION} for Android ({', '.join(ANDROID['abis'])}) checked -> {dest}")


def main(platform, dest):
    if platform == "android":
        return android(dest)
    if platform not in SHA256:
        sys.exit(f"unknown platform {platform}; one of {', '.join(SHA256)}")
    ext = ".zip" if platform.startswith("windows") else ".tar.gz"
    name = f"syncthing-{platform}-{VERSION}{ext}"
    url = f"https://github.com/syncthing/syncthing/releases/download/{VERSION}/{name}"
    with urllib.request.urlopen(url, timeout=300) as r:
        data = r.read()
    got = hashlib.sha256(data).hexdigest()
    if got != SHA256[platform]:
        sys.exit(f"REFUSED: {name} has SHA-256 {got}, expected {SHA256[platform]}")
    exe = "syncthing.exe" if platform.startswith("windows") else "syncthing"
    os.makedirs(dest, exist_ok=True)
    wanted = {exe: exe, "LICENSE.txt": "LICENSE-syncthing.txt"}
    found = set()
    if ext == ".zip":
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for info in z.infolist():
                base = info.filename.rsplit("/", 1)[-1]
                if base in wanted and info.filename.count("/") == 1:
                    with open(os.path.join(dest, wanted[base]), "wb") as fh:
                        fh.write(z.read(info))
                    found.add(base)
    else:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as t:
            for m in t.getmembers():
                base = m.name.rsplit("/", 1)[-1]
                if base in wanted and m.isfile() and m.name.count("/") == 1:
                    with open(os.path.join(dest, wanted[base]), "wb") as fh:
                        fh.write(t.extractfile(m).read())
                    found.add(base)
    if found != set(wanted):
        sys.exit(f"{name} did not contain {', '.join(sorted(set(wanted) - found))}")
    if not platform.startswith("windows"):
        os.chmod(os.path.join(dest, exe), 0o755)
    print(f"Syncthing {VERSION} for {platform} checked (sha256 {got[:16]}...) -> {dest}")


if __name__ == "__main__":
    main(*sys.argv[1:3])
