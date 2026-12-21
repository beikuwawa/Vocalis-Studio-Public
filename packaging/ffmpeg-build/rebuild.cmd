@echo off
setlocal
cd /d "%~dp0"
set "TEMP=%CD%"
set "TMP=%CD%"
if not defined VSVC set "VSVC=C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools\VC\Auxiliary\Build\vcvars64.bat"
call "%VSVC%" >nul || exit /b 1
set "VSLANG=1033"
set "CL="
if not defined GITUSR set "GITUSR=C:\Program Files\Git\usr\bin"
if not exist zlib\zlib.lib (
  pushd zlib
  nmake -nologo -f win32\Makefile.msc zlib.lib "CFLAGS=-nologo -MD -W3 -O2 -Oy- -DNDEBUG" || exit /b 1
  popd
)
set "INCLUDE=%CD%\zlib;%INCLUDE%"
set "LIB=%CD%\zlib;%LIB%"
set "PATH=%CD%\usr\bin;%GITUSR%;%PATH%"
set "revision=9.0.2"
set "GIT_CEILING_DIRECTORIES=%CD%"
set "LC_ALL=C"
set "LANG=C"
set "HOME=%CD%"
if not defined JOBS set JOBS=16
cd src
set "_CL_=/experimental:deterministic /pathmap:%CD%\="
if not exist ffbuild\config.mak (
  sed.exe -f ../localized.sed configure > configure-local || exit /b 1
  sh.exe ./configure-local --toolchain=msvc --arch=x86_64 --extra-cflags=-MD --extra-cflags=-utf-8 --disable-autodetect --enable-zlib --disable-x86asm --disable-doc --disable-debug --disable-network --disable-ffplay --disable-hwaccels --disable-outdevs --disable-indevs --enable-indev=lavfi > ..\configure.log 2>&1 || exit /b 2
)
make.exe -j%JOBS% ffmpeg.exe ffprobe.exe > ..\build.log 2>&1 || exit /b 3
ffmpeg.exe -version
ffprobe.exe -version
