# Install GnuCOBOL

The `lu mock` commands that compile and run COBOL (`run`, `init`, `debug`, `mutate`, `job`, `app run`) need GnuCOBOL 3.2 or later. On Linux (x64 and arm64) and Windows, one command gets it:

```bash
lu mock setup
```

It downloads GnuCOBOL 3.2 for your machine (about 2 MB on Linux) into Lucille's own folder, checks it against the SHA-256 pinned in this Lucille release, and needs no admin rights. The first command that needs a compiler does the same by itself, so a cloud agent or a CI job can go straight to `lu mock run`. On Linux the only other thing needed is a C compiler (`gcc`), which cobc calls; the Windows download carries its own. Then check:

```bash
lu mock setup --check
```

A GnuCOBOL 3.2 or later that is already on your PATH wins over the download, and nothing is downloaded. macOS has no download: use Homebrew (below). The trees come from the [`gnucobol-3.2-1` release](https://github.com/samdion1994/Lucille/releases/tag/gnucobol-3.2-1), which also carries the GnuCOBOL source they were built from.

Everything else in Lucille (parsing, analysis, `lu scan`, `lu mock lint`) works without GnuCOBOL.

The sections below are for installing a GnuCOBOL of your own instead.

[Back to the COBOL unit tests (`lu mock`) index](README.md) · [All commands](../README.md)

## Windows

Install the **GnuCOBOL 4.0 All-in-One for Windows** from SuperBOL:

<https://superbol.eu/en/resources/windows-aio-40/>

It is one `.msi` that carries GnuCOBOL 4.0, its C compiler (MinGW gcc) and gdb, and it adds `cobc` to your PATH. Open a new terminal afterwards. Lucille also looks in the folder the installer uses (`%LOCALAPPDATA%\Programs\GnuCOBOL 4.0`), so a terminal or an editor that was already open finds it too.

Two things to know about this build:

- SuperBOL labels it alpha: it is a snapshot of GnuCOBOL's 4.0 development line.
- It has no `gcov`, so `lu mock run --coverage` cannot report line coverage with it. Tests, mocks and the debugger do not need `gcov`. If you need coverage on Windows, the GnuCOBOL 3.2 that `lu mock setup` downloads has `gcov` (to use it while 4.0 is on PATH, point `LUCILLE_MOCK_GNUCOBOL_HOME` at it; `lu mock setup --check` shows where it is), and SuperBOL's [GnuCOBOL 3.2 All-in-One](https://superbol.eu/en/resources/windows-aio-32/) lists `gcov` in its changes; Lucille has not been run with that installer.

## macOS

```bash
brew install gnucobol
xcode-select --install   # once, for the C compiler
```

## Linux

Use your distribution's package when it is 3.2 or later, with gcc:

```bash
sudo apt install gnucobol3 gcc     # Debian 13 or later
sudo dnf install gnucobol gcc      # Fedora
cobc --version                     # must say 3.2 or later
```

Ubuntu 24.04 and Debian 12 ship GnuCOBOL 3.1.2, which Lucille refuses (it differs in dialect support and coverage output). There, `lu mock setup` is the easy way; to install 3.2 system-wide instead, build it from source, about three minutes:

```bash
sudo apt update
sudo apt install gcc make libgmp-dev libdb-dev libncurses-dev libxml2-dev libjson-c-dev
curl -L -o gnucobol-3.2.tar.xz https://sourceforge.net/projects/gnucobol/files/gnucobol/3.2/gnucobol-3.2.tar.xz/download
tar xf gnucobol-3.2.tar.xz
cd gnucobol-3.2
./configure
make -j8
sudo make install
sudo ldconfig
```

That installs `cobc` in `/usr/local/bin`, ahead of an older packaged one.

## Docker instead

With Docker running, Lucille can compile inside a container it builds itself, on any platform:

```bash
export LUCILLE_MOCK_TOOLCHAIN=docker    # PowerShell: $env:LUCILLE_MOCK_TOOLCHAIN = "docker"
lu mock setup
```

When there is no GnuCOBOL on the machine but a `docker` program is, Lucille picks the container by itself.

## A GnuCOBOL somewhere else

Point `LUCILLE_MOCK_GNUCOBOL_HOME` at a GnuCOBOL folder (the one that holds `bin/cobc`) to use it whatever is on PATH.

## What Lucille accepts

A GnuCOBOL 3.2 or later release. An older one, or a pre-release whose version carries a `-` suffix (`3.2-dev`, `4.0-early-dev`, which is what Debian's `gnucobol4` package is), is ignored, and `lu mock setup --check` says which `cobc` it found and why it was not used.
