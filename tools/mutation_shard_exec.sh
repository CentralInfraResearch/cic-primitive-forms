#!/bin/bash
# go-mutesting executor for one shard of a sharded run. It is go-mutesting's own test-mutated-package
# script (replace the file with the mutant, `go test` the package, exit 0 = killed, 1 = survived,
# 2 = did not compile) with two additions:
#   - a mutant is tested by the shard that owns it, the one numbered `hash(mutant) mod N`; every other shard
#     reports it as skipped (exit 2) without running a test;
#   - every mutant, owned or not, is written to the ledger (CIC_MUTATION_LEDGER) as
#     `<mutant>\t<shard>\t<shards>\t<verdict>`, so that tools/quality_gate.py can check that each mutant was
#     tested by exactly one shard and that no shard is missing.
# Each shard runs on its own checkout (the executor swaps the file in place). The same CIC_MUTATION_SHARD
# (`k/N`) and a ledger of its own go with each. The mutant is named by the digest of the mutated file.
set -u
: "${MUTATE_CHANGED:?}" "${MUTATE_ORIGINAL:?}" "${MUTATE_PACKAGE:?}" "${CIC_MUTATION_SHARD:?}" "${CIC_MUTATION_LEDGER:?}"
shard=${CIC_MUTATION_SHARD%/*}
shards=${CIC_MUTATION_SHARD#*/}
id=$(sha256sum < "$MUTATE_CHANGED" | cut -c1-16)
owner=$(( 16#${id:0:8} % shards ))
ledger() { printf '%s\t%s\t%s\t%s\n' "$id" "$shard" "$shards" "$1" >> "$CIC_MUTATION_LEDGER"; }

if [ "$owner" != "$shard" ]; then
	ledger offshard
	exit 2
fi

diff_out=$(diff -u "$MUTATE_ORIGINAL" "$MUTATE_CHANGED")
test_args=()
if [ -n "${CIC_MUTATION_SCOPE_FILE:-}" ] && [ -f "$CIC_MUTATION_SCOPE_FILE" ]; then
	HERE=$(cd "$(dirname "$0")" && pwd)
	go_root="${CIC_REPO_ROOT:-$(git rev-parse --show-toplevel)}/go"
	go_file=$(realpath --relative-to="$go_root" "$MUTATE_ORIGINAL") || go_file=
	package_dir=$(dirname "$go_file")
	selection=$(python3 "$HERE/proof-plan/mutation_scope.py" select --map "$CIC_MUTATION_SCOPE_FILE" \
		--package-dir "$package_dir" --file "$go_file" --original "$MUTATE_ORIGINAL" --changed "$MUTATE_CHANGED" \
		--commit "${CIC_MUTATION_SCOPE_SHA:-}" 2>/dev/null) || selection=
	mode=$(python3 -c 'import json,sys; print(json.load(sys.stdin).get("mode", "full"))' <<<"$selection" 2>/dev/null) || mode=full
	if [ "$mode" = selected ]; then
		run_re=$(python3 -c 'import json,sys; print(json.load(sys.stdin)["regex"])' <<<"$selection") || run_re=
		if [ -n "$run_re" ]; then
			test_args=(-run "$run_re")
			printf 'mutation test scope: selected %s (%s)\n' "$run_re" "$(python3 -c 'import json,sys; print(json.load(sys.stdin).get("reason", ""))' <<<"$selection")"
		else
			echo 'mutation test scope: full package (empty selection)'
		fi
	else
		reason=$(python3 -c 'import json,sys; print(json.load(sys.stdin).get("reason", "scope unavailable"))' <<<"$selection" 2>/dev/null) || reason='scope unavailable'
		echo "mutation test scope: full package ($reason)"
	fi
else
	echo 'mutation test scope: full package (no trusted exact-commit map)'
fi
mv "$MUTATE_ORIGINAL" "$MUTATE_ORIGINAL.tmp"
trap 'mv "$MUTATE_ORIGINAL.tmp" "$MUTATE_ORIGINAL"' EXIT
cp "$MUTATE_CHANGED" "$MUTATE_ORIGINAL"
. "$(dirname "$0")/mutation_go_test.sh"
case $(go_test_verdict "$MUTATE_PACKAGE" "${test_args[@]}" -timeout "${MUTATE_TIMEOUT:-10}s") in
survived) ledger survived; echo "$diff_out"; exit 1 ;;
killed) ledger killed; exit 0 ;;
uncompilable) ledger uncompilable; exit 2 ;;
*) ledger unknown; exit 3 ;;
esac
