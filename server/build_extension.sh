#!/bin/sh
# Builds the extension zip for friends: everything in extension/ except config.json
# (a local server's settings and tokens) and the test file. Needs extension/oauth.json.
#   dist/write-in-my-voice/              THE folder to load in a test Chrome profile; updated in place on every
#                                        build, so the reload arrow is enough (no new folder, no reinstall)
#   dist/zips/write-in-my-voice-<v>.zip  the copy to send a friend
set -e
cd "$(dirname "$0")/.."
V=$(python3 -c "import json;print(json.load(open('extension/manifest.json'))['version'])")
mkdir -p dist/zips dist/write-in-my-voice
OUT="dist/zips/write-in-my-voice-$V.zip"
rm -f "$OUT"
(cd extension && zip -q -X "../$OUT" manifest.json background.js content.js mailparse.js demo.js welcome.html welcome.js oauth.json)
# Overwrite the files in the fixed folder in place. (Deleting and recreating it can make Chrome
# drop the extension, because its folder briefly disappears.)
unzip -q -o "$OUT" -d dist/write-in-my-voice
echo "Load or reload: dist/write-in-my-voice/ (version $V). Zip for friends: $OUT"
unzip -l "$OUT" | tail -n +4 | sed '$d' | sed '$d' | awk '{print "  " $4}'
