# OpenHATOS package repositories

Cloudflare R2 bucket `packages-openhatos-org` serves
`https://packages.openhatos.org` through its R2 custom domain.
The package manager repositories have separate paths.

| Format | Repository | Initial target |
|--------|------------|----------------|
| RPM/DNF | `/rpm/fedora/$releasever/$basearch/` | Fedora 45 x86-64 |
| APT/DEB | `/apt/` | Debian 13 `trixie` and Ubuntu 24.04 `noble`, amd64 |

The public key is `/openhatos-archive.asc`. Check its fingerprint before
installation. The fingerprint for the OpenHATOS Package Archive is
`D868 16CF 09D1 AE2A EBC8 C61D E559 1D17 7C8F BF48`.

## Configure a client

### Fedora

Install [the DNF configuration](https://packages.openhatos.org/openhatos.repo)
in `/etc/yum.repos.d/openhatos.repo`. The configuration requires package
and repository signatures. Compare the key fingerprint shown by DNF
before accepting the key. Then run `sudo dnf makecache --repo=openhatos`.

### Debian or Ubuntu

Download [the key](https://packages.openhatos.org/openhatos-archive.asc).
Use `gpg --show-keys --fingerprint openhatos-archive.asc` to compare its
fingerprint. Install it as `/etc/apt/keyrings/openhatos-archive.asc`,
readable by the `_apt` user. Install the source file for your system in
`/etc/apt/sources.list.d/`, then run `sudo apt-get update`.

- [Debian 13 source](https://packages.openhatos.org/openhatos-trixie.sources)
- [Ubuntu 24.04 source](https://packages.openhatos.org/openhatos-noble.sources)

## Publish a package

Use a workstation with Python 3, GnuPG and an authenticated Wrangler
session with access to the R2 bucket. Fedora publication also needs
`rpm-sign` and `createrepo_c`. APT publication needs `dpkg-deb`.
The signer is the private counterpart of the public key above.
The initial signer lives in the maintainer's local GnuPG keyring.
Its passphrase is in the desktop Secret Service under
`project=openhatos purpose=package-signing`. Keep a secure recovery copy
of the signing key and its revocation certificate.

Run these commands from the root of this repository. Supply a Fedora
release and architecture, or an APT suite. Repeat `--file` to publish
multiple packages in one operation.

```bash
python3 packages/publish.py rpm 45 x86_64 --file /path/to/package.fc45.x86_64.rpm
python3 packages/publish.py apt trixie --file /path/to/package_amd64.deb
python3 packages/publish.py apt noble --file /path/to/package_amd64.deb
```

Use `--arch` on the APT command to include another architecture.
Include each architecture that the suite already supports. Omit
`--file` to create an empty repository or refresh its signed metadata.

GnuPG can use its normal pinentry. For a noninteractive run on the
initial signing workstation, use a private passphrase file in the
runtime directory and delete it when the command ends.

```bash
umask 077
passphrase=$(mktemp "${XDG_RUNTIME_DIR:-/tmp}/openhatos-signing.XXXXXXXX")
trap 'unlink "$passphrase"' EXIT
secret-tool lookup project openhatos purpose package-signing > "$passphrase"
OPENHATOS_SIGNING_PASSPHRASE_FILE="$passphrase" \
  python3 packages/publish.py rpm 45 x86_64 --file /path/to/package.fc45.x86_64.rpm
```

The publisher reads and verifies the current R2 index before it adds
packages. It uploads packages and checksum-addressed metadata before
the signed index. Keep published versions immutable, and run only one
publisher at a time across workstations. A local lock prevents two
runs on the same workstation. The publisher checks for an intervening
index change before it activates the new index.

The initial repositories have signed empty indexes. Publish installable
builds for each target as part of its release process.
