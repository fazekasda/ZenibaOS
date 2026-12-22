# SPDX-License-Identifier: Apache-2.0
#
# QR codes for the citizen badge: draw(board, payload) encodes one string
# offline and draws it. docs/citizen-qr.md has the limits and measurements.
#
# Written for this project from ISO/IEC 18004. Error correction level M, byte
# mode, versions 1 to 8. Version 9 would need one-pixel modules on a 120-pixel
# square, so it is refused. Nothing is kept between calls, and no message ever
# contains the payload.
#
# The symbol is one long integer, bit (row * stride + column), dark = 1. The
# mask scoring and the Reed-Solomon division then run inside the VM's integer
# code. The stride is four more than the symbol width: those columns stay
# light, so a shift along a row never picks up a dark module of the next row.

SIZE = 120  # the square, in logical pixels, at x = 0
QUIET = 4  # light modules required around the symbol
MIN_SCALE = 2  # logical pixels per module
WHITE, BLACK = 0xFFFF, 0x0000

# Version 1 to 8 at level M: check codewords per block, then the data
# codewords of each block.
BLOCKS = (
    (10, (16,)), (16, (28,)), (26, (44,)), (18, (32, 32)), (24, (43, 43)),
    (16, (27, 27, 27, 27)), (18, (31, 31, 31, 31)), (22, (38, 38, 39, 39)),
)
# The eight data masks repeat every 6 columns and every 12 rows. One byte per
# row, bit c is column c.
MASKS = (
    b"\x15\x2a\x15\x2a\x15\x2a\x15\x2a\x15\x2a\x15\x2a",
    b"\x3f\x00\x3f\x00\x3f\x00\x3f\x00\x3f\x00\x3f\x00",
    b"\x09\x09\x09\x09\x09\x09\x09\x09\x09\x09\x09\x09",
    b"\x09\x24\x12\x09\x24\x12\x09\x24\x12\x09\x24\x12",
    b"\x07\x07\x38\x38\x07\x07\x38\x38\x07\x07\x38\x38",
    b"\x3f\x01\x09\x15\x09\x01\x3f\x01\x09\x15\x09\x01",
    b"\x3f\x07\x1b\x15\x2d\x31\x3f\x07\x1b\x15\x2d\x31",
    b"\x15\x38\x31\x2a\x07\x0e\x15\x38\x31\x2a\x07\x0e",
)


def _repeat(value, step, count):
    # `count` copies of value, `step` bits apart.
    out = 0
    for i in range(count):
        out |= value << (i * step)
    return out


def _check(blocks, n):
    # The n Reed-Solomon check bytes of each block, over GF(256) with 0x11D.
    # A polynomial is an integer with one byte per coefficient, so doubling
    # every coefficient at once is a shift and a carry fix.
    low = int.from_bytes(b"\x7f" * n, "big")
    high = int.from_bytes(b"\x80" * n, "big")

    def powers(p):
        out = [p]
        for _ in range(7):
            carry = p & high
            p = ((p & low) << 1) ^ ((carry >> 7) * 0x1D)
            out.append(p)
        return out

    # The generator: the product of (x + 2**i), without its leading 1.
    gen, root = 0, 1
    for i in range(n):
        lead = 1 << (8 * i)
        rows = powers(gen)
        gen <<= 8
        for k in range(8):
            if root >> k & 1:
                gen ^= rows[k] ^ (lead << k)
        root <<= 1
        if root > 255:
            root ^= 0x11D
    rows, full = powers(gen), (1 << (8 * n)) - 1
    top = 8 * (n - 1)
    out = []
    for block in blocks:
        rem = 0
        for byte in block:
            byte ^= rem >> top
            rem = (rem << 8) & full
            for row in rows:
                if byte & 1:
                    rem ^= row
                byte >>= 1
        out.append(rem.to_bytes(n, "big"))
    return out


def _codewords(data, version):
    # The bit stream: mode 4, an 8-bit length, the bytes, a terminator, then
    # the pad bytes. Split into blocks, checked and interleaved.
    n, sizes = BLOCKS[version - 1]
    room = sum(sizes)
    head = (0x4 << 8 | len(data)) << (8 * len(data)) | int.from_bytes(data, "big")
    stream = (head << 4).to_bytes(len(data) + 2, "big")
    stream += (b"\xec\x11" * (room // 2 + 1))[: room - len(stream)]
    blocks, at = [], 0
    for size in sizes:
        blocks.append(stream[at : at + size])
        at += size
    out = bytearray()
    for i in range(sizes[-1]):
        for block in blocks:
            if i < len(block):
                out.append(block[i])
    checks = _check(blocks, n)
    for i in range(n):
        for block in checks:
            out.append(block[i])
    return out


def _bch(value, poly, bits):
    rem = value << bits
    for i in range(7, -1, -1):
        if rem >> (i + bits) & 1:
            rem ^= poly << i
    return value << bits | rem


def _bits(places):
    out = 0
    for i in places:
        out |= 1 << i
    return out


def _build(codewords, version):
    # (the unmasked symbol, the modules a mask may flip), as integers.
    n = 17 + 4 * version
    stride = n + 4
    used = bytearray(stride * n)
    dark = bytearray((stride * n + 7) // 8)
    free = bytearray(len(dark))

    def put(row, col, on):
        i = row * stride + col
        used[i] = 1
        if on:
            dark[i >> 3] |= 1 << (i & 7)

    for i in range(n):
        put(6, i, not i & 1)
        put(i, 6, not i & 1)
    # Finder patterns with their light separators.
    for row, col in ((3, 3), (3, n - 4), (n - 4, 3)):
        for y in range(-4, 5):
            for x in range(-4, 5):
                if 0 <= row + y < n and 0 <= col + x < n:
                    i = (row + y) * stride + col + x
                    dark[i >> 3] &= ~(1 << (i & 7))
                    put(row + y, col + x, max(abs(x), abs(y)) not in (2, 4))
    # Alignment patterns: versions 2 to 6 have one, 7 and 8 have six.
    if version > 6:
        mid = 8 + 2 * version
        centers = ((6, mid), (mid, 6), (mid, mid), (mid, n - 7), (n - 7, mid), (n - 7, n - 7))
    else:
        centers = ((n - 7, n - 7),) if version > 1 else ()
    for row, col in centers:
        for y in range(-2, 3):
            for x in range(-2, 3):
                i = (row + y) * stride + col + x
                dark[i >> 3] &= ~(1 << (i & 7))
                put(row + y, col + x, max(abs(x), abs(y)) != 1)
    # Version information, from version 7.
    if version > 6:
        info = _bch(version, 0x1F25, 12)
        for i in range(18):
            put(i // 3, n - 11 + i % 3, info >> i & 1)
            put(n - 11 + i % 3, i // 3, info >> i & 1)
    # Reserve the format information. The mask decides its value.
    for i in range(9):
        used[i * stride + 8] = used[8 * stride + i] = 1
    for i in range(8):
        used[(n - 1 - i) * stride + 8] = used[8 * stride + n - 1 - i] = 1
    put(n - 8, 8, 1)

    # The codewords, up and down in column pairs from the right. The zero
    # byte covers the remainder bits.
    codewords.append(0)
    k = 0
    down = False
    right = n - 1
    while right > 0:
        if right == 6:
            right = 5
        for row in range(n) if down else range(n - 1, -1, -1):
            i = row * stride + right
            for i in (i, i - 1):
                if not used[i]:
                    bit = 1 << (i & 7)
                    free[i >> 3] |= bit
                    if codewords[k >> 3] & (128 >> (k & 7)):
                        dark[i >> 3] |= bit
                    k += 1
        down = not down
        right -= 2
    return int.from_bytes(dark, "little"), int.from_bytes(free, "little")


def _format(mask, n):
    # Level M is 00, so the five data bits are the mask number.
    info = _bch(mask, 0x537, 10) ^ 0x5412
    stride = n + 4
    out = []
    for i in range(15):
        if info >> i & 1:
            # Up column 8 and along row 8 at the top left, past the timing.
            if i < 8:
                out.append((i + (i > 5)) * stride + 8)
                out.append(8 * stride + n - 1 - i)
            else:
                out.append(8 * stride + (7 if i == 8 else 14 - i))
                out.append((n - 15 + i) * stride + 8)
    return _bits(out)


def _mask(mask, n):
    stride = n + 4
    wide = _repeat(1, 6, 9)
    rows = 0
    for i in range(12):
        rows |= (MASKS[mask][i] * wide & ((1 << n) - 1)) << (i * stride)
    return _repeat(rows, 12 * stride, n // 12 + 1)


def _penalty(sym, n, area, pairs, count):
    # The four rules of ISO/IEC 18004, 7.8.3. Outside the symbol is light.
    stride = n + 4
    light = area ^ sym
    total = 0
    same = []
    for d in (1, stride):
        # Bit i of eq: modules i and i + d are equal. Bit i of run: five equal
        # modules start at i. A run of length k scores k - 2.
        eq = (sym ^ (sym >> d) ^ area) & (pairs if d == 1 else area >> stride)
        same.append(eq)
        run = eq & (eq >> d)
        run &= run >> (2 * d)
        total += count(run) + 2 * count(run & (run ^ (run >> d)))
        # 1011101 with four light modules before or after it.
        hit = sym & (light >> d) & (sym >> (2 * d)) & (sym >> (3 * d)) & (sym >> (4 * d))
        hit &= (light >> (5 * d)) & (sym >> (6 * d))
        if hit:
            two = sym | (sym >> d)
            crowded = (two | (two >> (2 * d))) >> (7 * d)
            two = sym | (sym << d)
            crowded &= (two | (two << (2 * d))) << d
            total += 40 * count(hit & (hit ^ crowded))
    # Blocks of 2 x 2 in one color.
    total += 3 * count(same[0] & same[1] & (same[0] >> stride))
    cells = n * n
    return total + 10 * (abs(20 * count(sym) - 10 * cells) // cells)


def _counter(size):
    # count(v): the dark modules of an integer of at most `size` bits. The
    # sums stay in bytes, so the VM's sum() finishes them.
    size = size // 8 + 1
    m1, m2, m4 = (int.from_bytes(v * size, "little") for v in (b"\x55", b"\x33", b"\x0f"))

    def count(v):
        v = (v & m1) + (v >> 1 & m1)
        v = (v & m2) + (v >> 2 & m2)
        return sum(((v & m4) + (v >> 4 & m4)).to_bytes(size, "little"))

    return count


def encode(payload):
    """(modules per side, the symbol as an integer), or None if unsupported."""
    if not isinstance(payload, str) or not payload:
        return None
    data = payload.encode()
    # Every supported link is ASCII. Other text has no charset a scanner must
    # assume, so refuse it instead of risking a different string.
    if max(data) > 127:
        return None
    for version in range(1, len(BLOCKS) + 1):
        if len(data) + 2 <= sum(BLOCKS[version - 1][1]):
            break
    else:
        return None
    n = 17 + 4 * version
    base, free = _build(_codewords(data, version), version)
    area = _repeat((1 << n) - 1, n + 4, n)
    pairs = area & (area >> 1)
    count = _counter((n + 4) * n)
    best = symbol = None
    for mask in range(8):
        sym = base ^ (_mask(mask, n) & free) | _format(mask, n)
        score = _penalty(sym, n, area, pairs, count)
        if best is None or score < best:
            best, symbol = score, sym
    return n, symbol


def draw(board, payload):
    """Draw payload as a QR code in the 120 x 120 square at the left edge.

    True if it was drawn. False if it is not a nonempty ASCII string or needs
    modules under two pixels; then nothing was drawn. The caller presents.
    """
    code = encode(payload)
    if code is None:
        return False
    n, symbol = code
    scale = SIZE // (n + 2 * QUIET)
    if scale < MIN_SCALE:
        return False
    edge = (SIZE - n * scale) // 2
    fill = board.fill
    fill(0, 0, SIZE, SIZE, WHITE)
    lead = 1 << n
    for row in range(n):
        # Text of the row, last column first, closed by one light module.
        text = bin(lead | (symbol >> (row * (n + 4)) & (lead - 1)))[3:] + "0"
        y = edge + row * scale
        at = text.find("1")
        while at >= 0:
            end = text.find("0", at)
            fill(edge + (n - end) * scale, y, (end - at) * scale, scale, BLACK)
            at = text.find("1", end)
    return True
