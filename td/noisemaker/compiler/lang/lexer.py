"""lexer.py — DSL tokenizer. 1:1 port of hlsl Compiler/Lang/Lexer.cs (itself a 1:1 port
of shaders/src/lang/lexer.js). reference/01 §1.

PARITY-CRITICAL details replicated exactly:
  - 1-based line/col; col counts code units (Python str index == JS UTF-16 unit for the
    BMP; the DSL is ASCII-only for identifiers). Tabs = 1. '\\n' resets col=1, line++.
  - Rule order is load-bearing (reference/01 §1.4): comments, surface-prefix refs
    (o/s, then vol BEFORE vel — disambiguated by the 3rd char — geo, xyz; rgba/mesh need
    4 prefix chars + digit), hex {3,6,8} only, arrow FUNC, leading-dot number, single-char
    punctuation, triple-quote string, single/double string (escapes NOT decoded), number,
    identifier/keyword, else throw.
  - HEX gated to total length 4/7/9 (i.e. 3/6/8 hex digits) and the run may not be
    followed by an identifier character (`[A-Za-z0-9_]`); otherwise '#' falls through
    to the final throw (`#123g`, `#123_` are L001, never HEX + IDENT).
  - String escapes are NOT decoded: lexeme is the raw inter-delimiter text.
"""

from .token import Token, TokenType as T
from .dsl_syntax_error import DslSyntaxError
from . import diagnostics as _diag

# RESERVED_KEYWORDS (reference/01 §1.3 / lexer.js, frozen).
_KEYWORDS = {
    'let': T.LET,
    'render': T.RENDER,
    'write': T.WRITE,
    'write3d': T.WRITE3D,
    'true': T.TRUE,
    'false': T.FALSE,
    'if': T.IF,
    'elif': T.ELIF,
    'else': T.ELSE,
    'break': T.BREAK,
    'continue': T.CONTINUE,
    'return': T.RETURN,
    'search': T.SEARCH,
    'subchain': T.SUBCHAIN,
}

_SINGLE = {
    '.': T.DOT,
    '(': T.LPAREN,
    ')': T.RPAREN,
    '{': T.LBRACE,
    '}': T.RBRACE,
    '[': T.LBRACKET,
    ']': T.RBRACKET,
    ',': T.COMMA,
    ':': T.COLON,
    '=': T.EQUAL,
    ';': T.SEMICOLON,
    '+': T.PLUS,
    '-': T.MINUS,
    '*': T.STAR,
    '/': T.SLASH,
    '%': T.PERCENT,
}


def _is_digit(c):
    return '0' <= c <= '9'


def _is_letter(c):
    return ('a' <= c <= 'z') or ('A' <= c <= 'Z')


def _is_ident_char(c):
    return _is_letter(c) or _is_digit(c) or c == '_'


_CLOSERS = {'(': ')', '[': ']'}


def _is_hex(c):
    return ('0' <= c <= '9') or ('a' <= c <= 'f') or ('A' <= c <= 'F')


def _u16_len(text):
    """UTF-16 code-unit length of `text`, i.e. JS `string.length`.

    Counted rather than encoded: a lone surrogate (U+D800..U+DFFF) is one code
    unit in JS, but a strict `utf-16-le` encode raises `UnicodeEncodeError` on
    it, which would escape as a crash instead of an L001/L002 diagnostic.
    """
    return sum(2 if ord(ch) > 0xFFFF else 1 for ch in text)


def _scan_exponent(src, k, n):
    """Scan an exponent starting at `src[k]` ('e' or 'E').

    Returns `(end, ok)`. `end` is the exclusive end of the exponent digits, or —
    when `ok` is False — the end of the malformed tail, so the diagnostic can
    name the whole literal (`1e+`, `1e3e4`). An exponent needs at least one
    digit and may not be followed by a second exponent marker.
    """
    m = k + 1
    if m < n and (src[m] == '+' or src[m] == '-'):
        m += 1
    if m >= n or not _is_digit(src[m]):
        return m, False
    while m < n and _is_digit(src[m]):
        m += 1
    if m < n and (src[m] == 'e' or src[m] == 'E'):
        m += 1
        if m < n and (src[m] == '+' or src[m] == '-'):
            m += 1
        while m < n and _is_digit(src[m]):
            m += 1
        return m, False
    return m, True


def _scan_number(src, i, n):
    """Scan a numeric literal (digits, optional `.`+digits, optional exponent).

    `src[i]` is a digit, or a `.` with a digit after it. Returns `(end, ok)`;
    `ok` is False for a malformed exponent, in which case `end` covers the
    malformed tail.
    """
    k = i
    while k < n and _is_digit(src[k]):
        k += 1
    if k + 1 < n and src[k] == '.' and _is_digit(src[k + 1]):
        k += 1
        while k < n and _is_digit(src[k]):
            k += 1
    if k < n and (src[k] == 'e' or src[k] == 'E'):
        return _scan_exponent(src, k, n)
    return k, True


def lex(src):
    """Tokenize `src` into a list[Token] ending in one EOF token (reference/01 §1)."""
    tokens = []
    if src is None:
        src = ''
    i = 0
    line = 1
    col = 1
    n = len(src)

    # Bounds-safe char fetch (JS src[k] past end == undefined; here a NUL sentinel that
    # never matches any real test).
    def at(k):
        return src[k] if 0 <= k < n else '\0'

    # A surface ref is only a ref when its digit run is NOT followed by an identifier
    # character: `o0_foo`, `o0a`, `mesh0_hi` are plain IDENTs. Returns 0 in that case.
    def ref_end(k, prefix_len):
        j = k + prefix_len
        while j < n and _is_digit(src[j]):
            j += 1
        return 0 if _is_ident_char(at(j)) else j

    # Only scan source coordinates on failure. Successful tokens and legacy
    # error messages retain their existing position bookkeeping.
    def pos_at(k):
        """1-based line/col of offset k, in UTF-16 units, ignoring a leading BOM."""
        ln, cl = 1, 1
        prefix = src[:k]
        if prefix.startswith('\ufeff'):
            prefix = prefix[1:]
        for ch_ in prefix:
            if ch_ == '\n':
                ln += 1
                cl = 1
            else:
                cl += 2 if ord(ch_) > 0xFFFF else 1
        return ln, cl

    def fail(code, message, start, end):
        error_line, column = pos_at(start)
        start_u16 = _u16_len(src[:start])
        end_u16 = _u16_len(src[:end])
        diag = {
            'code': code,
            'stage': _diag.stage(code),
            'severity': _diag.severity(code),
            'message': message,
            'location': {'line': error_line, 'column': column},
            'span': {'start': start_u16, 'end': end_u16},
        }
        raise DslSyntaxError(message, line=error_line, col=column, diagnostic=diag)

    while i < n:
        ch = src[i]

        if ch == ' ' or ch == '\t' or ch == '\r':
            i += 1
            col += 1
            continue
        # A leading UTF-8 BOM is dropped before position tracking starts, so the first
        # real token stays at 1:1 (only at offset 0; anywhere else it is still L001).
        if ch == '\ufeff' and i == 0:
            i += 1
            continue
        if ch == '\n':
            i += 1
            line += 1
            col = 1
            continue

        start_line = line
        start_col = col

        # 2. line comment //...
        if ch == '/' and at(i + 1) == '/':
            j = i + 2
            while j < n and src[j] != '\n':
                j += 1
            tokens.append(Token(T.COMMENT, src[i:j], start_line, start_col))
            col += _u16_len(src[i:j])
            i = j
            continue

        # 3. block comment /* ... */
        if ch == '/' and at(i + 1) == '*':
            j = i + 2
            end_line = line
            end_col = col + 2
            while j < n and not (src[j] == '*' and at(j + 1) == '/'):
                if src[j] == '\n':
                    end_line += 1
                    end_col = 1
                else:
                    end_col += 2 if ord(src[j]) > 0xFFFF else 1
                j += 1
            if j >= n:
                fail('L003', f"Unterminated comment at line {start_line} col {start_col}", i, n)
            j += 2
            tokens.append(Token(T.COMMENT, src[i:j], start_line, start_col))
            line = end_line
            col = end_col + 2
            i = j
            continue

        # 4. output or source reference (o/s + digit)
        if (ch == 'o' or ch == 's') and _is_digit(at(i + 1)):
            j = ref_end(i, 1)
            if j:
                lexeme = src[i:j]
                t = T.OUTPUT_REF if ch == 'o' else T.SOURCE_REF
                # Member segment: the nearest preceding non-comment token is a DOT.
                # Intervening comments are skipped, so `foo./*c*/o8` is a member too
                # (reference/01 §1.4 rule 4).
                k = len(tokens) - 1
                while k >= 0 and tokens[k].type == T.COMMENT:
                    k -= 1
                is_member_segment = k >= 0 and tokens[k].type == T.DOT
                if t == T.OUTPUT_REF and not is_member_segment:
                    if not (len(lexeme) == 2 and '0' <= lexeme[1] <= '7'):
                        fail(
                            'L004',
                            f"Output surface reference '{lexeme}' is out of range; expected o0-o7 at line {start_line} col {start_col}",
                            i,
                            j,
                        )
                tokens.append(Token(t, lexeme, start_line, start_col))
                col += j - i
                i = j
                continue

        # 5. vol reference (vol + digit) — tested BEFORE vel (rule 8)
        if ch == 'v' and at(i + 1) == 'o' and at(i + 2) == 'l' and _is_digit(at(i + 3)):
            j = ref_end(i, 3)
            if j:
                tokens.append(Token(T.VOL_REF, src[i:j], start_line, start_col))
                col += j - i
                i = j
                continue

        # 6. geo reference (geo + digit)
        if ch == 'g' and at(i + 1) == 'e' and at(i + 2) == 'o' and _is_digit(at(i + 3)):
            j = ref_end(i, 3)
            if j:
                tokens.append(Token(T.GEO_REF, src[i:j], start_line, start_col))
                col += j - i
                i = j
                continue

        # 7. xyz reference (xyz + digit)
        if ch == 'x' and at(i + 1) == 'y' and at(i + 2) == 'z' and _is_digit(at(i + 3)):
            j = ref_end(i, 3)
            if j:
                tokens.append(Token(T.XYZ_REF, src[i:j], start_line, start_col))
                col += j - i
                i = j
                continue

        # 8. vel reference (vel + digit) — v disambiguated from vol by 3rd char
        if ch == 'v' and at(i + 1) == 'e' and at(i + 2) == 'l' and _is_digit(at(i + 3)):
            j = ref_end(i, 3)
            if j:
                tokens.append(Token(T.VEL_REF, src[i:j], start_line, start_col))
                col += j - i
                i = j
                continue

        # 9. rgba reference (rgba + digit)
        if (ch == 'r' and at(i + 1) == 'g' and at(i + 2) == 'b' and at(i + 3) == 'a'
                and _is_digit(at(i + 4))):
            j = ref_end(i, 4)
            if j:
                tokens.append(Token(T.RGBA_REF, src[i:j], start_line, start_col))
                col += j - i
                i = j
                continue

        # 10. mesh reference (mesh + digit)
        if (ch == 'm' and at(i + 1) == 'e' and at(i + 2) == 's' and at(i + 3) == 'h'
                and _is_digit(at(i + 4))):
            j = ref_end(i, 4)
            if j:
                tokens.append(Token(T.MESH_REF, src[i:j], start_line, start_col))
                col += j - i
                i = j
                continue

        # 11. hex color literal (#); only emit for total length 4/7/9
        if ch == '#':
            j = i + 1
            while j < n and _is_hex(src[j]):
                j += 1
            length = j - i
            # ... and the run may not be followed by an identifier character
            # (`#123g`, `#123_` are not HEX; the '#' falls through to L001).
            if (length == 4 or length == 7 or length == 9) and not _is_ident_char(at(j)):
                tokens.append(Token(T.HEX, src[i:j], start_line, start_col))
                col += length
                i = j
                continue
            # else fall through ('#' matches no later rule -> final throw)

        # 12. arrow function () => expr
        if ch == '(' and at(i + 1) == ')':
            j = i + 2
            while j < n and (src[j] == ' ' or src[j] == '\t'):
                j += 1
            if at(j) == '=' and at(j + 1) == '>':
                j += 2
                while j < n and (src[j] == ' ' or src[j] == '\t'):
                    j += 1
                expr_start = j
                stack = []
                while j < n:
                    c = src[j]
                    # Quoted strings are body text: a ',' / ')' inside them is not a
                    # terminator and escapes keep the quote from closing early.
                    if c == '"' or c == "'":
                        # Same break rules as rule 16: a backslash keeps the
                        # literal open, and `\` + CRLF is one break (3 chars),
                        # while a bare LF or CR before the quote is L002.
                        k = j + 1
                        while k < n and src[k] != c and src[k] != '\n' and src[k] != '\r':
                            if src[k] == '\\':
                                k += 3 if at(k + 1) == '\r' and at(k + 2) == '\n' else 2
                            else:
                                k += 1
                        if k >= n or src[k] != c:
                            # Name the opening quote, not the arrow head: the body
                            # may have crossed lines since `start_line`/`start_col`,
                            # and rule 16 always reports the quote's own position.
                            q_line, q_col = pos_at(j)
                            fail('L002', f"Unterminated string literal at line {q_line} col {q_col}", j, k)
                        j = k + 1
                        continue
                    # Block comments are body text too.
                    if c == '/' and at(j + 1) == '*':
                        k = j + 2
                        while k < n and not (src[k] == '*' and at(k + 1) == '/'):
                            k += 1
                        if k >= n:
                            break  # unterminated: the comment rule reports L003
                        j = k + 2
                        continue
                    if c == '(' or c == '[':
                        stack.append(c)
                    elif c == ')' or c == ']':
                        if not stack:
                            break  # closes the enclosing group
                        if _CLOSERS[stack.pop()] != c:
                            fail('L001', f"Mismatched '{c}' in arrow function body at line {start_line} col {start_col}", i, j + 1)
                    elif c == '}':
                        if not stack:
                            break
                    elif not stack:
                        if c == ',' or c == ';' or c == '\n':
                            break
                    j += 1
                if stack:
                    fail('L001', f"Unclosed '{stack[-1]}' in arrow function body at line {start_line} col {start_col}", i, n)
                expr = src[expr_start:j].strip()
                if not expr:
                    fail('L001', f"Empty arrow function body at line {start_line} col {start_col}", i, j)
                # The blanked-out run can span lines (a nested group or comment).
                # Positions after it resume on the last line, so `line` and `col`
                # follow the same convention as the top-level loop.
                blanked = src[i:j]
                if '\n' in blanked:
                    end_line = line + blanked.count('\n')
                    end_col = _u16_len(blanked.rsplit('\n', 1)[-1]) + 1
                else:
                    end_line = line
                    end_col = col + _u16_len(blanked)
                tokens.append(Token(T.FUNC, expr, start_line, start_col,
                                    end_line, end_col))
                line, col = end_line, end_col
                i = j
                continue
            # else fall through: '(' handled by single-char punctuation below

        # 13. leading-dot number .D
        if ch == '.' and _is_digit(at(i + 1)):
            j, ok = _scan_number(src, i, n)
            if not ok:
                fail('L005', f"Malformed number literal '{src[i:j]}' at line {start_line} col {start_col}", i, j)
            tokens.append(Token(T.NUMBER, src[i:j], start_line, start_col))
            col += j - i
            i = j
            continue

        # 14. single-char punctuation
        punct = _SINGLE.get(ch)
        if punct is not None:
            tokens.append(Token(punct, ch, start_line, start_col))
            i += 1
            col += 1
            continue

        # 15. triple-quoted string """ ... """ (checked before single quotes)
        if ch == '"' and at(i + 1) == '"' and at(i + 2) == '"':
            j = i + 3
            while j < n - 2:
                if src[j] == '"' and src[j + 1] == '"' and src[j + 2] == '"':
                    break
                if src[j] == '\n':
                    line += 1
                    col = 0
                j += 1
            if j >= n - 2 or not (at(j) == '"' and at(j + 1) == '"' and at(j + 2) == '"'):
                fail('L002', f"Unterminated triple-quoted string at line {start_line} col {start_col}", i, n)
            content = src[i + 3:j]
            # multi-line col fixup (reference/01 §1.4 rule 15)
            lines = content.split('\n')
            if len(lines) > 1:
                col = _u16_len(lines[-1]) + 4
            else:
                col += _u16_len(src[i:j + 3])
            tokens.append(Token(T.STRING, content, start_line, start_col,
                                line, col))
            i = j + 3
            continue

        # 16. single/double quoted string (escapes consume 2 chars, NOT decoded).
        # An escaped line break keeps the literal open: `\` + LF, and `\` + CRLF
        # (all three characters, since CRLF is one line break). A bare LF or CR
        # before the closing quote is L002.
        if ch == '"' or ch == "'":
            quote = ch
            j = i + 1
            while j < n and src[j] != quote and src[j] != '\n' and src[j] != '\r':
                if src[j] == '\\':
                    if at(j + 1) == '\r' and at(j + 2) == '\n':
                        j += 3
                    elif j + 1 < n:
                        j += 2
                    else:
                        j += 1          # trailing backslash at EOF: consume it
                else:
                    j += 1
            if j >= n or src[j] == '\n':
                fail('L002', f"Unterminated string literal at line {line} col {col}", i, j)
            if src[j] == '\r':
                # A bare CR is the break, so the span stops before a following LF.
                fail('L002', f"Unterminated string literal at line {line} col {col}", i, j)
            content = src[i + 1:j]
            # An escaped line break advances the logical line (LF, or the LF of
            # CRLF); the col is the UTF-16 length of the last line, plus the
            # closing quote and opening quote/delimiter handoff.
            end_col = (_u16_len(content.rsplit('\n', 1)[-1]) + 2
                       if '\n' in content
                       else col + _u16_len(src[i:j + 1]))
            end_line = line + content.count('\n')
            tokens.append(Token(T.STRING, content, start_line, start_col,
                                end_line, end_col))
            col = end_col
            line = end_line
            i = j + 1
            continue

        # 17. number D...
        if _is_digit(ch):
            j, ok = _scan_number(src, i, n)
            if not ok:
                fail('L005', f"Malformed number literal '{src[i:j]}' at line {start_line} col {start_col}", i, j)
            tokens.append(Token(T.NUMBER, src[i:j], start_line, start_col))
            col += j - i
            i = j
            continue

        # 18. identifier / keyword
        if _is_letter(ch) or ch == '_':
            j = i
            while j < n and (_is_letter(src[j]) or _is_digit(src[j]) or src[j] == '_'):
                j += 1
            lexeme = src[i:j]
            kw = _KEYWORDS.get(lexeme)
            tokens.append(Token(kw if kw is not None else T.IDENT, lexeme, start_line, start_col))
            col += j - i
            i = j
            continue

        # 19. anything else
        fail('L001', f"Unexpected character '{ch}' at line {line} col {col}", i, i + 1)

    tokens.append(Token(T.EOF, "", line, col))
    return tokens
