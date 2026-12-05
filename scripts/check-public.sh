#!/usr/bin/env bash
# Scan only publishable Git content, never local recordings or credential stores.
set -euo pipefail
root="$(git rev-parse --show-toplevel)"
cd "$root"

if ! command -v gitleaks >/dev/null 2>&1; then
    printf '%s\n' 'Install the local scanner: brew install gitleaks' >&2
    exit 1
fi

check_path() {
    case "$1" in
        .gitignore|.gitleaks.toml|.python-version|Makefile|pyproject.toml|uv.lock|README.md|SECURITY.md|AGENTS.md) ;;
        .agents/skills/*/SKILL.md) ;;
        tests/stateful_guard_fixture.py) ;;
        src/replay/*.py|src/replay/py.typed|tests/test_*.py|docs/*.md|scripts/*.sh|.github/workflows/*.yml) ;;
        scripts/check-bgm-bed.py|scripts/remote-sr-setup.ps1|scripts/matte_remote_worker.py|scripts/replay-resume.plist.in) ;;
        scripts/mirrored-text/.gitignore|scripts/mirrored-text/README.md) ;;
        scripts/mirrored-text/*.py|scripts/mirrored-text/ocr.swift) ;;
        TranscriptViewer/scripts/check-join-captions.py) ;;
        native/caption-render/Sources/CaptionHarness/main.swift) ;;
        TranscriptViewer/Package.swift|TranscriptViewer/Package.resolved|TranscriptViewer/.swift-format|TranscriptViewer/build-app.sh) ;;
        TranscriptViewer/Sources/TranscriptCore/*.swift|TranscriptViewer/Sources/TranscriptViewer/*.swift|TranscriptViewer/Sources/TranscriptCheck/*.swift|TranscriptViewer/Sources/TranscriptSummaries/*.swift|TranscriptViewer/Sources/TranscriptSummaryCLI/*.swift) ;;
        TranscriptViewer/Tests/TranscriptCoreTests/*.swift) ;;
        TranscriptViewer/DEFAULT_LIBRARIES.md) ;;
        TranscriptViewer/App/Info.plist|TranscriptViewer/App/generate-icon.py|TranscriptViewer/App/generate-icon.sh) ;;
        native/apple-pro-apps/Package.swift|native/apple-pro-apps/Package.resolved|native/apple-pro-apps/README.md) ;;
        native/apple-pro-apps/Sources/ProAppsCore/*.swift|native/apple-pro-apps/Sources/AppleProApps/*.swift) ;;
        native/apple-pro-apps/Tests/ProAppsCoreTests/*.swift|native/apple-pro-apps/Tests/ProAppsNativeTests/*.swift|native/apple-pro-apps/Tests/AppleProAppsTests/*.swift|native/apple-pro-apps/Tests/UIFixture/main.swift) ;;
        native/caption-render/Package.swift|native/caption-render/Sources/CaptionRender/*.swift|native/caption-render/Sources/CaptionBurn/*.swift|native/caption-render/Tests/CaptionRenderTests/*.swift) ;;
        native/apple-pro-apps/Tests/ProAppsNativeTests/Fixtures/README.md|native/apple-pro-apps/Tests/ProAppsNativeTests/Fixtures/black.mp4|native/apple-pro-apps/Tests/ProAppsNativeTests/Fixtures/quadrants-30.mp4|native/apple-pro-apps/Tests/ProAppsNativeTests/Fixtures/motion-caption-part.moti) ;;
        web-viewer/.gitignore|web-viewer/README.md|web-viewer/biome.json|web-viewer/bun.lock|web-viewer/package.json|web-viewer/tsconfig.json|web-viewer/vitest.config.ts) ;;
        web-viewer/cloudflare.config.ts|web-viewer/wrangler.config.ts|web-viewer/sync.config.example.json|web-viewer/public/index.html) ;;
        web-viewer/public/*.js|web-viewer/public/fonts/OFL.txt) ;;
        web-viewer/secrets.example.json|web-viewer/deploy.env.example|web-viewer/src/fixtures/clip-record-contract.json) ;;
        tests/fixtures/caption-*-v[12].json|tests/fixtures/synthetic-review.nameplate.png|tests/fixtures/synthetic-multi.speaker-*.png) ;;
        web-viewer/src/*.js|web-viewer/src/*.ts|web-viewer/tools/*.py) ;;
        native/apple-pro-apps/Sources/AudioClockProbe/*.swift|native/apple-pro-apps/Sources/AudioEncodingCapabilities/*.swift|native/apple-pro-apps/Sources/FontIdentityProbe/*.swift|native/apple-pro-apps/Sources/CaptionAlphaRender/*.swift) ;;
        native/apple-pro-apps/Tests/AudioClockProbeTests/*.swift|native/apple-pro-apps/Tests/AudioEncodingCapabilitiesTests/*.swift|native/apple-pro-apps/Tests/FontIdentityProbeTests/*.swift) ;;
        native/apple-pro-apps/Sources/ForegroundMatte/*.swift|native/apple-pro-apps/Sources/PictureArea/*.swift) ;;
        native/apple-pro-apps/Tests/ForegroundMatteTests/*.swift|native/apple-pro-apps/Tests/PictureAreaTests/*.swift) ;;
        tests/conftest.py) ;;
        native/transcribe-multiplatform-app/.gitattributes|native/transcribe-multiplatform-app/.gitignore|native/transcribe-multiplatform-app/README.md|native/transcribe-multiplatform-app/THIRD_PARTY_NOTICES.md|native/transcribe-multiplatform-app/package.json|native/transcribe-multiplatform-app/bun.lock|native/transcribe-multiplatform-app/biome.json|native/transcribe-multiplatform-app/tsconfig.json|native/transcribe-multiplatform-app/vite.config.ts|native/transcribe-multiplatform-app/index.html|native/transcribe-multiplatform-app/components.json) ;;
        native/transcribe-multiplatform-app/scripts/release/whisper-cpp.patch|native/transcribe-multiplatform-app/scripts/release/nemo-speech.patch|native/transcribe-multiplatform-app/scripts/release/make-speaker-models.py|native/transcribe-multiplatform-app/src-tauri/resources/speaker-decoder-head.gguf|native/transcribe-multiplatform-app/scripts/release/updater-artifacts.json|native/transcribe-multiplatform-app/scripts/*.sh|native/transcribe-multiplatform-app/scripts/verify/*.ts|native/transcribe-multiplatform-app/scripts/verify/*.swift|native/transcribe-multiplatform-app/scripts/docs/*.ts|native/transcribe-multiplatform-app/docs/issues/*.md|native/transcribe-multiplatform-app/public/help/*/*.webp|native/transcribe-multiplatform-app/src/*/*.ts|native/transcribe-multiplatform-app/src/*/*.tsx|native/transcribe-multiplatform-app/src/entry/styles.css|native/transcribe-multiplatform-app/tests/a11y/*.ts|native/transcribe-multiplatform-app/tests/a11y/tauri-mock.js) ;;
        native/transcribe-multiplatform-app/src-tauri/Cargo.toml|native/transcribe-multiplatform-app/src-tauri/Cargo.lock|native/transcribe-multiplatform-app/src-tauri/build.rs|native/transcribe-multiplatform-app/src-tauri/tauri.conf.json|native/transcribe-multiplatform-app/src-tauri/capabilities/default.json) ;;
        native/transcribe-multiplatform-app/public/licenses.js) ;;
        native/transcribe-multiplatform-app/separate-coreml/.gitignore|native/transcribe-multiplatform-app/separate-coreml/Package.swift|native/transcribe-multiplatform-app/separate-coreml/Sources/*/*.swift|native/transcribe-multiplatform-app/separate-coreml/Tests/*) ;;
        native/transcribe-multiplatform-app/src-tauri/src/*.rs|native/transcribe-multiplatform-app/src-tauri/src/capcut-template.json|native/transcribe-multiplatform-app/src-tauri/src/drt_template/*.xml|native/transcribe-multiplatform-app/src-tauri/tests/*.rs|native/transcribe-multiplatform-app/src-tauri/examples/*.rs) ;;
        native/transcribe-multiplatform-app/src-tauri/resources/ipadic-*|native/transcribe-multiplatform-app/src-tauri/resources/whisper-vocab.json|native/transcribe-multiplatform-app/src-tauri/resources/face_detection_yunet_2023mar.onnx|native/transcribe-multiplatform-app/src-tauri/icons/*.png|native/transcribe-multiplatform-app/src-tauri/icons/*.ico|native/transcribe-multiplatform-app/src-tauri/icons/*.icns) ;;
        '') ;;
        *) printf 'Unapproved public path: %s\n' "$1" >&2; return 1 ;;
    esac
}

umask 077
work="$root/edits/work/public-check"
for directory in "$root/edits" "$root/edits/work" "$work"; do
    if [ -L "$directory" ]; then
        printf '%s\n' 'Publication working storage must not be a symlink.' >&2
        exit 1
    fi
    mkdir -p "$directory"
    test "$(cd "$directory" && pwd -P)" = "$directory"
done
temporary="$(mktemp -d "$work/index.XXXXXXXX")"
trap 'rm -rf "$temporary"' EXIT
# Collect first so Git failures cannot be hidden by process substitution.
git ls-files > "$temporary/index-paths"
git log --all --format= --name-only > "$temporary/history-paths"
git ls-files --stage > "$temporary/modes"
# Positive path policy complements .gitignore, which is not a security boundary.
while IFS= read -r path; do
    check_path "$path"
done < "$temporary/index-paths"
while IFS= read -r path; do
    check_path "$path"
done < "$temporary/history-paths"
if grep -Eq '^(120000|160000) ' "$temporary/modes"; then
    printf '%s\n' 'Public symlinks and submodules require explicit security review.' >&2
    exit 1
fi

# Export the index: this includes staged changes but cannot copy ignored private data.
mkdir "$temporary/index"
git checkout-index --all --prefix="$temporary/index/"
# Only these byte-verified synthetic videos may use the narrow media exceptions.
verify_fixture() {
    local file="$temporary/index/native/apple-pro-apps/Tests/ProAppsNativeTests/Fixtures/$1"
    local actual
    if [ -f "$file" ]; then
        actual="$(shasum -a 256 "$file")"
        if [ "${actual%% *}" != "$2" ]; then
            printf 'Synthetic fixture hash differs: %s\n' "$1" >&2
            return 1
        fi
    fi
}
verify_fixture black.mp4 7db0b4ade347132cf1ba46942efe01fc2723dfaf19618ad88cd718af5fe02398
verify_fixture quadrants-30.mp4 208c378209f9c8e0e96d9e4dda602f1dffdb03f0c4f01233047a7ec8556754c8
gitleaks dir "$temporary/index" --config "$root/.gitleaks.toml" --redact --no-banner
gitleaks git "$root" --config "$root/.gitleaks.toml" --log-opts=--all --redact --no-banner
printf '%s\n' 'Index and complete referenced history passed public-source checks.'
printf '%s\n' 'Review commit author/email metadata separately; scanning is not a guarantee.'
