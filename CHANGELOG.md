# EXI 2 parser changelog

This tracks experimental Kilo wire decisions for other implementations.
Entries describe Kilo's proposals, which may change before standardization.

## Unreleased — delimited typed tokens, revision 1

Use `urn:exig:draft-2:tokens-1` as the grammar file schema ID when any
`pieces` declaration has a `tokens` attribute, even if explicitly false.
This takes precedence over the union ID. The [schema](schemas/exig-2-tokens.xsd)
and [bootstrap](kilo/grammars/exig-2-tokens.xml) include ordered unions.
Omit the attribute to keep the previous bootstrap. Framing is unchanged.

For `tokens="true"` start at state zero and follow these rules.

1. A field state contains one `piece` and nothing else. It leads to a
   delimiter state. Delimiter states contain distinct nonempty `text`
   literals and at most one `end`. Every state must have a path to an end.
2. Consume the nonempty field up to, but excluding, the earliest occurrence
   of any following literal. If none occurs, consume the remaining input.
   Parse the whole field with the referenced simple type. With `exact="true"`
   reject a field whose selected representation decodes to a different
   spelling. No retries with a later union member.
3. At a delimiter state take the first matching literal in declaration order.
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
The complete 765-byte stream has SHA-256
`cd294ec6b90aeb8ae6c279c4083d5d4d51900a09542544319c37dfe895e094f1`.

## Unreleased — ordered EXIG 2 unions, revision 1

### Grammar dispatch

- Keep the EXI 2 stream header, framing, grammar numbering, per-document
  options and digest calculation unchanged. There is no stream cookie.
- Read the EXI 1 envelope of the grammar file. When its schema ID is
  `urn:exig:draft-2:union-1`, use the [union bootstrap](kilo/grammars/exig-2-union.xml)
  compiled from [the extended schema](schemas/exig-2-union.xsd). The EXIG XML
  element namespace remains `urn:exig:draft-2`.
- In the absence of the tokens extension, use that ID for any union, including an
  unused union. Keep the original `urn:exig:draft-2` bootstrap and existing
  bytes for ordinary EXIG 2 files. EXIG 1 is unchanged. Implementations
  lacking this extension should report an unsupported grammar.
- In `simpleTypes`, a `union` contains one or more `member` children. Each
  required `type` attribute is a zero-based simple type reference in this
  grammar, including built-ins when enabled. Preserve order and nesting.
  Forward references are allowed. Reject cycles and out-of-range references.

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
and `11` is invalid. The stream is 60 bytes. Its SHA-256 is
`e7e3724f57b17597b410549387aff99e4b4f58175e3e924331a243be8b37ee8f`.

Run `python3 -m unittest discover tests -p test_union.py` for selection,
alignment, lexical mode, nested types and invalid cases. The existing
[octet suite](tests/exi2/cases.tsv) includes this vector alongside the
unchanged non-union vectors.
