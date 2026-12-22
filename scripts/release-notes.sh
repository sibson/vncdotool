#!/bin/sh
set -eu
cd "$(dirname "$0")/.."

awk '
	NF == 0 { next }
	{ sub(/^[ \t]+/, ""); sub(/[ \t]+$/, "") }
	FILENAME != cur { if (cur != "") print buf; cur = FILENAME; sub(/^- /, ""); buf = "- " $0; next }
	{ buf = buf " " $0 }
	END { if (cur != "") print buf }
' changes.d/*.txt
