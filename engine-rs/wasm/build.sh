#!/usr/bin/env bash
# Build the WebAssembly engine: wasm/pkg-node (Node, CommonJS) and wasm/pkg-web (browsers and Web Workers, ES module).
# Needs the wasm32-unknown-unknown target and wasm-bindgen-cli at the version pinned in wasm/Cargo.toml (0.2.108).
set -euo pipefail
cd "$(dirname "$0")/.."
cargo build --release --target wasm32-unknown-unknown -p bxp-wasm
W=target/wasm32-unknown-unknown/release/bxp_wasm.wasm
wasm-bindgen --target nodejs --out-dir wasm/pkg-node "$W"
wasm-bindgen --target web --out-dir wasm/pkg-web "$W"
ls -la wasm/pkg-node/*.wasm wasm/pkg-web/*.wasm
