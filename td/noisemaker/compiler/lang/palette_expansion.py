"""palette_expansion.py — classicNoisedeck cosine-palette index expansion. 1:1 port of hlsl
Compiler/Lang/PaletteExpansion.cs (shaders/src/runtime/palette-expansion.js, reference/03 §7).

A type:'palette' global holds a 1-BASED integer index; expand_vectors(index) maps it to
paletteOffset/Amp/Freq/Phase (vec3) and expand_mode(index) to paletteMode (int). index <= 0 or
> 55 -> None. The 55 constants are verbatim (several non-round). This 1-based index is DISTINCT
from the 0-based palette ENUM (reference/03 §8) — do not conflate.
"""

import math


def _palette_index(index):
    if isinstance(index, bool):
        return None
    if isinstance(index, float):
        return int(index) if math.isfinite(index) and index.is_integer() else None
    if isinstance(index, int):
        return index
    return None


# Each entry: (amp, freq, offset, phase, mode) — constructor order from PaletteExpansion.cs.
_PALETTES = [
    ([.76, .88, .37], [1, 1, 1], [.93, .97, .52], [.21, .41, .56], 3),                                  # 1 seventiesShirt
    ([.56851584, .7740668, .23485267], [1, 1, 1], [.5, .5, .5], [.727029, .08039695, .10427457], 3),    # 2 fiveG
    ([.5, .5, .5], [1, 1, 1], [.5, .5, .5], [.3, .2, .2], 3),                                            # 3 afterimage
    ([.45, .2, .1], [1, 1, 1], [.7, .2, .2], [.5, .4, 0], 3),                                            # 4 barstow
    ([.09, .59, .48], [1, 1, 1], [.2, .31, .98], [.88, .4, .33], 3),                                     # 5 bloob
    ([.5, .5, .5], [1, 1, 1], [.1, .4, .7], [.1, .1, .1], 3),                                            # 6 blueSkies
    ([.5, .5, .5], [1, 1, 1], [.5, .5, .5], [0, .1, .2], 3),                                             # 7 brushedMetal
    ([.7259015, .7004237, .9494409], [1, 1, 1], [.63290054, .37883538, .29405284], [0, .1, .2], 3),      # 8 burningSky
    ([.94, .33, .27], [1, 1, 1], [.74, .37, .73], [.44, .17, .88], 3),                                   # 9 california
    ([1, .7, 1], [1, 1, 1], [1, .4, .9], [.4, .5, .6], 3),                                               # 10 columbia
    ([.51, .39, .41], [1, 1, 1], [.59, .53, .94], [.15, .41, .46], 3),                                   # 11 cottonCandy
    ([0, 0, .51], [1, 1, 1], [0, 0, .43], [0, 0, .36], 1),                                               # 12 darkSatin
    ([.83, .45, .19], [1, 1, 1], [.79, .45, .35], [.28, .91, .61], 3),                                   # 13 dealerHat
    ([.5, .5, .5], [1, 1, 1], [.5, .5, .5], [0, .2, .25], 3),                                            # 14 dreamy
    ([.5, .5, .5], [1, 1, 1], [.22, .48, .62], [.1, .3, .2], 3),                                         # 15 eventHorizon
    ([.02, .92, .76], [1, 1, 1], [.51, .49, .51], [.71, .23, .66], 1),                                   # 16 ghostly
    ([.5, .5, .5], [2, 2, 2], [.5, .5, .5], [1, 1, 1], 3),                                               # 17 grayscale
    ([.79, .56, .22], [1, 1, 1], [.96, .5, .49], [.15, .98, .87], 3),                                    # 18 hazySunset
    ([.75804377, .62868536, .2227562], [1, 1, 1], [.35536355, .12935615, .17060602], [0, .25, .5], 3),   # 19 heatmap
    ([.79, .5, .23], [1, 1, 1], [.75, .47, .45], [.08, .84, .16], 3),                                    # 20 hypercolor
    ([.7, .81, .73], [1, 1, 1], [.1, .22, .27], [.99, .12, .94], 3),                                     # 21 jester
    ([.5, .5, .5], [0, 0, 1], [.5, .5, .5], [.5, .5, .5], 3),                                            # 22 justBlue
    ([.5, .5, .5], [0, 1, 1], [.5, .5, .5], [.5, .5, .5], 3),                                            # 23 justCyan
    ([.5, .5, .5], [0, 1, 0], [.5, .5, .5], [.5, .5, .5], 3),                                            # 24 justGreen
    ([.5, .5, .5], [1, 0, 1], [.5, .5, .5], [.5, .5, .5], 3),                                            # 25 justPurple
    ([.5, .5, .5], [1, 0, 0], [.5, .5, .5], [.5, .5, .5], 3),                                            # 26 justRed
    ([.5, .5, .5], [1, 1, 0], [.5, .5, .5], [.5, .5, .5], 3),                                            # 27 justYellow
    ([.74, .33, .09], [1, 1, 1], [.62, .2, .2], [.2, .1, 0], 3),                                         # 28 mars
    ([.56, .68, .39], [1, 1, 1], [.72, .07, .62], [.25, .4, .41], 3),                                    # 29 modesto
    ([.78, .39, .07], [1, 1, 1], [0, .53, .33], [.94, .92, .9], 3),                                      # 30 moss
    ([.5, .5, .5], [1, 1, 1], [.2, .64, .62], [.15, .2, .3], 3),                                         # 31 neptune
    ([.5, .5, .5], [1, 1, 1], [.64, .12, .84], [.1, .25, .15], 3),                                       # 32 netOfGems
    ([.42, .42, .04], [1, 1, 1], [.47, .27, .27], [.41, .14, .11], 3),                                   # 33 organic
    ([.65, .4, .11], [1, 1, 1], [.72, .45, .08], [.71, .8, .84], 3),                                     # 34 papaya
    ([.62, .79, .11], [1, 1, 1], [.22, .56, .17], [.15, .1, .25], 3),                                    # 35 radioactive
    ([.5, .5, .5], [1, 1, 1], [.41, .22, .67], [.2, .25, .2], 3),                                        # 36 royal
    ([.5, .5, .5], [1, 1, 1], [.5, .5, .5], [.25, .5, .75], 3),                                          # 37 santaCruz
    ([.6059281, .17591387, .17166573], [1, 1, 1], [.5224456, .3864609, .36020845], [0, .25, .5], 3),     # 38 sherbet
    ([.6059281, .17591387, .17166573], [2, 2, 2], [.5224456, .3864609, .36020845], [0, .25, .5], 3),     # 39 sherbetDouble
    ([.42, 0, 0], [2, 2, 2], [.45, .5, .42], [.63, 1, 1], 2),                                            # 40 silvermane
    ([.5, .5, .5], [1, 1, 1], [.83, .6, .63], [.3, .1, 0], 3),                                           # 41 skykissed
    ([.5, .5, .5], [1, 1, 1], [.6, .4, .1], [.3, .2, .1], 3),                                            # 42 solaris
    ([.46, .73, .19], [1, 1, 1], [.27, .79, .78], [.27, .16, .04], 2),                                   # 43 spooky
    ([.67, .25, .27], [1, 1, 1], [.74, .48, .46], [.07, .79, .39], 3),                                   # 44 springtime
    ([.9, .43, .34], [1, 1, 1], [.56, .69, .32], [.03, .8, .4], 3),                                      # 45 sproingtime
    ([.73, .36, .52], [1, 1, 1], [.78, .68, .15], [.74, .93, .28], 3),                                   # 46 sulphur
    ([1, 0, .8], [1, 1, 1], [0, 0, 0], [0, .5, .1], 3),                                                  # 47 summoning
    ([1, .25, .5], [.5, .5, .5], [0, 0, .25], [.5, 0, 0], 3),                                            # 48 superhero
    ([.5, .5, .5], [1, 1, 1], [.26, .57, .03], [0, .1, .3], 3),                                          # 49 toxic
    ([.28, .08, .65], [1, 1, 1], [.48, .6, .03], [.1, .15, .3], 2),                                      # 50 tropicalia
    ([.65, .93, .73], [1, 1, 1], [.31, .21, .27], [.43, .45, .48], 3),                                   # 51 tungsten
    ([.9, .76, .63], [1, 1, 1], [0, .19, .68], [.43, .23, .32], 3),                                      # 52 vaporwave
    ([.78, .63, .68], [1, 1, 1], [.41, .03, .16], [.81, .61, .06], 3),                                   # 53 vibrant
    ([.97, .74, .23], [1, 1, 1], [.97, .38, .35], [.34, .41, .44], 3),                                   # 54 vintage
    ([.68, .79, .57], [1, 1, 1], [.56, .35, .14], [.73, .9, .99], 3),                                    # 55 vintagePhoto
]


def expand_vectors(index):
    """Five expanded vec3 uniforms (insertion-ordered) or None when out of range [1,55]."""
    idx = _palette_index(index)
    if idx is None or idx <= 0 or idx > 55:
        return None
    amp, freq, offset, phase, _mode = _PALETTES[idx - 1]
    return [
        ('paletteOffset', list(offset)),
        ('paletteAmp', list(amp)),
        ('paletteFreq', list(freq)),
        ('palettePhase', list(phase)),
    ]


def expand_mode(index):
    idx = _palette_index(index)
    if idx is None or idx <= 0 or idx > 55:
        return None
    return _PALETTES[idx - 1][4]
