#!/usr/bin/env python3
"""Publish signed OpenHATOS package repositories to their R2 custom domain."""

import argparse
import email.utils
import fcntl
import gzip
import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import tempfile
from xml.etree import ElementTree

BUCKET = "packages-openhatos-org"
FINGERPRINT = "D86816CF09D1AE2AEBC8C61DE5591D177C8FBF48"
CONFIG_DIR = Path(__file__).resolve().parent
PUBLIC_KEY = CONFIG_DIR / "openhatos-archive.asc"
IMMUTABLE = "public, max-age=31536000, immutable"
MUTABLE = "no-cache, max-age=0, must-revalidate"


def run(*args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def download(key, optional=False):
    result = subprocess.run(
        ["wrangler", "r2", "object", "get", f"{BUCKET}/{key}", "--remote",
         "--config", CONFIG_DIR / "wrangler.jsonc", "--pipe"],
        capture_output=True, check=False)
    if result.returncode == 0:
        return result.stdout
    if optional and b"The specified key does not exist." in result.stderr:
        return None
    raise RuntimeError(f"Could not read R2 object {key}: {result.stderr.decode().strip()}")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def verified_download(key, checksum):
    data = download(key)
    if digest(data) != checksum:
        raise ValueError(f"Checksum mismatch for {key}")
    return data


def upload(key, path, *, mutable=False, content_type="application/octet-stream"):
    run("wrangler", "r2", "object", "put", f"{BUCKET}/{key}", "--remote",
        "--config", CONFIG_DIR / "wrangler.jsonc", "--file", path, "--cache-control", MUTABLE if mutable else IMMUTABLE,
        "--content-type", content_type)


def sign(source, output, *, clear=False):
    args = ["gpg", "--batch", "--yes", "--local-user", FINGERPRINT]
    passphrase_file = os.environ.get("OPENHATOS_SIGNING_PASSPHRASE_FILE")
    if passphrase_file:
        args += ["--pinentry-mode", "loopback", "--passphrase-file", passphrase_file]
    run(*args, "--output", output, "--clearsign" if clear else "--detach-sign",
        "--armor", source)


def verify_unchanged(key, baseline):
    if download(key, optional=True) != baseline:
        raise ValueError(f"{key} changed during publication. Retry against the new index.")


def repo_path(path, directory):
    value = PurePosixPath(path)
    if (value.is_absolute() or ".." in value.parts or
            not value.parts or value.parts[0] != directory):
        raise ValueError(f"Invalid repository path: {path}")
    return value.as_posix()


def publish_rpm(work, keyring, release, arch, files):
    prefix = f"rpm/fedora/{release}/{arch}"
    index = f"{prefix}/repodata/repomd.xml"
    baseline = download(index, optional=True)
    packages = work / "Packages"
    packages.mkdir()
    previous_sig = work / "previous.asc"
    if baseline is not None:
        (work / "previous.xml").write_bytes(baseline)
        previous_sig.write_bytes(download(index + ".asc"))
        run("gpgv", "--keyring", keyring, previous_sig, work / "previous.xml")
        primary = next(entry for entry in ElementTree.fromstring(baseline)
                       if entry.get("type") == "primary")
        href = repo_path(primary.find("{*}location").get("href"), "repodata")
        metadata = verified_download(f"{prefix}/{href}", primary.findtext("{*}checksum"))
        for package in ElementTree.fromstring(gzip.decompress(metadata)):
            path = repo_path(package.find("{*}location").get("href"), "Packages")
            data = verified_download(f"{prefix}/{path}", package.findtext("{*}checksum"))
            target = work / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)

    rpmdb = work / "rpmdb"
    rpmdb.mkdir()
    if files:
        run("rpmkeys", "--dbpath", rpmdb, "--import", PUBLIC_KEY)
    new = []
    for artifact in files:
        name, version, package_release, package_arch = run(
            "rpm", "-qp", "--queryformat", "%{NAME}\n%{VERSION}\n%{RELEASE}\n%{ARCH}",
            artifact, capture_output=True, text=True).stdout.splitlines()
        if package_arch not in (arch, "noarch") or not re.search(
                rf"(?:^|\.)fc{release}(?:\.|$)", package_release):
            raise ValueError(f"{artifact.name} does not target Fedora {release} {arch}")
        filename = f"{name}-{version}-{package_release}.{package_arch}.rpm"
        if not re.fullmatch(r"[a-zA-Z0-9._+~^-]+", filename):
            raise ValueError(f"Invalid RPM filename: {filename}")
        target = packages / filename
        if target.exists():
            raise ValueError(f"{filename} is already published. Increase the RPM release.")
        shutil.copyfile(artifact, target)
        sign_args = ["rpmsign", "--resign", "--key-id", FINGERPRINT]
        passphrase_file = os.environ.get("OPENHATOS_SIGNING_PASSPHRASE_FILE")
        if passphrase_file:
            if not re.fullmatch(r"/[a-zA-Z0-9/._-]+", passphrase_file):
                raise ValueError("Use an absolute passphrase path without spaces or shell characters")
            sign_args += ["--define", "_gpg_sign_cmd_extra_args "
                          f"--pinentry-mode loopback --passphrase-file {passphrase_file}"]
        run(*sign_args, target)
        run("rpmkeys", "--dbpath", rpmdb, "--checksig", target)
        new.append(target)

    run("createrepo_c", "--checksum", "sha256", "--general-compress-type", "gz", work)
    repodata = work / "repodata"
    manifest = repodata / "repomd.xml"
    sig = repodata / "repomd.xml.asc"
    sign(manifest, sig)
    run("gpgv", "--keyring", keyring, sig, manifest)
    for package in new:
        upload(f"{prefix}/Packages/{package.name}", package)
    for metadata in repodata.iterdir():
        if metadata not in (manifest, sig):
            upload(f"{prefix}/repodata/{metadata.name}", metadata)
    verify_unchanged(index, baseline)
    try:
        upload(index + ".asc", sig, mutable=True, content_type="application/pgp-signature")
        upload(index, manifest, mutable=True, content_type="application/xml")
    except subprocess.CalledProcessError:
        if baseline is not None and download(index, optional=True) == baseline:
            upload(index + ".asc", previous_sig, mutable=True,
                   content_type="application/pgp-signature")
        raise
    if download(index) != manifest.read_bytes() or download(index + ".asc") != sig.read_bytes():
        raise ValueError("Stored RPM metadata does not match the signed publication")


def apt_checksums(release):
    in_sha256 = False
    checksums = {}
    for line in release.splitlines():
        if line and not line.startswith(" "):
            in_sha256 = line == "SHA256:"
        elif in_sha256 and line.strip():
            checksum, size, name = line.split()
            checksums[name] = (checksum, int(size))
    return checksums


def publish_apt(work, keyring, suite, architectures, files):
    prefix = f"apt/dists/{suite}"
    index = f"{prefix}/InRelease"
    baseline = download(index, optional=True)
    lists = {arch: [] for arch in architectures}
    if baseline is not None:
        (work / "previous.asc").write_bytes(baseline)
        previous = run("gpgv", "--keyring", keyring, "--output", "-",
                       work / "previous.asc", stdout=subprocess.PIPE, text=True).stdout
        old_arches = next(line.split()[1:] for line in previous.splitlines()
                          if line.startswith("Architectures:"))
        if not set(old_arches) <= lists.keys():
            raise ValueError("Include every architecture already in the published suite")
        checksums = apt_checksums(previous)
        for arch in old_arches:
            directory = f"main/binary-{arch}"
            checksum, _ = checksums[f"{directory}/Packages.gz"]
            data = verified_download(f"{prefix}/{directory}/by-hash/SHA256/{checksum}", checksum)
            lists[arch] = list(filter(None, gzip.decompress(data).decode().strip().split("\n\n")))
        for arch in lists.keys() - set(old_arches):
            lists[arch] = [entry for entry in lists[old_arches[0]]
                           if "Architecture: all" in entry.splitlines()]

    new = {}
    for artifact in files:
        control = run("dpkg-deb", "--field", artifact, capture_output=True, text=True).stdout
        fields = dict(line.split(": ", 1) for line in control.splitlines()
                      if line and not line[0].isspace() and ": " in line)
        if fields.keys() & {"Filename", "Size", "MD5sum", "SHA1", "SHA256", "SHA512"}:
            raise ValueError(f"{artifact} contains reserved APT index fields")
        name, version, arch = (fields[key] for key in ("Package", "Version", "Architecture"))
        if not re.fullmatch(r"[a-z0-9][a-z0-9+.-]+", name) or not re.fullmatch(
                r"[0-9][A-Za-z0-9.+:~-]*", version):
            raise ValueError(f"Invalid package name or version in {artifact}")
        if arch != "all" and arch not in lists:
            raise ValueError(f"{artifact} does not target one of {architectures}")
        path = f"pool/{suite}/main/{name}/{name}_{version.replace(':', '_')}_{arch}.deb"
        if path in new or any(f"Filename: {path}" in stanza.splitlines()
                              for entries in lists.values() for stanza in entries):
            raise ValueError(f"{path} is already published. Increase the Debian version.")
        data = artifact.read_bytes()
        stanza = control.rstrip() + f"\nFilename: {path}\nSize: {len(data)}\nSHA256: {digest(data)}"
        for target_arch in (architectures if arch == "all" else [arch]):
            lists[target_arch].append(stanza)
        new[path] = artifact

    metadata = {}
    for arch, entries in lists.items():
        directory = f"main/binary-{arch}"
        index_data = "\n\n".join(filter(None, entries))
        if index_data:
            index_data += "\n\n"
        plain = work / f"Packages-{arch}"
        plain.write_bytes(index_data.encode())
        compressed = work / f"Packages-{arch}.gz"
        compressed.write_bytes(gzip.compress(plain.read_bytes(), mtime=0))
        metadata[f"{directory}/Packages"] = plain
        metadata[f"{directory}/Packages.gz"] = compressed
    release_path = work / "Release"
    release_path.write_text(
        f"Origin: OpenHATOS\nLabel: OpenHATOS\nSuite: {suite}\nCodename: {suite}\n"
        f"Date: {email.utils.formatdate(usegmt=True)}\n"
        f"Architectures: {' '.join(architectures)}\nComponents: main\nAcquire-By-Hash: yes\n"
        "Description: OpenHATOS packages\nSHA256:\n"
        + "".join(f" {digest(path.read_bytes())} {path.stat().st_size:16d} {name}\n"
                  for name, path in metadata.items()))
    signed = work / "InRelease"
    sign(release_path, signed, clear=True)
    run("gpgv", "--keyring", keyring, signed)
    for path, artifact in new.items():
        upload(f"apt/{path}", artifact, content_type="application/vnd.debian.binary-package")
    for name, path in metadata.items():
        by_hash = f"{name.rsplit('/', 1)[0]}/by-hash/SHA256/{digest(path.read_bytes())}"
        content_type = "application/gzip" if name.endswith(".gz") else "text/plain"
        upload(f"{prefix}/{by_hash}", path, content_type=content_type)
        upload(f"{prefix}/{name}", path, mutable=True, content_type=content_type)
    verify_unchanged(index, baseline)
    upload(index, signed, mutable=True, content_type="text/plain")
    if download(index) != signed.read_bytes():
        raise ValueError("Stored APT metadata does not match the signed publication")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="format", required=True)
    rpm = commands.add_parser("rpm")
    rpm.add_argument("release", type=int)
    rpm.add_argument("architecture", choices=("x86_64", "aarch64"))
    apt = commands.add_parser("apt")
    apt.add_argument("suite", choices=("trixie", "noble"))
    apt.add_argument("--arch", dest="architectures", choices=("amd64", "arm64"),
                     action="append")
    for command in (rpm, apt):
        command.add_argument("--file", type=Path, action="append", default=[])
    args = parser.parse_args()
    if any(not path.is_file() for path in args.file):
        parser.error("All --file arguments must be regular files")
    lock_dir = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state"))
    lock_dir = lock_dir / "openhatos-packages"
    lock_dir.mkdir(parents=True, exist_ok=True)
    with (lock_dir / "publish.lock").open("a") as lock, tempfile.TemporaryDirectory() as tmp:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        work = Path(tmp)
        keyring = work / "archive.gpg"
        run("gpg", "--batch", "--dearmor", "--output", keyring, PUBLIC_KEY)
        if args.format == "rpm":
            publish_rpm(work, keyring, args.release, args.architecture, args.file)
        else:
            architectures = list(dict.fromkeys(args.architectures or ["amd64"]))
            publish_apt(work, keyring, args.suite, architectures, args.file)


if __name__ == "__main__":
    main()
