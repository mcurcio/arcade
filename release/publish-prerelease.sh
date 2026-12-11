#!/usr/bin/env bash
# Publishes a pull request's preview as a GitHub prerelease (docs/release.md#publishing), through the
# REST API with `gh api` and the workflow's GITHUB_TOKEN (contents: write):
#
#   GH_REPO=owner/repo release/publish-prerelease.sh <tag> <target-sha> <pr> <assets-dir>
#
# 1. Removes a release already at <tag> (a rerun of the same run reuses its run number).
# 2. Creates a draft, uploads every file in <assets-dir> as an asset, then publishes it, so the tag
#    and a complete set of assets appear together.
# 3. Keeps only the newest prerelease of the pull request: every other v*-pr.<pr>.<run> release and
#    its tag is deleted, drafts left by cancelled runs included, except the tags named in
#    $KEEP_PRERELEASES (separated by spaces or commas; the repository variable of that name), which a
#    flashed preview card names and needs (docs/release.md#publishing).
#
# Prints the release's html_url on its last line.
set -euo pipefail

[ "$#" -eq 4 ] || { echo "usage: GH_REPO=owner/repo $0 <tag> <target-sha> <pr> <assets-dir>" >&2; exit 2; }
tag=$1 target=$2 pr=$3 assets=$4
: "${GH_REPO:?set GH_REPO to owner/repo}"
repo=$GH_REPO

[[ "$pr" =~ ^[1-9][0-9]*$ ]] || { echo "publish-prerelease: pull request $pr is not a number" >&2; exit 2; }
[[ "$tag" =~ ^v[0-9]+\.[0-9]+\.[0-9]+-pr\.${pr}\.([1-9][0-9]*)$ ]] ||
	{ echo "publish-prerelease: $tag is not a preview tag of pull request $pr" >&2; exit 2; }
run=${BASH_REMATCH[1]}

shopt -s nullglob
files=("$assets"/*)
[ "${#files[@]}" -gt 0 ] || { echo "publish-prerelease: $assets holds no files" >&2; exit 1; }
for file in "${files[@]}"; do
	name=${file##*/}
	[ -f "$file" ] || { echo "publish-prerelease: $file is not a file" >&2; exit 1; }
	# GitHub renames other names, and Packages names its files exactly (docs/release.md#asset-names).
	[[ "$name" =~ ^[A-Za-z0-9._-]+$ ]] || { echo "publish-prerelease: $name is not a name GitHub keeps" >&2; exit 1; }
done

delete_release() { # <id> <tag>
	gh api --method DELETE "repos/$repo/releases/$1" >/dev/null
	# A draft has no tag yet; anything else that fails here is a real failure.
	if ! out=$(gh api --method DELETE "repos/$repo/git/refs/tags/$2" 2>&1); then
		case "$out" in
		*"Reference does not exist"* | *"Not Found"* | *"HTTP 404"* | *"HTTP 422"*) ;;
		*) echo "$out" >&2; return 1 ;;
		esac
	fi
	echo "publish-prerelease: deleted release $2 ($1)" >&2
}

# One "<id>\t<tag>\t<draft>" line per release of this pull request.
pr_releases() {
	gh api --paginate "repos/$repo/releases?per_page=100" \
		--jq ".[] | select(.tag_name | test(\"^v[0-9]+\\\\.[0-9]+\\\\.[0-9]+-pr\\\\.${pr}\\\\.[1-9][0-9]*$\")) | [.id, .tag_name, .draft] | @tsv"
}

while IFS=$'\t' read -r id old_tag _draft; do
	if [ "$old_tag" = "$tag" ]; then delete_release "$id" "$old_tag"; fi
done < <(pr_releases)

body="Preview of pull request #$pr (run $run, commit $target). Flat apt repository: this release's
download URL with Suites ./; image: arcade-base-${tag#v}.img.xz. docs/release.md#publishing"
created=$(gh api --method POST "repos/$repo/releases" \
	-f tag_name="$tag" -f target_commitish="$target" -f name="$tag" -f body="$body" \
	-F draft=true -F prerelease=true --jq '[.id, .upload_url] | @tsv')
IFS=$'\t' read -r id upload_url <<<"$created"
upload_url=${upload_url%%\{*}
echo "publish-prerelease: draft $id for $tag" >&2

for file in "${files[@]}"; do
	name=${file##*/}
	uploaded=$(gh api --method POST -H "Content-Type: application/octet-stream" \
		"$upload_url?name=$name" --input "$file" --jq '.name')
	[ "$uploaded" = "$name" ] || { echo "publish-prerelease: GitHub named $name as $uploaded" >&2; exit 1; }
	echo "publish-prerelease: uploaded $name" >&2
done

published=$(gh api --method PATCH "repos/$repo/releases/$id" -F draft=false \
	--jq '[.tag_name, (.draft | tostring), (.prerelease | tostring), .html_url] | @tsv')
IFS=$'\t' read -r p_tag p_draft p_pre html_url <<<"$published"
if [ "$p_tag" != "$tag" ] || [ "$p_draft" != false ] || [ "$p_pre" != true ]; then
	echo "publish-prerelease: published $published, expected $tag as a prerelease" >&2
	exit 1
fi

# Tags kept on request: a preview card trusts only its own prerelease's key, so deleting the
# prerelease its profile names strands it until a reflash.
keep=" $(printf '%s' "${KEEP_PRERELEASES:-}" | tr ',' ' ') "

# Keep the newest: this run's, unless a later run of the same pull request already published.
newest=$run
lines=$(pr_releases)
while IFS=$'\t' read -r id old_tag draft; do
	[ -n "$old_tag" ] || continue
	old_run=${old_tag##*.}
	if [ "$draft" = false ] && [ "$old_run" -gt "$newest" ]; then newest=$old_run; fi
done <<<"$lines"
while IFS=$'\t' read -r id old_tag draft; do
	[ -n "$old_tag" ] || continue
	old_run=${old_tag##*.}
	if [ "$old_run" -eq "$newest" ]; then continue; fi
	if [[ "$keep" == *" $old_tag "* ]]; then
		echo "publish-prerelease: kept $old_tag (KEEP_PRERELEASES)" >&2
		continue
	fi
	# A later run's draft is that run's work in progress.
	if [ "$draft" = true ] && [ "$old_run" -gt "$run" ]; then continue; fi
	delete_release "$id" "$old_tag"
done <<<"$lines"

echo "$html_url"
