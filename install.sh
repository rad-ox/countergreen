#!/bin/sh
# COUNTERGREEN Free installer (Linux / macOS).
# Works offline from an extracted release archive (bin/cg present) or downloads
# the pinned SHA-256-verified Free release archive from GitHub Releases.
# Needs no administrator rights and never edits shell profiles.
set -eu

here=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
repo=${COUNTERGREEN_RELEASE_REPO:-rad-ox/countergreen}
version=
if [ -f "$here/VERSION" ]; then
	version=$(tr -d ' \t\r\n' < "$here/VERSION")
fi
version=${COUNTERGREEN_VERSION:-${version:-0.4.1}}

prefix=$HOME/.local
skills_dir=$HOME/.copilot/skills
with_skill=1
dry=0
action=install
bad=

need() {
	if [ $# -lt 2 ] || [ -z "$2" ]; then
		bad="$1"
		action=bad
		return 1
	fi
}

while [ $# -gt 0 ]; do
	case $1 in
	--prefix=*) prefix=${1#*=} ;;
	--prefix) need "$@" && prefix=$2 && shift ;;
	--skills-dir=*) skills_dir=${1#*=} ;;
	--skills-dir) need "$@" && skills_dir=$2 && shift ;;
	--version=*) version=${1#*=} ;;
	--version) need "$@" && version=$2 && shift ;;
	--no-skill) with_skill=0 ;;
	--dry-run) dry=1 ;;
	--uninstall) action=uninstall ;;
	-h | --help) action=help ;;
	*) bad=$1 action=bad ;;
	esac
	[ "$action" = bad ] && break
	shift
done

usage() {
	cat <<'TXT'
Usage: ./install.sh [options]

Install COUNTERGREEN Free (cg binary + MIT skill, verifier, scripts, schemas).
Works offline from a release archive or downloads a SHA-256-verified release
archive from GitHub Releases. Never requires root or modifies shell profiles.

Options:
  --prefix DIR       install cg into DIR/bin and open surface into
                     DIR/share/countergreen (default: ~/.local)
  --skills-dir DIR   agent skill directory (default: ~/.copilot/skills)
  --version X.Y.Z    release version to download when running outside an archive
  --no-skill         skip linking the countergreen agent skill
  --dry-run          print planned actions without writing
  --uninstall        remove files installed by this script
  -h, --help         show this help
TXT
}

die() {
	printf 'countergreen install: %s\n' "$*" >&2
	exit 1
}

run() {
	if [ "$dry" = 1 ]; then
		printf '  [dry-run] %s\n' "$*"
	else
		"$@"
	fi
}

detect_platform() {
	os=$(uname -s | tr '[:upper:]' '[:lower:]')
	arch=$(uname -m)
	case "$os" in
	linux) ;;
	darwin) ;;
	*) die "unsupported OS: $os" ;;
	esac
	case "$arch" in
	x86_64 | amd64) arch=x86_64 ;;
	arm64 | aarch64) arch=arm64 ;;
	*) die "unsupported architecture: $arch" ;;
	esac
	printf '%s-%s' "$os" "$arch"
}

verify_sha256() {
	sums=$1
	archive=$2
	expected=$(awk -v f="$archive" '$2 == f || $2 == "*" f { print $1; exit }' "$sums")
	[ -n "$expected" ] || die "archive $archive not listed in SHA256SUMS"
	if command -v sha256sum >/dev/null 2>&1; then
		actual=$(sha256sum "$archive" | awk '{print $1}')
	elif command -v shasum >/dev/null 2>&1; then
		actual=$(shasum -a 256 "$archive" | awk '{print $1}')
	else
		die "neither sha256sum nor shasum found to verify archive digest"
	fi
	[ "$actual" = "$expected" ] || die "SHA-256 mismatch for $archive (expected $expected, got $actual)"
}

case "$action" in
help)
	usage
	exit 0
	;;
bad)
	printf 'countergreen install: invalid option: %s\n\n' "$bad" >&2
	usage >&2
	exit 2
	;;
uninstall)
	share_dir=$prefix/share/countergreen
	bin_path=$prefix/bin/cg
	skill_link=$skills_dir/countergreen
	agents_link=$HOME/.agents/skills/countergreen
	printf 'Uninstalling COUNTERGREEN from %s\n' "$prefix"
	[ -e "$bin_path" ] || [ -L "$bin_path" ] && run rm -f "$bin_path"
	[ -L "$skill_link" ] && run rm -f "$skill_link"
	if [ -L "$agents_link" ] && [ "$agents_link" != "$skill_link" ]; then
		agents_target=$(readlink "$agents_link" 2>/dev/null || true)
		case "$agents_target" in
		"$share_dir" | "$share_dir"/*) run rm -f "$agents_link" ;;
		esac
	fi
	[ -d "$share_dir" ] && run rm -rf "$share_dir"
	printf 'Done.\n'
	exit 0
	;;
esac

src_dir=$here
tmp_dir=
cleanup() {
	if [ -n "$tmp_dir" ] && [ -d "$tmp_dir" ]; then
		rm -rf "$tmp_dir"
	fi
}
trap cleanup EXIT

if [ ! -x "$src_dir/bin/cg" ]; then
	plat=$(detect_platform)
	archive="cg-free-v${version}-${plat}.tar.gz"
	base_url="https://github.com/${repo}/releases/download/v${version}"
	if [ "$dry" = 1 ]; then
		printf '  [dry-run] download %s/%s and verify SHA256SUMS\n' "$base_url" "$archive"
	else
		command -v curl >/dev/null 2>&1 || die "curl is required to download release archive $archive"
		tmp_dir=$(mktemp -d)
		curl -fsSL -o "$tmp_dir/SHA256SUMS" "${base_url}/SHA256SUMS" \
			|| die "failed to download ${base_url}/SHA256SUMS"
		curl -fsSL -o "$tmp_dir/$archive" "${base_url}/${archive}" \
			|| die "failed to download ${base_url}/${archive}"
		(cd "$tmp_dir" && verify_sha256 SHA256SUMS "$archive")
		mkdir -p "$tmp_dir/extract"
		tar -xzf "$tmp_dir/$archive" -C "$tmp_dir/extract"
		src_dir=$tmp_dir/extract
		[ -x "$src_dir/bin/cg" ] || die "release archive did not contain bin/cg"
	fi
fi

bin_dir=$prefix/bin
share_dir=$prefix/share/countergreen
run mkdir -p "$bin_dir" "$share_dir"
run install -m 755 "$src_dir/bin/cg" "$bin_dir/cg"

if [ "$dry" = 1 ]; then
	printf '  [dry-run] sync Open Integration Surface (SKILL.md, action.yml, community docs, docs/, verifier/, scripts/, schemas/, references/, examples/, templates/, assets/) -> %s\n' "$share_dir"
else
	rm -rf "$share_dir" && mkdir -p "$share_dir"
	for item in LICENSE LICENSE-BINARY VERSION README.md EDITIONS.md SKILL.md skills install.sh action.yml \
		assets references schemas examples templates verifier scripts docs evals; do
		if [ -e "$src_dir/$item" ]; then
			cp -R "$src_dir/$item" "$share_dir/$item"
		fi
	done
	for item in .github/CODE_OF_CONDUCT.md .github/CONTRIBUTING.md .github/SECURITY.md \
		docs/CHANGELOG.md; do
		if [ -f "$src_dir/$item" ]; then
			mkdir -p "$share_dir/${item%/*}"
			cp "$src_dir/$item" "$share_dir/$item"
		elif [ -f "$src_dir/${item##*/}" ]; then
			# Preserve links in release archives that predate the move.
			cp "$src_dir/${item##*/}" "$share_dir/"
		fi
	done
fi

if [ "$with_skill" = 1 ]; then
	skill_target=$share_dir
	if [ -f "$share_dir/skills/countergreen/SKILL.md" ]; then
		skill_target="$share_dir/skills/countergreen"
	fi
	run mkdir -p "$skills_dir"
	run ln -sfn "$skill_target" "$skills_dir/countergreen"
	if [ -d "$HOME/.agents/skills" ] && [ "$skills_dir" != "$HOME/.agents/skills" ]; then
		run ln -sfn "$skill_target" "$HOME/.agents/skills/countergreen"
	fi
fi

printf 'Installed COUNTERGREEN Free v%s:\n' "$version"
printf '  binary: %s/cg\n' "$bin_dir"
printf '  surface: %s\n' "$share_dir"
if [ "$with_skill" = 1 ]; then
	printf '  skill: %s/countergreen\n' "$skills_dir"
fi
case ":${PATH:-}:" in
*":$bin_dir:"*) ;;
*) printf 'Note: add %s to your PATH to invoke `cg` directly.\n' "$bin_dir" ;;
esac
