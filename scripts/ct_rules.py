"""Locate the legacy managed policy block without decoding user instructions."""

START = '<!-- coding-team-policy:start -->'
END = '<!-- coding-team-policy:end -->'


def _markers(original: bytes):
    start, end = START.encode(), END.encode()
    if original.count(start) != original.count(end) or original.count(start) > 1:
        raise ValueError('malformed or duplicate coding-team policy block')
    if start not in original:
        return None
    begin, finish = original.index(start), original.index(end)
    if finish < begin:
        raise ValueError('reversed coding-team policy markers')
    for offset, marker in ((begin, start), (finish, end)):
        before = original[offset - 1:offset]
        begins_line = (offset == 0 or before in (b'\r', b'\n')
                       or (offset == 3 and original.startswith(b'\xef\xbb\xbf')))
        after = original[offset + len(marker):offset + len(marker) + 1]
        if not begins_line or after not in (b'', b'\r', b'\n'):
            raise ValueError('coding-team policy markers must be on their own lines')
    return begin, finish + len(end)
