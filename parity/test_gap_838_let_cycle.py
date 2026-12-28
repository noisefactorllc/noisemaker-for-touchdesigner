#!/usr/bin/env python3
"""GAP-838: let-chain cycles are refused with S005, not by unbounded recursion.

The 2.x compiler expands a saved texture by inlining the call it holds. When a
`let` reads itself through that expansion the walk would re-enter the same
saved value forever. Two different guards refuse the three programs filed in
noisefactorllc/noisemaker#1211, and this module pins which one answers which,
so a regression shows up as a coded S005 rather than a stack overflow:

1. self cycle       `let c = blendMode(blendTex: noise().c())`
2. mutual cycle     `let a = ... noise().b()`, `let b = ... noise().a()`
3. bare alias       `let a = noise().noise()`, `let c = a()`,
                    `let a = blendMode(blendTex: c)` (redeclared `a`)

Each is refused with one error-severity S005 naming the blendMode it feeds,
never a bare RecursionError. Cases 1 and 2 are stopped by the saved-expansion
guard: `_active_saved` marks the saved value being expanded, and
`_saved_cycle_ref`, called from `_resolve_args` (validator.py:1737), sees the
raw `blendTex` argument re-read it, so S005 is raised there
(validator.py:1743) on the re-reading use - `c()` and `a()` inside the
argument, which is also the position the diagnostic carries.

Case 3 is *not* that guard, and no cycle detection runs for it. It is refused
by `_process_chain`'s starterless-root branch (validator.py:1492-1493), which
is evaluated before the call's arguments are resolved: the merged `blendMode`
the last statement expands has no input to chain onto, so it is refused there
and its `blendTex` argument is never inspected - instrumenting
`_saved_cycle_ref` shows it is not entered at all for this program. The
location it carries is the loc the alias merge copies from the stored call
(validator.py:1092), i.e. the `a()` in `let c = a()`, not the redeclaration.
Both branches are load-bearing and separate: neutering the cycle guard makes
cases 1 and 2 recurse, neutering the starterless branch makes case 3 recurse.

The control programs below keep a blanket ban from creeping in: an unused
cyclic binding never draws and still compiles, a cycle redeclared after a
*different* earlier binding (`let a = noise()`) captures the earlier draw, a
nested effect chain inside an argument stays legal, and a plain non-cyclic
starterless blend argument is refused by the same branch - which is what makes
case 3's S005 the starterless rule rather than cycle detection.
"""
import os
import sys
import time
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, 'td'))

from noisemaker.compiler.dsl_compiler import CompileError, compile_graph  # noqa: E402
from noisemaker.compiler.lang.effect_registry import EffectRegistry  # noqa: E402

HEAD = 'search synth, mixer\nseed 7\n'
TAIL = 'render(o0)\n'
MESSAGE = "Illegal chain structure: 'blendMode'"


def _joined(statements):
    """The single-line `;` form of a program, as the issue writes it."""
    return '; '.join(statements) + '\n'


def _broken(statements):
    """The same program one statement per line."""
    return '\n'.join(statements) + '\n'


SELF = ['let c = blendMode(blendTex: noise().c())',
        'noise().c().write(o0)']
MUTUAL = ['let a = blendMode(blendTex: noise().b())',
          'let b = blendMode(blendTex: noise().a())',
          'noise().a().write(o0)']
REDECL = ['let a = noise().noise()',
          'let c = a()',
          'let a = blendMode(blendTex: c)',
          'noise().a().write(o0)']

# S005 sites of the single-line form: (line, column) that the diagnostic
# carries. Cases 1 and 2 point at the re-reading use inside the blendTex
# argument (`c()`, `a()`), which is where `_resolve_args` raises. Case 3 points
# at the loc of the `a()` inside `let c = a()` that the alias merge copies onto
# the merged blend, which is where `_process_chain`'s starterless branch
# raises. HEAD is lines 1-2.
SITES = {'self': (3, 37), 'mutual': (3, 79), 'redecl': (3, 34)}
# The same programs, one statement per line: cases 1 and 2 move down with
# their own statement (both re-read on the blend's line), case 3 stays on the
# line of the `a()` that `let c = a()` stores.
LINE_SITES = {'self': (3, 37), 'mutual': (4, 37), 'redecl': (4, 9)}

# Cyclic bindings that nothing draws: no expansion, so nothing recurses.
UNUSED_SELF = ['let c = blendMode(blendTex: noise().c())',
               'noise().write(o0)']
UNUSED_MUTUAL = ['let a = blendMode(blendTex: noise().b())',
                 'let b = blendMode(blendTex: noise().a())',
                 'noise().write(o0)']

# `a` is a different, earlier binding (a drawn noise) when `c` captures it, so
# the redeclared `a` closes no cycle and the blend reads that noise.
EARLIER = ['let a = noise()',
           'let c = a()',
           'let a = blendMode(blendTex: c)',
           'noise().a().write(o0)']

# Nested effect chain inside an argument, with no saved value involved.
NESTED = ['noise().blendMode(blendTex: noise()).write(o0)']
# An acyclic program whose inner blend is a starterless root inside an
# argument: the starterless-root branch refuses it, so case 3's S005 cannot be
# read as evidence that the 2.x compiler detects let cycles in general.
NESTED_STARTERLESS = [
    'noise().blendMode(blendTex: blendMode(blendTex: noise())).write(o0)']


def _funcs(graph):
    return [p['func'] for p in graph['passes']]


class LetCycleDiagnosticsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = EffectRegistry.load_from_directory()

    def compile(self, statements, form='line'):
        body = _joined(statements) if form == 'semi' else _broken(statements)
        return compile_graph(HEAD + body + TAIL, self.registry)

    def errors(self, statements, form='line'):
        try:
            self.compile(statements, form)
        except CompileError as raised:
            return [d for d in (raised.diagnostics or [])
                    if d.get('severity') == 'error']
        except RecursionError as raised:  # explicit: a recursion is the bug
            self.fail('unbounded recursion instead of a diagnostic: %s' % raised)
        return []

    def assert_s005(self, name, statements):
        for form in ('semi', 'line'):
            with self.subTest(program=name, form=form):
                errors = self.errors(statements, form)
                self.assertEqual(['S005'], [d['code'] for d in errors])
                self.assertEqual(MESSAGE, errors[0]['message'])
                self.assertEqual('blendMode', errors[0]['identifier'])
                self.assertEqual((SITES if form == 'semi' else LINE_SITES)[name],
                                 (errors[0]['line'], errors[0]['column']))

    def assert_draws(self, statements, expected):
        graph = self.compile(statements)
        self.assertEqual(expected, _funcs(graph))
        # A drawn graph never collapses into a self-reference.
        for passed in graph['passes']:
            self.assertNotIn(passed['outputs'].get('fragColor'),
                             passed['inputs'].values())
        return graph

    def test_self_cycle_is_refused_with_s005(self):
        self.assert_s005('self', SELF)

    def test_mutual_cycle_is_refused_with_s005(self):
        self.assert_s005('mutual', MUTUAL)

    def test_redeclared_bare_alias_cycle_is_refused_with_s005(self):
        self.assert_s005('redecl', REDECL)

    def test_the_cycles_are_refused_promptly(self):
        # Unbounded re-entry burns stack until Python raises RecursionError;
        # the guard answers immediately, so a generous bound still separates
        # the two behaviours.
        for name, statements in (('self', SELF), ('mutual', MUTUAL),
                                 ('redecl', REDECL)):
            for form in ('semi', 'line'):
                with self.subTest(program=name, form=form):
                    started = time.monotonic()
                    errors = self.errors(statements, form)
                    self.assertEqual(['S005'], [d['code'] for d in errors])
                    self.assertLess(time.monotonic() - started, 5.0)

    def test_unused_self_cycle_binding_still_compiles(self):
        graph = self.assert_draws(UNUSED_SELF, ['noise', 'blit'])
        # The drawn noise is the statement's own draw, one element only; the
        # cyclic binding contributes no pass. It takes the second occurrence
        # slot, after the `noise()` inside the unexpanded argument.
        self.assertEqual([22], [p['uniforms'].get('seed')
                                for p in graph['passes'] if p['func'] == 'noise'])

    def test_unused_mutual_cycle_binding_still_compiles(self):
        self.assert_draws(UNUSED_MUTUAL, ['noise', 'blit'])

    def test_redeclaration_over_an_earlier_binding_still_compiles(self):
        graph = self.assert_draws(
            EARLIER, ['noise', 'noise', 'blendMode', 'blit'])
        blend, = [p for p in graph['passes'] if p['func'] == 'blendMode']
        self.assertEqual('mixer.blendMode', blend['effectKey'])
        self.assertNotEqual('none', blend['inputs']['tex'])
        self.assertNotEqual(blend['inputs']['inputTex'],
                            blend['inputs']['tex'])

    def test_a_nested_effect_chain_in_an_argument_still_compiles(self):
        self.assert_draws(NESTED, ['noise', 'noise', 'blendMode', 'blit'])

    def test_a_plain_starterless_blend_argument_is_refused_by_the_same_rule(self):
        # Why case 3's S005 is the starterless rule and not cycle detection:
        # the inner blend of this acyclic program is refused the same way, at
        # its own call site, with the same message and identifier.
        errors = self.errors(NESTED_STARTERLESS)
        self.assertEqual(['S005'], [d['code'] for d in errors])
        self.assertEqual(MESSAGE, errors[0]['message'])
        self.assertEqual('blendMode', errors[0]['identifier'])
        self.assertEqual((3, 29), (errors[0]['line'], errors[0]['column']))


if __name__ == '__main__':
    unittest.main()
