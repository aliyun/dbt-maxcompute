#!/usr/bin/env bash
# Licensed under the Apache License, Version 2.0.
set -euo pipefail
root="$PWD"
export PATH="$root/build/pb/bin:$PATH"
protoc --version
rustc --version
go version
mkdir payload
out="$root/payload"
case "$(go env GOOS)" in
    windows) cli=dbt.exe; lib=adbc_driver_maxcompute.dll ;;
    darwin) cli=dbt; lib=libadbc_driver_maxcompute.dylib ;;
    linux) cli=dbt; lib=libadbc_driver_maxcompute.so ;;
    *) exit 2 ;;
esac
(
    cd build/src/adbc
    go work init . ./adbc
    CGO_ENABLED=1 go build -mod=readonly -trimpath -buildvcs=false -tags driverlib \
        -ldflags="-s -w" -buildmode=c-shared -o "$out/$lib" ./adbc/driver/pkg
    cp adbc/NOTICE "$out/ADBC-NOTICE"
)
(
    cd build/src/dbt
    export CARGO_INCREMENTAL=0 CARGO_PROFILE_RELEASE_LTO=false
    export CARGO_PROFILE_RELEASE_CODEGEN_UNITS=16 CARGO_PROFILE_RELEASE_STRIP=symbols
    export CARGO_PROFILE_RELEASE_OPT_LEVEL=1
    cargo build --release --locked -p dbt-sa-cli --bin dbt --no-default-features
    cp "target/release/$cli" "$out/dbt-oss${cli#dbt}"
)
rm -f "$out"/*.h
ls -lh "$out"
DBT_SEND_ANONYMOUS_USAGE_STATS=false DBT_DISABLE_VERSION_CHECK=true "$out/dbt-oss${cli#dbt}" --version
