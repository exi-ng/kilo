#!/bin/sh
# Makes kilo/grammars/*.xml from schemas/*.xsd with the exi tool, which has the
# XSD compiler that Kilo has not: https://github.com/cor-dance/exi
set -e
cd "$(dirname "$0")/.."
tmp=$(mktemp)
for schema in schemas/*.xsd; do
    ${EXI:-exi} compile "$schema" -o "$tmp"
    ${EXI:-exi} exig "$tmp" | xmllint --format - \
        > "kilo/grammars/$(basename "$schema" .xsd).xml"
done
rm "$tmp"
