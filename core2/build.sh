#!/usr/bin/env bash
# Licensed under the Apache License, Version 2.0.
set -euo pipefail

root="$(cd "$(dirname "$0")" && pwd)"
dest="${1:?Usage: build.sh NEW_DIRECTORY [--prepare-only]}"
mode="${2:-build}"
case "$mode" in build|--prepare-only) ;; *) exit 2 ;; esac
mkdir -- "$dest"
dest="$(cd "$dest" && pwd)"
mkdir "$dest/src"

prepare_source() {
    local name="$1" url="$2" revision="$3"
    local dir="$dest/src/$name"
    git init -q "$dir"
    git -C "$dir" fetch --no-tags --depth=1 "$url" "$revision"
    git -C "$dir" checkout --quiet --detach FETCH_HEAD
    test "$(git -C "$dir" rev-parse HEAD)" = "$revision"
    git -C "$dir" apply --index --whitespace=error "$root/patches/$name.patch"
    git -C "$dir" diff --cached --check
}

prepare_source dbt https://github.com/dbt-labs/dbt.git 7315d40b86169f6439d7a7f5dc65027ae27cdc9b
prepare_source adbc https://github.com/aliyun/aliyun-odps-go-sdk.git e4734e27fd69890a0a3dac92e0e5bbc646f3a780
"$root/verify-sources.sh" "$dest"
if [[ "$mode" == --prepare-only ]]; then
    exit 0
fi

mkdir "$dest/bin" "$dest/lib"
GOWORK=off bash "$dest/src/adbc/adbc/build.sh" "$dest/lib"
(
    cd "$dest/src/dbt"
    export CARGO_INCREMENTAL=0 CARGO_PROFILE_DEV_DEBUG=0 CARGO_PROFILE_DEV_BUILD_OVERRIDE_DEBUG=false
    cargo build --locked -p dbt-sa-cli --bin dbt --no-default-features \
        --config 'profile.dev.package."*".opt-level=0' --target-dir "$dest/target"
)
install -m 755 "$dest/target/debug/dbt" "$dest/bin/dbt-oss"
install -m 755 "$root/dbt" "$dest/bin/dbt"
"$dest/bin/dbt" --version
