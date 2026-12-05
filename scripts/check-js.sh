#!/bin/bash
# Syntax-checks the frontend scripts with the JavaScript engine built into macOS (no Node needed).
# Returns non-zero and names the file if a script has a syntax error. Imports and exports are removed first; nothing is run.
cd "$(dirname "$0")/../frontend" || exit 1
status=0
for f in app.js backend.js; do
  result=$(osascript -l JavaScript -e '
    ObjC.import("Foundation");
    var src = $.NSString.stringWithContentsOfFileEncodingError($("'"$f"'"), 4, null).js;
    var Async = Object.getPrototypeOf(async function () {}).constructor;
    try { new Async(src.replace(/^import .*$/mg, "").replace(/^export /mg, "")); "ok" } catch (e) { "SYNTAX ERROR: " + e.message }')
  [ "$result" = "ok" ] || { echo "frontend/$f: $result"; status=1; }
done
exit $status
