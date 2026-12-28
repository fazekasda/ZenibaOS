#!/usr/bin/env bash
# Store the results of a CI group in a binary cache directory, and refuse to
# store anything else. See ci/default.nix for what a group is.
#
#   ci/results.sh key GROUP            print the store hash of the group's output
#   ci/results.sh build GROUP DIR      build the group, reusing results from DIR
#   ci/results.sh export GROUP DIR     verify the finished results, write them to DIR
#   ci/results.sh verify GROUP PATH... verify store paths only
#   ci/results.sh verify-text DIR      verify what ci/sim-repeat.py wrote
#   ci/results.sh self-test            prove that both refuse what they must
#   ci/results.sh fetch GROUP DIR SHA  on GitHub: results of the merged pull request
#   ci/results.sh groups [GROUP...]    the named groups, or all, as a JSON list
#   ci/results.sh check-groups         compare the list below with ci/default.nix
#   ci/results.sh digests DIR          merge the SHA256SUMS of all reports in DIR
#
# GROUP is one of the names below. The directory is a file:// Nix binary cache.
set -euo pipefail

# One CI job each. The last job of check.yml waits for all of them.
# The caches are found by the start of their name, so no name may begin with
# another name and a hyphen.
groups=(older-images v1 native full-ctf sim-native sim-usbip sim-ctf host-tests)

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

# The names ci/default.nix gives its outputs: only these groups, no other name. A firmware image, its `objects`
# output and a vendor source tree all have other names. This holds even if the
# allowlist is wrong, for example because an image was added to a group.
stored_name='^/nix/store/[0-9a-z]{32}-ci-(report-[a-z0-9-]+|digest-[a-z0-9-]+|image-digests|'$(IFS='|' && echo "${groups[*]}")')$'

is_text() {
  [ "$(tr -d '\0' <"$1" | wc -c)" -eq "$(stat -c %s "$1")" ]
}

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
      if ! is_text "$file"; then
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

# verify_text DIR: the results of ci/sim-repeat.py. They are no store paths, so
# the rules are: its own file names only, no link, printable UTF-8 only, and the
# size limit of a report for all files together.
verify_text() {
  local dir=$1 file name size=0 bad=0
  [ -d "$dir" ] && [ ! -L "$dir" ] || die "$dir is not a directory"
  [ -f "$dir/results.json" ] || die "$dir has no results.json"
  while IFS= read -r -d '' file; do
    name=${file#"$dir"/}
    if [ "$name" = logs ] && [ -d "$file" ] && [ ! -L "$file" ]; then continue; fi
    if [ -L "$file" ] || [ ! -f "$file" ]; then
      echo "forbidden: $name is not a plain file" >&2
      bad=1
      continue
    fi
    if ! [[ $name =~ ^(results\.json|logs/set[0-9]{2}-tufty2350-sim-[a-z0-9-]+\.log)$ ]]; then
      echo "forbidden: $name is not a result" >&2
      bad=1
    fi
    if ! is_text "$file" || ! iconv -f UTF-8 -t UTF-8 "$file" >/dev/null 2>&1 ||
      [ "$(tr -d '\001-\010\013-\037\177' <"$file" | wc -c)" -ne "$(stat -c %s "$file")" ]; then
      echo "forbidden: $name is not text" >&2
      bad=1
    fi
    size=$((size + $(stat -c %s "$file")))
  done < <(find "$dir" -mindepth 1 -print0)
  if [ "$size" -gt "$max_report_bytes" ]; then
    echo "forbidden: $dir holds more than $max_report_bytes bytes" >&2
    bad=1
  fi
  [ "$bad" -eq 0 ] || die "refusing to upload these results"
}

# expect ok|refused ALLOWLIST PATH...
expect() {
  expect_from verify "$@"
}

# expect_from FUNCTION ok|refused ARGUMENT...
expect_from() {
  local check=$1 want=$2 got=ok
  shift 2
  ("$check" "$@") 2>&1 | sed 's/^/  /' || got=refused
  [ "$got" = "$want" ] || die "self-test: $check $*: expected $want, got $got"
  echo "$want: ${*: -1}"
}

# known_groups GROUP...: every name is a group.
known_groups() {
  local name
  for name in "$@"; do
    printf '%s\n' "${groups[@]}" | grep -qxF -- "$name" || die "there is no group $name"
  done
}

# digests DIR: print every digest that the reports in DIR hold, once. Each job
# builds its own images, so the same image must have the same digest in every
# job. Otherwise a check ran on another image than the one that was audited.
digests() {
  local sums twice
  # download-artifact makes a directory per report, but not for a single one.
  sums=$(find "$1" -maxdepth 2 -name SHA256SUMS -exec cat {} + | sort -u | sort -k2)
  [ -n "$sums" ] || die "$1 has no digests"
  twice=$(awk '{ print $2 }' <<<"$sums" | uniq -d)
  [ -z "$twice" ] || die "the jobs built different images: $twice"
  echo "$sums"
}

self_test_groups() {
  local tmp name
  tmp=$(mktemp -d)
  trap 'rm -rf "$tmp"' RETURN
  expect_from known_groups ok "${groups[@]}"
  for name in "${groups[@]}"; do
    [[ " ${groups[*]}" != *" $name-"* ]] || die "self-test: another group begins with $name-"
  done
  for name in images sim tufty2350-netnative '' 'v1 native' '.*'; do
    expect_from known_groups refused "$name"
  done
  mkdir -p "$tmp"/{same,other,none}/{a,b}
  printf '%s\n' '11  x/x.uf2' '22  y/y.uf2' | tee "$tmp/same/a/SHA256SUMS" >"$tmp/other/a/SHA256SUMS"
  echo '22  y/y.uf2' >"$tmp/same/b/SHA256SUMS"
  echo '33  y/y.uf2' >"$tmp/other/b/SHA256SUMS"
  expect_from digests ok "$tmp/same"
  expect_from digests ok "$tmp/same/a"
  [ "$(digests "$tmp/same" | wc -l)" -eq 2 ] || die "self-test: a digest is missing or there twice"
  expect_from digests refused "$tmp/other"
  expect_from digests refused "$tmp/none"
}

# Each case adds one thing to a good result directory.
self_test_text() {
  local tmp good log=logs/set01-tufty2350-sim-fake.log
  tmp=$(mktemp -d)
  trap 'rm -rf "$tmp"' RETURN
  good=$tmp/good
  mkdir -p "$good/logs"
  echo '{"sets": []}' >"$good/results.json"
  printf 'FAIL: caf\303\251\tno pixel\n' >"$good/$log"
  expect_from verify_text ok "$good"
  text_case() {
    cp -r "$good" "$tmp/$1"
  }
  text_case no-results && rm "$tmp/no-results/results.json"
  text_case uf2 && printf 'UF2\n\x57\x51\x5d\x9e\0\0' >"$tmp/uf2/$log"
  text_case not-utf8 && printf 'UF2\n\x57\x51\x5d\x9e' >"$tmp/not-utf8/$log"
  text_case control && printf 'a\033[31mb' >"$tmp/control/$log"
  text_case name && echo text >"$tmp/name/logs/image.uf2"
  text_case narinfo && echo 'StorePath: x' >"$tmp/narinfo/x.narinfo"
  text_case directory && mkdir "$tmp/directory/nar"
  text_case link && ln -s /etc/hostname "$tmp/link/logs/set02-tufty2350-sim-fake.log"
  text_case linked-logs && rm -r "$tmp/linked-logs/logs" && ln -s "$good/logs" "$tmp/linked-logs/logs"
  text_case pipe && mkfifo "$tmp/pipe/logs/set02-tufty2350-sim-fake.log"
  # Too large only as a whole.
  text_case large
  head -c $((max_report_bytes / 2 + 1)) /dev/zero | tr '\0' x |
    tee "$tmp/large/$log" >"$tmp/large/logs/set02-tufty2350-sim-fake.log"
  local name
  for name in no-results uf2 not-utf8 control name narinfo directory link linked-logs pipe large; do
    expect_from verify_text refused "$tmp/$name"
  done
}

self_test() {
  local tmp image objects text other linked symlink binary large name path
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
  # The farm of each group has an allowed name. An image has none, whatever it
  # is called after "ci-", and neither has a group that does not exist.
  for name in "${groups[@]}"; do
    path=$(nix-store --add "$(cp "$tmp/ci-report-fake" "$tmp/ci-$name" && echo "$tmp/ci-$name")")
    expect ok "$path" "$path"
  done
  for name in images sim tufty2350-netnative sim-native-objects native-3.1.1; do
    path=$(nix-store --add "$(cp "$tmp/ci-report-fake" "$tmp/ci-$name" && echo "$tmp/ci-$name")")
    expect refused "$path" "$path"
  done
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
  self_test_text
  self_test_groups
  exit
fi
if [ "${1:-}" = groups ]; then
  shift
  [ $# -gt 0 ] || set -- "${groups[@]}"
  known_groups "$@"
  jq -cn '$ARGS.positional | unique' --args "$@"
  exit
fi
if [ "${1:-}" = check-groups ]; then
  listed=$(printf '%s\n' "${groups[@]}" | sort)
  built=$(nix eval --json .#ci-host-tests.groups | jq -r '.[]' | sort)
  [ "$listed" = "$built" ] || die "ci/default.nix has other groups:"$'\n'"$built"
  echo "every group of ci/default.nix has a job"
  exit
fi
if [ "${1:-}" = digests ]; then
  [ $# -eq 2 ] || die "usage: ci/results.sh digests DIR"
  digests "${2%/}"
  exit
fi
if [ "${1:-}" = verify-text ]; then
  [ $# -eq 2 ] || die "usage: ci/results.sh verify-text DIR"
  verify_text "${2%/}"
  echo "$2 may be uploaded"
  exit
fi
[ $# -ge 2 ] || die "usage: ci/results.sh key|build|export|verify|fetch GROUP [...], groups [GROUP...], check-groups, digests DIR, verify-text DIR, or self-test"
command=$1 group=$2
shift 2
known_groups "$group"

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
