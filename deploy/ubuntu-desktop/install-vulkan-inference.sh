#!/usr/bin/env bash
set -Eeuo pipefail
. /etc/os-release
[[ ${ID:-} == ubuntu ]] || { echo "Ubuntu required"; exit 1; }
base="$HOME/.local/share/sirus-vulkan"
src="$base/llama.cpp"
build="$base/build"
upstream="https://github.com/ggml-org/llama.cpp.git"
fail() { printf '%s\n' "$*" >&2; exit 1; }
usage() { fail "Usage: bash $0 --install FULL_LLAMA_CPP_SHA | --bench /path/model.gguf"; }
source_git() { GIT_NO_REPLACE_OBJECTS=1 git -c core.hooksPath=/dev/null "$@"; }

check_source() {
  local checkout=$1 expected=$2 actual status origin tracked
  [[ -d "$checkout/.git" && ! -L "$checkout" && ! -L "$checkout/.git" ]] ||
    fail "Expected a standalone llama.cpp checkout"
  origin=$(source_git -C "$checkout" remote get-url origin)
  [[ "$origin" == "$upstream" ]] || fail "Unexpected llama.cpp origin"
  actual=$(source_git -C "$checkout" rev-parse --verify 'HEAD^{commit}')
  [[ "$actual" == "$expected" ]] ||
    fail "Existing llama.cpp checkout is not at the approved revision; no checkout was changed"
  tracked=$(source_git -C "$checkout" ls-files -v)
  if grep -q '^[a-zS] ' <<< "$tracked"; then
    fail "Source index contains hidden or sparse worktree entries; use a clean checkout"
  fi
  status=$(source_git -C "$checkout" status --porcelain=v1 --untracked-files=all --ignored=matching)
  [[ -z "$status" ]] || fail "Source has local or ignored changes; stopping"
}

prepare_source() {
  local expected=$1
  if [[ -e "$src" || -L "$src" ]]; then
    check_source "$src" "$expected"
    return
  fi
  (
    stage=$(mktemp -d "$base/.llama-checkout.XXXXXX")
    trap 'rm -rf -- "$stage"' EXIT
    source_git init --quiet "$stage/source"
    source_git -C "$stage/source" remote add origin "$upstream"
    source_git -C "$stage/source" fetch --no-tags --depth=1 origin "$expected"
    [[ "$(source_git -C "$stage/source" cat-file -t "$expected")" == commit ]] ||
      fail "Approved revision does not name a commit"
    source_git -C "$stage/source" checkout --quiet --detach "$expected"
    check_source "$stage/source" "$expected"
    mv -T -n -- "$stage/source" "$src"
  )
  check_source "$src" "$expected"
}

case "${1:-}" in
--install)
  [[ $# == 2 && $2 =~ ^[0-9a-f]{40}$ ]] || usage
  [[ $EUID != 0 ]] || fail "Run as desktop user (sudo is invoked for packages only)"
  expected=$2
  # Verify the source before invoking sudo or compiling anything.
  command -v git >/dev/null || fail "Install Git from Ubuntu packages before running this installer"
  mkdir -p "$base"
  prepare_source "$expected"
  sudo apt-get update
  sudo apt-get install -y --no-remove git cmake ninja-build build-essential libvulkan-dev glslang-tools vulkan-tools libcurl4-openssl-dev
  check_source "$src" "$expected"
  cmake -S "$src" -B "$build" -G Ninja -DGGML_VULKAN=ON -DGGML_CUDA=OFF -DGGML_HIP=OFF -DCMAKE_BUILD_TYPE=Release
  cmake --build "$build" --parallel 4 --target llama-cli llama-bench
  "$build/bin/llama-cli" --list-devices
  printf '%s\n' "$expected" > "$base/source-commit.txt"
  ;;
--bench)
  [[ $# == 2 && -r "$2" ]] || { echo "Usage: $0 --bench /path/model.gguf"; exit 2; }
  [[ $EUID != 0 ]] || exit 1
  bench="$build/bin/llama-bench"
  [[ -x "$bench" ]] || { echo "Run --install first"; exit 1; }
  "$build/bin/llama-cli" --list-devices
  mkdir -p "$base/results"
  log="$base/results/$(date +%Y%m%d-%H%M%S).log"
  for devices in 0 1 0,1; do
    echo "=== GGML_VK_VISIBLE_DEVICES=$devices ===" | tee -a "$log"
    GGML_VK_VISIBLE_DEVICES="$devices" "$build/bin/llama-cli" --list-devices 2>&1 | tee -a "$log"
    # A short test, not a thermal stress run. Stop on any failure.
    GGML_VK_VISIBLE_DEVICES="$devices" timeout 180 "$bench" -m "$2" -ngl 99 -p 128 -n 32 -r 1 -sm layer 2>&1 | tee -a "$log"
    sleep 20
  done
  echo "Results: $log"
  ;;
*) usage;;
esac
