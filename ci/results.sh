#!/usr/bin/env bash
# Store the results of a CI group in a binary cache directory, and refuse to
# store anything else. See ci/default.nix for what a group is.
#
#   ci/results.sh key GROUP            print the store hash of the group's output
#   ci/results.sh build GROUP DIR      build the group, reusing results from DIR
#   ci/results.sh export GROUP DIR     verify the finished results, write them to DIR
#   ci/results.sh verify GROUP PATH... verify store paths only
#   ci/results.sh self-test            prove that verify refuses what it must
#   ci/results.sh fetch GROUP DIR SHA  on GitHub: results of the merged pull request
#
# GROUP is images or host-tests. The directory is a file:// Nix binary cache.
set -euo pipefail

# All files of one report together. The largest report is about 1 MB, a link
# map or disassembly of an image is over 4 MiB.
max_report_bytes=$((2 * 1024 * 1024))

die() {
  echo "ci/results.sh: $*" >&2
  exit 1
}

# The allowlist: exact store paths, from evaluating the flake.
stored_paths() {
  nix eval --json ".#ci-$1.stored" --apply 'builtins.mapAttrs (_: d: d.outPath)' |
    jq -r '.[]' | sort -u
}

# The names ci/default.nix gives its outputs. A firmware image, its `objects`
# output and a vendor source tree all have other names. This holds even if the
# allowlist is wrong, for example because an image was added to a group.
stored_name='^/nix/store/[0-9a-z]{32}-ci-(report-[a-z0-9-]+|digest-[a-z0-9-]+|image-digests|images|host-tests)$'

# verify ALLOWLIST PATH...: the closure of the paths must stay inside the
# allowlist, carry the names above, and hold nothing but small text files.
verify() {
  local allowed=$1 closure path file size target bad=0
  shift
  closure=$(nix-store --query --requisites "$@" | sort -u)
  while read -r path; do
    if ! grep -qxF "$path" <<<"$allowed" || ! [[ $path =~ $stored_name ]]; then
      echo "forbidden: $path is not a CI report" >&2
      bad=1
      continue
    fi
    size=0
    while IFS= read -r -d '' file; do
      size=$((size + $(stat -c %s "$file")))
      if [ "$(tr -d '\0' <"$file" | wc -c)" -ne "$(stat -c %s "$file")" ]; then
        echo "forbidden: $file is not text" >&2
        bad=1
      fi
    done < <(find "$path" -type f -print0)
    if [ "$size" -gt "$max_report_bytes" ]; then
      echo "forbidden: $path holds more than $max_report_bytes bytes" >&2
      bad=1
    fi
    # The workflow copies the reports with links followed, so a link may only
    # lead to another verified path.
    while IFS= read -r -d '' file; do
      target=$(readlink "$file")
      if ! grep -qxF "$target" <<<"$allowed"; then
        echo "forbidden: $file links to $target" >&2
        bad=1
      fi
    done < <(find "$path" -type l -print0)
  done <<<"$closure"
  [ "$bad" -eq 0 ] || die "refusing to store these results"
}

# expect ok|refused ALLOWLIST PATH...
expect() {
  local want=$1 got=ok
  shift
  (verify "$@") 2>&1 | sed 's/^/  /' || got=refused
  [ "$got" = "$want" ] || die "self-test: $*: expected $want, got $got"
  echo "$want: ${*:2}"
}

self_test() {
  local tmp image objects text other linked symlink binary large
  tmp=$(mktemp -d)
  trap 'rm -rf "$tmp"' RETURN
  image=$tmp/tufty2350-zeniba-fake
  objects=$tmp/tufty2350-zeniba-fake-objects
  text=$tmp/ci-report-fake
  other=$tmp/ci-report-fake-other
  symlink=$tmp/ci-report-fake-symlink
  binary=$tmp/ci-report-fake-binary
  large=$tmp/ci-report-fake-large
  mkdir "$image" "$objects" "$symlink" "$large"
  printf 'UF2\n\x57\x51\x5d\x9e\0\0\0\0' | tee "$image/fake.uf2" >"$binary"
  echo 'a text file in a ccache directory' >"$objects/stats"
  echo 'audit: ok' >"$text"
  echo 'another audit: ok' >"$other"
  # Too large only as a whole.
  head -c $((max_report_bytes / 2 + 1)) /dev/zero | tr '\0' x | tee "$large/a.txt" >"$large/b.txt"
  image=$(nix-store --add "$image")
  objects=$(nix-store --add "$objects")
  text=$(nix-store --add "$text")
  other=$(nix-store --add "$other")
  # nix-store --add records no reference, as unsafeDiscardReferences does.
  ln -s "$image/fake.uf2" "$symlink/audit.txt"
  symlink=$(nix-store --add "$symlink")
  binary=$(nix-store --add "$binary")
  large=$(nix-store --add "$large")
  linked=$(nix-instantiate --eval --read-write-mode --expr \
    "builtins.toFile \"ci-report-fake-linked\" \"\${builtins.storePath \"$image\"}\"" | tr -d '"')

  expect ok "$text" "$text"
  # Not in the allowlist. The first has an allowed name.
  expect refused "$text" "$other"
  expect refused "$text" "$image"
  expect refused "$text" "$objects"
  # In the allowlist by mistake.
  expect refused "$image" "$image"
  expect refused "$objects" "$objects"
  # A listed report whose closure holds an image, also when both are listed.
  expect refused "$linked" "$linked"
  expect refused "$linked"$'\n'"$image" "$linked"
  # A listed report that links to an image without depending on it.
  expect refused "$symlink" "$symlink"
  # A listed report that is binary, or too large.
  expect refused "$binary" "$binary"
  expect refused "$large" "$large"
}

# A run on main cannot read the caches of a pull request. Its results are also
# a workflow artifact, so find the pull request that SHA merged and unpack the
# results of its last commit. Only this repository's own branches count: a fork
# could put anything into its artifact.
fetch() {
  local group=$1 dir=$2 sha=$3 repo=$GITHUB_REPOSITORY head id zip
  head=$(gh api "repos/$repo/commits/$sha/pulls" --jq \
    "[.[] | select(.merge_commit_sha == \"$sha\" and .head.repo.full_name == \"$repo\")][0].head.sha // empty")
  [ -n "$head" ] || { echo "$sha does not merge a pull request of $repo"; return; }
  id=$(gh api "repos/$repo/actions/artifacts?name=ci-results-$group&per_page=100" --jq \
    "[.artifacts[] | select(.expired | not) | select(.workflow_run.head_sha == \"$head\"
      and .workflow_run.head_repository_id == .workflow_run.repository_id)][0].id // empty")
  [ -n "$id" ] || { echo "no results for $head"; return; }
  zip=$(mktemp)
  gh api "repos/$repo/actions/artifacts/$id/zip" >"$zip"
  mkdir -p "$dir"
  unzip -qo "$zip" -d "$dir"
  rm "$zip"
  echo "using the results of pull request commit $head"
}

if [ "${1:-}" = self-test ]; then
  self_test
  exit
fi
[ $# -ge 2 ] || die "usage: ci/results.sh key|build|export|verify|fetch GROUP [...], or self-test"
command=$1 group=$2
shift 2

case "$command" in
  key)
    nix eval --raw ".#ci-$group.outPath" | sed 's|^/nix/store/||; s|-.*||'
    ;;

  build)
    mkdir -p "$1"
    # The results in DIR are unsigned. They come from this repository's own
    # cache scope, see .github/workflows/check.yml. A damaged one is built again.
    nix build ".#ci-$group" --keep-going --fallback --print-build-logs --out-link "result-$group" \
      --extra-substituters "file://$(realpath "$1")?trusted=1" "${@:2}"
    ;;

  export)
    dir=$1
    allowed=$(stored_paths "$group")
    # After a failed check the group is incomplete. Keep the results that exist.
    paths=()
    while read -r path; do
      if nix-store --check-validity "$path" 2>/dev/null; then paths+=("$path"); fi
    done <<<"$allowed"
    [ ${#paths[@]} -gt 0 ] || die "no results to store"
    if nix-store --check-validity "$(nix eval --raw ".#ci-$group.outPath")" 2>/dev/null &&
      [ ${#paths[@]} -ne "$(wc -l <<<"$allowed")" ]; then
      die "the group is complete, but some of its results are not linked from it"
    fi
    verify "$allowed" "${paths[@]}"

    # Start from an empty directory, so the cache holds this commit's results
    # and never grows with the history.
    rm -rf "$dir"
    mkdir -p "$dir"
    nix copy --quiet --to "file://$(realpath "$dir")?compression=zstd" "${paths[@]}"

    # Check what was written, not only what was asked for.
    written=$(sed -n 's/^StorePath: //p' "$dir"/*.narinfo | sort)
    [ "$written" = "$(printf '%s\n' "${paths[@]}" | sort)" ] ||
      die "$dir does not hold exactly the verified paths"
    [ "$(find "$dir/nar" -type f | wc -l)" -le "$(wc -l <<<"$written")" ] ||
      die "$dir holds data without a narinfo"
    nix path-info --size "${paths[@]}"
    echo "stored ${#paths[@]} of $(wc -l <<<"$allowed") results, $(du -sh "$dir" | cut -f1)"
    ;;

  fetch)
    fetch "$group" "$1" "$2"
    ;;

  verify)
    verify "$(stored_paths "$group")" "$@"
    echo "$# paths may be stored"
    ;;

  *)
    die "unknown command $command"
    ;;
esac
