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


if __name__ == '__main__':
    unittest.main()
