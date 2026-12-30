"""Hex color literal lengths and L001 invalid-# diagnostics, 2.x DSL lexer.

Offline parity check of the ported lexer (`td/noisemaker/compiler/lang/lexer.py`,
rule 11) against the canonical 2.x oracle `shaders/src/lang/lexer.js`
(reference/01-dsl-frontend.md §1.4 rule 11):

  * `#` consumes `[0-9a-fA-F]` and emits ONE `HEX` token only when the run
    including `#` is exactly 4, 7 or 9 characters -- 3, 6 or 8 hex digits
    (`#abc`, `#000`, `#fff`, `#a1b2c3`, `#11223344`, mixed case preserved);
  * every other `#` run falls through to the catch-all and raises `L001`
    `Unexpected character '#'` at the `#` position: empty run (`#`), wrong
    lengths (`#12`, `#1234`, `#12345`, `#1234567`, `#123456789`), non-hex
    characters (`#ggg`), and a valid-length run followed by `[A-Za-z0-9_]`
    (`#123g`, `#123_`), which must never split into HEX + IDENT.

Token counts, exact lexemes, start line/column, and diagnostic code/stage/
severity/location/span are asserted. Python stdlib unittest only.

Position anchors below were read off the live lexer, not assumed:
`solid(color: #a1b2c3)` puts `#` at col 14 and `HEX` at 1:14..(col 21 for `)`).
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.lang.dsl_syntax_error import DslSyntaxError  # noqa: E402
from noisemaker.compiler.lang.lexer import lex  # noqa: E402

# Valid: 3, 6 and 8 hex digits, lower/upper/mixed.
VALID = ['#abc', '#000', '#fff', '#a1b2c3', '#11223344', '#AbCdEf', '#ABCDEF12']

# Invalid: bad lengths, non-hex letters, bare '#', trailing ident char.
INVALID = [
    '#', '#12', '#1234', '#12345', '#1234567', '#123456789',
    '#ggg', '#123g', '#123_',
]


def tokens(src):
    return [(t.type, t.lexeme, t.line, t.col) for t in lex(src)]


def lex_error(src):
    with unittest.TestCase().assertRaises(DslSyntaxError) as caught:
        lex(src)
    return caught.exception


class ValidHexLiteralTests(unittest.TestCase):
    def test_valid_hex_is_one_hex_token_at_1_1(self):
        for literal in VALID:
            with self.subTest(literal=literal):
                self.assertEqual(
                    tokens(literal),
                    [('HEX', literal, 1, 1), ('EOF', '', 1, len(literal) + 1)])

    def test_valid_hex_lengths_are_exactly_4_7_or_9(self):
        for literal in VALID:
            with self.subTest(literal=literal):
                self.assertIn(len(literal), (4, 7, 9))
                (token,) = [t for t in lex(literal) if t.type == 'HEX']
                self.assertEqual(token.lexeme, literal)

    def test_hex_digit_counts_are_3_6_or_8(self):
        counts = {len(t.lexeme) - 1 for t in lex(' '.join(VALID)) if t.type == 'HEX'}
        self.assertEqual(counts, {3, 6, 8})

    def test_hex_in_effect_call_argument_keeps_punctuation_positions(self):
        self.assertEqual(
            tokens('solid(color: #a1b2c3)'),
            [('IDENT', 'solid', 1, 1), ('LPAREN', '(', 1, 6),
             ('IDENT', 'color', 1, 7), ('COLON', ':', 1, 12),
             ('HEX', '#a1b2c3', 1, 14), ('RPAREN', ')', 1, 21),
             ('EOF', '', 1, 22)])

    def test_eight_digit_hex_in_call_with_semicolon_and_comma(self):
        self.assertEqual(
            tokens('write(o0, #11223344);'),
            [('WRITE', 'write', 1, 1), ('LPAREN', '(', 1, 6),
             ('OUTPUT_REF', 'o0', 1, 7), ('COMMA', ',', 1, 9),
             ('HEX', '#11223344', 1, 11), ('RPAREN', ')', 1, 20),
             ('SEMICOLON', ';', 1, 21), ('EOF', '', 1, 22)])

    def test_two_hex_literals_in_one_statement(self):
        types = [t[0] for t in tokens('let a=#11223344, b=#abc;')]
        self.assertEqual(types.count('HEX'), 2)


class InvalidHexDiagnosticTests(unittest.TestCase):
    def assert_l001(self, src, start, line=1, col=1):
        err = lex_error(src)
        diag = err.diagnostic
        self.assertEqual((err.line, err.col), (line, col))
        self.assertEqual(diag['code'], 'L001')
        self.assertEqual(diag['stage'], 'lexer')
        self.assertEqual(diag['severity'], 'error')
        self.assertEqual(diag['location'], {'line': line, 'column': col})
        self.assertEqual(diag['span'], {'start': start, 'end': start + 1})
        self.assertEqual(err.message,
                         "Unexpected character '#' at line %d col %d" % (line, col))

    def test_every_invalid_form_raises_l001_at_1_1(self):
        for src in INVALID:
            with self.subTest(src=src):
                self.assert_l001(src, 0)

    def test_invalid_forms_never_yield_a_hex_token(self):
        for src in INVALID:
            with self.subTest(src=src):
                with self.assertRaises(DslSyntaxError):
                    lex(src)

    def test_invalid_hex_inside_effect_call_anchors_on_hash(self):
        # '#' of `#12345` sits at 1:14; `(`=6, colon=12.
        self.assert_l001('solid(color: #12345)', 13, line=1, col=14)

    def test_invalid_hex_after_valid_hex_on_later_line(self):
        src = 'search synth\nsolid(color: #ggg)'
        self.assertEqual(lex('search synth\nsolid(color: #abc)')[-1].line, 2)
        self.assert_l001(src, 26, line=2, col=14)

    def test_invalid_hex_after_equals_in_expression(self):
        self.assert_l001('let a = #1234567', 8, line=1, col=9)


class HexGateBoundaryTests(unittest.TestCase):
    """Regression tests derived from the rule text, not from lexer output.

    Rule 11 emits HEX iff the run starting at `#` is exactly 4, 7 or 9
    characters, i.e. 3, 6 or 8 hex digits, and the run must not be a strict
    prefix of a longer identifier. So `len(src) in (4, 7, 9)` is the
    acceptance predicate, and every other length must raise L001.
    """

    def test_length_sweep_accepts_exactly_3_6_and_8_digits(self):
        for digits in range(0, 13):
            src = '#' + 'a' * digits
            with self.subTest(digits=digits):
                if digits in (3, 6, 8):
                    self.assertEqual(
                        tokens(src),
                        [('HEX', src, 1, 1), ('EOF', '', 1, digits + 2)])
                else:
                    err = lex_error(src)
                    self.assertEqual(err.diagnostic['code'], 'L001')
                    self.assertEqual((err.line, err.col), (1, 1))
                    self.assertEqual(err.diagnostic['span'], {'start': 0, 'end': 1})

    def test_zero_and_max_value_literals_are_accepted(self):
        for literal in ('#00000000', '#ffffffff', '#000', '#FFFFFF'):
            with self.subTest(literal=literal):
                (hex_token,) = [t for t in lex(literal) if t.type == 'HEX']
                self.assertEqual(hex_token.lexeme, literal)

    def test_identifier_guard_rejects_trailing_letter_at_every_valid_length(self):
        # A HEX token would be a strict prefix of a longer identifier here.
        for digits in ('abc', 'a1b2c3', '11223344'):
            for tail in ('g', 'G', 'z', '_', '9'):
                src = '#' + digits + tail
                with self.subTest(src=src):
                    err = lex_error(src)
                    self.assertEqual(err.diagnostic['span'], {'start': 0, 'end': 1})
                    self.assertEqual((err.line, err.col), (1, 1))

    def test_adjacent_valid_literals_stay_two_tokens(self):
        self.assertEqual(
            tokens('#abc#def'),
            [('HEX', '#abc', 1, 1), ('HEX', '#def', 1, 5), ('EOF', '', 1, 9)])

    def test_hash_inside_string_and_comment_is_never_a_literal(self):
        self.assertEqual(
            tokens('"#abc" // #def\n#012'),
            [('STRING', '#abc', 1, 1), ('COMMENT', '// #def', 1, 8),
             ('HEX', '#012', 2, 1), ('EOF', '', 2, 5)])

    def test_utf16_columns_count_astral_chars_as_two_units(self):
        # '"😀" ' is quote(1) + U+1F600(2) + quote(1) + space(1) = 5 UTF-16
        # code units, so '#' is at column 6. Per-character counting gives 5.
        self.assertEqual(
            tokens('"😀" #abc'),
            [('STRING', '😀', 1, 1), ('HEX', '#abc', 1, 6), ('EOF', '', 1, 10)])
        err = lex_error('"😀" #ggg')
        self.assertEqual((err.line, err.col), (1, 6))
        self.assertEqual(err.diagnostic['span'], {'start': 5, 'end': 6})
        # Same rule when the astral char sits inside a string mid-expression:
        # '"😀"+"a" ' is 9 code units, so '#' lands on column 10.
        self.assertEqual(
            tokens('"😀"+"a" #abc'),
            [('STRING', '😀', 1, 1), ('PLUS', '+', 1, 5),
             ('STRING', 'a', 1, 6), ('HEX', '#abc', 1, 10), ('EOF', '', 1, 14)])
        self.assertEqual((lex_error('"😀"+"a" #ggg').col), 10)

    def test_tabs_and_blank_lines_offset_the_column_by_one_unit_each(self):
        # 'let a = 1;'(10) + '\n' + '\n' + '\t' => 13 code units before '#'.
        err = lex_error('let a = 1;\n\n\t#ggg')
        self.assertEqual((err.line, err.col), (3, 2))
        self.assertEqual(err.diagnostic['span'], {'start': 13, 'end': 14})
        self.assertEqual(err.diagnostic['location'], {'line': 3, 'column': 2})

    def test_message_column_agrees_with_location_column(self):
        for src in ('#ggg', 'x = 1; #12345', 'let a = #1234567'):
            with self.subTest(src=src):
                err = lex_error(src)
                self.assertIn('at line %d col %d' % (err.line, err.col), err.message)
                self.assertEqual(err.diagnostic['location']['column'], err.col)

    def test_invalid_literal_is_repeatable_and_does_not_poison_later_lexes(self):
        first = lex_error('#ggg')
        second = lex_error('#ggg')
        self.assertEqual(first.diagnostic, second.diagnostic)
        self.assertEqual(tokens('#abc'),
                         [('HEX', '#abc', 1, 1), ('EOF', '', 1, 5)])


class HexTailGuardTests(unittest.TestCase):
    """Rule 11's terminator clause, swept over the whole printable ASCII range.

    A valid literal may only be emitted when the character after the run is not
    `[A-Za-z0-9_]`. So for every printable ASCII byte after `#abc` exactly one
    of two things may happen, and which one it is is decided by that class:
    an identifier tail keeps the gate closed (L001 on the `#` at 1:1), and any
    other byte lets the literal close (a HEX token at 1:1, or a later error
    that is anchored on the byte at column 5, never on the `#`).
    """

    def test_no_printable_ascii_tail_is_silently_absorbed(self):
        ident = set('0123456789') | set('abcdefghijklmnopqrstuvwxyz')
        ident |= set('ABCDEFGHIJKLMNOPQRSTUVWXYZ') | {'_'}
        for code in range(0x20, 0x7F):
            ch = chr(code)
            src = '#abc' + ch
            with self.subTest(code=code, ch=ch):
                try:
                    got = tokens(src)
                except DslSyntaxError as err:
                    if ch in ident:
                        self.assertEqual((err.line, err.col), (1, 1))
                        self.assertEqual(err.diagnostic['span'],
                                         {'start': 0, 'end': 1})
                    else:
                        # The literal closed first; the fault belongs to `ch`,
                        # which is either unroutable (L001) or an opening
                        # quote with no close (L002). Either way the anchor is
                        # the tail at 1:5, never the `#`.
                        self.assertIn(err.diagnostic['code'], ('L001', 'L002'))
                        self.assertEqual((err.line, err.col), (1, 5))
                        self.assertEqual(err.diagnostic['span'],
                                         {'start': 4, 'end': 5})
                    continue
                if ch in ident:
                    self.fail('identifier tail must keep the gate closed')
                self.assertEqual(got[0], ('HEX', '#abc', 1, 1))

    def test_non_identifier_tail_errors_name_the_stray_byte(self):
        # '#abc!' is not a gate failure: the HEX token is well formed and the
        # diagnostic moves off the '#' onto the byte that has no rule.
        for ch in ('!', '@', '$', '~', '\x00'):
            with self.subTest(ch=ch):
                err = lex_error('#abc' + ch)
                self.assertEqual(err.diagnostic['code'], 'L001')
                self.assertEqual((err.line, err.col), (1, 5))
                self.assertEqual(err.diagnostic['span'], {'start': 4, 'end': 5})
                self.assertIn("Unexpected character '%s'" % ch, err.message)

    def test_bmp_and_astral_tails_get_one_and_two_unit_spans(self):
        # '#12345678' is 9 characters, so the tail starts at column 10.
        bmp = lex_error('#12345678\u00e9')
        self.assertEqual((bmp.line, bmp.col), (1, 10))
        self.assertEqual(bmp.diagnostic['span'], {'start': 9, 'end': 10})
        astral = lex_error('#12345678\U0001F600')
        self.assertEqual((astral.line, astral.col), (1, 10))
        self.assertEqual(astral.diagnostic['span'], {'start': 9, 'end': 11})

    def test_hex_run_of_wrong_length_is_fatal_even_when_well_terminated(self):
        # 0,1,2,4,5,7,9,10 digits: terminated correctly but no accepted length.
        for run in ('', 'a', 'ab', 'abcd', 'abcde', 'abcdefg', 'abcdefghi',
                    'abcdefghij'):
            with self.subTest(run=run):
                err = lex_error('#' + run + ' ')
                self.assertEqual(err.diagnostic['code'], 'L001')
                self.assertEqual((err.line, err.col), (1, 1))
                self.assertEqual(err.diagnostic['span'], {'start': 0, 'end': 1})

    def test_a_longer_run_that_ends_in_a_valid_length_is_rejected_whole(self):
        # '#abc012' is 7 chars and valid; '#abc0123' is 8 and is not. The gate
        # must not truncate to the 3-digit prefix, which would leave '0123'
        # behind as NUMBER tokens.
        self.assertEqual(tokens('#abc012'),
                         [('HEX', '#abc012', 1, 1), ('EOF', '', 1, 8)])
        for src in ('#abc0123', '#11223344f', '#abcdef123'):
            with self.subTest(src=src):
                err = lex_error(src)
                self.assertEqual(err.diagnostic['span'], {'start': 0, 'end': 1})


class HexContextTests(unittest.TestCase):
    """Lexical context: what shields a `#`, and how offsets are anchored."""

    def test_hash_in_strings_and_comments_never_reaches_the_gate(self):
        self.assertEqual(tokens('"""#abc"""'), [('STRING', '#abc', 1, 1),
                                                ('EOF', '', 1, 11)])
        # A block comment ends exactly where the literal starts: 10 chars of
        # comment, so '#' is at column 11.
        self.assertEqual(tokens('/* #def */#abc'),
                         [('COMMENT', '/* #def */', 1, 1), ('HEX', '#abc', 1, 11),
                          ('EOF', '', 1, 15)])

    def test_leading_bom_is_stripped_but_keeps_the_gate_exhaustive(self):
        # BOM at offset 0 is dropped before position tracking: 1:1 either way.
        self.assertEqual(tokens('\ufeff#abc'),
                         [('HEX', '#abc', 1, 1), ('EOF', '', 1, 5)])
        # With a BOM present the span still counts it, so the byte offset is 1
        # while the reported column is 1. Both facts are asserted together.
        err = lex_error('\ufeff#ggg')
        self.assertEqual((err.line, err.col), (1, 1))
        self.assertEqual(err.diagnostic['span'], {'start': 1, 'end': 2})
        self.assertEqual(err.diagnostic['location'], {'line': 1, 'column': 1})

    def test_carriage_return_is_not_layout_for_column_tracking(self):
        # Only '\n' starts a new line, so a bare '\r' advances the column and
        # a second literal after it stays on line 1.
        self.assertEqual(tokens('#abc\r'),
                         [('HEX', '#abc', 1, 1), ('EOF', '', 1, 6)])
        self.assertEqual(tokens('#abc\r#def'),
                         [('HEX', '#abc', 1, 1), ('HEX', '#def', 1, 6),
                          ('EOF', '', 1, 10)])

    def test_arrow_body_captures_the_run_verbatim_without_the_gate(self):
        # Rule 12 hands the body back as raw text, so the gate is not applied
        # inside it; the FUNC lexeme keeps the whole run.
        self.assertEqual(tokens('(() => #12345)'),
                         [('LPAREN', '(', 1, 1), ('FUNC', '#12345', 1, 2),
                          ('RPAREN', ')', 1, 14), ('EOF', '', 1, 15)])

    def test_returned_token_list_is_not_shared_between_calls(self):
        first = lex('#abc')
        first.append('poison')
        first[0].lexeme = 'poison'
        self.assertEqual(tokens('#abc'),
                         [('HEX', '#abc', 1, 1), ('EOF', '', 1, 5)])


class HexUtf16OffsetTests(unittest.TestCase):
    """Lone UTF-16 surrogates are one code unit each, same as JS.

    A lone surrogate (U+D800..U+DFFF) is a legal JS UTF-16 code unit, so it must
    shift a column by exactly 1 and never fault the lexer. Encoding the source
    with a strict `utf-16-le` codec raises `UnicodeEncodeError` on such a string,
    which escapes as a crash instead of a `DslSyntaxError` -- so both the
    well-formed and the invalid-input paths are pinned here.
    """

    def test_surrogate_inside_string_shifts_the_hex_column_by_one(self):
        # quote(1) + U+D800(1) + quote(1) + space(1) => '#' at column 5.
        self.assertEqual(
            tokens('"\ud800" #abc'),
            [('STRING', '\ud800', 1, 1), ('HEX', '#abc', 1, 5),
             ('EOF', '', 1, 9)])

    def test_surrogate_before_invalid_hex_raises_l001_not_a_crash(self):
        err = lex_error('"\ud800" #ggg')
        self.assertEqual((err.line, err.col), (1, 5))
        self.assertEqual(err.diagnostic['code'], 'L001')
        self.assertEqual(err.diagnostic['location'], {'line': 1, 'column': 5})
        self.assertEqual(err.diagnostic['span'], {'start': 4, 'end': 5})

    def test_surrogate_tail_after_a_valid_literal_is_one_unit_wide(self):
        # '#12345678' fills columns 1-9, so the tail surrogate is at column 10.
        err = lex_error('#12345678\ud800')
        self.assertEqual((err.line, err.col), (1, 10))
        self.assertEqual(err.diagnostic['span'], {'start': 9, 'end': 10})

    def test_surrogate_inside_comment_still_anchors_the_literal_correctly(self):
        self.assertEqual(
            tokens('// \ud800\n#abc'),
            [('COMMENT', '// \ud800', 1, 1), ('HEX', '#abc', 2, 1),
             ('EOF', '', 2, 5)])
        err = lex_error('// \ud800\n#ggg')
        self.assertEqual((err.line, err.col), (2, 1))
        self.assertEqual(err.diagnostic['span'], {'start': 5, 'end': 6})

    def test_wellformed_surrogate_program_never_faults_the_lexer(self):
        # Every offset-counting path must accept these; a strict encode of the
        # prefix would raise UnicodeEncodeError instead.
        for src in ('"\ud800" #abc', '"""\ud800""" #abc',
                    '(() => "\ud800") #abc', '"\ud800\udc00" #abc'):
            with self.subTest(src=ascii(src)):
                lex(src)

    def test_trailing_lone_surrogate_errors_as_l001_not_a_crash(self):
        # A surrogate is not `[0-9a-fA-F]`, so the literal closes and the stray
        # unit is L001 at its own column -- the failure mode pinned here is the
        # UnicodeEncodeError crash, not the diagnostic.
        err = lex_error('#12345678\udfff')
        self.assertEqual(err.diagnostic['code'], 'L001')
        self.assertEqual((err.line, err.col), (1, 10))
        self.assertEqual(err.diagnostic['span'], {'start': 9, 'end': 10})


class HexChannelTests(unittest.TestCase):
    """§5: every channel is `int(pair, 16) / 255`, recomputed from the formula."""

    @classmethod
    def setUpClass(cls):
        from noisemaker.compiler.lang.effect_registry import EffectRegistry
        cls.registry = EffectRegistry.load_from_directory()

    def color_elements(self, literals):
        from noisemaker.compiler.lang.parser import parse
        src = 'search synth\nlet a = [%s]' % ', '.join(literals)
        program = parse(lex(src), self.registry)
        elements = program['vars'][0]['expr']['elements']
        self.assertEqual(len(elements), len(literals))
        return elements

    def test_all_4096_three_digit_literals_duplicate_each_nibble(self):
        from itertools import product
        literals = ['#%s%s%s' % t for t in product('0123456789abcdef', repeat=3)]
        for literal, node in zip(literals, self.color_elements(literals)):
            with self.subTest(literal=literal):
                digits = literal[1:]
                self.assertEqual(node['type'], 'Color')
                self.assertEqual(node['value'],
                                 [int(d + d, 16) / 255.0 for d in digits] + [1.0])

    def test_all_256_alpha_bytes_map_to_their_own_value(self):
        literals = ['#000000%02x' % a for a in range(256)]
        for a, node in zip(range(256), self.color_elements(literals)):
            with self.subTest(alpha=a):
                self.assertEqual(node['value'], [0.0, 0.0, 0.0, a / 255.0])

    def test_default_alpha_is_exactly_one_for_three_and_six_digit_forms(self):
        for literal in ('#000', '#abc', '#000000', '#a1b2c3', '#FFFFFF'):
            with self.subTest(literal=literal):
                (node,) = self.color_elements([literal])
                self.assertEqual(node['value'][3], 1.0)

    def test_channel_extremes_are_exact_doubles(self):
        (node,) = self.color_elements(['#0080ff'])
        low, mid, high = node['value'][:3]
        self.assertEqual((low, mid, high), (0.0, 128 / 255.0, 1.0))

    def test_each_color_in_an_array_keeps_its_own_token_position(self):
        first, second = self.color_elements(['#abc', '#def'])
        # '[' at 2:9; elements at 2:10 and 2:16 (', ' is two units wide).
        self.assertEqual(first['loc'], {'line': 2, 'col': 10})
        self.assertEqual(second['loc'], {'line': 2, 'col': 16})

    def test_hex_is_not_an_arithmetic_operand(self):
        from noisemaker.compiler.lang.parser import parse
        for expr in ('-#abc', '#abc + 1', '#abc * 2', '#abc / 2'):
            with self.subTest(expr=expr):
                with self.assertRaises(DslSyntaxError) as caught:
                    parse(lex('search synth\nlet c = %s' % expr), self.registry)
                self.assertEqual(caught.exception.diagnostic['code'], 'P001')
                self.assertIn('Expected number', caught.exception.message)


if __name__ == '__main__':
    unittest.main()
