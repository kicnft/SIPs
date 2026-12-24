#!/bin/bash
# Rattle のソースを build/symbol-transfer にコンパイルする（x86-64 Linux 用。WSL 可）。
#   build.sh <rattle リポジトリの場所>
# 必要なもの: gcc, rustup。初回は AnTT のビルドも含めて 20 分ほど、メモリは 8 GB ほど。
# 正式な Rattle コンパイラ（32 GB・4〜6 時間）は作らず、AnTT で直接コンパイルする。証明は付かない。
set -euo pipefail
here=$(dirname "$(realpath "$0")")
cd "$1/rattle"
export JOBS=${JOBS:-2} CARGO_BUILD_JOBS=${CARGO_BUILD_JOBS:-4}

source bootstrap/steps.sh
if [ ! -x build/cargo/release/antt ]; then
  (cd ../antt && rustup toolchain install && rustup target add "$musl")
  build_antt --config profile.release.lto=false --config profile.release.codegen-units=16
  generate_sources
  bootstrap/mounts/generate.sh
fi

mkdir -p "$here/build"
printf 'core %s\nos %s\napp %s os\n' "$PWD/library/core/src/lib.rt" "$here/os/lib.rt" "$here/src/main.rt" > "$here/build/crates"
reference/stage0/stage0.sh --unproved "$here/build/crates" "$here/build/symbol-transfer"
bash "$here/test.sh"
