cmd_ci() {
    inf "Running CI checks..."
    cargo +nightly fmt --all -- --check
    cargo clippy --workspace --all-targets --all-features --no-deps -- -D warnings
    cargo test --workspace --all-targets --all-features --no-fail-fast -- --test-threads=1
    scs "CI checks completed"
}
