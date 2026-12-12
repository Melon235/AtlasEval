# Protocol v2 (current, authoritative)
Use a frame containing the UTF-8 byte count in ASCII decimal, a single colon, then
the original string. Preserve colons in the payload. Reject missing separators,
empty counts, non-ASCII digits, signs, whitespace, leading zeroes (except zero
itself), or mismatched lengths with ValueError. Both APIs take and return str.
