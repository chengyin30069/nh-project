#!/usr/bin/env bash
set -euo pipefail

if (( $# < 2 )); then
    printf 'Usage: %s WORK_DIRECTORY LABEL=GIT_REF [LABEL=GIT_REF ...]\n' "$0" >&2
    exit 2
fi

repo=$(git -C "$(dirname "$0")" rev-parse --show-toplevel)
work=$1
shift
labels=()
hashes=()
for revision in "$@"; do
    label=${revision%%=*}
    ref=${revision#*=}
    if [[ "$revision" != *=* || ! "$label" =~ ^[a-z0-9_-]+$ || -z "$ref" ]]; then
        printf 'Invalid revision %s. Use LABEL=GIT_REF.\n' "$revision" >&2
        exit 2
    fi
    if ! hash=$(git -C "$repo" rev-parse --verify --quiet --end-of-options "$ref^{commit}"); then
        printf 'Git ref %s for %s is missing or does not resolve to a commit.\n' "$ref" "$label" >&2
        exit 2
    fi
    labels+=("$label")
    hashes+=("$hash")
done

if ! docker_info=$(docker version); then
    printf 'Docker is required. Check that docker version can reach the daemon.\n' >&2
    exit 1
fi
mkdir -p "$work"
work=$(realpath "$work")
if [[ -e "$work/seed" || -e "$work/results" ]]; then
    printf 'Choose a fresh workspace: %s\n' "$work" >&2
    exit 2
fi
mkdir "$work/results"
cpu_limit=${NH_PROFILE_CPUS:-2}
memory_limit=${NH_PROFILE_MEMORY:-1g}
concurrency=${NH_PROFILE_CONCURRENCY:-4}
images=()
profile_dir="$repo/profiling"
host=$(uname -n)
{
    uname -a
    cat /proc/meminfo
    lscpu
    findmnt -T "$work"
    printf '%s\n' "$docker_info"
} > "$work/results/host.txt"

for i in "${!labels[@]}"; do
    label=${labels[i]}
    hash=${hashes[i]}
    build=$(mktemp -d)
    git -C "$repo" archive "$hash" | tar -x -C "$build"
    image="nh-profiling:$hash"
    printf 'Building %s (%s)\n' "$label" "$hash" >&2
    if ! docker build -f "$build/server.Dockerfile" -t "$image" "$build" >&2; then
        rm -rf -- "$build"
        exit 1
    fi
    rm -rf -- "$build"
    images+=("$image")
    image_details=$(docker image inspect -f '{{.Id}} {{.Size}}' "$image")
    printf '%s\t%s\t%s\n' "$label" "$hash" "$image_details"
done > "$work/results/images.tsv"

run() {
    local image=$1
    shift
    docker run --rm --network none --cpus "$cpu_limit" --memory "$memory_limit" --memory-swap "$memory_limit" \
        --pids-limit 128 --user "$(id -u):$(id -g)" -e PYTHONUNBUFFERED=1 \
        --mount "type=bind,src=$profile_dir,dst=/profiling,readonly" \
        --mount "type=bind,src=$work,dst=/work" \
        --mount "type=bind,src=$work/results,dst=/results" \
        --entrypoint python3 "$image" /profiling/benchmark.py "$@"
}
printf 'host=%s\ncpus=%s\nmemory=%s\nconcurrency=%s\n' "$host" "$cpu_limit" "$memory_limit" "$concurrency" \
    > "$work/results/parameters.txt"
run "${images[0]}" prepare
failure=0
for records in 15000 30000; do
    for trial in 1 2 3; do
        for ((i=0; i<${#labels[@]}; i++)); do
            n=$(((i+trial-1) % ${#labels[@]}))
            printf 'Running %s with %s metadata records, trial %s\n' "${labels[n]}" "$records" "$trial"
            run "${images[n]}" trial --label "${labels[n]}" --records "$records" --trial "$trial" \
                --concurrency "$concurrency" || failure=1
        done
    done
    if [[ ${NH_PROFILE_INSTRUMENT:-0} == 1 ]]; then
        for ((n=0; n<${#labels[@]}; n++)); do
            run "${images[n]}" trial --label "${labels[n]}" --records "$records" --trial 4 \
                --concurrency "$concurrency" --instrument || failure=1
        done
    fi
done
run "${images[0]}" summarize
printf 'Results: %s/results\n' "$work"
exit "$failure"
