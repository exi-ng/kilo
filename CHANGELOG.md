# EXI 2 parser changelog

This tracks experimental Kilo wire decisions for other implementations.
Entries describe Kilo's proposals, which may change before standardization.

## Unreleased — ordered EXIG 2 unions, revision 1

### Grammar dispatch

- Keep the EXI 2 stream header, framing, grammar numbering, per-document
  options and digest calculation unchanged. There is no stream cookie.
- Read the EXI 1 envelope of the grammar file. When its schema ID is
  `urn:exig:draft-2:union-1`, use the [union bootstrap](kilo/grammars/exig-2-union.xml)
  compiled from [the extended schema](schemas/exig-2-union.xsd). The EXIG XML
  element namespace remains `urn:exig:draft-2`.
- Use that ID exactly when at least one union is declared, including an
  unused union. Keep the original `urn:exig:draft-2` bootstrap and existing
  bytes for ordinary EXIG 2 files. EXIG 1 is unchanged. Implementations
  lacking this extension should report an unsupported grammar.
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
and `11` is invalid. The stream is 60 bytes. Its SHA-256 is
`e7e3724f57b17597b410549387aff99e4b4f58175e3e924331a243be8b37ee8f`.

Run `python3 -m unittest discover tests -p test_union.py` for selection,
alignment, lexical mode, nested types and invalid cases. The existing
[octet suite](tests/exi2/cases.tsv) includes this vector alongside the
unchanged non-union vectors.
