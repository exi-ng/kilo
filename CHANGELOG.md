# EXI 2 parser changelog

This tracks experimental Kilo wire decisions for other implementations.
Entries describe Kilo's proposals, which may change before standardization.

## Unreleased — one EXIG 2 bootstrap (breaking draft change)

Every EXIG 2 file now uses the [same schema](schemas/exig-2.xsd) and
[bootstrap grammar](kilo/grammars/exig-2.xml). The grammar file remains
a strict bit-packed EXI 1 document with schema ID `urn:exig:draft-2`.
The XML namespace is unchanged. The experimental `:union-1` and `:tokens-1`
IDs are retired and rejected. EXIG 1 and EXI 2 stream framing are unchanged.

**Regenerate EXIG 2 files, inline grammar items, digests and caches from
source.** The old base draft used the same ID with different event codes,
so the header alone cannot distinguish old base files. Upgrade both ends
together. All current [EXI 2 vectors](tests/exi2/cases.tsv) were regenerated.

### Delimited typed tokens

Omit `tokens` for ordinary pieces. Explicit false (including `0`) is invalid.
Every state in either mode must have a path to an end. This rejects
nonterminating zero-bit loops before decoding.

For `tokens="true"` start at state zero and follow these rules.

1. A field state contains one `piece` and nothing else. It leads to a
   delimiter state. Delimiter states contain distinct nonempty `text`
   literals and at most one `end`. Every state must have a path to an end.
2. Consume the nonempty field up to, but excluding, the earliest occurrence
   of any following literal. If none occurs, consume the remaining input.
   Parse the whole field with the referenced simple type. With `exact="true"`
   reject a field whose selected representation decodes to a different
   spelling. In both modes reject a field whose decoded value is empty
   or contains any literal from its following state. No retries with a
   later union member.
3. At a delimiter state take the longest matching literal.
   End only at input exhaustion with an end production. There is no escaping
   or backtracking. A missing transition fails the typed production.
4. Write the ordinary zero-based piece selector in declaration order, then
   the existing datatype payload for a field. A field selector costs zero
   bits. Literals and end have no payload. Reject unused selector codes.
   Concatenate decoded values and literals directly, without implicit spaces.
   Lexical preservation still encodes the whole value as a string.

The [EXI-NG logo](tests/exi2/exi-ng.svg) comes from `exi/assets/exi-ng.svg`.
The [example grammar](tests/exi2/exi-ng.grammar.xml) and
[strict stream](tests/exi2/exi-ng.exi) retain indentation and omit comments.
The complete 756-byte stream has SHA-256
`aa133a55febc5db6fd33964dbb461920c606c2a7c27eb14b89ccc870482fc814`.

### Ordered unions

- In `simpleTypes`, a `union` contains one or more `member` children. Each
  required `type` attribute is a zero-based simple type reference in this
  grammar, including built-ins when enabled. Preserve order and nesting.
  Forward references are allowed. Reject cycles and out-of-range references.

### Kilo reader limits

Kilo rejects paths deeper than 64 declared simple types (built-ins count
as zero) and more than 4096 expanded union member references per simple
type. Repeated references count separately, including through lists,
enumerations and pieces. These local limits do not change the wire format.
Unknown `urn:exig:` schema IDs raise `Unsupported` before body decoding.

### Value encoding

1. In typed mode try member parsers in declaration order against the original
   whole value under the document's XSD version. Select the first success.
   Do not sort, deduplicate, choose the cheapest encoding or mutate string
   tables during selection. No match fails the typed production. Existing
   non-strict alternative productions remain available.
2. Write the zero-based index as an EXI n-bit unsigned integer with
   `n = (member_count - 1).bit_length()`. A single member needs zero bits.
   Bit-packed mode uses most significant bit first. Byte alignment uses
   the usual whole-octet little-endian representation.
3. Write only the selected member's normal payload using the same name and
   tables. A nested union writes its own selector. Lists of unions select
   per item. No additional length or type ID is sent.
4. Reject unused selector values before reading the payload. Decode using
   the indicated member. The resulting spelling may differ from the original,
   so trying to infer the selector again from decoded text is unreliable.
5. With lexical value preservation, use an unrestricted EXI string for a
   union value, with no selector or typed payload. This follows Kilo's
   existing lexical mode and skips typed validation.

### Interoperability vector

[Input](tests/exi2/union.xml) · [Grammar](tests/exi2/union.grammar.xml) ·
[Complete strict stream](tests/exi2/union.exi)

The ordered members are integer, boolean and string. In `<v x="1">true</v>`
the attribute uses selector `00` followed by integer 1. The text uses
selector `01` followed by boolean bit `1`. Selector `10` identifies string
and `11` is invalid. The stream is 52 bytes. Its SHA-256 is
`153ab3b32b3dcd927f85195892a155309525ddf8616b23a26f9e49825271de0d`.

Run `python3 -m unittest discover tests -p test_union.py` for selection,
alignment, lexical mode, nested types and invalid cases. The existing
[octet suite](tests/exi2/cases.tsv) includes this vector alongside the
other updated vectors.
