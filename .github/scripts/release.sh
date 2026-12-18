#!/usr/bin/env bash
set -euo pipefail

fail() {
    printf '%s\n' "$*" >&2
    exit 1
}

tag=${GITHUB_REF_NAME:?}
[[ ${GITHUB_REF:-} == "refs/tags/$tag" && $tag =~ ^v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$ ]] \
    || fail "Expected a stable vX.Y.Z tag"
version=${tag#v}
revision=$(git rev-parse HEAD)
repository=dermute/inboxone
[[ ${GITHUB_REPOSITORY:-} == "$repository" ]] || fail "Unexpected release repository"
source_url="https://github.com/$repository"
image_repository="ghcr.io/$repository"
release_image="$image_repository:$version"
verified_image=inboxone:verified
archive=/tmp/inboxone-image.tar
title="inboxone $version"

check_remote_tag() {
    local remote_revision
    remote_revision=$(
        git ls-remote --exit-code origin "$GITHUB_REF" "${GITHUB_REF}^{}" |
            awk -v ref="$GITHUB_REF" '
                $2 == ref { object = $1 }
                $2 == ref "^{}" { peeled = $1 }
                END { print (peeled ? peeled : object) }
            '
    ) || fail "Cannot resolve $tag on origin"
    [[ $remote_revision == "$revision" ]] || fail "$tag on origin does not point to $revision"
}

registry_read_token() {
    local basic_token
    basic_token=$(printf '%s:%s' "${GITHUB_ACTOR:?}" "${GH_TOKEN:?}" | base64 -w 0)
    printf 'Authorization: Basic %s\n' "$basic_token" |
        curl --fail --silent --show-error --max-time 30 --header @- --get \
            --data-urlencode 'service=ghcr.io' --data-urlencode "scope=repository:$repository:pull" \
            https://ghcr.io/token |
        jq -er '.token | select(test("^[A-Za-z0-9._~+/-]+=*$"))'
}

# Report the image ID and manifest digest, or leave both empty for a missing tag.
# Accept indexes so they are rejected explicitly instead of mistaken for a missing tag.
remote_image() {
    local response manifest status image_id manifest_hash
    local accept="application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json, application/vnd.oci.image.index.v1+json, application/vnd.docker.distribution.manifest.list.v2+json"
    response=$(printf 'Authorization: Bearer %s\n' "$registry_token" |
        curl --silent --show-error --max-time 30 --header @- --header "Accept: $accept" \
            --write-out $'\n%{http_code}' "https://ghcr.io/v2/$repository/manifests/$version")
    status=${response##*$'\n'}
    manifest=${response%$'\n'*}
    if [[ $status == 200 ]]; then
        image_id=$(jq -er '.config.digest | select(test("^sha256:[0-9a-f]{64}$"))' <<< "$manifest") \
            || fail "Expected a single image manifest for $release_image"
        manifest_hash=$(printf '%s' "$manifest" | sha256sum)
        printf '%s sha256:%s\n' "$image_id" "${manifest_hash%% *}"
    elif [[ $status != 404 ]] ||
        ! jq -e '.errors | (length == 1 and .[0].code == "MANIFEST_UNKNOWN")' <<< "$manifest" >/dev/null; then
        fail "Could not read the manifest for $release_image (HTTP $status)"
    fi
}

check_image_labels() {
    docker image inspect --format '{{json .Config.Labels}}' "$verified_image" |
        jq -e --arg source "$source_url" --arg revision "$revision" --arg version "$version" '
            ."org.opencontainers.image.source" == $source and
            ."org.opencontainers.image.revision" == $revision and
            ."org.opencontainers.image.version" == $version
        ' >/dev/null || fail "Image labels do not match $tag at $revision"
}

case ${1:-} in
    check)
        check_remote_tag
        git merge-base --is-ancestor "$revision" refs/remotes/origin/main \
            || fail "$tag must point to a commit on origin/main"
        python3 - "$version" <<'PY'
import json
import sys
import tomllib
from pathlib import Path

expected = sys.argv[1]
frontend = Path("frontend/package.json")
backend = Path("backend/pyproject.toml")
versions = {
    frontend: json.loads(frontend.read_text())["version"],
    backend: tomllib.loads(backend.read_text())["project"]["version"],
}
for path, version in versions.items():
    if version != expected:
        sys.exit(f"{path} has version {version!r}, expected {expected}")
PY
        printf 'version=%s\nrevision=%s\n' "$version" "$revision" >> "$GITHUB_OUTPUT"
        ;;
    prepare)
        registry_token=$(registry_read_token)
        remote=$(remote_image)
        read -r _ digest <<< "$remote"
        if [[ -n $digest ]]; then
            docker pull "$image_repository@$digest"
            docker tag "$image_repository@$digest" "$verified_image"
        else
            docker build --platform linux/amd64 --pull --no-cache -f docker/Dockerfile -t "$verified_image" \
                --label "org.opencontainers.image.source=$source_url" \
                --label "org.opencontainers.image.revision=$revision" \
                --label "org.opencontainers.image.version=$version" .
        fi
        check_image_labels
        ;;
    publish)
        check_remote_tag
        release=$(gh api graphql -f tag="$tag" -f query='
            query ($tag: String!) {
                repository(owner: "dermute", name: "inboxone") {
                    release(tagName: $tag) {
                        name
                        isDraft
                        isPrerelease
                        tagCommit { oid }
                    }
                }
            }
        ' | jq -ce '.data.repository | select(type == "object" and has("release"))')
        release_exists=$(jq -r '.release != null' <<< "$release")
        if [[ $release_exists == true ]]; then
            jq -e --arg title "$title" --arg revision "$revision" '
                .release | .name == $title and .isDraft == false and
                .isPrerelease == false and .tagCommit.oid == $revision
            ' <<< "$release" >/dev/null || fail "A different GitHub release already uses $tag"
        fi

        docker load -i "$archive"
        check_image_labels
        # Docker can report a manifest ID for the local image. Compare config bytes instead.
        config_path=$(tar -xOf "$archive" manifest.json |
            jq -er 'if length == 1 then .[0].Config else error("Expected one image in artifact") end')
        config_hash=$(tar -xOf "$archive" -- "$config_path" | sha256sum)
        verified_id="sha256:${config_hash%% *}"
        registry_token=$(registry_read_token)
        remote=$(remote_image)
        if [[ -z $remote ]]; then
            [[ $release_exists == false ]] || fail "The existing release is missing $release_image"
            check_remote_tag
            docker tag "$verified_image" "$release_image"
            docker push --platform linux/amd64 "$release_image"
            for attempt in 1 2 3 4 5; do
                remote=$(remote_image)
                [[ -z $remote ]] || break
                sleep 2
            done
        fi
        read -r image_id digest <<< "$remote"
        [[ $image_id == "$verified_id" ]] || fail "$release_image does not match the verified image"
        printf 'Verified published image %s@%s\n' "$image_repository" "$digest"

        if [[ $release_exists == false ]]; then
            check_remote_tag
            notes="docs/releases/$version.md"
            args=(--repo "$repository" --verify-tag --title "$title")
            if [[ -f $notes ]]; then
                args+=(--notes-file "$notes")
            else
                args+=(--generate-notes --notes "Container image $release_image.")
            fi
            gh release create "$tag" "${args[@]}"
        fi
        ;;
    *)
        fail "Expected check, prepare or publish"
        ;;
esac
