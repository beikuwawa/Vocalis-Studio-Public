# Rebuilding the standalone FFmpeg utilities for Vocalis Studio on Windows x64

The application runs ffmpeg.exe and ffprobe.exe as separate command-line
programs. These instructions apply to those two programs only. This build uses
the upstream FFmpeg 9.0.2 source and zlib 1.4. It uses no Gyan binary and does
not include libx264, LAME, libass, OpenSSL or other external codec libraries.
No network protocol or GPU acceleration is enabled. Operating system libraries
and the Microsoft dynamic C runtime are supplied by Windows and/or the
Microsoft Visual C++ Redistributable. For details of included codecs and
filters run ffmpeg.exe -decoders, -encoders, -filters and -buildconf.

## Corresponding source and notices

* FFmpeg 9.0.2, LGPL-2.1-or-later. The exact source archive is provided one
  directory above as FFmpeg-946fcce07b.tar.gz. The upstream source revision is
  https://github.com/FFmpeg/FFmpeg/commit/946fcce07b6dcd0331c8cc609192aeff5e1924f8
  and the archive SHA-256 is
  86f82e82456005881d1b97e9ce02f8a40bf2d181c8c958f8ae736886fdba2a34.
  See COPYING.LGPLv2.1, FFmpeg-LICENSE.md and the source tree for per-file
  notices. This software is based in part on the work of the Independent JPEG
  Group. IJG files were not changed for this build.
* zlib 1.4, distributed under the zlib license. The original archive is
  zlib-1.4.tar.gz, from https://zlib.net/zlib-1.4.tar.gz, SHA-256
  02dd159783677a749c04adbdd02b55b8a2bcc7e054f51b76b549199a916ad584.
  See zlib-LICENSE.txt. The unmodified static zlib build supplies compression,
  including support for PNG thumbnails.
* Build adaptation by the Vocalis Studio team, 2026-12-21. localized.sed
  generates configure-local from upstream configure for localized Visual C++
  command lines. It recognizes a localized version banner and identifies
  FFmpeg's mslink wrapper by its name. No changes to FFmpeg audio or video
  processing code or to zlib are applied. All the build scripts in this
  directory may be used, modified and redistributed under LGPL-2.1-or-later.

## Build instructions

Tested with VS 2022 Build Tools, MSVC 19.44.35213 for x64, Windows SDK
10.0.26100.0, Git for Windows 2.56.0.windows.4 with Bash and core shell tools,
PowerShell and tar.exe with zstd support. Use a short, fresh ASCII build path
without spaces. Git for Windows must have its MSYS2 runtime and shell tools
installed. No tool needs to be installed into the system MSYS directory.

The following build-only programs are prerequisites, not runtime components.
Supply these two unmodified packages from the official MSYS2 repository, in
a folder named BuildTools next to prepare.ps1 or specify -BuildTools PATH.

* https://repo.msys2.org/msys/x86_64/make-4.4.1-3-x86_64.pkg.tar.zst
* https://repo.msys2.org/msys/x86_64/coreutils-9.0-1-x86_64.pkg.tar.zst

In PowerShell, from the directory containing prepare.ps1, run

    .\prepare.ps1 -Destination .\build
    .\build\rebuild.cmd

prepare.ps1 performs no downloads. It checks the SHA-256 of both source
archives and the MSYS2 packages, then extracts into the new build directory.
The two MSYS2 package hashes are from https://repo.msys2.org/msys/x86_64/msys.db.
To supply sources explicitly, pass -FfmpegSource PATH and -ZlibSource PATH.
To use a non-default compiler or Git installation, set VSVC to the path of
vcvars64.bat and GITUSR to the directory containing Git's usr\bin\sh.exe.
JOBS controls the make job count (default 16). All compiler environment changes
are scoped to rebuild.cmd. Run from a clean destination for a new configuration.

MSVC /experimental:deterministic and /pathmap map the FFmpeg source
directory prefix to an empty string so that diagnostic source names
are relative and do not include the local build directory.

See rebuild.cmd for the full nmake, configure and GNU make invocations. The
two final utilities are build\src\ffmpeg.exe and build\src\ffprobe.exe.
Use the provided scripts to reproduce the build with the supplied sources.
To rebuild with your own source changes, edit build\src or build\zlib after
preparation and before running rebuild.cmd. No bit-identical output is claimed
across different compilers, locales or link timestamps.
