"""error_formatter.py — caret display for DSL diagnostics.

Port of noisemaker `shaders/src/lang/error-formatter.js`, as specified by
reference/01 §9. The lexer and parser raise DslSyntaxError whose text ends with
`at line L col C`; this module parses that suffix back out and renders the
source window with a caret under the reported column.

Alignment contract (reference/01 §1.2 + §9): the pointer line is
`(lineNumWidth+3) spaces + (col-1) spaces + "^-- error here"`, where the
`(col-1)` counts the displayed line's characters that lie before the offending
one, each measured in the lexer's own unit — UTF-16 code units, with
`ord(ch) > 0xFFFF` costing 2 and a tab costing 1. So the prefix is built by
walking the row and emitting one caret cell per displayed character while
consuming as many code units as that character occupies, until `col-1` units
have been covered: a tab keeps a single cell (never a tab stop) and an astral
character consumes two units but still shows one cell, which is exactly how the
JS formatter lines the caret up with `row.charAt(col-1)`. The rendered row
therefore still contains the literal tab; a viewer that expands tabs to a tab
stop displays the row wider than the caret row. Alignment holds in code-unit
offsets, which is the parity contract. A column past the end of the line pads
the remaining cells with spaces.
`source.split('\\n')` is the JS split, so a CRLF source keeps the `\\r` at the
end of each displayed row; it is display-only and does not move the column.
"""

import re

from .dsl_syntax_error import DslSyntaxError

_LOCATION = re.compile(r'at line (\d+) col(?:umn)? (\d+)')
_LOCATION_TAIL = re.compile(r'\s+at line \d+ col(?:umn)? \d+$')

POINTER = '^-- error here'


def parse_location(message):
    """Return (line, col) from a trailing `at line L col C`, or None."""
    match = _LOCATION.search(message or '')
    if match is None:
        return None
    return int(match.group(1)), int(match.group(2))


def extract_message(message):
    """Strip a trailing `at line L col C` (the location is shown separately)."""
    return _LOCATION_TAIL.sub('', message or '')


def is_dsl_syntax_error(error):
    """True for a syntax error whose text carries a parseable `at line L col C`.

    Mirrors `error instanceof SyntaxError && parseLocation(msg) !== null`
    (reference/01 §9): the type gate comes first, so a plain string or a
    non-syntax exception that happens to carry a location is rejected.
    `DslSyntaxError` is this port's carrier of the JS `SyntaxError` text shape.
    """
    if not isinstance(error, (SyntaxError, DslSyntaxError)):
        return False
    return parse_location(str(error)) is not None


def caret_prefix(line_text, column):
    """Indent for the pointer row: `column - 1` lexer columns, one cell each.

    The lexer reports 1-based columns in UTF-16 code units (reference/01 §1.2),
    so the walk consumes `2` units for a character above 0xFFFF and `1` for
    everything else, including a tab. Each displayed character still occupies a
    single cell of the rendered row, so it gets exactly one caret cell too —
    that is what puts the caret on `row.charAt(col-1)`. A column past the end of
    the line pads the leftover columns with spaces.
    """
    remaining = max(0, column - 1)
    cells = 0
    for ch in line_text:
        if remaining <= 0:
            break
        remaining -= 2 if ord(ch) > 0xFFFF else 1
        cells += 1
    return ' ' * (cells + max(0, remaining))


def format_dsl_error(source, error, context_lines=2):
    """Render `source` around the error's location with a caret pointer."""
    message = str(error)
    location = parse_location(message)
    if location is None:
        raise ValueError('not a DSL syntax error: %r' % (message,))

    line, column = location
    # The lexer drops a leading BOM before it starts counting columns, so a source
    # that still carries it would display one extra cell and pull the caret off its
    # character. Mirror the lexer: only offset 0 (reference/01 §1.2).
    if source.startswith('\ufeff'):
        source = source[1:]
    lines = source.split('\n')
    out = [
        'SyntaxError: ' + extract_message(message),
        '  --> line %d, column %d' % (line, column),
    ]

    width = len(str(min(line + context_lines, len(lines))))
    first = max(1, line - context_lines)
    last = min(line + context_lines, len(lines))
    for number in range(first, last + 1):
        out.append('%*d | %s' % (width, number, lines[number - 1]))
        if number == line:
            out.append(' ' * (width + 3) + caret_prefix(lines[number - 1], column)
                       + POINTER)
    return '\n'.join(out)
