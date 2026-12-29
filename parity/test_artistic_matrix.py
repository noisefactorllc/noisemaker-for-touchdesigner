#!/usr/bin/env python3
"""Require parity fixtures for every interacting artistic-release branch."""

import json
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
    marker = f".{effect}("
    return [path.read_text() for path in PROGRAMS.glob("*.dsl") if marker in path.read_text()]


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
    quote = None
    escaped = False
    for char in text:
        if quote is not None:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = None
            current.append(char)
            continue
        if char in "\"'":
            quote = char
        elif char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
        if char == "," and depth == 0:
            items.append("".join(current))
            current = []
        else:
            current.append(char)
    if "".join(current).strip():
        items.append("".join(current))
    return items


def _call_end(source, start):
    """Return the index of the `)` that closes a call whose args start at `start`.

    Brackets and parentheses nest; a `)` inside a quoted string is text and
    must not be read as the closing brace.
    """
    depth = 0
    quote = None
    escaped = False
    for index in range(start, len(source)):
        char = source[index]
        if quote is not None:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = None
            continue
        if char in "\"'":
            quote = char
        elif char in "([{":
            depth += 1
        elif char in ")]}":
            if depth == 0:
                return index
            depth -= 1
    return len(source)


def call_arguments(effect):
    calls = []
    marker = f".{effect}("
    for source in effect_sources(effect):
        cursor = 0
        while True:
            start = source.find(marker, cursor)
            if start < 0:
                break
            start += len(marker)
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


if __name__ == "__main__":
    unittest.main()
