"""Fields of the EXI header and EXI 2 preview item octets."""

COOKIE = b"$EXI"
EXI_MASK = 0b11 << 6
EXI = 0b10 << 6
OPTIONS = 1 << 5
PREVIEW = 1 << 4
VERSION_MASK = (1 << 4) - 1  # version less one
VERSION_2 = 2 - 1
FINAL = EXI | VERSION_2
STREAM = FINAL | PREVIEW

PADDING = 0
GRAMMAR_DIGEST = 1
GRAMMAR_INLINE = 2
SKIPPABLE = 1 << 7

DOCUMENT = 1 << 4
LENGTH = 1 << 1
ITEM_OPTIONS = 1 << 0
DOCUMENT_MASK = 0xff ^ (LENGTH | ITEM_OPTIONS)
