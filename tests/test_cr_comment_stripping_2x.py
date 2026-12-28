"""Lone-CR (`\\r`, old-Mac) line endings in TouchDesigner 2.x shader preflight.

Every check is spelled with all three break styles (LF, CRLF, lone CR) and compared against the
LF result, so a CR-naive scanner cannot pass silently. `_strip_comments_for_scan`,
`_bool_define_keys`, `_parse_input_order` and `expand_shader_includes` all treat a lone CR as a
line break; `uniform_binder` must therefore see the same declarations, in the same parameter
order, whatever the file's break style.

The DSL lexer is the opposite case and is pinned that way: `\\r` is ordinary whitespace there
(reference/01 §1.4 rule 1), so tokens and call-parameter layout are break-style independent
without the lexer ever starting a new line.
"""
import sys
import types
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'td'))

from noisemaker.compiler.lang.lexer import lex  # noqa: E402
from noisemaker.runtime import shader_includes  # noqa: E402
from noisemaker.runtime import td_backend  # noqa: E402
from noisemaker.runtime import uniform_binder  # noqa: E402

BREAKS = ('\n', '\r\n', '\r')
SHARED = 'shared/hash.glsl'


def join(lines, br):
    return br.join(lines)


def as_lf(text):
    return text.replace('\r\n', '\n').replace('\r', '\n')


class CrCommentStripTests(unittest.TestCase):
    def test_line_comment_stops_at_lone_cr(self):
        # Non-vacuity: with CR ignored, `#define` below is swallowed and the key vanishes.
        for br in BREAKS:
            src = join(['// #define HIDDEN false', '#define LIVE true', 'void main() {}', ''], br)
            self.assertEqual({'LIVE'}, td_backend._bool_define_keys(src), repr(br))
            self.assertNotIn('HIDDEN', td_backend._strip_comments_for_scan(src), repr(br))

    def test_trailing_comment_keeps_next_declaration(self):
        for br in BREAKS:
            src = join(['uniform float live; // tail', 'uniform vec4 data[4];', ''], br)
            self.assertEqual({'live'}, uniform_binder.declared_uniform_names(src), repr(br))
            self.assertEqual({'data'}, set(uniform_binder.declared_array_uniforms(src)), repr(br))

    def test_block_comment_layout_matches_lf(self):
        lines = ['a /* b', 'c */ d', 'e', '']
        expected = td_backend._strip_comments_for_scan(join(lines, '\n'))
        self.assertEqual('a \n  d\ne\n', expected)
        for br in BREAKS:
            got = td_backend._strip_comments_for_scan(join(lines, br))
            self.assertEqual(expected, as_lf(got), repr(br))
            self.assertEqual(expected.count('\n'), got.count('\n') + got.count('\r') - got.count('\r\n'),
                             repr(br))

    def test_comment_markers_do_not_nest(self):
        # `//` runs to the break (so a `/*` inside it opens nothing); a later `/*` swallows the
        # rest including `//`, so `w` is commented out and only `v` survives.
        for br in BREAKS:
            src = join(['// /* not a block', 'uniform float v;', '/* // not a line', 'uniform float w;',
                        '*/', ''], br)
            strip = td_backend._strip_comments_for_scan(src)
            self.assertNotIn('/*', strip, repr(br))
            self.assertEqual({'v'}, uniform_binder.declared_uniform_names(strip), repr(br))

    def test_unterminated_block_comment_is_survivable(self):
        for br in BREAKS:
            strip = td_backend._strip_comments_for_scan('int a; /* x' + br)
            self.assertTrue(strip.startswith('int a; '), repr(strip))
            self.assertNotIn('/*', strip, repr(br))


class CrDirectiveTests(unittest.TestCase):
    def test_nm_inputs_order_matches_lf(self):
        for br in BREAKS:
            src = join(['// NM_INPUTS: b=0 a=1', 'uniform sampler2D b;', 'uniform sampler2D a;', ''], br)
            self.assertEqual(['b', 'a'], td_backend._parse_input_order(src), repr(br))

    def test_include_expands_after_lone_cr_comment(self):
        for br in BREAKS:
            src = join(['// #include "%s"' % SHARED, '#include "%s"' % SHARED,
                        'void main() { nm_hash_u32(1u); }', ''], br)
            out = shader_includes.expand_shader_includes(src)
            self.assertIn('uint nm_hash_u32(uint u)', out, repr(br))
            # The live directive is gone; the one inside the `//` comment stays comment text.
            live = [ln for ln in as_lf(out).split('\n') if ln.lstrip().startswith('#include')]
            self.assertEqual([], live, repr(br))
            self.assertIn('// #include "%s"' % SHARED, as_lf(out), repr(br))
            self.assertIn('void main() { nm_hash_u32(1u); }', out, repr(br))

    def test_mid_line_include_is_not_a_directive(self):
        for br in BREAKS:
            src = 'int a; #include "%s"%s' % (SHARED, br)
            self.assertIn('#include', shader_includes.expand_shader_includes(src), repr(br))

    def test_malformed_and_duplicate_includes_still_fail(self):
        for br in BREAKS:
            with self.assertRaises(shader_includes.ShaderIncludeError, msg=repr(br)):
                shader_includes.expand_shader_includes('#include "../x.glsl"' + br)
            with self.assertRaises(shader_includes.ShaderIncludeError, msg=repr(br)):
                shader_includes.expand_shader_includes(
                    '#include "%s"%s#include "%s"%s' % (SHARED, br, SHARED, br))

    def test_shared_header_version_screen_sees_lone_cr(self):
        for br in BREAKS:
            with self.assertRaises(shader_includes.ShaderIncludeError, msg=repr(br)):
                shader_includes.expand_shader_includes(
                    '#include "%s"' % SHARED,
                    resolver=lambda t, br=br: join(['// hdr', '  #version 460', ''], br))


class UniformLayoutOrderTests(unittest.TestCase):
    FRAG_LINES = ['// uniform float dead;', 'uniform vec3 alpha;', 'uniform float zeta;',
                  'uniform vec4 data[4];', 'void main() {}', '']
    VALUES = (('zeta', 1.0), ('alpha', (0.1, 0.2, 0.3)))

    def _bound(self, br):
        frag = join(self.FRAG_LINES, br)
        declared = uniform_binder.declared_uniform_names(frag)
        return [name for name, _ in self.VALUES if name in declared], frag

    def test_declared_sets_match_across_break_styles(self):
        expected = {'alpha', 'zeta'}
        for br in BREAKS:
            bound, frag = self._bound(br)
            self.assertEqual(['zeta', 'alpha'], bound, repr(br))
            self.assertEqual(expected, td_backend._declared_uniform_names(frag), repr(br))
            self.assertEqual({'data'}, set(td_backend._declared_array_uniforms(frag)), repr(br))

    def test_vectors_page_slot_order_matches_across_break_styles(self):
        slots = {}
        for br in BREAKS:
            top = types.SimpleNamespace(par=types.SimpleNamespace())
            bound, _ = self._bound(br)
            self.assertEqual(2, uniform_binder.bind_uniforms(top, dict(self.VALUES)), repr(br))
            slots[br] = (top.par.vec, top.par.vec0name, top.par.vec1name,
                         top.par.vec0valuex, top.par.vec1valuey, top.par.vec1valuez)
        self.assertEqual((2, 'zeta', 'alpha', 1.0, 0.2, 0.3), slots['\n'])
        for br in BREAKS:
            self.assertEqual(slots['\n'], slots[br], repr(br))

    def test_trailing_comment_does_not_claim_a_vectors_slot(self):
        # A `uniform` spelled inside a line comment must not become a declaration: binding it
        # would take a Vectors slot and push `zeta` off slot 0 (wrong param layout).
        for br in BREAKS:
            frag = join(['uniform float zeta; // fallback: uniform float ghost;',
                         'uniform vec3 alpha;', 'void main() {}', ''], br)
            declared = td_backend._declared_uniform_names(frag)
            self.assertEqual({'zeta', 'alpha'}, declared, repr(br))
            self.assertNotIn('ghost', declared, repr(br))
            # Same filter `_build_effect` applies before binding: only declared names get slots.
            values = {'zeta': 1.0, 'ghost': 9.0, 'alpha': (0.1, 0.2, 0.3)}
            top = types.SimpleNamespace(par=types.SimpleNamespace())
            self.assertEqual(2, uniform_binder.bind_uniforms(
                top, {k: v for k, v in values.items() if k in declared}), repr(br))
            self.assertEqual(('vec0name', 'zeta'), ('vec0name', top.par.vec0name), repr(br))
            self.assertEqual(('vec1name', 'alpha'), ('vec1name', top.par.vec1name), repr(br))


class DslCrTokenTests(unittest.TestCase):
    BODY = ('search synth\n'
            '// lead comment\n'
            'let scale = 0.5\n'
            'noise(\n'
            '  scaleX: 3,\n'
            '  scaleY: 4\n'
            ').blur(radiusX: 2).write(o0)\n')

    def _tokens(self, src):
        return [(t.type, t.lexeme) for t in lex(src)]

    def test_crlf_tokens_and_layout_match_lf(self):
        lf = self._tokens(self.BODY)
        crlf = self._tokens(self.BODY.replace('\n', '\r\n'))
        self.assertIn(('IDENT', 'scaleX'), lf)
        # Token *kinds* and every lexeme outside a comment are identical; a COMMENT lexeme keeps
        # the raw CR that precedes the LF (reference/01 §1.4 rule 2 stops at LF only).
        self.assertEqual([kind for kind, _ in lf], [kind for kind, _ in crlf])
        self.assertEqual([lex_.rstrip('\r') for _, lex_ in lf], [lex_.rstrip('\r') for _, lex_ in crlf])
        self.assertEqual([(kind, lex_) for kind, lex_ in lf if kind != 'COMMENT'],
                         [(kind, lex_) for kind, lex_ in crlf if kind != 'COMMENT'])

    def test_lone_cr_is_one_whitespace_column_not_a_line_break(self):
        lf = self._tokens(self.BODY.replace('// lead comment\n', ''))
        cr = self._tokens(self.BODY.replace('// lead comment\n', '').replace('\n', '\r'))
        self.assertEqual(lf, cr)
        self.assertEqual([('IDENT', 'a', 1, 1), ('IDENT', 'b', 1, 3), ('EOF', '', 1, 4)],
                         [(t.type, t.lexeme, t.line, t.col) for t in lex('a\rb')])

    def test_lone_cr_inside_line_comment_does_not_end_it(self):
        # reference/01 §1.4 rule 2: `//` scans to LF only, so the CR is part of the comment.
        tokens = [t for t in lex('// c\rlet a = 1\r') if t.type == 'COMMENT']
        self.assertEqual(1, len(tokens))
        self.assertIn('\r', tokens[0].lexeme)


if __name__ == '__main__':
    unittest.main()
