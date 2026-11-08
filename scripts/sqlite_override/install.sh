#!/bin/bash
# Rebuild Python's _sqlite3 against a fixed SQLite and load it in the project
# .venv (2026-11-08, user 「按方案修」).
#
# The python.org 3.13.3 framework build links SQLite 3.49.1 statically into
# lib-dynload/_sqlite3.  Releases before 3.51.3 carry the WAL-reset bug
# (sqlite.org/wal.html#walresetbug); it corrupted the SSOT on 2026-11-07.
# This compiles CPython 3.13.3's own Modules/_sqlite sources against the
# SQLite amalgamation pinned below, with the python.org macOS build's SQLite
# options, runs CPython's test_sqlite3 against it, and installs it into
# $VENV/lib/sqlite_override plus a .pth that puts that directory ahead of
# lib-dynload.  The framework install itself is not touched.
#
# usage: scripts/sqlite_override/install.sh [VENV]   (default ~/weather_hot/.venv)
# Re-run after recreating the .venv; resource_bounds.assert_sqlite_library_safe
# refuses the SSOT to any process still on an older library.
set -euo pipefail

VENV="${1:-/Users/xiong/weather_hot/.venv}"
WORK="/Users/xiong/weather_hot/sqlite_build"
FRAMEWORK=/Library/Frameworks/Python.framework/Versions/3.13
BASE_PY="$FRAMEWORK/bin/python3.13"
INC="$FRAMEWORK/include/python3.13"

SQLITE_ZIP=sqlite-amalgamation-3540100.zip
SQLITE_URL=https://sqlite.org/2026/$SQLITE_ZIP
SQLITE_SHA3=92281c86e2957f9b9305890f9ac04204caa7b677cc868dc326d942689df28e30   # sqlite.org download page
CPY_TAR=Python-3.13.3.tar.xz
CPY_URL=https://www.python.org/ftp/python/3.13.3/$CPY_TAR
CPY_SHA256=40f868bcbdeb8149a3149580bb9bfd407b3321cd48f0be631af955ac92c0e041

[ "$("$BASE_PY" -c 'import sys;print(sys.version.split()[0])')" = 3.13.3 ] || {
  echo "base interpreter is not 3.13.3; the module sources must match it" >&2; exit 1; }

mkdir -p "$WORK/dl" "$WORK/out"
cd "$WORK/dl"
[ -f "$SQLITE_ZIP" ] || curl -fsSLO "$SQLITE_URL"
[ -f "$CPY_TAR" ] || curl -fsSLO "$CPY_URL"
"$BASE_PY" -I -c "import hashlib,sys;sys.exit(hashlib.sha3_256(open('$SQLITE_ZIP','rb').read()).hexdigest()!='$SQLITE_SHA3')" \
  || { echo "sqlite amalgamation hash mismatch" >&2; exit 1; }
[ "$(shasum -a 256 "$CPY_TAR" | cut -c1-64)" = "$CPY_SHA256" ] || { echo "cpython tarball hash mismatch" >&2; exit 1; }

rm -rf "$WORK/src" && mkdir "$WORK/src" && cd "$WORK/src"
tar xf "../dl/$CPY_TAR" Python-3.13.3/Modules/_sqlite
unzip -q "../dl/$SQLITE_ZIP"
P=Python-3.13.3/Modules/_sqlite
A=${SQLITE_ZIP%.zip}
# SQLite options of the python.org 3.13.3 macOS installer
# (Mac/BuildScript/build-installer.py); serialize is on, loadable
# extensions stay off as in the framework build.
SQ=(-DSQLITE_ENABLE_FTS5 -DSQLITE_ENABLE_FTS4 -DSQLITE_ENABLE_FTS3_PARENTHESIS
    -DSQLITE_ENABLE_MATH_FUNCTIONS -DSQLITE_ENABLE_RTREE -DSQLITE_OMIT_AUTOINIT
    -DSQLITE_TCL=0 -DSQLITE_THREADSAFE=1)
SO="$WORK/out/_sqlite3.cpython-313-darwin.so"
clang -bundle -undefined dynamic_lookup -arch arm64 -arch x86_64 \
  -fno-strict-overflow -fno-common -dynamic -DNDEBUG -O3 -w \
  -I"$INC" -I"$INC/internal" -I"$A" -DPY_SQLITE_HAVE_SERIALIZE=1 "${SQ[@]}" \
  $P/*.c "$A/sqlite3.c" -o "$SO"

"$BASE_PY" -I -c "
import sys; sys.path.insert(0, '$WORK/out')
import _sqlite3, sqlite3, unittest
assert _sqlite3.__file__.startswith('$WORK/out'), _sqlite3.__file__
assert sqlite3.sqlite_version_info >= (3, 51, 3), sqlite3.sqlite_version
r = unittest.TextTestRunner(verbosity=0).run(unittest.defaultTestLoader.loadTestsFromName('test.test_sqlite3'))
sys.exit(not r.wasSuccessful())"

DEST="$VENV/lib/sqlite_override"
mkdir -p "$DEST"
cp "$SO" "$DEST/.tmp_sqlite3.so" && mv "$DEST/.tmp_sqlite3.so" "$DEST/_sqlite3.cpython-313-darwin.so"
SITE=$("$VENV/bin/python" -I -c 'import site;print(site.getsitepackages()[0])')
printf '%s\n' "import sys; d='$DEST'; i=next((n for n,p in enumerate(sys.path) if p.endswith('lib-dynload')),0); d in sys.path or sys.path.insert(i,d)" \
  > "$SITE/zz_weather_sqlite_override.pth"
"$VENV/bin/python" -c "import sqlite3,_sqlite3;assert _sqlite3.__file__.startswith('$DEST');print('installed', sqlite3.sqlite_version, _sqlite3.__file__)"
