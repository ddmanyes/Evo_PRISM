"""Build local packages from locked official runtimes. Run on a universal2 macOS Python.
Usage: python build_packages.py --output /absolute/local/build-directory
Requires PyInstaller 6.22.3 and npm on the build machine only.
"""

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path


def run(*args):
    subprocess.run([str(a) for a in args], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    root = args.output.resolve()
    root.mkdir(parents=True, exist_ok=True)
    src = Path(__file__).resolve().parent
    cache = root / "cache"
    cache.mkdir(exist_ok=True)
    vendor = root / "vendor"
    vendor.mkdir(exist_ok=True)
    locked = json.loads((src / "runtime-lock.json").read_text())
    python_zip = None
    for item in locked:
        name = item["url"].rsplit("/", 1)[1]
        archive = cache / name
        if not archive.exists():
            run("curl", "-fSL", "--max-time", "180", item["url"], "-o", archive)
        if hashlib.sha256(archive.read_bytes()).hexdigest() != item["archive_sha256"]:
            raise RuntimeError("Runtime checksum mismatch: " + name)
        if name.startswith("python-"):
            python_zip = archive
            continue
        if name.endswith(".zip"):
            with zipfile.ZipFile(archive) as z:
                data = z.read(next(n for n in z.namelist() if n.endswith("/node.exe")))
            dest = vendor / "node-win-x64.exe"
        else:
            with tarfile.open(archive) as t:
                data = t.extractfile(
                    next(m for m in t.getmembers() if m.name.endswith("/bin/node"))
                ).read()
                license = t.extractfile(
                    next(m for m in t.getmembers() if m.name.endswith("/LICENSE"))
                ).read()
            (vendor / "Node-LICENSE.txt").write_bytes(license)
            dest = vendor / ("node-darwin-arm64" if "arm64" in name else "node-darwin-x64")
        if hashlib.sha256(data).hexdigest() != item["binary_sha256"]:
            raise RuntimeError("Binary checksum mismatch")
        dest.write_bytes(data)
        dest.chmod(0o755)
    for name in ("package.json", "package-lock.json"):
        shutil.copy2(src / name, vendor / name)
    run("npm", "ci", "--prefix", vendor, "--ignore-scripts", "--no-audit", "--no-fund")
    macvendor = root / "mac-vendor"
    if macvendor.exists():
        shutil.rmtree(macvendor)
    shutil.copytree(vendor, macvendor, symlinks=True)
    (macvendor / "node-win-x64.exe").unlink(missing_ok=True)
    run(
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--windowed",
        "--onedir",
        "--target-arch",
        "universal2",
        "--name",
        "EP Setup",
        "--osx-bundle-identifier",
        "org.evoprism.setup",
        "--exclude-module",
        "tkinter",
        "--paths",
        src.parent / "server",
        "--add-data",
        str(macvendor) + ":vendor",
        "--add-data",
        str(src / "public-ca.pem") + ":.",
        "--distpath",
        root / "dist",
        "--workpath",
        root / "build",
        "--specpath",
        root,
        src / "assistant.py",
    )
    app = root / "dist/EP Setup.app"
    shutil.copy2(src / "REPAIR.md", app / "Contents/Resources/AGENT-REPAIR.md")
    run("codesign", "--force", "--deep", "--sign", "-", app)
    run("codesign", "--verify", "--deep", "--strict", app)
    downloads = root / "downloads"
    downloads.mkdir(exist_ok=True)
    run(
        "ditto",
        "-c",
        "-k",
        "--sequesterRsrc",
        "--keepParent",
        app,
        downloads / "EP-Setup-macOS-universal.zip",
    )
    win = root / "dist/EP Setup Windows"
    if win.exists():
        shutil.rmtree(win)
    (win / "runtime").mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(python_zip) as z:
        z.extractall(win / "runtime")
    for p in (win / "runtime").glob("python*._pth"):
        p.write_text(p.stem + ".zip\n.\n../app\n", encoding="utf-8")
    (win / "app").mkdir(exist_ok=True)
    shutil.copy2(src / "assistant.py", win / "app/assistant.py")
    shutil.copy2(src / "public-ca.pem", win / "app/public-ca.pem")
    shutil.copy2(src.parent / "server/ep_client_setup.py", win / "app/ep_client_setup.py")
    shutil.copytree(vendor, win / "app/vendor", dirs_exist_ok=True)
    for name in ("node-darwin-arm64", "node-darwin-x64"):
        (win / "app/vendor" / name).unlink(missing_ok=True)
    for name, flag in [
        ("EP Setup.cmd", ""),
        ("EP Diagnose.cmd", " --diagnose"),
        ("EP Repair.cmd", " --repair"),
    ]:
        cmd = (
            'start "" "%~dp0runtime\\pythonw.exe" "%~dp0app\\assistant.py"'
            if not flag
            else '"%~dp0runtime\\python.exe" "%~dp0app\\assistant.py"' + flag + '\r\necho Diagnostic report: %LOCALAPPDATA%\\EvoPRISM\\Setup\\diagnostics.json\r\ntimeout /t 15'
        )
        (win / name).write_bytes(('@echo off\r\ncd /d "%TEMP%"\r\n' + cmd + "\r\n").encode("ascii"))
    shutil.copy2(src / "REPAIR.md", win / "AGENT-REPAIR.md")
    shutil.copy2(src / "runtime-lock.json", win / "RUNTIME-PROVENANCE.json")
    with zipfile.ZipFile(downloads / "EP-Setup-Windows-x64.zip", "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(win.rglob("*")):
            if p.is_file():
                z.write(p, "EP Setup Windows/" + str(p.relative_to(win)))
    manifest = {"version": "2026.10.22.6", "packages": {}}
    manifest["distribution"] = "private-tailscale-https"
    manifest["public_http_download"] = False
    manifest["ca_sha256"] = hashlib.sha256((src / "public-ca.pem").read_bytes()).hexdigest()
    for p in downloads.glob("*.zip"):
        manifest["packages"][p.name] = {
            "sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
            "bytes": p.stat().st_size,
        }
    (downloads / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")


if __name__ == "__main__":
    main()
