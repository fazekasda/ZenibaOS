#!/usr/bin/env bash
# Store the results of a CI group in a binary cache directory, and refuse to
# store anything else. See ci/default.nix for what a group is.
#
#   ci/results.sh key GROUP            print the store hash of the group's output
#   ci/results.sh build GROUP DIR      build the group, reusing results from DIR
#   ci/results.sh export GROUP DIR     verify the finished results, write them to DIR
#   ci/results.sh verify GROUP PATH... verify store paths only
#   ci/results.sh verify-text DIR      verify what ci/sim-repeat.py wrote
#   ci/results.sh verify-sweep DIR     verify the report of the full power cut sweep
#   ci/results.sh sweep-passed DIR     the same, and it must be a pass of the whole sweep
#   ci/results.sh self-test            prove that all three refuse what they must
#   ci/results.sh fetch GROUP DIR SHA  on GitHub: results of the merged pull request
#   ci/results.sh digests DIR GROUP... merge the SHA256SUMS of all reports in DIR,
#                                      and fail if one of the GROUPs has none
#
# GROUP is a group of ci/groups.nix, such as native or host-shell. The directory
# is a file:// Nix binary cache.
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

# The names ci/default.nix gives its outputs: only these groups, no other name. A firmware image, its `objects`
# output and a vendor source tree all have other names. This holds even if the
# allowlist is wrong, for example because an image was added to a group.
stored_name='^/nix/store/[0-9a-z]{32}-ci-(report-[a-z0-9-]+|digest-[a-z0-9-]+|image-digests|(early|storage)-images|v1|native|full-ctf|sim-(native|usbip|ctf)|host-(apps|ctf|network|settings|shell|transport))$'

is_text() {
  [ "$(tr -d '\0' <"$1" | wc -c)" -eq "$(stat -c %s "$1")" ]
}

# find_all ARGUMENT...: what `find` lists, in the array `files` of the caller. A
# guard must not pass because it could not read everything.
find_all() {
  mapfile -d '' -t files < <(find "$@" -print0)
  wait "$!" || die "cannot list everything in $1"
}

# verify ALLOWLIST PATH...: the closure of the paths must stay inside the
# allowlist, carry the names above, and hold nothing but small text files.
verify() {
  local allowed=$1 closure path file size target bad=0 files
  shift
  closure=$(nix-store --query --requisites "$@" | sort -u) || die "cannot list what the paths need"
  while read -r path; do
    if ! grep -qxF "$path" <<<"$allowed" || ! [[ $path =~ $stored_name ]]; then
      echo "forbidden: $path is not a CI report" >&2
      bad=1
      continue
    fi
    size=0
    find_all "$path" -type f
    for file in "${files[@]}"; do
      size=$((size + $(stat -c %s "$file")))
      if ! is_text "$file"; then
        echo "forbidden: $file is not text" >&2
        bad=1
      fi
    done
    if [ "$size" -gt "$max_report_bytes" ]; then
      echo "forbidden: $path holds more than $max_report_bytes bytes" >&2
      bad=1
    fi
    # The workflow copies the reports with links followed, so a link may only
    # lead to another verified path.
    find_all "$path" -type l
    for file in "${files[@]}"; do
      target=$(readlink "$file")
      if ! grep -qxF "$target" <<<"$allowed"; then
        echo "forbidden: $file links to $target" >&2
        bad=1
      fi
    done
  done <<<"$closure"
  [ "$bad" -eq 0 ] || die "refusing to store these results"
}

# verify_text DIR: the results of ci/sim-repeat.py.
verify_text() {
  verify_files "$1" results.json '^(results\.json|logs/set[0-9]{2}-tufty2350-sim-[a-z0-9-]+\.log)$' "$max_report_bytes"
}

# verify_sweep DIR: the report of tools/sim/powercut.py, for nightly.yml. It also
# goes into the Actions cache, so the limit is far below 1 MB.
verify_sweep() {
  verify_files "$1" report.txt '^report\.txt$' $((256 * 1024))
}

# sweep_passed DIR: the report is good and says that the whole sweep passed. A
# part of the sweep ends with "result: ok" too, but names its options.
sweep_passed() {
  local report=$1/report.txt name
  verify_sweep "$1"
  [ "$(tail -n 1 "$report")" = 'result: ok' ] || die "the sweep did not pass"
  grep -qxF 'run again: nix run .#sim-powercut --' "$report" || die "this was not the whole sweep"
  for name in first select erase wifi; do
    grep -qE "^$name: ([1-9][0-9]*) units .*, \1 of them cut, " "$report" || die "the sweep did not cut every unit of $name"
  done
}

# verify_files DIR REQUIRED PATTERN BYTES: text files that are no store paths. The
# rules are: only names that match, REQUIRED among them, no link, printable UTF-8
# only, and a size limit for all files together.
verify_files() {
  local dir=$1 required=$2 pattern=$3 limit=$4 file name size=0 bad=0 files
  [ -d "$dir" ] && [ ! -L "$dir" ] || die "$dir is not a directory"
  [ -f "$dir/$required" ] || die "$dir has no $required"
  find_all "$dir" -mindepth 1
  for file in "${files[@]}"; do
    name=${file#"$dir"/}
    if [ "$name" = logs ] && [[ $pattern == *logs/* ]] && [ -d "$file" ] && [ ! -L "$file" ]; then continue; fi
    if [ -L "$file" ] || [ ! -f "$file" ]; then
      echo "forbidden: $name is not a plain file" >&2
      bad=1
      continue
    fi
    if ! [[ $name =~ $pattern ]]; then
      echo "forbidden: $name is not a result" >&2
      bad=1
    fi
    if ! is_text "$file" || ! iconv -f UTF-8 -t UTF-8 "$file" >/dev/null 2>&1 ||
      [ "$(tr -d '\001-\010\013-\037\177' <"$file" | wc -c)" -ne "$(stat -c %s "$file")" ]; then
      echo "forbidden: $name is not text" >&2
      bad=1
    fi
    size=$((size + $(stat -c %s "$file")))
  done
  if [ "$size" -gt "$limit" ]; then
    echo "forbidden: $dir holds more than $limit bytes" >&2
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

# same_images GROUP: read "NAME IMAGE DIGEST SUMS" lines, store paths, and compare each
# image with the digests in the two files. A digest is a stored result, so the
# image that a check used here may be another build than the one it came from.
# An image that is not here was used by no check of this run.
same_images() {
  local name image digest sums line lines file bad=0 reports error
  while read -r name image digest sums; do
    if ! error=$(nix-store --check-validity "$image" 2>&1); then
      [ ! -e "$image" ] || die "$image is there, but Nix cannot say if it is valid: $error"
      echo "not on this runner: $name"
      continue
    fi
    lines=$(cd "$image" && sha256sum -- *.uf2 | sed "s|  |  $name/|") || die "$name has no UF2 file"
    while read -r line; do
      # Its bytes depend on the machine, see docs/reference-build.md.
      [[ $line != *"  tufty2350-reference/tufty2350-reference-with-filesystem.uf2" ]] || continue
      reports=0
      for file in "$digest" "$sums"; do
        # After a failed check one of them can be missing.
        [ -e "$file" ] || continue
        reports=$((reports + 1))
        grep -qxF "$line" "$file" || { echo "not in $file: $line" >&2; bad=1; }
      done
      echo "compared with $reports files: ${line#*  }"
    done <<<"$lines"
  done
  [ "$bad" -eq 0 ] || die "a check used another image than the one in the report.
If the digest is a stored one, it comes back until its cache entries are gone:
  gh cache list --key results-$1-    then for each: gh cache delete ID"
}

# digests DIR GROUP...: print every digest that the reports in DIR hold, once.
# Each job builds its own images, so the same image must have the same digest in
# every job. Each GROUP must have a report with digests.
digests() {
  local dir=$1 sums twice group
  shift
  # download-artifact makes a directory per report, but not for a single one.
  for group in "$@"; do
    [ -s "$dir/report-$group/SHA256SUMS" ] || { [ $# -eq 1 ] && [ -s "$dir/SHA256SUMS" ]; } ||
      die "the report of $group has no digests"
  done
  sums=$(find "$dir" -maxdepth 2 -name SHA256SUMS -exec cat {} + | sort -u | sort -k2) || die "cannot read every report in $dir"
  [ -n "$sums" ] || die "$dir has no digests"
  twice=$(awk '{ print $2 }' <<<"$sums" | uniq -d)
  [ -z "$twice" ] || die "the jobs built different images: $twice"
  echo "$sums"
}

self_test_digests() {
  local tmp
  tmp=$(mktemp -d)
  trap 'rm -rf "$tmp"' RETURN
  mkdir -p "$tmp"/{same,other,none}/{a,b}
  printf '%s\n' '11  x/x.uf2' '22  y/y.uf2' | tee "$tmp/same/a/SHA256SUMS" >"$tmp/other/a/SHA256SUMS"
  echo '22  y/y.uf2' >"$tmp/same/b/SHA256SUMS"
  echo '33  y/y.uf2' >"$tmp/other/b/SHA256SUMS"
  expect_from digests ok "$tmp/same"
  expect_from digests ok "$tmp/same/a"
  [ "$(digests "$tmp/same" | wc -l)" -eq 2 ] || die "self-test: a digest is missing or there twice"
  expect_from digests refused "$tmp/other"
  expect_from digests refused "$tmp/none"
  # Every group that builds images needs a report with digests.
  mkdir "$tmp/run" && cp -r "$tmp/same/a" "$tmp/run/report-v1" && cp -r "$tmp/same/b" "$tmp/run/report-native"
  expect_from digests ok "$tmp/run" v1 native
  expect_from digests ok "$tmp/same/a" v1
  expect_from digests refused "$tmp/run" v1 native sim-ctf
  : >"$tmp/run/report-native/SHA256SUMS"
  expect_from digests refused "$tmp/run" v1 native
}

self_test_images() {
  local tmp image fs=tufty2350-reference-with-filesystem.uf2
  tmp=$(mktemp -d)
  trap 'rm -rf "$tmp"' RETURN
  mkdir "$tmp/fake-image" "$tmp/fake-empty"
  echo a >"$tmp/fake-image/a.uf2"
  echo b >"$tmp/fake-image/$fs"
  image=$(nix-store --add "$tmp/fake-image")
  (cd "$image" && sha256sum -- *.uf2 | sed "s|  |  tufty2350-reference/|") >"$tmp/good"
  sed "/$fs/s/^..../0000/" "$tmp/good" >"$tmp/other-fs"
  sed "/a.uf2/s/^..../0000/" "$tmp/good" >"$tmp/bad"
  # shellcheck disable=SC2329 # expect_from calls it.
  images_case() {
    same_images early-images <<<"tufty2350-reference $1 $tmp/$2 $tmp/$3"
  }
  expect_from images_case ok "$image" good good
  expect_from images_case ok "$image" good missing
  expect_from images_case ok "$image" other-fs other-fs
  expect_from images_case refused "$image" bad good
  expect_from images_case refused "$image" good bad
  expect_from images_case ok "/nix/store/00000000000000000000000000000000-absent" bad bad
  expect_from images_case refused "$(nix-store --add "$tmp/fake-empty")" good good
  # On the disk, but not known to Nix.
  expect_from images_case refused "$tmp/fake-image" good good
  # `export` makes the comparison. This nix names an image with a wrong digest.
  printf '#!/bin/sh\necho "tufty2350-reference %s %s %s"\n' "$image" "$tmp/bad" "$tmp/bad" >"$tmp/nix"
  chmod +x "$tmp/nix"
  [[ $(PATH=$tmp:$PATH "$0" export early-images "$tmp/results" 2>&1 || true) == *"used another image"* ]] ||
    die "self-test: export does not compare the images"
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

self_test_sweep() {
  local tmp name
  tmp=$(mktemp -d)
  trap 'rm -rf "$tmp"' RETURN
  for name in good empty uf2 name log link large; do
    mkdir "$tmp/$name"
    printf 'tufty2350-sim-powercut\nresult: ok\n' >"$tmp/$name/report.txt"
  done
  expect_from verify_sweep ok "$tmp/good"
  rm "$tmp/empty/report.txt"
  printf 'UF2\n\x57\x51\x5d\x9e\0\0' >"$tmp/uf2/report.txt"
  echo text >"$tmp/name/cut-wifi-2-torn.bin"
  mkdir "$tmp/log/logs"
  ln -sf /etc/hostname "$tmp/link/report.txt"
  head -c $((256 * 1024 + 1)) /dev/zero | tr '\0' x >"$tmp/large/report.txt"
  for name in empty uf2 name log link large; do
    expect_from verify_sweep refused "$tmp/$name"
  done
  # Text, but no pass of the whole sweep.
  expect_from sweep_passed refused "$tmp/good"
  mkdir "$tmp/full"
  printf '%s\n' 'first: 4 units (2 erases, 2 programs), 4 of them cut, 12 cuts, 5 boots' \
    'select: 3 units (0 erases, 3 programs), 3 of them cut, 9 cuts, 7 boots' \
    'erase: 5 units (2 erases, 3 programs), 5 of them cut, 15 cuts, 12 boots' \
    'wifi: 119 units (7 erases, 112 programs), 119 of them cut, 357 cuts, 355 boots' \
    'run again: nix run .#sim-powercut --' 'total 711 s wall, 4 jobs' 'result: ok' >"$tmp/full/report.txt"
  expect_from sweep_passed ok "$tmp/full"
  for name in 's/^result: ok/result: FAIL/' 's/ --$/ -- --ci/' 's/ --$/ -- --scenario select/' '/^wifi/d' \
    's/ 119 of them/ 2 of them/' '$d'; do
    sed "$name" "$tmp/full/report.txt" >"$tmp/good/report.txt"
    expect_from sweep_passed refused "$tmp/good"
  done
  cp "$tmp/full/report.txt" "$tmp/name/"
  expect_from sweep_passed refused "$tmp/name"
}

# A `find` that lists what is there and then fails, as for a folder that it may
# not read. Each guard must then refuse what it accepts otherwise.
self_test_find() {
  local tmp real path
  tmp=$(mktemp -d)
  trap 'rm -rf "$tmp"' RETURN
  real=$(command -v find)
  mkdir -p "$tmp/bin" "$tmp/report-v1" "$tmp/sweep" "$tmp/text"
  printf '#!/bin/sh\n"%s" "$@"\nexit 1\n' "$real" >"$tmp/bin/find"
  chmod +x "$tmp/bin/find"
  echo '11  x/x.uf2' >"$tmp/report-v1/SHA256SUMS"
  echo text >"$tmp/sweep/report.txt"
  echo text >"$tmp/text/results.json"
  echo text >"$tmp/ci-report-find"
  path=$(nix-store --add "$tmp/ci-report-find")
  # shellcheck disable=SC2329 # expect_from calls it.
  broken_find() { PATH=$tmp/bin:$PATH "$@"; }
  expect_from verify ok "$path" "$path"
  expect_from broken_find refused verify "$path" "$path"
  expect_from verify_sweep ok "$tmp/sweep"
  expect_from broken_find refused verify_sweep "$tmp/sweep"
  expect_from verify_text ok "$tmp/text"
  expect_from broken_find refused verify_text "$tmp/text"
  expect_from digests ok "$tmp" v1
  expect_from broken_find refused digests "$tmp" v1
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
  for name in early-images v1 sim-usbip host-shell; do
    path=$(nix-store --add "$(cp "$tmp/ci-report-fake" "$tmp/ci-$name" && echo "$tmp/ci-$name")")
    expect ok "$path" "$path"
  done
  for name in images sim host tufty2350-netnative sim-native-objects native-3.1.1; do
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
  self_test_sweep
  self_test_find
  self_test_digests
  self_test_images
  exit
fi
if [ "${1:-}" = digests ]; then
  [ $# -ge 2 ] || die "usage: ci/results.sh digests DIR [GROUP...]"
  digests "${2%/}" "${@:3}"
  exit
fi
if [ "${1:-}" = verify-text ]; then
  [ $# -eq 2 ] || die "usage: ci/results.sh verify-text DIR"
  verify_text "${2%/}"
  echo "$2 may be uploaded"
  exit
fi
if [ "${1:-}" = verify-sweep ]; then
  [ $# -eq 2 ] || die "usage: ci/results.sh verify-sweep DIR"
  verify_sweep "${2%/}"
  echo "$2 may be stored"
  exit
fi
if [ "${1:-}" = sweep-passed ]; then
  [ $# -eq 2 ] || die "usage: ci/results.sh sweep-passed DIR"
  sweep_passed "${2%/}"
  echo "$2 is a pass of the whole sweep"
  exit
fi
[ $# -ge 2 ] || die "usage: ci/results.sh key|build|export|verify|fetch GROUP [...], digests DIR, verify-text DIR, verify-sweep DIR, sweep-passed DIR, or self-test"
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
    # shellcheck disable=SC2016 # Nix fills these in.
    images=$(nix eval --raw ".#ci-$group" --apply 'g: toString (builtins.attrValues (builtins.mapAttrs (name: image:
      "${name} ${image} ${g.stored."digests/${name}"} ${g.stored.SHA256SUMS}\n") g.images))')
    # Before anything is stored, so that this run saves no wrong digest. One that
    # was restored comes back until its cache entry is deleted or the image changes.
    if [ -n "$images" ]; then same_images "$group" <<<"$images"; fi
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
    find_all "$dir/nar" -type f
    [ ${#files[@]} -le "$(wc -l <<<"$written")" ] ||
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
