"""Build the packages KiCad's Plugin and Content Manager installs, and the repository files that
point to them.

Each plugin lives in its own folder (``simple-step/``, ``simple-gerbers/``) with its
``metadata.json``, ``resources/icon.png`` and ``plugins/``. The code shared by the plugins is in
``common/`` and is copied into each package's ``plugins/``.

Writes, all meant to be committed:

- ``dist/<package>-<version>.zip`` for the newest version in each ``metadata.json``: the package -
  ``metadata.json``, ``plugins/`` and ``resources/icon.png``. Also what "Install from File..."
  takes. A zip that is already in ``dist/`` is never rebuilt, because users may have it
  installed under that version; if its sources changed since, this says so - add a new version.
- ``packages.json``: every package's ``metadata.json`` with download details added to each
  version that has a zip in ``dist/``.
- ``resources.zip``: the icons the manager shows before a package is installed.
- ``repository.json``: the file users add as a repository URL; it points at the other two, with
  their hashes.

The URLs point at the main branch on GitHub, so pushing is publishing. To release: add the new
version at the top of ``versions`` in the plugin's ``metadata.json``, run this, commit and push.
Older zips stay in ``dist/`` so users can still pick them. Needs only Python's standard library.

The zips are built with fixed timestamps, so rebuilding unchanged sources gives the same bytes and
the same hashes.
"""

import copy
import datetime
import hashlib
import json
import os
import sys
import time
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASE_URL = "https://raw.githubusercontent.com/xx0x/kicad-simple-tools/main/"
REPOSITORY_NAME = "Simple Tools repository"
PACKAGES = ["simple-step", "simple-gerbers"]
FIXED_TIME = (2026, 1, 1, 0, 0, 0)


def package_files(package):
    """(path in the zip, path on disk) for everything a package carries."""
    folder = os.path.join(ROOT, package)
    yield "resources/icon.png", os.path.join(folder, "resources", "icon.png")
    plugins = os.path.join(folder, "plugins")
    files = []
    for path, dirs, names in os.walk(plugins):
        dirs[:] = sorted(d for d in dirs if d != "__pycache__")
        for name in sorted(names):
            if name.endswith(".pyc") or name == ".DS_Store":
                continue
            full = os.path.join(path, name)
            files.append(("plugins/" + os.path.relpath(full, plugins).replace(os.sep, "/"), full))
    for name in sorted(os.listdir(os.path.join(ROOT, "common"))):
        if name.endswith(".py"):
            files.append(("plugins/" + name, os.path.join(ROOT, "common", name)))
    for entry in sorted(files):
        yield entry


def zip_bytes(entries):
    """``entries`` are (name, bytes); a zip written in order with fixed timestamps."""
    import io
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries:
            info = zipfile.ZipInfo(name, FIXED_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, data)
    return buffer.getvalue()


def read(path):
    with open(path, "rb") as f:
        return f.read()


def sha256(path):
    return hashlib.sha256(read(path)).hexdigest()


def dump(path, data):
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, indent=4, ensure_ascii=False)
        f.write("\n")


def zip_path(metadata, version):
    return os.path.join(ROOT, "dist", "{}-{}.zip".format(
        metadata["identifier"].rsplit(".", 1)[-1], version["version"]))


def resource(path, now):
    return {
        "url": BASE_URL + os.path.relpath(path, ROOT).replace(os.sep, "/"),
        "sha256": sha256(path),
        "update_timestamp": int(now.timestamp()),
        "update_time_utc": now.strftime("%Y-%m-%d %H:%M:%S"),
    }


def build(package):
    """Build the newest version's zip if it is not in dist/ yet. Returns the package's entry for
    packages.json."""
    metadata = json.loads(read(os.path.join(ROOT, package, "metadata.json")))
    newest = metadata["versions"][0]
    inside = copy.deepcopy(metadata)
    inside["versions"] = [newest]
    files = list(package_files(package))
    entries = [("metadata.json", (json.dumps(inside, indent=4) + "\n").encode())] + \
        [(name, read(path)) for name, path in files]
    data = zip_bytes(entries)
    target = zip_path(metadata, newest)
    if os.path.exists(target):
        if read(target) != data:
            print("{} {}: the sources changed since dist/{} was built - add a new version to "
                  "{}/metadata.json before releasing".format(
                      package, newest["version"], os.path.basename(target), package),
                  file=sys.stderr)
        else:
            print("{} {}: dist/{} is up to date".format(package, newest["version"],
                                                       os.path.basename(target)))
    else:
        with open(target, "wb") as f:
            f.write(data)
        print("{} {}: built dist/{}".format(package, newest["version"],
                                            os.path.basename(target)))

    listed = copy.deepcopy(metadata)
    listed["versions"] = []
    for version in metadata["versions"]:
        path = zip_path(metadata, version)
        if not os.path.exists(path):
            print("  no zip for {} {} in dist/ - left out".format(package, version["version"]))
            continue
        entry = dict(version)
        entry["download_url"] = BASE_URL + os.path.relpath(path, ROOT).replace(os.sep, "/")
        entry["download_sha256"] = sha256(path)
        entry["download_size"] = os.path.getsize(path)
        with zipfile.ZipFile(path) as archive:
            entry["install_size"] = sum(i.file_size for i in archive.infolist())
        listed["versions"].append(entry)
    listed.pop("$schema", None)
    return listed, metadata


def main():
    os.makedirs(os.path.join(ROOT, "dist"), exist_ok=True)
    listed, icons = [], []
    for package in PACKAGES:
        entry, metadata = build(package)
        listed.append(entry)
        icons.append((metadata["identifier"] + "/icon.png",
                      read(os.path.join(ROOT, package, "resources", "icon.png"))))
    dump(os.path.join(ROOT, "packages.json"), {"packages": listed})

    resources = os.path.join(ROOT, "resources.zip")
    with open(resources, "wb") as f:
        f.write(zip_bytes(icons))

    first = json.loads(read(os.path.join(ROOT, PACKAGES[0], "metadata.json")))
    now = datetime.datetime.fromtimestamp(int(time.time()), datetime.timezone.utc)
    dump(os.path.join(ROOT, "repository.json"), {
        "$schema": "https://go.kicad.org/pcm/schemas/v1#/definitions/Repository",
        "name": REPOSITORY_NAME,
        "maintainer": first["maintainer"],
        "packages": resource(os.path.join(ROOT, "packages.json"), now),
        "resources": resource(resources, now),
    })
    print("Wrote packages.json, resources.zip and repository.json")


if __name__ == "__main__":
    main()
