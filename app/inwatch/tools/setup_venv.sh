#!/bin/zsh
# Creates inwatch/.venv, the one Python environment fwpatch/build.sh and native/build.sh use by default.
#
#   tools/setup_venv.sh                         pip install -r tools/requirements.txt (needs PyPI access)
#   tools/setup_venv.sh --from-venv DIR [DIR..] offline: copy the pinned packages out of existing
#                                               virtualenvs (same Python version) instead of downloading
#
# Override the interpreter with PYTHON (default /usr/bin/python3). Writes only inwatch/.venv.
set -e
setopt null_glob
H=${0:A:h}; ROOT=${H:h}; V=$ROOT/.venv
PY=${PYTHON:-/usr/bin/python3}
[[ -x $V/bin/python ]] || $PY -m venv $V
SP=$($V/bin/python -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')
if [[ "$1" == "--from-venv" ]]; then
  shift
  for pkg in elftools pyelftools-0.32.dist-info capstone capstone-5.0.9.dist-info unicorn unicorn-2.1.4.dist-info; do
    found=""
    for d in "$@"; do
      for src in $d/lib/python3.*/site-packages/$pkg; do   # null_glob: no match -> no iteration
        if [[ -d $src && ${src:t} == $pkg ]]; then rm -rf "$SP/$pkg"; cp -R "$src" "$SP/$pkg"; found=1; break; fi
      done
      [[ -n $found ]] && break
    done
    [[ -n $found ]] || { echo "not found in the given venvs: $pkg"; exit 1; }
  done
else
  $V/bin/python -m pip install -r $H/requirements.txt
fi
$V/bin/python -I -c 'import elftools, capstone, unicorn; import importlib.metadata as m; print("inwatch venv ok:", *[f"{p} {m.version(p)}" for p in ("pyelftools", "capstone", "unicorn")])'
