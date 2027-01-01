# The tools of the declared checks of this repository (sourced by tools.sh).
pip install -q -r tools/requirements.txt
rustup component add rustfmt clippy --toolchain "$RUST_TOOLCHAIN"
rustup default "$RUST_TOOLCHAIN"
