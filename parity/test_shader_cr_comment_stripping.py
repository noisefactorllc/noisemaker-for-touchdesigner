"""Shader-source preflight must treat a lone CR as a line break for `//` comments.

Covers the GLSL/WGSL shader sources, not the DSL lexer (whose line-break semantics stay LF-only).
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'td'))

from noisemaker.runtime import shader_includes  # noqa: E402
from noisemaker.runtime import td_backend  # noqa: E402
from noisemaker.runtime import uniform_binder  # noqa: E402

BREAKS = ('\n', '\r\n', '\r')
FOLD = {'vs': 1, 'm': 2, 'bands': 1, 'w': 4, 'h': 4}


def join(lines, br):
    return br.join(lines)


class ShaderCrCommentStrippingTests(unittest.TestCase):
    def test_comment_strip_matches_lf(self):
        lines = ['a', '// c #x', 'd', '']
        expected = td_backend._strip_comments_for_scan(join(lines, '\n'))
        self.assertEqual('a\n \nd\n', expected)
        for br in BREAKS:
            got = td_backend._strip_comments_for_scan(join(lines, br))
            self.assertNotIn('#x', got, br)
            self.assertEqual(expected, got.replace('\r\n', '\n').replace('\r', '\n'), br)

    def test_bool_define_keys_match_lf(self):
        lines = ['// #define COUNT false', '/* void gone(){ if (HIDDEN) {} } */',
                 '#define COUNT 5', 'void main() { if (COUNT) {} }', '']
        expected = td_backend._bool_define_keys(join(lines, '\n'))
        self.assertEqual({'COUNT'}, expected)
        for br in BREAKS:
            self.assertEqual(expected, td_backend._bool_define_keys(join(lines, br)), br)

    def test_uniform_bindings_and_input_order_match_lf(self):
        lines = ['// NM_INPUTS: b=0 a=1', 'uniform sampler2D b; // second input',
                 'uniform sampler2D a;', 'void main() {}', '']
        for br in BREAKS:
            src = join(lines, br)
            self.assertEqual(['b', 'a'], td_backend._parse_input_order(src), br)
            self.assertIn('uniform sampler2D a;', src)

    def test_entry_point_detection_matches_lf(self):
        lines = ['// void main() { legacy(); }', 'void main() {', '  fragColor = vec4(1.0);', '}', '']
        for br in BREAKS:
            self.assertEqual(1, td_backend._strip_comments_for_scan(join(lines, br)).count('void main()'), br)
        body = ['void main() {', '  fragColor = texture(inputTex, gl_FragCoord.xy);', '}', '']
        for br in BREAKS:
            folded = td_backend._apply_volume_fold(join(body, br), FOLD, None)
            self.assertEqual(1, folded.count('void nm_volumeMain()'), br)
            self.assertIn('nm_FragCoord', folded, br)

    def test_include_expansion_and_version_screening_match_lf(self):
        lines = ['// #include "shared/nonexistent.glsl"', '#include "shared/hash.glsl"',
                 'void main() { uint h = nm_hash_u32(42u); }', '']
        for br in BREAKS:
            expanded = shader_includes.expand_shader_includes(join(lines, br))
            self.assertIn('uint nm_hash_u32(uint u)', expanded, br)
            self.assertNotIn('#include "shared/hash.glsl"', expanded, br)

        for br in BREAKS:
            with self.assertRaises(shader_includes.ShaderIncludeError, msg=br):
                shader_includes.expand_shader_includes(
                    '#include "shared/hash.glsl"', resolver=lambda t: join(['// hdr', '#version 460', ''], br))

    def test_block_comment_newlines_retained_identically(self):
        lines = ['a /* b', 'c */ d', 'e', '']
        expected = td_backend._strip_comments_for_scan(join(lines, '\n'))
        self.assertEqual('a \n  d\ne\n', expected)
        for br in BREAKS:
            got = td_backend._strip_comments_for_scan(join(lines, br))
            self.assertEqual(expected, got.replace('\r\n', '\n').replace('\r', '\n'), br)

    def test_include_expansion_text_matches_lf(self):
        lines = ['// c', '#include "shared/hash.glsl"', 'void main() {}', '']
        expected = shader_includes.expand_shader_includes(join(lines, '\n'))
        self.assertEqual(70, expected.count('\n'))
        for br in BREAKS:
            got = shader_includes.expand_shader_includes(join(lines, br))
            self.assertEqual(expected, got.replace('\r\n', '\n').replace('\r', '\n'), br)

    def test_uniform_declarations_survive_cr_comment_strip(self):
        lines = ['// uniform float shadowed;', 'uniform float live;',
                 'uniform vec4 data[4];', 'void main() {}', '']
        for br in BREAKS:
            scan = td_backend._strip_comments_for_scan(join(lines, br))
            self.assertEqual({'live'}, uniform_binder.declared_uniform_names(scan), br)
            self.assertEqual({'data'}, set(uniform_binder.declared_array_uniforms(scan)), br)

    def test_crlf_is_not_two_line_breaks(self):
        src = '// NM_INPUTS: a=0 brute\r\nvoid main() {}\r\n'
        self.assertEqual(['a'], td_backend._parse_input_order(src))
        self.assertIn('void main()', td_backend._strip_comments_for_scan(src))


class InputOrderBoundaryTests(unittest.TestCase):
    def test_header_inside_block_comment_is_documentation(self):
        # A `// NM_INPUTS:` line spelled inside `/* ... */` is example text: only the live header
        # may wire inputs, and a block-commented one alone wires nothing.
        lines = ['/* @example', '// NM_INPUTS: ghost=0', '*/', '// NM_INPUTS: live=0 other=1',
                 'void main() {}', '']
        for br in BREAKS:
            self.assertEqual(['live', 'other'], td_backend._parse_input_order(join(lines, br)), br)
        for br in BREAKS:
            doc_only = ['/* @example', '// NM_INPUTS: ghost=0', '*/', 'void main() {}', '']
            self.assertEqual([], td_backend._parse_input_order(join(doc_only, br)), br)

    def test_unterminated_block_comment_hides_header(self):
        for br in BREAKS:
            src = '/* doc' + br + '// NM_INPUTS: ghost=0' + br
            self.assertEqual([], td_backend._parse_input_order(src), br)

    def test_header_terminator_and_shape_variants(self):
        self.assertEqual(['a', 'b'], td_backend._parse_input_order('// NM_INPUTS: a=0 b=1'))
        for br in BREAKS:
            padded = '// NM_INPUTS:  a=0\tb=1  ' + br + 'void main() {}'
            self.assertEqual(['a', 'b'], td_backend._parse_input_order(padded), br)
            # Only the first header line counts; a later one is inert.
            twice = '// NM_INPUTS: a=0' + br + '// NM_INPUTS: b=0' + br
            self.assertEqual(['a'], td_backend._parse_input_order(twice), br)
            # Position is the list index, so a gap (2 -> 0 -> 1) still orders by the stated index.
            gapped = '// NM_INPUTS: a=2 b=0 c=1' + br
            self.assertEqual(['b', 'c', 'a'], td_backend._parse_input_order(gapped), br)
            # A non-numeric index degrades to declaration order instead of raising.
            bad_idx = '// NM_INPUTS: a=x b=1' + br
            self.assertEqual(['a', 'b'], td_backend._parse_input_order(bad_idx), br)
            self.assertEqual([], td_backend._parse_input_order('// NM_INPUTS: (none)' + br), br)
            self.assertEqual([], td_backend._parse_input_order('// NM_INPUTS:' + br), br)


class CommentStripBoundaryTests(unittest.TestCase):
    def test_empty_and_unterminated_marker_strip_to_one_space(self):
        self.assertEqual('', td_backend._strip_comments_for_scan(''))
        for src in ('//', '/*', '// x', '/* x'):
            self.assertEqual(' ', td_backend._strip_comments_for_scan(src), src)

    def test_crlf_inside_block_comment_is_one_line_break(self):
        for br in BREAKS:
            self.assertEqual('x\n y', td_backend._strip_comments_for_scan('x/*' + br + '*/y'), br)
        for src, expected in (('/*\r\n\r\n*/', '\n\n '), ('/*\r\r*/', '\n\n '), ('/*\n\r*/', '\n\n ')):
            self.assertEqual(expected, td_backend._strip_comments_for_scan(src), repr(src))

    def test_block_markers_do_not_nest(self):
        # The first `*/` closes the block, so `c` is live code and the opener is not reopened.
        self.assertEqual('  c', td_backend._strip_comments_for_scan('/* a /* b */ c'))

    def test_scan_texts_agree_across_break_styles(self):
        lines = ['a /* b', 'c */ d', '// e f', 'g', '']
        expected = td_backend._strip_comments_for_scan(join(lines, '\n'))
        keys_src = ['if (F) {}', '#define G false', '// #define H false', '']
        expected_keys = td_backend._bool_define_keys(join(keys_src, '\n'))
        # Non-vacuity: `F` comes from the live `if`, `G` from the live define, `H` is commented out.
        self.assertEqual({'F', 'G'}, expected_keys)
        for br in BREAKS:
            got = td_backend._strip_comments_for_scan(join(lines, br))
            self.assertEqual(expected, got.replace('\r\n', '\n').replace('\r', '\n'), br)
            self.assertEqual(expected_keys, td_backend._bool_define_keys(join(keys_src, br)), br)


class IncludeBoundaryTests(unittest.TestCase):
    def test_directive_at_eof_without_line_break(self):
        src = '#include "shared/hash.glsl"'
        expanded = shader_includes.expand_shader_includes(src)
        self.assertIn('uint nm_hash_u32(uint u)', expanded)
        self.assertNotIn('#include', expanded)

    def test_version_screen_accepts_lookalikes(self):
        # The screen is line-anchored and space-delimited: `#versionx` and `#version` mid-line are
        # not directives, and the resolver output replaces the include directive entirely.
        for header in ('uint myversion() { return 1u; }\n#versionx 4\n', 'version = 1;\n',
                       'int a; #version 460\n'):
            out = shader_includes.expand_shader_includes(
                '#include "shared/hash.glsl"\n', resolver=lambda t, h=header: h)
            self.assertNotIn('#include', out)
            self.assertEqual(header, out)

    def test_version_screen_fires_at_eof_without_line_break(self):
        with self.assertRaises(shader_includes.ShaderIncludeError):
            shader_includes.expand_shader_includes(
                '#include "shared/hash.glsl"\n', resolver=lambda t: '#version 460')

    def test_duplicate_include_reports_break_style_independently(self):
        for br in BREAKS:
            with self.assertRaises(shader_includes.ShaderIncludeError) as ctx:
                shader_includes.expand_shader_includes(
                    '#include "shared/hash.glsl"' + br + '#include "shared/hash.glsl"' + br)
            self.assertIn('duplicate-include', str(ctx.exception), br)

    def test_directive_chain_stops_at_depth_limit(self):
        def chain(target, br):
            name = target.rsplit('/', 1)[1]
            nxt = 0 if name == 'hash.glsl' else int(name[1:-len('.glsl')]) + 1
            return '#include "shared/d%d.glsl"%s' % (nxt, br)

        for br in BREAKS:
            with self.assertRaises(shader_includes.ShaderIncludeError) as ctx:
                shader_includes.expand_shader_includes(
                    '#include "shared/hash.glsl"' + br, resolver=lambda t, br=br: chain(t, br))
            self.assertIn('nesting depth', str(ctx.exception), br)
            self.assertLess(shader_includes.MAX_INCLUDE_DEPTH, 40)

    def test_forbidden_targets_fail_across_break_styles(self):
        for br in BREAKS:
            for bad in ('../escape.glsl', '/etc/x.glsl', 'shared/../../x.glsl'):
                with self.assertRaises(shader_includes.ShaderIncludeError, msg=bad + repr(br)):
                    shader_includes.expand_shader_includes('#include "%s"%s' % (bad, br))

    def test_empty_and_comment_only_sources_pass_through(self):
        self.assertEqual('', shader_includes.expand_shader_includes(''))
        self.assertEqual('// c', shader_includes.expand_shader_includes('// c'))


class VolumeFoldBoundaryTests(unittest.TestCase):
    BODY = 'void main() { fragColor = texture(inputTex, gl_FragCoord.xy); }\r\n'

    def test_unfolded_source_is_returned_untouched(self):
        self.assertIs(self.BODY, td_backend._apply_volume_fold(self.BODY, None, None))

    def test_read_only_fold_keeps_the_entry_point(self):
        folded = td_backend._apply_volume_fold(self.BODY, None, FOLD)
        self.assertIn('void main()', folded)
        self.assertNotIn('nm_volumeMain', folded)
        self.assertIn('#define NM_FOLD_VS 1', folded)

    def test_two_entry_points_is_rejected(self):
        for br in BREAKS:
            two = join(['void main() {}', 'void main() {}', ''], br)
            with self.assertRaises(ValueError) as ctx:
                td_backend._apply_volume_fold(two, FOLD, None)
            self.assertIn('found 2', str(ctx.exception), br)

    def test_missing_entry_point_is_rejected(self):
        with self.assertRaises(ValueError):
            td_backend._apply_volume_fold('int helper() { return 0; }\r\n', FOLD, None)

    def test_folded_body_renames_every_gl_FragCoord(self):
        for br in BREAKS:
            folded = td_backend._apply_volume_fold(join(['void main() {', '  f(gl_FragCoord.xy, gl_FragCoord.z);',
                                                         '}', ''], br), FOLD, None)
            self.assertEqual(1, folded.count('void nm_volumeMain()'), br)
            body = folded.split('void nm_volumeMain()', 1)[1]
            self.assertNotIn('gl_FragCoord', body.split('void main()', 1)[0], br)
            self.assertEqual(1, folded.count('void main()'), br)


if __name__ == '__main__':
    unittest.main()
