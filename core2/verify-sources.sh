#!/usr/bin/env bash
# Licensed under the Apache License, Version 2.0.
set -euo pipefail
base="$(cd "${1:?Usage: verify-sources.sh BUILD_DIRECTORY}/src" && pwd)"
check_tree() {
    local dir="$1" expected="$2"
    git -C "$dir" diff --quiet
    test "$(git -C "$dir" write-tree)" = "$expected" || {
        echo "Unexpected patched source tree in $dir" >&2
        exit 1
    }
}
check_tree "$base/dbt" 582b67e11c476c6e06627aaa3844ab63ce4c8b2b
check_tree "$base/adbc" 37bcc7a5b944876516b7179e139981b211777c52
echo 'PASS pinned source trees'
