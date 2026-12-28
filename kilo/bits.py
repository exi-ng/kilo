"""Bits and Unsigned Integers (EXI 1.0 §7.1.6, §7.1.9)."""


def width(count):
    """Bits needed to tell `count` things apart: 0 for one thing."""
    return (count - 1).bit_length() if count > 1 else 0


class BitWriter:
    """Bits, most significant first, into octets."""

    def __init__(self):
        self.octets = bytearray()
        self.waiting = 0  # bits not yet in `octets`
        self.count = 0  # how many of them

    def __len__(self):
        """Bits written so far."""
        return 8 * len(self.octets) + self.count

    def bits(self, value, n):
        """An n-bit Unsigned Integer (§7.1.9)."""
        if value >> n:
            raise ValueError(f"{value} does not fit {n} bits")
        self.waiting = self.waiting << n | value
        self.count += n
        while self.count >= 8:
            self.count -= 8
            self.octets.append(self.waiting >> self.count)
            self.waiting &= (1 << self.count) - 1

    def uint(self, value):
        """An Unsigned Integer: groups of 7 bits, the least first (§7.1.6)."""
        while value >= 128:
            self.bits(value & 127 | 128, 8)
            value >>= 7
        self.bits(value, 8)

    def chars(self, text):
        for c in text:
            self.uint(ord(c))

    def align(self):
        """Zero bits up to the next octet."""
        if self.count:
            self.bits(0, 8 - self.count)


class BitReader:
    def __init__(self, octets, position=0):
        self.octets = octets
        self.position = position  # in bits

    def bits(self, n):
        start = self.position
        end = start + n
        if end > 8 * len(self.octets):
            raise EOFError("the stream ends too early")
        self.position = end
        whole = int.from_bytes(self.octets[start >> 3 : end + 7 >> 3], "big")
        return whole >> (-end & 7) & (1 << n) - 1

    def uint(self):
        value = shift = 0
        while True:
            octet = self.bits(8)
            value |= (octet & 127) << shift
            if octet < 128:
                return value
            shift += 7

    def chars(self, count):
        return "".join(chr(self.uint()) for _ in range(count))

    def align(self):
        self.position += -self.position & 7


class ByteWriter(BitWriter):
    """An n-bit Unsigned Integer takes whole octets, the least first."""

    def bits(self, value, n):
        if value >> n:
            raise ValueError(f"{value} does not fit {n} bits")
        self.octets.extend(value.to_bytes((n + 7) >> 3, "little"))


class ByteReader(BitReader):

    def bits(self, n):
        size = n + 7 >> 3
        value = super().bits(8 * size)
        return int.from_bytes(value.to_bytes(size, "big"), "little")
