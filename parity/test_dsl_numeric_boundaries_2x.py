"""Numeric literal boundaries in the 2.x DSL lexer.

Pins the number-grammar boundaries of `td/noisemaker/compiler/lang/lexer.py`
(reference/01-dsl-frontend.md §1.4 rules 13/14/17), i.e. the canonical
`shaders/src/lang/lexer.js` behaviour, at exact (type, lexeme, line, col):

  * plain integers, leading-zero integers, decimals and leading-dot decimals
    (`0`, `42`, `00`, `007`, `3.14`, `.5`) are ONE `NUMBER`;
  * a trailing dot with no following digit (`12.`, `0.`) is NEVER absorbed:
    `NUMBER` + `DOT`, the DOT at its own column;
  * chained dots split (`1.2.3` -> `NUMBER '1.2'` + `NUMBER '.3'`), and
    `1.2.3.` appends a trailing `DOT`;
  * hex prefixes and numeric underscores are not number syntax: `0x10` ->
    `NUMBER '0'` + `IDENT 'x10'`, `1_000` -> `NUMBER '1'` + `IDENT '_000'`.

Exponents: the reference lexer has no exponent rule, so `1e5` is
`NUMBER '1'` + `IDENT 'e5'` there. This port deliberately adds an exponent to
rule 17 (reference/01 §1.4 rule 17, "additive, this port"), so the last class
below records the divergence explicitly instead of pretending it away.

Dot/sign boundaries: a dot ends the number even right after an exponent
(`1e3.5` -> `1e3` + `.5`, `1e3.` -> `NUMBER` + `DOT`), dot runs keep at most
one dot in a `NUMBER` (`1..5`, `..5`, `0..`), a sign outside an exponent is a
token of its own (`1-2`, `.5-.25`), and non-ASCII digits or a no-break space
are `L001` rather than number text.

`L005` is pinned on code, stage, severity, message, location and span: the
message names exactly `src[span.start:span.end]`, from the literal's own start
(`x=1e+` -> col 3), so the caret lands on the first character of the number.
`format_dsl_error` is exercised end to end to prove that caret alignment.

`excursion_sweep` additionally enumerates every string over `0-9 . e E` up to
length 4 (30,940 cases) and proves, for all of them, that (a) concatenating the
lexemes reproduces the source exactly and (b) every `NUMBER` lexeme matches
the number grammar — the check that catches a merge or split bug anywhere in
the literal surface, not just at the hand-picked boundaries. Length 5 (371,293
strings, where a second exponent marker first becomes possible) repeats the
proof and adds: every `L005` names exactly its span, the span is a malformed
number tail, and the text before the span re-lexes to itself.

Python stdlib unittest only: no TouchDesigner, no node, no installs.
"""

import itertools
import re
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.lang.lexer import lex  # noqa: E402
from noisemaker.compiler.lang.dsl_syntax_error import DslSyntaxError  # noqa: E402
from noisemaker.compiler.lang.error_formatter import format_dsl_error  # noqa: E402

# The lexeme grammar a NUMBER may have: digits, optional fraction with at least
# one digit after the dot, or a leading-dot fraction; exponent variants are the
# documented port addition. A single dot never appears twice, never trails.
NUMBER_LEXEME = re.compile(r'(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?\Z')


def stream(src):
    return [(t.type, t.lexeme, t.line, t.col) for t in lex(src)]


def numbers(src):
    return [t.lexeme for t in lex(src) if t.type == 'NUMBER']


class SingleNumberTokenTest(unittest.TestCase):
    """Whole literals that must stay ONE token, at accurate positions."""

    def test_plain_and_leading_zero_integers(self):
        for src in ('0', '42', '00', '007', '0001200'):
            with self.subTest(src=src):
                self.assertEqual(stream(src), [
                    ('NUMBER', src, 1, 1),
                    ('EOF', '', 1, 1 + len(src)),
                ])

    def test_decimals_and_leading_dot_decimals(self):
        for src in ('3.14', '.5', '.25', '0.5', '00.5', '000.000', '.0', '.007'):
            with self.subTest(src=src):
                self.assertEqual(stream(src), [
                    ('NUMBER', src, 1, 1),
                    ('EOF', '', 1, 1 + len(src)),
                ])

    def test_no_octal_reading_of_leading_zeros(self):
        # `007` is a decimal NUMBER; it is not re-read as octal and not an error.
        self.assertEqual(numbers('007'), ['007'])
        self.assertEqual(numbers('00.5+007'), ['00.5', '007'])

    def test_positions_across_lines_tabs_and_crlf(self):
        src = 'search synth\r\nlet a = .5\r\nblur(radiusX: 3.14, y: 007)\r\n'
        found = [(t.lexeme, t.line, t.col) for t in lex(src) if t.type == 'NUMBER']
        self.assertEqual(found, [('.5', 2, 9), ('3.14', 3, 15), ('007', 3, 24)])
        # A leading tab costs exactly one column, not a tab width.
        self.assertEqual(stream('\t.5'), [('NUMBER', '.5', 1, 2), ('EOF', '', 1, 4)])

    def test_leading_dot_is_not_a_member_dot(self):
        self.assertEqual(stream('x .5'), [
            ('IDENT', 'x', 1, 1), ('NUMBER', '.5', 1, 3), ('EOF', '', 1, 5),
        ])
        self.assertEqual(stream('(.5)'), [
            ('LPAREN', '(', 1, 1), ('NUMBER', '.5', 1, 2),
            ('RPAREN', ')', 1, 4), ('EOF', '', 1, 5),
        ])


class TrailingDotSplitTest(unittest.TestCase):
    """A dot with no following digit is a DOT token at its own column."""

    def test_trailing_dot_after_integer(self):
        self.assertEqual(stream('12.'), [
            ('NUMBER', '12', 1, 1), ('DOT', '.', 1, 3), ('EOF', '', 1, 4),
        ])
        self.assertEqual(stream('0.'), [
            ('NUMBER', '0', 1, 1), ('DOT', '.', 1, 2), ('EOF', '', 1, 3),
        ])

    def test_trailing_dot_after_leading_zero_and_leading_dot_forms(self):
        for src, lexeme in (('00.', '00'), ('007.', '007'), ('.5.', '.5')):
            with self.subTest(src=src):
                self.assertEqual(stream(src), [
                    ('NUMBER', lexeme, 1, 1),
                    ('DOT', '.', 1, 1 + len(lexeme)),
                    ('EOF', '', 1, 2 + len(lexeme)),
                ])

    def test_trailing_dot_then_member_name(self):
        self.assertEqual(stream('12.foo'), [
            ('NUMBER', '12', 1, 1), ('DOT', '.', 1, 3),
            ('IDENT', 'foo', 1, 4), ('EOF', '', 1, 7),
        ])

    def test_trailing_dot_column_inside_a_call(self):
        src = 'search synth\r\nblur(radiusX: 12.)\r\n'
        self.assertEqual(stream(src)[6:9], [
            ('NUMBER', '12', 2, 15), ('DOT', '.', 2, 17), ('RPAREN', ')', 2, 18),
        ])


class ChainedDotSplitTest(unittest.TestCase):
    def test_two_dots_split_into_two_numbers(self):
        self.assertEqual(stream('1.2.3'), [
            ('NUMBER', '1.2', 1, 1), ('NUMBER', '.3', 1, 4), ('EOF', '', 1, 6),
        ])

    def test_trailing_dot_after_a_chain(self):
        self.assertEqual(stream('1.2.3.'), [
            ('NUMBER', '1.2', 1, 1), ('NUMBER', '.3', 1, 4),
            ('DOT', '.', 1, 6), ('EOF', '', 1, 7),
        ])

    def test_three_leading_dot_fragments(self):
        self.assertEqual(stream('1.2.3.4'), [
            ('NUMBER', '1.2', 1, 1), ('NUMBER', '.3', 1, 4),
            ('NUMBER', '.4', 1, 6), ('EOF', '', 1, 8),
        ])

    def test_chain_positions_after_an_assignment(self):
        self.assertEqual(stream('a=1.2.3')[2:], [
            ('NUMBER', '1.2', 1, 3), ('NUMBER', '.3', 1, 6), ('EOF', '', 1, 8),
        ])


class NonNumberSyntaxTest(unittest.TestCase):
    """Hex prefixes and underscores are outside the number grammar."""

    def test_hex_prefix_splits_into_number_plus_ident(self):
        self.assertEqual(stream('0x10'), [
            ('NUMBER', '0', 1, 1), ('IDENT', 'x10', 1, 2), ('EOF', '', 1, 5),
        ])
        self.assertEqual(stream('0X1F'), [
            ('NUMBER', '0', 1, 1), ('IDENT', 'X1F', 1, 2), ('EOF', '', 1, 5),
        ])

    def test_numeric_underscore_splits_into_number_plus_ident(self):
        self.assertEqual(stream('1_000'), [
            ('NUMBER', '1', 1, 1), ('IDENT', '_000', 1, 2), ('EOF', '', 1, 6),
        ])
        self.assertEqual(stream('1_0.5'), [
            ('NUMBER', '1', 1, 1), ('IDENT', '_0', 1, 2),
            ('NUMBER', '.5', 1, 4), ('EOF', '', 1, 6),
        ])

    def test_hex_digits_after_a_decimal_are_still_an_ident(self):
        self.assertEqual(stream('1.5x'), [
            ('NUMBER', '1.5', 1, 1), ('IDENT', 'x', 1, 4), ('EOF', '', 1, 5),
        ])


class DocumentedExponentDivergenceTest(unittest.TestCase):
    """NOT lexer.js parity: rule 17's additive exponent, kept deliberately.

    The canonical JS lexer emits `NUMBER '1'` + `IDENT 'e5'` for `1e5`. This port
    absorbs a well-formed exponent into the same NUMBER (reference/01 §1.4 rule
    17, "additive, this port"), matching `parity/test_dsl_number_literals_2x.py`
    and `tests/test_number_literals_2x.py`. The test exists so the divergence is
    pinned and visible rather than silently drifting.
    """

    def test_well_formed_exponent_is_one_number(self):
        self.assertEqual(stream('1e5'), [('NUMBER', '1e5', 1, 1), ('EOF', '', 1, 4)])
        self.assertEqual(stream('1E-3'), [
            ('NUMBER', '1E-3', 1, 1), ('EOF', '', 1, 5),
        ])

    def test_a_dot_still_terminates_before_a_malformed_exponent(self):
        # Whatever the exponent policy, a dot never absorbs a second dot.
        self.assertEqual(numbers('1.2.3'), ['1.2', '.3'])


class ExponentThenDotSplitTest(unittest.TestCase):
    """A dot ends the number even when an exponent was just absorbed."""

    def test_dot_after_exponent_starts_a_leading_dot_number(self):
        self.assertEqual(stream('1e3.5'), [
            ('NUMBER', '1e3', 1, 1), ('NUMBER', '.5', 1, 4), ('EOF', '', 1, 6),
        ])
        self.assertEqual(numbers('1.5e3.5'), ['1.5e3', '.5'])
        self.assertEqual(numbers('.5e3.5'), ['.5e3', '.5'])

    def test_trailing_dot_after_exponent_is_a_dot(self):
        self.assertEqual(stream('1e3.'), [
            ('NUMBER', '1e3', 1, 1), ('DOT', '.', 1, 4), ('EOF', '', 1, 5),
        ])

    def test_a_dot_right_after_the_marker_is_never_an_exponent_digit(self):
        for src in ('1.e5', '5.e5'):
            with self.subTest(src=src):
                self.assertEqual(stream(src), [
                    ('NUMBER', src[0], 1, 1), ('DOT', '.', 1, 2),
                    ('IDENT', 'e5', 1, 3), ('EOF', '', 1, 5),
                ])


class DotClusterBoundaryTest(unittest.TestCase):
    """Runs of dots: at most one dot joins a NUMBER, the rest stay DOTs."""

    def test_double_dot_before_a_fraction(self):
        self.assertEqual(stream('1..5'), [
            ('NUMBER', '1', 1, 1), ('DOT', '.', 1, 2),
            ('NUMBER', '.5', 1, 3), ('EOF', '', 1, 5),
        ])
        self.assertEqual(stream('12..5'), [
            ('NUMBER', '12', 1, 1), ('DOT', '.', 1, 3),
            ('NUMBER', '.5', 1, 4), ('EOF', '', 1, 6),
        ])

    def test_leading_double_dot(self):
        self.assertEqual(stream('..5'), [
            ('DOT', '.', 1, 1), ('NUMBER', '.5', 1, 2), ('EOF', '', 1, 4),
        ])

    def test_dot_inside_a_chain_and_at_end_of_source(self):
        self.assertEqual(stream('1.2..3'), [
            ('NUMBER', '1.2', 1, 1), ('DOT', '.', 1, 4),
            ('NUMBER', '.3', 1, 5), ('EOF', '', 1, 7),
        ])
        self.assertEqual(stream('0..'), [
            ('NUMBER', '0', 1, 1), ('DOT', '.', 1, 2),
            ('DOT', '.', 1, 3), ('EOF', '', 1, 4),
        ])

    def test_a_bare_dot_run_emits_no_number(self):
        self.assertEqual(numbers('.'), [])
        self.assertEqual(numbers('..'), [])
        self.assertEqual(numbers('.e5'), [])


class SignAndSeparatorBoundaryTest(unittest.TestCase):
    """A sign outside an exponent is a separate token, never a literal prefix."""

    def test_unary_minus_stays_a_token(self):
        self.assertEqual(stream('1-2'), [
            ('NUMBER', '1', 1, 1), ('MINUS', '-', 1, 2),
            ('NUMBER', '2', 1, 3), ('EOF', '', 1, 4),
        ])
        self.assertEqual(numbers('.5-.25'), ['.5', '.25'])
        self.assertEqual(numbers('007-1'), ['007', '1'])

    def test_exponent_sign_inside_leading_zero_forms(self):
        self.assertEqual(stream('.5E+3'), [
            ('NUMBER', '.5E+3', 1, 1), ('EOF', '', 1, 6),
        ])
        self.assertEqual(numbers('00.00e-00'), ['00.00e-00'])
        self.assertEqual(numbers('1e05'), ['1e05'])
        self.assertEqual(numbers('1e-0'), ['1e-0'])

    def test_non_ascii_digits_and_separators_are_not_numbers(self):
        # Full-width and Arabic-Indic digits are outside the grammar: L001, and
        # never part of a preceding NUMBER.
        for src, col in (('１', 1), ('1٢', 2), ('1 ٢', 3)):
            with self.subTest(src=src):
                with self.assertRaises(DslSyntaxError) as ctx:
                    lex(src)
                self.assertEqual(ctx.exception.diagnostic['code'], 'L001')
                self.assertEqual(ctx.exception.diagnostic['location']['column'], col)
        # A no-break space is not whitespace: the number ends, then L001.
        with self.assertRaises(DslSyntaxError) as ctx:
            lex('1e5\u00a0')
        self.assertEqual(ctx.exception.diagnostic['code'], 'L001')
        self.assertEqual(ctx.exception.diagnostic['location']['column'], 4)


class MalformedExponentDiagnosticTest(unittest.TestCase):
    """L005 carries the whole malformed literal and its exact span.

    The literal is named from its own start, so the caret lands on the first
    character of the number rather than on the exponent marker.
    """

    def assert_l005(self, src, start, end, column=1, line=1):
        with self.assertRaises(DslSyntaxError) as ctx:
            lex(src)
        exc = ctx.exception
        diag = exc.diagnostic
        literal = src[start:end]
        self.assertEqual(diag['code'], 'L005')
        self.assertEqual(diag['stage'], 'lexer')
        self.assertEqual(diag['severity'], 'error')
        self.assertEqual(diag['location'], {'line': line, 'column': column})
        self.assertEqual(diag['span'], {'start': start, 'end': end})
        self.assertEqual(
            exc.message,
            "Malformed number literal '%s' at line %d col %d" % (literal, line, column),
        )
        self.assertEqual((exc.line, exc.col), (line, column))

    def test_missing_exponent_digits(self):
        for src in ('1e', '1E', '1e+', '1e-', '2.5e', '.5e', '.5E-', '007e'):
            with self.subTest(src=src):
                self.assert_l005(src, 0, len(src))

    def test_second_exponent_marker_is_named_to_the_end(self):
        for src in ('1e3e4', '1e5e5', '1e3e+', '1e3E+', '.5e3e2', '9e9e9'):
            with self.subTest(src=src):
                self.assert_l005(src, 0, len(src))

    def test_only_the_first_failure_is_reported(self):
        # `1e++5` fails at the first '+' — the second one is not scanned.
        self.assert_l005('1e++5', 0, 3)
        self.assert_l005('1e+-5', 0, 3)
        self.assert_l005('1ee5', 0, 2)

    def test_failure_after_leading_dot_and_word_prefix(self):
        self.assert_l005('x.1e+', 1, 5, column=2)
        self.assert_l005('x=1e+', 2, 5, column=3)
        self.assert_l005('o0.5e+', 2, 6, column=3)
        self.assert_l005('a\r\n  .5e+', 5, 9, column=3, line=2)

    def test_span_skips_a_leading_bom(self):
        self.assert_l005('\ufeff1e+', 1, 4)

    def test_exponent_is_not_absorbed_across_a_dot(self):
        # The malformed tail stops at the dot: `.5e.x` names `.5e`, not `.5e.x`.
        self.assert_l005('.5e.x', 0, 3)

    def test_glued_identifier_after_a_valid_exponent_is_not_an_error(self):
        # A well-formed exponent followed by a letter is NUMBER + IDENT, so the
        # "second marker" rule above must not spill over to plain identifiers.
        self.assertEqual(stream('1e5x'), [
            ('NUMBER', '1e5', 1, 1), ('IDENT', 'x', 1, 4), ('EOF', '', 1, 5),
        ])
        self.assertEqual(numbers('1x5e3'), ['1'])

    def test_caret_lands_on_the_literal_start(self):
        src = 'search synth\nlet a = 1e+\n'
        with self.assertRaises(DslSyntaxError) as ctx:
            lex(src)
        rendered = format_dsl_error(src, ctx.exception).split('\n')
        self.assertEqual(rendered[1], '  --> line 2, column 9')
        self.assertEqual(rendered[3], '2 | let a = 1e+')
        self.assertEqual(rendered[4], ' ' * 12 + '^-- error here')
        self.assertEqual(rendered[4].index('^'), 12)


class AlphabetSweepTest(unittest.TestCase):
    """Exhaustive split/merge proof over the literal alphabet (30,940 strings)."""

    ALPHABET = '0123456789.eE'

    def test_every_string_up_to_length_four_round_trips(self):
        merged = []
        escaped = 0
        total = 0
        for length in range(1, 5):
            for chars in itertools.product(self.ALPHABET, repeat=length):
                src = ''.join(chars)
                total += 1
                try:
                    tokens = lex(src)
                except DslSyntaxError as exc:
                    # Only a malformed exponent may be rejected at lex time.
                    self.assertEqual(exc.diagnostic['code'], 'L005', src)
                    escaped += 1
                    continue
                body = tokens[:-1]
                self.assertEqual(tokens[-1].type, 'EOF', src)
                self.assertEqual(tokens[-1].lexeme, '', src)
                if ''.join(t.lexeme for t in body) != src:
                    merged.append((src, [t.lexeme for t in body]))
                for token in body:
                    if token.type == 'NUMBER':
                        if not NUMBER_LEXEME.match(token.lexeme):
                            merged.append((src, 'NUMLEX ' + token.lexeme))
                        if token.lexeme.count('.') > 1:
                            merged.append((src, 'DOTS ' + token.lexeme))
        self.assertEqual(total, 30940)
        self.assertEqual(merged, [])
        # `1e`, `1E`, `2.5e+` ... : the additive exponent rejects ~4.6k strings.
        self.assertEqual(escaped, 4600)

    def test_every_length_five_string_round_trips_or_names_its_span(self):
        """Length 5 is where the second-exponent-marker diagnostic first exists.

        For each rejected string the L005 message must name exactly the slice
        the diagnostic spans (`src[span.start:span.end]`), that slice must be a
        malformed number tail (starts as a number, carries an exponent marker,
        and is not a valid literal), and the text before the span must re-lex
        to itself.
        """
        merged = []
        escaped = 0
        total = 0
        for chars in itertools.product(self.ALPHABET, repeat=5):
            src = ''.join(chars)
            total += 1
            try:
                tokens = lex(src)
            except DslSyntaxError as exc:
                diag = exc.diagnostic
                self.assertEqual(diag['code'], 'L005', src)
                span = diag['span']
                literal = src[span['start']:span['end']]
                self.assertRegex(literal, r'\A(?:[0-9]|\.[0-9])')
                self.assertIn('e', literal.lower())
                self.assertIsNone(NUMBER_LEXEME.match(literal), src)
                self.assertEqual(
                    exc.message,
                    "Malformed number literal '%s' at line %d col %d"
                    % (literal, diag['location']['line'], diag['location']['column']),
                    src,
                )
                prefix = src[:span['start']]
                self.assertEqual(
                    ''.join(t.lexeme for t in lex(prefix)[:-1]), prefix, src,
                )
                escaped += 1
                continue
            body = tokens[:-1]
            if ''.join(t.lexeme for t in body) != src:
                merged.append((src, [t.lexeme for t in body]))
            for token in body:
                if token.type == 'NUMBER' and not NUMBER_LEXEME.match(token.lexeme):
                    merged.append((src, 'NUMLEX ' + token.lexeme))
        self.assertEqual(total, 371293)
        self.assertEqual(merged, [])
        self.assertEqual(escaped, 67280)


if __name__ == '__main__':
    unittest.main()
