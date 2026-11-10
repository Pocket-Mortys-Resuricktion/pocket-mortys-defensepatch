#!/usr/bin/env python3
"""
patch_defencebase.py -- fix the base-defence bug in Pocket Mortys.

THE BUG
-------
MortyDefs.DefenceBase() looks up the JSON key "defensebase" (American
spelling) while every shipped copy of MortyInfo.json spells the key
"defencebase" (British).  The lookup misses, SimpleJSON hands back a lazy
creator whose empty .Value parses as 0, and so every Morty in the game has
a base defence of zero.

THE FIX
-------
Flip one byte: the 's' in "defen[s]ebase" becomes a 'c'.

Why a raw byte patch is correct here: IL2CPP stores C# string literals as a
packed blob plus a table of (length, offset) pairs.  Changing a literal's
LENGTH means rewriting that table.  "defensebase" -> "defencebase" is 11
bytes either way, so the table stays valid and only the blob changes.

WHY IT READS THE DATA TOO
-------------------------
The bug is not a property of the code alone -- it is a DISAGREEMENT between
the code and MortyInfo.json, and a tool that inspects only one side of a
disagreement cannot tell which side is wrong.  So before writing anything
this script also reads the game data, and refuses to patch a build whose
data ALSO spells the key "defensebase": there the two already agree, there
is no bug, and rewriting the code would CREATE one.  --skip-data-check
overrides that.

WHAT IT ACCEPTS
---------------
  * a plain .apk                       (older versions)
  * a split bundle: .apkm / .apks / .xapk   (modern versions)
  * IL2CPP builds (global-metadata.dat) and, as a best effort, Mono builds
    (Assembly-CSharp.dll, where the string is stored as UTF-16)

For bundles, every split is re-signed with ONE key (Android rejects splits
signed with different keys) and the result is written to a folder plus a
.apks file that split-APK installers can open.

HOW TO RUN
----------
  Double-click it with the APK / bundle in the same folder, or:
    python3 patch_defencebase.py [--apk FILE] [--dry-run] [--no-sign] ...

The window stays open at the end (or on an error) until you press Enter.

NOT COVERED
-----------
This only fixes the typo.  It does not alter any Google Play licence check
a build may contain; see the notice the script prints if it finds one.

Requires Python 3.8+.  Signing needs a JDK (for keytool) plus ONE signer, and
it will find any of these on its own:
  * apksigner from the Android SDK build-tools, on PATH or under ANDROID_HOME
  * uber-apk-signer-<version>.jar beside this script, the APK, or the cwd
  * apksigner.jar in the same places (APK Tool GUI ships one)
  * --signer <path> to point straight at any of the above
--dry-run and --no-sign need none of it.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import traceback
import zipfile
from pathlib import Path

OLD = b"defensebase"
NEW = b"defencebase"
# Mono builds keep user strings in the .NET #US heap, which is UTF-16LE.
OLD16 = OLD.decode().encode("utf-16-le")
NEW16 = NEW.decode().encode("utf-16-le")

# 0xFAB11BAF little-endian: the IL2CPP metadata sanity word.
IL2CPP_MAGIC = b"\xaf\x1b\xb1\xfa"

TARGET_PATTERNS = (
    re.compile(r"(^|/)global-metadata\.dat$"),
    re.compile(r"(^|/)libil2cpp\.so$"),
    re.compile(r"(^|/)Assembly-CSharp[^/]*\.dll$", re.I),
)

BUNDLE_SUFFIXES = (".apkm", ".apks", ".xapk")

# Zip alignment.  16384 for stored native libs: it satisfies the old 4 KiB
# rule AND the 16 KiB page-size rule newer Android versions enforce.
# 4 for everything else (resources.arsc must be stored and 4-aligned).
ALIGN_NATIVE_LIB = 16384
ALIGN_DEFAULT = 4
PAD_EXTRA_ID = 0xD935  # the header ID zipalign uses for its padding field

KEY_ALIAS = "mortypatch"

# Python's deflater defaults to level 6 while the original build used a
# stronger one, so repacking at 6 grows the APK by about 1%.  9 recovers most
# of that for some extra CPU time.
DEFAULT_COMPRESS_LEVEL = 9


# --------------------------------------------------------------------------
# locating the literal
# --------------------------------------------------------------------------

def find_occurrences(buf: bytes, needle: bytes) -> list[int]:
    out, i = [], buf.find(needle)
    while i != -1:
        out.append(i)
        i = buf.find(needle, i + 1)
    return out


def parse_string_literals(buf: bytes):
    """Parse the IL2CPP string-literal table, or return None if this does not
    look like plain (unencrypted) global-metadata.dat.

        0x00 u32 sanity (0xFAB11BAF)
        0x04 i32 version
        0x08 i32 stringLiteralOffset      -> array of Il2CppStringLiteral
        0x0C i32 stringLiteralCount       -> SIZE IN BYTES, not a count
        0x10 i32 stringLiteralDataOffset  -> the packed character blob
        0x14 i32 stringLiteralDataCount   -> size in bytes
    Il2CppStringLiteral is { u32 length; i32 dataIndex; } = 8 bytes.

    The blob is NOT null-terminated, so a hit can be a substring of a longer
    literal.  Walking the table is what tells the two apart.
    """
    if len(buf) < 0x18 or buf[0:4] != IL2CPP_MAGIC:
        return None
    version, lit_off, lit_size, data_off, data_size = struct.unpack_from("<5i", buf, 4)

    ok = (
        0 < lit_off <= len(buf)
        and 0 < lit_size
        and lit_size % 8 == 0
        and lit_off + lit_size <= len(buf)
        and 0 < data_off <= len(buf)
        and 0 <= data_size
        and data_off + data_size <= len(buf)
    )
    if not ok:
        return None

    literals = []
    for i in range(lit_size // 8):
        length, data_index = struct.unpack_from("<Ii", buf, lit_off + i * 8)
        if data_index < 0 or length > data_size or data_index + length > data_size:
            continue  # bogus row; skip rather than abort
        literals.append((i, data_off + data_index, length))
    return version, literals


def needles_for(name: str):
    """(old, new) byte strings to look for in this file."""
    if name.lower().endswith(".dll"):
        return OLD16, NEW16
    return OLD, NEW


def looks_like_us_heap_entry(buf: bytes, off: int) -> bool:
    """A .NET #US heap entry is [length][UTF-16 data][1 flag byte].  For exactly
    our 11 characters the length byte is 11*2+1 = 0x17 and the flag byte is
    0 or 1, so check both ends rather than trusting a bare substring."""
    end = off + len(OLD16)
    return off > 0 and buf[off - 1] == 2 * len(OLD) + 1 and end < len(buf) and buf[end] in (0, 1)


def context(buf: bytes, off: int, length: int, pad: int = 24) -> str:
    lo, hi = max(0, off - pad), min(len(buf), off + length + pad)
    chunk = buf[lo:hi]
    printable = "".join(chr(b) if 0x20 <= b < 0x7F else "." for b in chunk)
    marker = " " * (off - lo) + "^" * length
    return f"      {printable}\n      {marker}"


def analyse(name: str, buf: bytes) -> dict:
    """Work out what, if anything, should be patched in this file."""
    old, new = needles_for(name)
    report = {
        "name": name,
        "old": old,
        "new": new,
        "offsets": find_occurrences(buf, old),
        "verified": set(),
        "already_patched": find_occurrences(buf, new),
        "metadata_version": None,
    }
    if not report["offsets"]:
        return report

    if old is OLD16:
        report["verified"] = {h for h in report["offsets"] if looks_like_us_heap_entry(buf, h)}
        return report

    parsed = parse_string_literals(buf)
    if parsed:
        version, literals = parsed
        report["metadata_version"] = version
        exact = {off for _, off, length in literals if length == len(OLD)}
        report["verified"] = {h for h in report["offsets"] if h in exact}
    return report


# --------------------------------------------------------------------------
# repacking
# --------------------------------------------------------------------------

def is_signature_member(name: str) -> bool:
    upper = name.upper()
    if not upper.startswith("META-INF/"):
        return False
    return upper == "META-INF/MANIFEST.MF" or upper.endswith((".SF", ".RSA", ".DSA", ".EC"))


def _padding_extra(n: int) -> bytes:
    if n == 0:
        return b""
    if n < 4:
        raise ValueError("extra fields need a 4-byte header")
    return struct.pack("<HH", PAD_EXTRA_ID, n - 4) + b"\x00" * (n - 4)


def repack(src: Path, dst: Path, replacements: dict[str, bytes], strip_signature: bool = True,
           compress_level: int = DEFAULT_COMPRESS_LEVEL) -> None:
    """Copy src to dst, substituting replacements, preserving compression and
    restoring the alignment that Python's zipfile would otherwise destroy."""
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w", allowZip64=True) as zout:
        for item in zin.infolist():
            name = item.filename
            if strip_signature and is_signature_member(name):
                continue

            data = replacements.get(name)
            if data is None:
                data = zin.read(item)

            zi = zipfile.ZipInfo(name, date_time=item.date_time)
            zi.compress_type = item.compress_type
            zi.external_attr = item.external_attr
            zi.internal_attr = item.internal_attr
            zi.create_system = item.create_system

            if zi.compress_type == zipfile.ZIP_STORED and not name.endswith("/"):
                align = ALIGN_NATIVE_LIB if name.endswith(".so") else ALIGN_DEFAULT
                base = zout.fp.tell() + 30 + len(name.encode("utf-8"))  # local header
                need = (-base) % align
                if 0 < need < 4:
                    need += align  # cannot express 1-3 bytes of extra field
                zi.extra = _padding_extra(need)

            # compresslevel belongs on this call, not on the ZipFile:
            # writestr ignores the archive-level setting when it is handed a
            # ZipInfo, because ZipInfo carries its own (unset) level.
            zout.writestr(zi, data, compresslevel=compress_level)


def verify_repack(path: Path, patched: dict) -> None:
    """Re-open the output and check each patched offset byte for byte.  This is
    deliberately per-offset, not a file-wide "old string is gone" test: skipped
    matches legitimately leave the old string behind."""
    with zipfile.ZipFile(path) as zf:
        for name, (offsets, new) in patched.items():
            data = zf.read(name)
            for off in offsets:
                got = data[off:off + len(new)]
                if got != new:
                    raise SystemExit(
                        f"[!] verification failed: {name} at 0x{off:08X} "
                        f"holds {got!r}, expected {new!r}"
                    )
            print(f"    {path.name}: {name}: {len(offsets)} offset(s) confirmed")


# --------------------------------------------------------------------------
# signing
# --------------------------------------------------------------------------

def find_apksigner() -> str | None:
    found = shutil.which("apksigner")
    if found:
        return found
    for var in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        root = os.environ.get(var)
        if not root:
            continue
        build_tools = Path(root) / "build-tools"
        if not build_tools.is_dir():
            continue
        for version_dir in sorted(build_tools.iterdir(), reverse=True):
            for exe in ("apksigner", "apksigner.bat"):
                candidate = version_dir / exe
                if candidate.is_file():
                    return str(candidate)
    return None


# apksigner.jar first: it takes the passwords from the environment, where
# uber-apk-signer can only take them on the command line.
JAR_SEARCH = ("apksigner.jar", "uber-apk-signer*.jar")

SIGNER_MISSING = (
    "[!] no signer found. Any ONE of these is enough:\n"
    "      * Android SDK build-tools on PATH or under ANDROID_HOME (apksigner)\n"
    "      * uber-apk-signer-<version>.jar beside this script, the APK or the cwd\n"
    "      * apksigner.jar in the same places (APK Tool GUI ships one)\n"
    "      * --signer <path to any of the above>\n"
    "    Or use --no-sign and sign the splits yourself: every one of them, with\n"
    "    the SAME key, or Android rejects the set."
)


def find_signer_jar(*folders: Path) -> str | None:
    """A signer jar beside the input, beside this script, or in the current
    folder, so dropping the jar next to the APK is enough to get going."""
    unique: list[Path] = []
    for folder in folders:
        if folder and folder.is_dir() and folder not in unique:
            unique.append(folder)
    for pattern in JAR_SEARCH:
        for folder in unique:
            for found in sorted(folder.glob(pattern), reverse=True):
                return str(found)
    return None


class Signer:
    """Which backend signs this run, resolved ONCE so every split in a set is
    signed by the same tool with the same key.

    Both backends end in Google's apksig -- uber-apk-signer bundles it -- so
    either way the output carries a v1+v2+v3 signature.
      kind "apksigner": build-tools tool, as a native exe or as apksigner.jar
      kind "uber":      uber-apk-signer, which also verifies on its own
    """

    def __init__(self, kind: str, prefix: list[str], label: str):
        self.kind = kind
        self.prefix = prefix
        self.label = label

    def __str__(self) -> str:
        return self.label


def _signer_for(path: Path) -> Signer:
    if path.suffix.lower() != ".jar":
        return Signer("apksigner", [str(path)], f"apksigner ({path})")
    java = shutil.which("java")
    if not java:
        raise SystemExit(
            f"[!] {path.name} is a Java program and java was not found on PATH.\n"
            "    Install a JDK, or point --signer at a native apksigner."
        )
    if "uber" in path.name.lower():
        return Signer("uber", [java, "-jar", str(path)], f"uber-apk-signer ({path})")
    return Signer("apksigner", [java, "-jar", str(path)], f"apksigner.jar ({path})")


def resolve_signer(spec: str | None, src: Path) -> Signer:
    """Prefer a native apksigner, then a jar found nearby.  A jar whose name
    contains "uber" is treated as uber-apk-signer; the printed label makes a
    wrong guess obvious straight away."""
    if spec:
        path = Path(spec)
        if not path.is_file():
            raise SystemExit(f"[!] --signer: no such file: {path}")
        return _signer_for(path)

    native = find_apksigner()
    if native:
        return Signer("apksigner", [native], f"apksigner ({native})")

    jar = find_signer_jar(src.parent, Path(__file__).resolve().parent, Path.cwd())
    if jar:
        return _signer_for(Path(jar))

    raise SystemExit(SIGNER_MISSING)


def pick_keystore(src: Path, fallback_dir: Path) -> Path:
    """Beside the INPUT when that folder is writable -- a stable location, so
    patching a later version reuses the same key and installs over the earlier
    patch -- and beside the output when the input is on read-only storage."""
    name = "mortypatch.jks"
    if os.access(src.parent, os.W_OK):
        return src.parent / name
    return fallback_dir / name


def preview_signer(args, src: Path) -> None:
    """In a dry run, say whether signing WOULD work. Non-fatal, because a dry
    run needs no tools -- but it means --dry-run answers "will this finish?"
    rather than leaving you to find out after the repack."""
    if args.no_sign:
        return
    try:
        signer = resolve_signer(args.signer, src)
    except SystemExit:
        if args.signer:
            raise  # an explicit --signer that does not resolve is a typo
        print("[!] no signer found: a real run would stop before writing anything.")
        print("    Supply one (see --help) or use --no-sign.")
        return
    print(f"[*] signer: {signer}")


def preflight_signing(args, src: Path, fallback_dir: Path):
    """Resolve the signing tools and the keystore path BEFORE the slow repack.
    Without this, a missing JDK or build-tools surfaces only after minutes of
    work, and a keystore is generated for a run that cannot finish."""
    if args.no_sign:
        return None, None
    signer = resolve_signer(args.signer, src)
    print(f"[*] signer: {signer}")
    keystore = Path(args.keystore) if args.keystore else pick_keystore(src, fallback_dir)
    if not keystore.exists() and not shutil.which("keytool"):
        raise SystemExit(
            f"[!] no keystore at {keystore}, and keytool not found. Install a JDK,\n"
            "    or supply your own with --keystore, or skip signing with --no-sign."
        )
    return signer, keystore


def ensure_keystore(path: Path, password: str, alias: str = KEY_ALIAS) -> None:
    if path.exists():
        return
    keytool = shutil.which("keytool")
    if not keytool:
        raise SystemExit(
            "[!] no keystore and keytool not found. Install a JDK, or supply\n"
            "    your own with --keystore, or skip signing with --no-sign."
        )
    print(f"[*] generating throwaway keystore at {path}")
    print("    KEEP THIS FILE: signing a later patch with the same key lets it")
    print("    install over this one without wiping your data.")
    env = dict(os.environ, MORTY_KS_PASS=password)
    subprocess.run(
        [
            keytool, "-genkeypair", "-noprompt",
            "-keystore", str(path),
            "-alias", alias,
            "-keyalg", "RSA", "-keysize", "2048",
            "-validity", "10000",
            "-dname", "CN=Pocket Mortys patch, O=local, C=US",
            # passwords come from the environment, not argv: anything on a
            # command line is visible to other processes.
            "-storepass:env", "MORTY_KS_PASS",
            "-keypass:env", "MORTY_KS_PASS",
        ],
        check=True, env=env,
    )


def sign(apk: Path, keystore: Path, password: str, alias: str, min_sdk: int | None,
         signer: Signer) -> None:
    """Sign ONE apk in place.  Callers hand every split the same keystore and
    alias, because Android refuses a set signed with different keys."""
    env = dict(os.environ, MORTY_KS_PASS=password)
    print(f"[*] signing {apk.name}")

    if signer.kind == "uber":
        if min_sdk is not None:
            print("    note: uber-apk-signer works the min-sdk out itself; "
                  "--min-sdk-version is ignored")
        # Two deliberate choices here:
        #  * the passwords go on the command line because uber-apk-signer has
        #    no environment form -- so they are visible to other processes on
        #    this machine.  Tolerable only for a local throwaway key; the
        #    apksigner backend uses env: instead.
        #  * --skipZipAlign keeps the alignment repack() already did. Plain
        #    zipalign redoes it at 4 bytes, which would undo the 16 KiB page
        #    alignment newer Android wants for STORED native libs.
        subprocess.run(
            signer.prefix + [
                "-a", str(apk),
                "--ks", str(keystore), "--ksAlias", alias,
                "--ksPass", password, "--ksKeyPass", password,
                "--overwrite", "--allowResign", "--skipZipAlign",
            ],
            check=True, env=env,
        )
        return  # it verifies on its own

    cmd = signer.prefix + [
        "sign",
        "--ks", str(keystore),
        "--ks-key-alias", alias,
        "--ks-pass", "env:MORTY_KS_PASS",
        "--key-pass", "env:MORTY_KS_PASS",
        "--v1-signing-enabled", "true",
        "--v2-signing-enabled", "true",
        "--v3-signing-enabled", "true",
    ]
    if min_sdk is not None:
        cmd += ["--min-sdk-version", str(min_sdk)]
    cmd.append(str(apk))
    subprocess.run(cmd, check=True, env=env)
    subprocess.run(signer.prefix + ["verify", str(apk)], check=True)


# --------------------------------------------------------------------------
# scanning
# --------------------------------------------------------------------------

def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def confirm(question: str, assume_yes: bool) -> bool:
    if assume_yes:
        return True
    try:
        return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")
    except EOFError:
        return False


def describe_and_select(report: dict, buf: bytes, args) -> list[int]:
    """Print what was found and decide which offsets to patch."""
    name, old = report["name"], report["old"]
    if report["metadata_version"] is not None:
        print(f"    IL2CPP metadata version {report['metadata_version']}")
    if report["already_patched"]:
        print(f"    note: {len(report['already_patched'])} occurrence(s) of the fixed "
              f"spelling already present")

    verified = sorted(report["verified"])
    unverified = [o for o in report["offsets"] if o not in report["verified"]]

    for off in report["offsets"]:
        tag = "verified string literal" if off in report["verified"] else "raw byte match"
        print(f"    0x{off:08X}  {tag}")
        print(context(buf, off, len(old)))

    if verified and not args.all:
        if unverified:
            print(f"    skipping {len(unverified)} unverified match(es); use --all to include them")
        return verified

    if not verified:
        print("    [!] could not confirm any match against the file's own structure.")
        print("        The metadata may be encrypted, or this is a native binary where")
        print("        there is nothing to check against. Read the context above.")
        if not confirm(f"    patch {len(report['offsets'])} raw match(es) in {name}?", args.yes):
            print(f"    skipping {name}")
            return []
    return list(report["offsets"])


def scan_zip(zf: zipfile.ZipFile, args):
    """Find and prepare patches inside one APK.
    Returns (replacements, patched, already_patched_names)."""
    names = zf.namelist()
    if args.scan_all:
        targets = [n for n in names if not n.endswith("/")]
    else:
        targets = [n for n in names if any(p.search(n) for p in TARGET_PATTERNS)]

    replacements: dict[str, bytes] = {}
    patched: dict = {}
    already: list[str] = []
    for name in targets:
        data = zf.read(name)
        report = analyse(name, data)
        if not report["offsets"]:
            if report["already_patched"]:
                already.append(name)
            continue
        print(f"[*] {name}")
        offsets = describe_and_select(report, data, args)
        if not offsets:
            continue
        old, new = report["old"], report["new"]
        buf = bytearray(data)
        for off in offsets:
            buf[off:off + len(old)] = new
        replacements[name] = bytes(buf)
        patched[name] = (offsets, new)
    return replacements, patched, already


def data_side_spelling(zf: zipfile.ZipFile) -> str | None:
    """Which spelling the GAME DATA uses, read out of the asset bundles.

    Returns "defencebase", "defensebase", "both", or None when neither spelling
    is visible -- an internally compressed bundle, or data shipped in an OBB.

    MortyInfo.json lives in a hash-named Unity bundle under assets/bin/Data, so
    those entries are read first and the walk stops at the first hit."""
    names = [
        n for n in zf.namelist()
        if not n.endswith("/") and not any(p.search(n) for p in TARGET_PATTERNS)
    ]
    names.sort(key=lambda n: (not n.startswith("assets/bin/Data/"), n))
    for name in names:
        try:
            data = zf.read(name)
        except Exception:
            continue  # one unreadable entry is no reason to abandon the check
        old, new = OLD in data, NEW in data
        if old and new:
            return "both"
        if new:
            return NEW.decode()
        if old:
            return OLD.decode()
    return None


def report_data_side(spelling: str | None, args) -> None:
    if args.skip_data_check:
        print("[*] data-side check skipped (--skip-data-check)")
    elif spelling is None:
        print("[!] neither spelling found in the game data: the bundle may be")
        print("    internally compressed, or MortyInfo.json may live in an OBB.")
        print("    Carrying on, but confirm the JSON key yourself if you can.")
    elif spelling == "both":
        print("[!] the game data holds BOTH spellings, so which key MortyInfo.json")
        print("    actually uses is unclear. Carrying on -- check the result.")
    else:
        print(f"[*] game data spells the key {spelling!r}")


def guard_data_side(spelling: str | None) -> None:
    """Refuse the one case where patching would CREATE the bug."""
    if spelling == OLD.decode():
        raise SystemExit(
            "[!] REFUSING TO PATCH: the game data in this build also spells the key\n"
            f"    {OLD.decode()!r}, so the code and the data already agree and there is\n"
            f"    no bug here. Rewriting the code to {NEW.decode()!r} would CREATE one.\n"
            "    Use --skip-data-check only if you are certain this reading is wrong."
        )


NOTHING_TO_DO = "    Either this build never had the bug, or it is already patched."


def has_play_license_check(zf: zipfile.ZipFile) -> bool:
    # Broader than com/pairip/licensecheck on purpose: PairIP also ships
    # VMRunner and other integrity classes that repacking can upset.
    for n in zf.namelist():
        if n.endswith(".dex") and b"com/pairip/" in zf.read(n):
            return True
    return False


LICENSE_NOTICE = (
    "\n[!] NOTICE: this build contains Google's Play licence check (PairIP).\n"
    "    This script fixes the typo only and does not touch that check, so a\n"
    "    copy installed outside Google Play may refuse to start on this\n"
    "    version.  Builds from before that check was added are unaffected."
)


# --------------------------------------------------------------------------
# single APK
# --------------------------------------------------------------------------

def handle_apk(apk: Path, args) -> int:
    print(f"[*] input  {apk}")
    print(f"    sha256 {sha256(apk)}")

    with zipfile.ZipFile(apk) as zf:
        if not args.scan_all and not any(p.search(n) for n in zf.namelist() for p in TARGET_PATTERNS):
            raise SystemExit(
                "[!] no global-metadata.dat, libil2cpp.so or Assembly-CSharp.dll in this APK.\n"
                "    Try --scan-all, or check whether the game data is in an OBB / downloaded bundle."
            )
        data_spelling = None if args.skip_data_check else data_side_spelling(zf)
        replacements, patched, already = scan_zip(zf, args)
        licensed = has_play_license_check(zf)

    report_data_side(data_spelling, args)

    if not replacements:
        if already:
            print(f"[=] nothing to do: the code already asks for {NEW.decode()!r} "
                  f"({', '.join(already)}).")
            print(NOTHING_TO_DO)
            return 0
        raise SystemExit(f"[!] {OLD.decode()!r} not found anywhere scanned. Nothing patched.")

    guard_data_side(data_spelling)

    if args.dry_run:
        print("[*] dry run; nothing written.")
        preview_signer(args, apk)
        if licensed:
            print(LICENSE_NOTICE)
        return 0

    out = Path(args.out) if args.out else apk.with_name(apk.stem + ".patched.apk")
    signer, keystore = preflight_signing(args, apk, out.parent)

    print(f"[*] repacking -> {out}")
    repack(apk, out, replacements, compress_level=args.compress_level)
    verify_repack(out, patched)

    if args.no_sign:
        print("[*] unsigned; sign it before installing.")
    else:
        ensure_keystore(keystore, args.ks_pass, args.ks_alias)
        sign(out, keystore, args.ks_pass, args.ks_alias, args.min_sdk_version, signer)

    print(f"\n[+] done: {out}")
    print(f"    sha256 {sha256(out)}")
    print_install_warning()
    if licensed:
        print(LICENSE_NOTICE)
    return 0


def print_install_warning() -> None:
    print("\n    This is signed with a different key than the original, so Android")
    print("    will refuse to install it over the existing app.  BACK UP YOUR SAVE")
    print("    DATA FIRST, then uninstall, then install this.  (On some older")
    print("    Android versions you must uninstall with `adb uninstall`.)")


# --------------------------------------------------------------------------
# split bundle (.apkm / .apks / .xapk)
# --------------------------------------------------------------------------

def handle_bundle(bundle: Path, args) -> int:
    print(f"[*] bundle {bundle}")
    print(f"    sha256 {sha256(bundle)}")

    outdir = Path(args.out) if args.out else bundle.with_name(bundle.stem + ".patched")
    results: list[tuple[str, Path | None, dict]] = []  # (member, extracted path, patched)
    licensed = False
    any_patched = False
    already_any = False

    with tempfile.TemporaryDirectory(prefix="mortypatch_") as tmp, zipfile.ZipFile(bundle) as bz:
        members = [n for n in bz.namelist() if n.lower().endswith(".apk")]
        if not members:
            raise SystemExit("[!] no .apk files inside this bundle.")
        others = [n for n in bz.namelist() if n.lower().endswith(".obb")]
        if others:
            print(f"[!] bundle carries {len(others)} .obb file(s); they are NOT copied. "
                  "Install them yourself.")

        flat = [Path(m).name for m in members]
        if len(set(flat)) != len(flat):
            raise SystemExit("[!] two APKs in this bundle share a file name; cannot flatten.")

        print(f"[*] {len(members)} APK(s): {', '.join(flat)}")
        extracted: dict[str, Path] = {}
        for m in members:
            dst = Path(tmp) / Path(m).name
            with bz.open(m) as src, open(dst, "wb") as fh:
                shutil.copyfileobj(src, fh, 1 << 20)
            extracted[Path(m).name] = dst

        plans: dict[str, tuple[dict, dict]] = {}
        spellings: list[str | None] = []
        for fname, path in extracted.items():
            with zipfile.ZipFile(path) as zf:
                if not args.skip_data_check:
                    spellings.append(data_side_spelling(zf))
                repl, patched, already = scan_zip(zf, args)
                if has_play_license_check(zf):
                    licensed = True
            if already and not repl:
                already_any = True
            if repl:
                any_patched = True
                plans[fname] = (repl, patched)

        # The data lives in the base APK; the config splits normally say
        # nothing, so one definite answer across the set is the answer.
        seen = {s for s in spellings if s}
        data_spelling = seen.pop() if len(seen) == 1 else ("both" if seen else None)
        report_data_side(data_spelling, args)

        if not any_patched:
            if already_any:
                print(f"[=] nothing to do: the code already asks for {NEW.decode()!r}.")
                print(NOTHING_TO_DO)
                return 0
            raise SystemExit(
                f"[!] {OLD.decode()!r} not found in any APK in this bundle. Nothing patched.")

        guard_data_side(data_spelling)

        if args.dry_run:
            print(f"[*] dry run; would patch: {', '.join(plans)}")
            preview_signer(args, bundle)
            if licensed:
                print(LICENSE_NOTICE)
            return 0

        signer, keystore = preflight_signing(args, bundle, outdir.parent)

        outdir.mkdir(parents=True, exist_ok=True)
        out_files: list[Path] = []
        for fname, path in extracted.items():
            dst = outdir / fname
            # Every split goes through repack, even the ones with nothing to
            # patch.  That strips the original Google signature (apksigner is
            # not guaranteed to clear a previous signer's stale .SF/.RSA) and
            # normalises alignment, so the whole set is consistent.
            repl, patched = plans.get(fname, ({}, {}))
            print(f"[*] repacking {fname}" if repl else f"[*] normalising {fname}")
            repack(path, dst, repl, compress_level=args.compress_level)
            if patched:
                verify_repack(dst, patched)
            out_files.append(dst)

    if args.no_sign:
        print("[*] unsigned. Signatures were stripped from ALL splits; you must sign")
        print("    every one of them with the SAME key or Android rejects the set.")
    else:
        ensure_keystore(keystore, args.ks_pass, args.ks_alias)
        for f in out_files:  # every split, same key, or Android rejects the set
            sign(f, keystore, args.ks_pass, args.ks_alias, args.min_sdk_version, signer)

        apks_path = outdir.parent / (outdir.name + ".apks")
        with zipfile.ZipFile(apks_path, "w", zipfile.ZIP_STORED) as z:
            for f in out_files:
                z.write(f, f.name)
        print(f"[+] wrote {apks_path}  (open with a split-APK installer such as SAI)")

    print(f"\n[+] done: {outdir}")
    quoted = " ".join(f'"{f}"' for f in out_files)
    print("\n    Install from a computer with USB debugging on:")
    print(f"      adb install-multiple {quoted}")
    print("    If that complains about a split, drop the config split for the CPU")
    print("    architecture your phone does not have and retry.")
    print("\n    You do NOT need to merge these into one APK. If you choose to, sign")
    print("    the merged APK AFTERWARDS: merging discards the input signatures.")
    print_install_warning()
    if licensed:
        print(LICENSE_NOTICE)
    return 0


# --------------------------------------------------------------------------
# loose file
# --------------------------------------------------------------------------

def patch_loose_file(path: Path, args) -> int:
    data = path.read_bytes()
    report = analyse(path.name, data)
    if not report["offsets"]:
        if report["already_patched"]:
            print(f"[=] nothing to do: {path.name} already contains {NEW.decode()!r}.")
            print(NOTHING_TO_DO)
            return 0
        raise SystemExit(f"[!] target string not found in {path.name}")
    print("[!] a loose file carries no game data, so the code/data cross-check")
    print(f"    cannot run here. Confirm MortyInfo.json spells the key "
          f"{NEW.decode()!r} yourself.")
    offsets = describe_and_select(report, data, args)
    if not offsets:
        raise SystemExit("[!] nothing to patch.")
    if args.dry_run:
        print("[*] dry run; nothing written.")
        return 0
    buf = bytearray(data)
    old, new = report["old"], report["new"]
    for off in offsets:
        buf[off:off + len(old)] = new
    out = Path(args.out) if args.out else path.with_suffix(path.suffix + ".patched")
    out.write_bytes(bytes(buf))
    print(f"[+] wrote {out}")
    return 0


# --------------------------------------------------------------------------
# entry points
# --------------------------------------------------------------------------

def pick_input() -> Path:
    """Look beside the script, then in the directory it was run from."""
    searched, candidates = [], []
    for folder in dict.fromkeys([Path(__file__).resolve().parent, Path.cwd().resolve()]):
        searched.append(folder)
        candidates = sorted(
            p for p in folder.iterdir()
            if p.suffix.lower() in (".apk",) + BUNDLE_SUFFIXES and ".patched" not in p.name
        )
        if candidates:
            break
    if len(candidates) == 1:
        return candidates[0]
    if not candidates:
        where = " or ".join(str(f) for f in searched)
        raise SystemExit(f"[!] no .apk / .apkm / .apks / .xapk found in {where}.\n"
                         "    Put the game file next to this script, or pass --apk FILE.")
    listing = "\n".join(f"      {c.name}" for c in candidates)
    raise SystemExit(f"[!] several candidate files found; pick one with --apk:\n{listing}")


def main() -> int:
    ap = argparse.ArgumentParser(description="Fix the defensebase/defencebase typo in Pocket Mortys.")
    ap.add_argument("--apk", type=Path, help="APK or split bundle to patch (default: the one beside this script)")
    ap.add_argument("--file", type=Path, help="patch a loose file instead of an APK")
    ap.add_argument("--out", help="output path (a folder, for bundles)")
    ap.add_argument("--dry-run", action="store_true", help="report findings, write nothing")
    ap.add_argument("--no-sign", action="store_true", help="repack but do not sign")
    ap.add_argument("--scan-all", action="store_true", help="scan every APK entry, not just the usual suspects")
    ap.add_argument("--all", action="store_true", help="patch unverified raw byte matches too")
    ap.add_argument("--skip-data-check", action="store_true",
                    help="skip reading the game data to confirm it spells the key 'defencebase'")
    ap.add_argument("--compress-level", type=int, default=DEFAULT_COMPRESS_LEVEL,
                    choices=range(10), metavar="0-9",
                    help=f"deflate level for the repack (default: {DEFAULT_COMPRESS_LEVEL})")
    ap.add_argument("--yes", "-y", action="store_true", help="do not prompt")
    ap.add_argument("--keystore", type=Path,
                    help="keystore to sign with (default: mortypatch.jks beside the input)")
    ap.add_argument("--signer",
                    help="path to apksigner, apksigner.jar or uber-apk-signer*.jar "
                         "(default: look on PATH, under ANDROID_HOME, then beside "
                         "the script / APK / cwd)")
    ap.add_argument("--ks-pass", default="mortypatch", help="keystore password (local throwaway key)")
    ap.add_argument("--ks-alias", default=KEY_ALIAS, help="key alias")
    ap.add_argument("--min-sdk-version", type=int, help="passed to apksigner if it cannot work it out")
    ap.add_argument("--pause", action="store_true", help="wait for Enter before exiting")
    ap.add_argument("--no-pause", action="store_true", help="never wait for Enter before exiting")
    args = ap.parse_args()

    if args.file:
        return patch_loose_file(args.file, args)

    target = args.apk or pick_input()
    if not target.is_file():
        raise SystemExit(f"[!] not a file: {target}")
    if not zipfile.is_zipfile(target):
        raise SystemExit(f"[!] {target.name} is not a zip/APK file (damaged download?).")

    if target.suffix.lower() in BUNDLE_SUFFIXES:
        return handle_bundle(target, args)
    return handle_apk(target, args)


def should_pause(argv: list[str]) -> bool:
    """Keep the window open when launched by double-click, so errors can be
    read.  A double-click passes no arguments; on Windows we also check that
    the console belongs to this process alone."""
    if "--no-pause" in argv:
        return False
    if "--pause" in argv or len(argv) <= 1:
        return True
    if os.name == "nt":
        try:
            import ctypes
            pids = (ctypes.c_uint * 4)()
            return ctypes.windll.kernel32.GetConsoleProcessList(pids, 4) <= 2
        except Exception:
            return False
    return False


def wait_for_enter() -> None:
    if not sys.stdin or not sys.stdin.isatty():
        return
    try:
        input("\nPress Enter to close this window...")
    except (EOFError, KeyboardInterrupt):
        pass


def entry() -> int:
    pause = should_pause(sys.argv)
    code = 0
    try:
        code = main() or 0
    except SystemExit as exc:
        if isinstance(exc.code, str):
            # stdout is block-buffered when redirected while stderr is not, so
            # without this flush the error prints above the findings it refers to.
            sys.stdout.flush()
            print(exc.code, file=sys.stderr)
            code = 1
        else:
            code = exc.code or 0
    except KeyboardInterrupt:
        print("\n[!] cancelled.", file=sys.stderr)
        code = 130
    except subprocess.CalledProcessError as exc:
        print(f"\n[!] a helper program failed (exit {exc.returncode}): {' '.join(map(str, exc.cmd))}",
              file=sys.stderr)
        code = 1
    except Exception:
        print("\n[!] unexpected error. This is a bug; the details are below.\n", file=sys.stderr)
        traceback.print_exc()
        code = 1
    sys.stdout.flush()
    sys.stderr.flush()
    if pause:
        wait_for_enter()
    return code


if __name__ == "__main__":
    sys.exit(entry())
