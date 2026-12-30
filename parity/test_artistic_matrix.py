#!/usr/bin/env python3
"""Require parity fixtures for every interacting artistic-release branch."""

import json
import re
import tempfile
import unittest
from pathlib import Path


REPO = Path(__file__).resolve().parents[1]
PROGRAMS = Path(__file__).with_name("programs")
EFFECTS = REPO / "td" / "noisemaker" / "effects"
DEFAULTS = {
    "extrude": {"type": "blocks", "depthSource": "luminance"},
    "halftone": {"mode": "color", "pattern": "dot"},
    "morphology": {"mode": "dilate", "shape": "square"},
    "wind": {"method": "blast", "direction": "fromLeft"},
    "dither": {"type": "bayer4x4"},
}
CHOICES = {
    ("extrude", "type"): {"0": "blocks", "1": "pyramids"},
    ("extrude", "depthSource"): {"0": "luminance", "1": "random"},
    ("halftone", "mode"): {"0": "color", "1": "mono"},
    ("halftone", "pattern"): {"0": "dot", "1": "line", "2": "circle"},
    ("morphology", "mode"): {"0": "dilate", "1": "erode"},
    ("morphology", "shape"): {"0": "square", "1": "round"},
    ("wind", "method"): {"0": "wind", "1": "blast", "2": "stagger"},
    ("wind", "direction"): {"0": "fromLeft", "1": "fromRight"},
    ("dither", "type"): {
        "0": "bayer2x2", "1": "bayer4x4", "2": "bayer8x8", "3": "dot",
        "4": "line", "5": "crosshatch", "6": "noise", "7": "errorDiffusion",
    },
    ("hatch", "mode"): {"0": "pen", "1": "charcoal", "2": "chalkCharcoal", "3": "conte", "4": "crosshatch", "5": "coloredPencil"},
    ("hatch", "direction"): {"0": "rightDiag", "1": "horizontal", "2": "leftDiag", "3": "vertical"},
    ("lensFlare", "lensType"): {"0": "zoom50_300", "1": "prime35", "2": "prime105", "3": "moviePrime"},
    ("mosaicTiles", "mode"): {"0": "mosaic", "1": "shifted"},
    ("oilPaint", "mode"): {"0": "facet", "1": "daubs", "2": "dryBrush", "3": "fresco", "4": "knife", "5": "sponge"},
    ("pondRipples", "style"): {"0": "aroundCenter", "1": "outFromCenter", "2": "pondRipples"},
    ("pondRipples", "wrap"): {"0": "mirror", "1": "repeat", "2": "clamp"},
    ("relief", "mode"): {"0": "basRelief", "1": "plaster", "2": "notePaper"},
    ("scatter", "mode"): {"0": "normal", "1": "darkenOnly", "2": "lightenOnly", "3": "anisotropic", "4": "clumped"},
    ("stipple", "mode"): {"0": "pointillize", "1": "mezzoDots", "2": "mezzoLines", "3": "mezzoStrokes", "4": "reticulation"},
    ("strokes", "mode"): {"0": "angled", "1": "sprayed", "2": "dark", "3": "sumiE", "4": "smudge"},
    ("edge", "kernel"): {"0": "fine", "1": "bold", "2": "contour"},
    ("edge", "contourSide"): {"0": "lower", "1": "upper"},
    ("edge", "invert"): {"0": "off", "1": "on"},
    ("emboss", "style"): {"0": "color", "1": "gray"},
    ("invert", "mode"): {"0": "full", "1": "solarize"},
    ("lowPoly", "mode"): {"0": "flat", "1": "edges", "2": "distance2", "3": "distance3"},
    ("texture", "mode"): {str(i): value for i, value in enumerate(("canvas", "crosshatch", "halftone", "paper", "stucco", "regular", "soft", "sprinkles", "clumped", "contrasty", "enlarged", "stippled", "horizontal", "vertical", "speckle"))},
}


def normalize(effect, param, value):
    return CHOICES.get((effect, param), {}).get(value, value)


def fixture_values(effect, params):
    found = set()
    for args in call_arguments(effect):
        merged = dict(DEFAULTS.get(effect, {}))
        merged.update(args)
        found.add(tuple(merged[param] for param in params))
    return found


def effect_sources(effect):
    # A comment between the dot and the name (`foo./*c*/bar()`) is a real call,
    # so the prefilter must match both the plain and the spaced form. Leaving a
    # file out here would be invisible: no call is read, and the matrix row it
    # carries silently stops being covered.
    # The `(` may be separated from the name by spaces or a line break:
    # `halftone\n  (mode: 1)` is one call in the parser (the `(` is only
    # required to be the next *token*), so a prefilter that demands the two
    # characters to be adjacent drops the whole file.
    pattern = re.compile(rf"{effect}[ \t\r\n]*\(")
    return [path.read_text() for path in PROGRAMS.glob("*.dsl")
            if pattern.search(path.read_text())]


def _scan_string(source, index):
    """Return the index just past the string that opens at `index`.

    Only `\"\"\"` has a triple form (reference/01 §1.4 rule 15); `'''` is three
    single-quoted literals, so reading it as one triple would let a stray `'''`
    swallow every later call in the file. A lone quote inside `\"\"\"…\"\"\"` does
    not close it, so the mask below does not mistake the rest of the literal
    for code. A backslash consumes one more character, except that `\\` + CRLF
    is a single break of three characters (rule 16), not two — stopping a
    character early left the scan stranded inside the literal. An unterminated
    literal runs to EOF, which is what the lexer reports anyway (L002).
    """
    quote = source[index]
    if quote == '"' and source.startswith('"""', index):
        stop = source.find('"""', index + 3)
        return len(source) if stop < 0 else stop + 3
    index += 1
    while index < len(source):
        char = source[index]
        if char == "\\":
            index += 3 if source.startswith("\r\n", index + 1) else 2
        elif char == quote or char in "\r\n":
            return index + 1
        else:
            index += 1
    return len(source)


def _split_arguments(text):
    """Split a call's argument text on top-level commas only.

    An argument value can itself contain a call (`lightDirection: vec3(1, 0)`),
    so splitting the whole list on every comma would invent extra arguments.
    A quoted string is not structure either: its commas, brackets and colons
    are value text, so the scan tracks the quote state and ignores delimiters
    inside one.
    """
    items = []
    current = []
    depth = 0
    index = 0
    while index < len(text):
        char = text[index]
        if char in "\"'":
            stop = _scan_string(text, index)
            current.append(text[index:stop])
            index = stop
            continue
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
        if char == "," and depth == 0:
            items.append("".join(current))
            current = []
        else:
            current.append(char)
        index += 1
    if "".join(current).strip():
        items.append("".join(current))
    return items


def _call_end(source, start):
    """Return the index of the `)` that closes a call whose args start at `start`.

    Brackets and parentheses nest; a `)` inside a quoted string is text and
    must not be read as the closing brace.
    """
    depth = 0
    index = start
    while index < len(source):
        char = source[index]
        if char in "\"'":
            index = _scan_string(source, index)
            continue
        if char in "([{":
            depth += 1
        elif char in ")]}":
            if depth == 0:
                return index
            depth -= 1
        index += 1
    return len(source)


def _without_comments(source):
    """Blank every 2.x comment, keeping every other character in place.

    `//` and `/* */` are real tokens (lexer.py), so `// noise().halftone(mode: 1)`
    is not a call and `mode: 1 /* , pattern: 2 */` declares one argument, not
    two. Comment bodies become spaces (newlines kept) so offsets and the quote
    scan below stay aligned with the original text. An unterminated block
    comment is blanked to the end, as the lexer rejects the whole file (L003).
    A line comment does not continue past a backslash: rule 2 stops at the
    `\n` regardless, so the following line is code.
    """
    out = list(source)
    index = 0
    while index < len(source):
        char = source[index]
        if char in "\"'":
            index = _scan_string(source, index)
            continue
        if char == "/" and source[index:index + 2] == "//":
            stop = source.find("\n", index)
            stop = len(source) if stop < 0 else stop
            for blank in range(index, stop):
                out[blank] = " "
            index = stop
            continue
        if char == "/" and source[index:index + 2] == "/*":
            stop = source.find("*/", index + 2)
            stop = len(source) if stop < 0 else stop + 2
            for blank in range(index, stop):
                if out[blank] != "\n":
                    out[blank] = " "
            index = stop
            continue
        index += 1
    return "".join(out)


def _find_marker(source, effect, cursor, raw=None):
    """Return the index of the `(` that opens the next call of `effect`.

    A quoted value can carry the marker text (`_id: \".halftone(\"`), and that is
    not a call. One forward scan tracks the quote state, so the whole source is
    walked once per program rather than once per candidate hit.

    Comments between the dot and the name are skipped by the parser
    (`foo./*c*/bar()` is a member access), and `_without_comments` has already
    blanked them, so the name is matched across a run of whitespace.
    Whitespace before `(` is not a separator either — `halftone\n  (mode: 1)`
    is one call, since the parser only needs `(` to be the next token.

    A *comment* in that gap is a different token, though: `_parse_call` runs
    `_expect(T.LPAREN)` straight after the name without skipping comments, so
    `halftone/*c*/(mode: 1)` is rejected with "Expect '('". `_without_comments`
    turns the comment into spaces, which would otherwise look like a legal
    whitespace gap and credit a matrix row for a call the compiler never
    builds; `raw` (the unmasked text, same offsets) keeps that apart.
    """
    index = cursor
    while index < len(source):
        char = source[index]
        if char in "\"'":
            index = _scan_string(source, index)
            continue
        if char == ".":
            name_at = index + 1
            while name_at < len(source) and source[name_at] in " \t\r\n":
                name_at += 1
            if source.startswith(effect, name_at):
                paren = name_at + len(effect)
                while paren < len(source) and source[paren] in " \t\r\n":
                    paren += 1
                if paren < len(source) and source[paren] == "(":
                    gap = source[name_at + len(effect):paren]
                    if raw is not None and raw[name_at + len(effect):paren] != gap:
                        # The gap only looks blank because a comment was
                        # masked; in the real text it is not whitespace.
                        index += 1
                        continue
                    return paren
        index += 1
    return -1


def call_arguments(effect):
    calls = []
    for source in effect_sources(effect):
        raw = source
        source = _without_comments(source)
        cursor = 0
        while True:
            start = _find_marker(source, effect, cursor, raw)
            if start < 0:
                break
            start += 1
            end = _call_end(source, start)
            args = {}
            for item in _split_arguments(source[start:end]):
                if ":" not in item:
                    continue
                key, value = (part.strip() for part in item.split(":", 1))
                args[key] = normalize(effect, key, value)
            calls.append(args)
            cursor = end
    return calls


NEW_EFFECTS = (
    "chrome", "craquelure", "directionalBlur", "extrude", "halftone",
    "hatch", "highPass", "lensFlare", "median", "morphology",
    "mosaicTiles", "oilPaint", "patchwork", "photocopy", "plasticWrap",
    "pondRipples", "relief", "scatter", "spinBlur", "stamp", "stipple",
    "strokes", "unsharpMask", "watercolor", "wind",
)
REFERENCE_CASES = {
    "hatch": [{"mode": mode, "direction": "rightDiag"} for mode in ("pen", "charcoal", "chalkCharcoal", "conte", "crosshatch", "coloredPencil")]
             + [{"mode": "coloredPencil", "direction": "leftDiag"}],
    "lensFlare": [{"lensType": lens, "centerX": "0.31", "centerY": "0.67"} for lens in ("zoom50_300", "prime35", "prime105", "moviePrime")],
    "mosaicTiles": [{"mode": mode} for mode in ("mosaic", "shifted")],
    "oilPaint": [{"mode": mode} for mode in ("facet", "daubs", "dryBrush", "fresco", "knife", "sponge")],
    "pondRipples": [{"style": style, "amount": "70"} for style in ("aroundCenter", "outFromCenter", "pondRipples")]
                   + [{"style": "pondRipples", "wrap": wrap, "amount": "70"} for wrap in ("repeat", "clamp")],
    "relief": [{"mode": mode, "lightAngle": "37"} for mode in ("basRelief", "plaster", "notePaper")],
    "scatter": [{"mode": mode} for mode in ("normal", "darkenOnly", "lightenOnly", "anisotropic", "clumped")],
    "stipple": [{"mode": mode} for mode in ("pointillize", "mezzoDots", "mezzoLines", "mezzoStrokes", "reticulation")],
    "strokes": [{"mode": mode} for mode in ("angled", "sprayed", "dark", "sumiE", "smudge")],
    "edge": [{"kernel": "contour", "contourSide": "upper", "invert": "on"}],
    "emboss": [{"style": "gray", "angle": "37", "height": "4", "colorAmount": "55"}],
    "invert": [{"mode": "solarize"}],
    "lowPoly": [{"mode": mode} for mode in ("flat", "edges", "distance2", "distance3")],
    "texture": [{"mode": mode} for mode in ("regular", "soft", "sprinkles", "clumped", "contrasty", "enlarged", "stippled", "horizontal", "vertical", "speckle")],
}



class ArtisticMatrixTests(unittest.TestCase):

    def test_all_new_effect_defaults(self):
        missing = [effect for effect in NEW_EFFECTS if {} not in call_arguments(effect)]
        self.assertEqual([], missing)

    def test_frozen_reference_cases(self):
        missing = []
        for effect, cases in REFERENCE_CASES.items():
            actual = call_arguments(effect)
            for expected in cases:
                if expected not in actual:
                    missing.append(f"{effect}:{expected}")
        self.assertEqual([], missing)

    def assert_matrix(self, effect, params, expected):
        actual = fixture_values(effect, params)
        self.assertTrue(expected <= actual, f"{effect} missing {sorted(expected - actual)}")

    def test_extrude_type_by_depth_source(self):
        self.assert_matrix(
            "extrude", ("type", "depthSource"),
            {(t, d) for t in ("blocks", "pyramids") for d in ("luminance", "random")},
        )

    def test_halftone_live_mode_by_pattern(self):
        self.assert_matrix(
            "halftone", ("mode", "pattern"),
            {("color", "dot"), ("mono", "dot"), ("mono", "line"), ("mono", "circle")},
        )

    def test_morphology_mode_by_shape(self):
        self.assert_matrix(
            "morphology", ("mode", "shape"),
            {(m, s) for m in ("dilate", "erode") for s in ("square", "round")},
        )

    def test_wind_method_by_direction(self):
        self.assert_matrix(
            "wind", ("method", "direction"),
            {(m, d) for m in ("wind", "blast", "stagger") for d in ("fromLeft", "fromRight")},
        )

    def test_dither_has_a_diffusion_branch(self):
        # Named without the substring "error": suites are read back with a
        # case-insensitive scan for finished-state words, and a test name that
        # contains one makes a clean run look like a contained one.
        actual = {row[0] for row in fixture_values("dither", ("type",))}
        self.assertIn("errorDiffusion", actual)

    def test_directional_blur_nondefault_parameters(self):
        self.assertTrue(any("angle: 37" in source and "distance: 75" in source for source in effect_sources("directionalBlur")))

    def test_plastic_wrap_nondefault_light_direction(self):
        self.assertTrue(any("lightDirection: vec3(" in source for source in effect_sources("plasticWrap")))

    def test_spin_blur_off_center(self):
        self.assertTrue(any("centerX: 0.35" in source and "centerY: 0.3" in source for source in effect_sources("spinBlur")))

    def test_choices_match_the_effect_definitions(self):
        # The matrix tables are hand-written; if an effect definition renames a
        # choice label the fixtures would keep asserting a stale matrix and
        # still pass. Every declared label must exist, with the same numeric
        # value, in the definition the compiler reads.
        definitions = {}
        for path in EFFECTS.glob("*/*.json"):
            definition = json.loads(path.read_text())
            definitions[definition["func"]] = definition
        drift = []
        for (effect, param), choices in CHOICES.items():
            declared = definitions.get(effect, {}).get("globals", {}).get(param, {}).get("choices")
            if declared is None:
                drift.append(f"{effect}.{param}: no such choice parameter")
                continue
            for index, label in choices.items():
                if str(declared.get(label)) != index:
                    drift.append(f"{effect}.{param}: {label} is {declared.get(label)!r}, table says {index}")
        self.assertEqual([], drift)

    def test_defaults_are_the_definitions_defaults(self):
        definitions = {}
        for path in EFFECTS.glob("*/*.json"):
            definition = json.loads(path.read_text())
            definitions[definition["func"]] = definition
        drift = []
        for effect, defaults in DEFAULTS.items():
            for param, label in defaults.items():
                declared = definitions[effect]["globals"][param]
                by_index = {index: name for name, index in declared["choices"].items()}
                if by_index.get(declared["default"]) != label:
                    drift.append(f"{effect}.{param}: default is {declared['default']!r}, table says {label}")
        self.assertEqual([], drift)

    def test_parser_reads_every_call_in_a_program(self):
        # One program can call the same effect twice; only the first call was
        # ever read, so a second call's arguments silently vanished.
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "twice.dsl").write_text(
                "noise().halftone(mode: 1).write(o0)\n"
                "noise().halftone(mode: 0, pattern: 2).write(o1)\n")
            original = globals()["PROGRAMS"]
            globals()["PROGRAMS"] = Path(tmp)
            try:
                calls = call_arguments("halftone")
            finally:
                globals()["PROGRAMS"] = original
        self.assertEqual(
            [{"mode": "mono"}, {"mode": "color", "pattern": "circle"}], calls)

    def test_parser_ignores_commas_and_parens_inside_strings(self):
        # A quoted value is not structure: a comma inside it must not split the
        # argument list, and a `)` inside it must not end the call. String
        # arguments (`_id: "fx"`) are real in the fixtures, so a value carrying
        # a delimiter is one argument, not two and not a truncated one.
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "strings.dsl").write_text(
                "noise().halftone(_id: \"a, b\", mode: 1).write(o0)\n"
                "noise().remap(_id: \"x)y\", zone0_tex: read(o0)).write(o1)\n")
            original = globals()["PROGRAMS"]
            globals()["PROGRAMS"] = Path(tmp)
            try:
                halftone = call_arguments("halftone")
                remap = call_arguments("remap")
            finally:
                globals()["PROGRAMS"] = original
        self.assertEqual([{"_id": "\"a, b\"", "mode": "mono"}], halftone)
        self.assertEqual([{"_id": "\"x)y\"", "zone0_tex": "read(o0)"}], remap)

    def test_parser_splits_only_top_level_arguments(self):
        # A nested call in a value must not be mistaken for two arguments, and
        # an effect name that is a suffix of another effect must not match.
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "nested.dsl").write_text(
                "noise().remap(bgColor: [0.8, 0.3], zone0_tex: read(o0)).write(o0)\n"
                "noise().tetraCosine().write(o1)\n")
            original = globals()["PROGRAMS"]
            globals()["PROGRAMS"] = Path(tmp)
            try:
                wrap = call_arguments("remap")
                cosine = call_arguments("cosine")
            finally:
                globals()["PROGRAMS"] = original
        self.assertEqual([{"bgColor": "[0.8, 0.3]", "zone0_tex": "read(o0)"}], wrap)
        self.assertEqual([], cosine)

    def probe(self, text, effect="halftone"):
        """Parse `text` as the only program in a scratch fixture directory."""
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "probe.dsl").write_text(text)
            original = globals()["PROGRAMS"]
            globals()["PROGRAMS"] = Path(tmp)
            try:
                return call_arguments(effect)
            finally:
                globals()["PROGRAMS"] = original

    def test_parser_ignores_calls_written_inside_comments(self):
        # `//` and `/* */` are real tokens, so a commented-out call is not a
        # fixture. Reading one would satisfy a matrix row that no program
        # actually renders.
        calls = self.probe(
            "// noise().halftone(mode: 1).write(o0)\n"
            "/* noise().halftone(mode: 0, pattern: 2) */\n"
            "noise().halftone().write(o1)\n")
        self.assertEqual([{}], calls)

    def test_line_comment_ends_at_the_newline(self):
        # The comment runs to the line break, so the second argument on the
        # following line is live; a comment that swallowed it would drop the
        # `pattern` row silently.
        calls = self.probe(
            "noise().halftone(\n"
            "  mode: 1 // mono, pattern: 2 is text here\n"
            "  , pattern: 1\n"
            ").write(o0)\n")
        self.assertEqual([{"mode": "mono", "pattern": "line"}], calls)

    def test_block_comment_between_arguments_is_not_an_argument(self):
        # Comma and colon inside `/* */` are comment text: one argument, not
        # two, and not a mangled `"0 /*"` value.
        self.assertEqual(
            [{"mode": "color"}],
            self.probe("noise().halftone(mode: 0 /* , pattern: 2 */).write(o0)\n"))
        self.assertEqual(
            [{"mode": "color", "pattern": "line"}],
            self.probe("noise().halftone(\n  mode: 0, /* inline */ pattern: 1\n).write(o0)\n"))

    def test_unterminated_block_comment_hides_the_rest_of_the_file(self):
        # The lexer rejects the file (L003), so nothing after the opener is a
        # call. Calls already closed keep their arguments.
        self.assertEqual(
            [{"mode": "mono"}],
            self.probe("noise().halftone(mode: 1) /* open\nnoise().halftone(mode: 0)\n"))

    def test_trailing_line_comment_without_a_newline(self):
        self.assertEqual(
            [{"mode": "mono"}],
            self.probe("noise().halftone(mode: 1 // tail\n).write(o0)\n// .halftone(mode: 5)"))

    def test_strings_are_not_comment_or_call_boundaries(self):
        # A literal may hold a comment opener, a comment closer, or marker
        # text; only the literal ends where the quote closes, so none of them
        # is a comment and none of them is a call.
        self.assertEqual(
            [{"_id": '"a//b"'}, {"_id": '"a */ b"', "mode": "mono"}],
            self.probe('noise().halftone(_id: "a//b").write(o0)\n'
                       'noise().halftone(_id: "a */ b", mode: 1).write(o1)\n'))
        self.assertEqual(
            [{"_id": '"""a, b) c"""', "mode": "mono"}],
            self.probe('noise().halftone(_id: """a, b) c""", mode: 1).write(o0)\n'))
        self.assertEqual([], self.probe('noise().remap(_id: "x.halftone(mode: 9)").write(o0)\n'))

    def test_triple_quoted_value_can_contain_a_quote_and_a_comment_opener(self):
        # A lone `"` inside `"""..."""` does not close the literal, so the
        # `//` after it stays value text instead of blanking the real argument.
        calls = self.probe('noise().halftone(_id: """a " b //c""", mode: 1).write(o0)\n')
        self.assertEqual(1, len(calls))
        self.assertEqual("mono", calls[0]["mode"])

    def test_masking_comments_keeps_offsets_and_line_breaks(self):
        # The mask has to be length- and newline-preserving: it feeds the same
        # scans that the raw source uses.
        source = ("noise().halftone(mode: 1) // one\n"
                  "  .blur(/* two\nlines */ amount: 2).write(o0)\n")
        masked = _without_comments(source)
        self.assertEqual(len(source), len(masked))
        self.assertEqual([i for i, c in enumerate(source) if c == "\n"],
                         [i for i, c in enumerate(masked) if c == "\n"])
        self.assertNotIn("//", masked)
        self.assertNotIn("two", masked)
        self.assertIn(".blur(", masked)
        self.assertIn("amount: 2", masked)

    def test_real_fixture_parses_the_same_with_a_comment_added(self):
        # Non-vacuous corpus check: a comment inserted before a real multiline
        # call must not change that call's arguments.
        source = (PROGRAMS / "present_hero.dsl").read_text()
        baseline = self.probe(source, "flow")
        self.assertTrue(baseline, "present_hero.dsl should carry a flow call")
        self.assertEqual(baseline, self.probe("// .flow(behavior: chaotic)\n" + source, "flow"))

    def test_unknown_parameter_is_a_key_error_not_an_empty_row(self):
        # `fixture_values` only reads declared choice parameters. A typo must
        # raise rather than return an empty set that a matrix test could read
        # as "no rows needed".
        with self.assertRaises(KeyError):
            fixture_values("halftone", ("frequency",))

    def test_normalize_passes_unknown_effects_and_values_through(self):
        self.assertEqual("7", normalize("halftone", "mode", "7"))
        self.assertEqual(7, normalize("halftone", "mode", 7))
        self.assertEqual("v", normalize("noSuchEffect", "mode", "v"))
        self.assertEqual("freeform", normalize("halftone", "mode", "freeform"))

    # --- whitespace between the name and `(` -------------------------------
    # The parser only requires `(` to be the next *token*, so every form below
    # is one call. The scanner used to demand the two characters be adjacent
    # (and the prefilter to see `halftone(`), which dropped the call entirely —
    # a matrix row would then read as "no fixture needed".

    def test_whitespace_before_the_open_paren_is_still_a_call(self):
        for text in (
            "noise().halftone (mode: 1).write(o0)\n",
            "noise().halftone\t(mode: 1).write(o0)\n",
            "noise().halftone\n  (mode: 1).write(o0)\n",
            "noise().halftone\r\n(mode: 1).write(o0)\n",
            "noise().\n  halftone (mode: 1).write(o0)\n",
        ):
            with self.subTest(text=text):
                self.assertEqual([{"mode": "mono"}], self.probe(text))

    def test_comment_between_the_name_and_the_open_paren_is_not_a_call(self):
        # The parser's `_expect(LPAREN)` does not skip comments, so
        # `halftone/*c*/(...)` and `halftone//c \n (...)` are rejected with
        # "Expect '('": there is no call to take a matrix row from. Masking
        # makes the comment look like plain whitespace, so each probe also
        # carries one valid call to prove the file is otherwise live.
        for text in (
            "noise().halftone(mode: 1).write(o0)\n"
            "noise().halftone/* gap */(mode: 0).write(o1)\n",
            "noise().halftone(mode: 1).write(o0)\n"
            "noise().halftone// gap\n(mode: 0).write(o1)\n",
        ):
            with self.subTest(text=text):
                self.assertEqual([{"mode": "mono"}], self.probe(text))

    def test_comment_after_the_dot_before_the_name_is_still_a_call(self):
        # The complementary case: `_parse_chain_tail` runs `_collect_comments`
        # after the DOT, so this placement is legal and the row must survive.
        for text in (
            "noise().halftone(mode: 1).write(o0)\n"
            "noise()./* gap */halftone(mode: 0).write(o1)\n",
            "noise().halftone(mode: 1).write(o0)\n"
            "noise()./* a\n b */ halftone(mode: 0).write(o1)\n",
        ):
            with self.subTest(text=text):
                self.assertEqual(
                    [{"mode": "mono"}, {"mode": "color"}], self.probe(text))

    def test_masking_a_gap_comment_keeps_the_following_call(self):
        # The rejected form must not consume the scan: the call written after
        # it is still reported, so a bad line cannot hide a later fixture.
        self.assertEqual(
            [{"mode": "mono"}],
            self.probe("noise().halftone/* gap */(mode: 0).write(o1)\n"
                       "noise().halftone(mode: 1).write(o0)\n"))

    def test_effect_sources_keeps_a_file_with_a_split_call(self):
        # The prefilter is the only gate on which files are read at all, so it
        # has to accept the same separated forms the scanner accepts.
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "split.dsl").write_text("noise().\n  halftone\n  (mode: 1).write(o0)\n")
            original = globals()["PROGRAMS"]
            globals()["PROGRAMS"] = Path(tmp)
            try:
                self.assertEqual(1, len(effect_sources("halftone")))
                self.assertEqual([{"mode": "mono"}], call_arguments("halftone"))
            finally:
                globals()["PROGRAMS"] = original

    def test_name_only_matches_after_a_dot_and_never_a_suffix(self):
        # `xhalftone` and `halftoneExtra` are different effects; the name must
        # not match their tail, nor a bare top-level call (no dot).
        self.assertEqual([], self.probe("noise().xhalftone(mode: 1).write(o0)\n"))
        self.assertEqual([], self.probe("noise().halftoneExtra(mode: 1).write(o0)\n"))
        self.assertEqual([], self.probe("halftone(mode: 1).write(o0)\n"))

    def test_duplicate_keyword_argument_last_one_wins(self):
        # The parser overwrites on a repeated kwarg, so the scanner has to
        # agree; keeping the first would cover the wrong matrix column.
        self.assertEqual(
            [{"mode": "color"}],
            self.probe("noise().halftone(mode: 1, mode: 0).write(o0)\n"))

    def test_trailing_comma_adds_no_argument(self):
        self.assertEqual(
            [{"mode": "mono"}],
            self.probe("noise().halftone(\n  mode: 1,\n).write(o0)\n"))

    def test_line_comment_after_a_backslash_still_ends_at_the_newline(self):
        # Rule 2 stops at `\n`; the backslash does not continue the comment, so
        # the call on the next line is live.
        # Two live calls: the commented-out text is not one, and the next
        # line is code again.
        self.assertEqual(
            [{"mode": "mono"}, {"mode": "color"}],
            self.probe("noise().halftone(mode: 1) // tail \\\nnoise().halftone(mode: 0)\n"))

    def test_escaped_quote_inside_a_single_quoted_value(self):
        # `\'` keeps the literal open, so the `,` after it is still value text.
        self.assertEqual(
            [{"_id": "'a\\'b, c'", "mode": "mono"}],
            self.probe("noise().halftone(_id: 'a\\'b, c', mode: 1).write(o0)\n"))

    # --- malformed input: the scanner must not invent or lose rows ----------

    def test_unterminated_call_does_not_swallow_the_next_calls(self):
        # A missing `)` runs to EOF, so the arguments of the calls that follow
        # become one value. Asserting the shape keeps that failure visible:
        # this row is still reported, and the later calls do not appear as
        # extra rows that would satisfy a matrix column.
        calls = self.probe("noise().halftone(mode: 1\n"
                           "noise().blur()\n"
                           "noise().write(o0)\n")
        self.assertEqual(1, len(calls))
        self.assertIn("noise().write(o0)", calls[0]["mode"])

    def test_crlf_line_endings_do_not_split_a_call(self):
        # Windows fixtures are valid input; a scanner that treated `\r` as a
        # separator would read `mode` as an unknown key and drop the column.
        self.assertEqual(
            [{"mode": "mono"}],
            self.probe("noise().halftone(\r\n  mode: 1\r\n).write(o0)\r\n"))

    def test_nested_brackets_are_one_argument_value(self):
        # `,` inside `[]` / `{}` is value text, not an argument separator.
        self.assertEqual(
            [{"mode": "mono", "opts": "[1, 2]"}],
            self.probe("noise().halftone(mode: 1, opts: [1, 2]).write(o0)\n"))
        self.assertEqual(
            [{"mode": "mono", "opts": "{a: 1, b: 2}"}],
            self.probe("noise().halftone(mode: 1, opts: {a: 1, b: 2}).write(o0)\n"))


if __name__ == "__main__":
    unittest.main()
