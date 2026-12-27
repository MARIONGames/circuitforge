"""Install tools into a private folder (~/.circuitforge/tools). Nothing is installed system-wide.

Versions and SHA-256 checksums are pinned. FreeRouting and GHDL publish checksums, and theirs match
these. The other projects publish none, so those values were recorded when the version was chosen.
"""
import hashlib
import os
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor

from . import config, tools
from .common import ForgeError, run

PIP = {"yosys": "yowasp-yosys==0.72.0.0.post1310", "klayout": "klayout==0.30.14", "easyeda": "easyeda2kicad==1.0.1"}

DOWNLOADS = {
    "freerouting": {
        "url": "https://github.com/freerouting/freerouting/releases/download/v2.6.0/freerouting-2.6.0.jar",
        "sha256": "a2929fe37767a71d119f52ac99a1615a9aa2b0538742fa514ddafd72a7785729"},
    "digital": {
        "url": "https://github.com/hneemann/Digital/releases/download/v0.31/Digital.zip",
        "sha256": "12f014c8b99140554f8f7464ebc771bbe3de6af39c83c20463492bcb892afc69"},
    "ghdl": {
        "windows_only": True,
        "url": "https://github.com/ghdl/ghdl/releases/download/v6.1.0/ghdl-mcode-6.1.0-ucrt64.zip",
        "sha256": "ee092493ca1bb9c2b1b87fe125f181670e45bceede0ed557851e587952258c43"},
    "librepcb": {
        "windows_only": True,
        "url": "https://download.librepcb.org/releases/2.1.1/librepcb-2.1.1-windows-x86_64.zip",
        "sha256": "5fed82a57ede5e807bca4a737108389c64fbd323d29b967dbb2eafa63b6cb3ae"},
    "ngspice": {
        "windows_only": True,
        "url": "https://downloads.sourceforge.net/project/ngspice/ng-spice-rework/47/ngspice-47_64.7z",
        "sha256": "59225971bd68cdd1199443649aa4615a9e6d684933f205ab49006a3942518f5a"},
}


def _available(name):
    return lambda: name in PIP or not DOWNLOADS[name].get("windows_only") or tools.WINDOWS


INSTALLABLE = {name: _available(name) for name in list(PIP) + list(DOWNLOADS)}


def install(names, settings, say=print):
    """Install the named tools, or every enabled tool that is missing. Returns {name: result text}."""
    unknown = [n for n in names if n not in INSTALLABLE]
    if unknown:
        raise ForgeError("Setup cannot install: %s" % ", ".join(unknown),
                         "It can install: %s" % ", ".join(sorted(INSTALLABLE)))
    chosen = names or [n for n in INSTALLABLE if settings["tools"][n]["enabled"]
                       and INSTALLABLE[n]() and tools.find(n, required=False, settings=settings) is None]
    results = {n: "not available for this system; %s" % tools.how_to_get(n)
               for n in chosen if not INSTALLABLE[n]()}
    chosen = [n for n in chosen if n not in results]
    if not chosen:
        return results
    os.makedirs(tools.private(), exist_ok=True)
    say("Installing into %s: %s" % (tools.private(), ", ".join(chosen)))
    jobs = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        packages = [n for n in chosen if n in PIP]
        if packages:
            jobs[pool.submit(_pip, packages)] = packages
        for name in chosen:
            if name in DOWNLOADS:
                jobs[pool.submit(_download, name)] = [name]
        for job, covered in jobs.items():
            try:
                job.result()
                outcome = "installed"
            except (ForgeError, OSError) as exc:
                outcome = "FAILED: %s" % exc
            for name in covered:
                results[name] = outcome
                say("  %s: %s" % (name, outcome))
    return results


def _pip(names):
    python = tools.private_python()
    if not os.path.isfile(python):
        code, out, err = run([sys.executable, "-m", "venv", tools.private("venv")], timeout=300)
        if code != 0:
            raise ForgeError("Could not create a private Python environment: %s" % (out + err).strip())
    code, out, err = run([python, "-m", "pip", "install", "--disable-pip-version-check", "-q"]
                         + [PIP[n] for n in names], timeout=900)
    if code != 0:
        raise ForgeError("pip failed: %s" % err.strip()[-400:])
    if "yosys" in names:
        # The first start compiles WebAssembly for about a minute. Do it now so later runs are quick.
        yosys = os.path.join(os.path.dirname(python), "yowasp-yosys" + tools.EXE)
        code, out, err = run([yosys, "-V"], timeout=600)
        if code != 0:
            raise ForgeError("yosys was installed but does not start: %s" % err.strip()[-400:])


def _download(name):
    entry = DOWNLOADS[name]
    filename = entry["url"].rsplit("/", 1)[1]
    target = tools.private(filename)
    partial = target + ".part"
    digest = hashlib.sha256()
    request = urllib.request.Request(entry["url"], headers={"User-Agent": "circuitforge-setup"})
    with urllib.request.urlopen(request, timeout=60) as source, open(partial, "wb") as sink:
        for block in iter(lambda: source.read(1 << 16), b""):
            digest.update(block)
            sink.write(block)
    if digest.hexdigest() != entry["sha256"]:
        os.remove(partial)
        raise ForgeError("the download does not match its pinned checksum, so it was thrown away")
    os.replace(partial, target)
    if filename.endswith(".jar"):
        return
    folder = tools.private(name)
    os.makedirs(folder, exist_ok=True)
    if filename.endswith(".zip"):
        _unzip(target, folder)
    else:
        _un7zip(target, folder)
    os.remove(target)


def _unzip(archive, folder):
    root = os.path.realpath(folder) + os.sep
    with zipfile.ZipFile(archive) as bundle:
        for member in bundle.namelist():
            if not os.path.realpath(os.path.join(folder, member)).startswith(root):
                raise ForgeError("the archive tries to write outside its folder: %s" % member)
        bundle.extractall(folder)


def _un7zip(archive, folder):
    """Windows ships bsdtar, which reads .7z. It skips a few oddly named example files, so test the result."""
    tar = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "tar.exe")
    if not os.path.isfile(tar):
        raise ForgeError("Windows tar.exe is needed to unpack %s" % os.path.basename(archive))
    subprocess.run([tar, "-xf", archive, "-C", folder], stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, timeout=300)
    program = os.path.join(folder, "Spice64", "bin", "ngspice_con.exe")
    if not os.path.isfile(program) or run([program, "--version"], timeout=60)[0] != 0:
        raise ForgeError("ngspice was unpacked but does not start")


def remove_all():
    """Delete the private tools folder. Settings are kept."""
    folder = tools.private()
    if os.path.isdir(folder):
        shutil.rmtree(folder)
    return folder
