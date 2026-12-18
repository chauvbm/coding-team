"""Locate the legacy managed policy block while preserving the surrounding bytes."""

import codecs


START = '<!-- coding-team-policy:start -->'
END = '<!-- coding-team-policy:end -->'
_WIDE_ENCODINGS = (
    (codecs.BOM_UTF32_LE, 'utf-32-le'),
    (codecs.BOM_UTF32_BE, 'utf-32-be'),
    (codecs.BOM_UTF16_LE, 'utf-16-le'),
    (codecs.BOM_UTF16_BE, 'utf-16-be'),
)


def _wide_encoding(original):
    return next(
        ((bom, encoding) for bom, encoding in _WIDE_ENCODINGS if original.startswith(bom)),
        (b'', None),
    )


def _span(content, start, end, line_breaks):
    if content.count(start) != content.count(end) or content.count(start) > 1:
        raise ValueError('malformed or duplicate coding-team policy block')
    if start not in content:
        return None
    begin, finish = content.index(start), content.index(end)
    if finish < begin:
        raise ValueError('reversed coding-team policy markers')
    for offset, marker in ((begin, start), (finish, end)):
        after = offset + len(marker)
        if (offset != 0 and content[offset - 1:offset] not in line_breaks
                or after != len(content) and content[after:after + 1] not in line_breaks):
            raise ValueError('coding-team policy markers must be on their own lines')
    return begin, finish + len(end)


def _markers(original: bytes):
    """Return byte offsets even for a legacy block written with a wide BOM."""
    bom, encoding = _wide_encoding(original)
    if encoding is None:
        offset = len(codecs.BOM_UTF8) if original.startswith(codecs.BOM_UTF8) else 0
        found = _span(original[offset:], START.encode(), END.encode(), (b'\r', b'\n'))
        return (offset + found[0], offset + found[1]) if found else None

    # Older bootstrap versions could append raw UTF-8 to a wide-encoded file.
    content = original[len(bom):]
    if START.encode() in content or END.encode() in content:
        raise ValueError('mixed-encoding legacy coding-team policy block')
    if START.encode(encoding) not in content and END.encode(encoding) not in content:
        return None
    text = content.decode(encoding)
    found = _span(text, START, END, ('\r', '\n'))
    if found is None:
        return None
    begin, end = found
    return len(bom) + len(text[:begin].encode(encoding)), len(bom) + len(text[:end].encode(encoding))


def without_legacy_block(original: bytes, *, legacy_uninstall=False) -> bytes:
    """Cut the managed span, undoing old separators only on direct legacy uninstall."""
    found = _markers(original)
    if found is None:
        return original
    before, after = original[:found[0]], original[found[1]:]
    if legacy_uninstall:
        _, encoding = _wide_encoding(original)
        newline = '\n'.encode(encoding or 'utf-8')
        if after in (b'', newline):
            after = b''
            if before.endswith(newline):
                before = before[:-len(newline)]
    return before + after
