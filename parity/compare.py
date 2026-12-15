#!/usr/bin/env python3
"""Compare two PNGs for the Noisemaker parity harness.

Loads a GOLDEN reference PNG (rendered from the upstream engine via
parity/batch-golden.mjs) and a CANDIDATE PNG (rendered in TouchDesigner), computes
max-abs-diff and a simple global SSIM, and fails if either exceeds a per-program
tolerance. Follows the same image-regression conventions as the sibling Noisemaker
ports (argparse CLI, numpy, PIL, max-abs-diff gate) and emits a small JSON report.

Both PNGs are expected to be the SAME size and the SAME orientation (top-down)
and SAME encoding (linear 8-bit, NOT sRGB) — the renderers are responsible for
producing matching orientation/encoding (the Y-flip reconciliation point).

CLI:
  python compare.py golden.png candidate.png [--tolerance 2] [--ssim-min 0.98] \
         [--report out.json] [--name synth/noise]

Exit code 0 = within tolerance, 1 = divergence, 2 = bad input.
"""

import argparse
import hashlib
import json
import sys
from pathlib import Path

import numpy as np
from PIL import Image


def _golden_provenance(golden: Path) -> dict:
    """Read the staged golden's provenance sidecar (<stem>.json), when present.

    batch-golden.mjs and export-and-render.mjs write one next to every golden:
    the reference commit and the exact browser build that rendered it. A failed
    compare then names the staging environment that produced its golden in the
    status line, so a deterministic divergence between two hosts can be tied to
    its source without re-rendering anything."""
    try:
        data = json.loads(golden.with_suffix(".json").read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    browser = data.get("browser")
    version = browser.get("version") if isinstance(browser, dict) else browser
    sha = data.get("reference_sha")
    content = data.get("reference_content")
    digest = content.get("digest") if isinstance(content, dict) else content
    dsl = data.get("dsl_sha256")
    dirs = data.get("reference_dirs")
    dir_parts = []
    if isinstance(dirs, dict):
        labels = {"shaders/src/runtime": "runtime", "shaders/src": "src",
                  "shaders/effects": "effects", "demo": "demo",
                  "vendor/shade-mcp/harness": "harness"}
        for key, label in labels.items():
            value = dirs.get(key)
            if isinstance(value, dict) and isinstance(value.get("digest"), str):
                dir_parts.append(f"{label}:{value['digest'][:16]}")
    return {"reference_sha": sha if isinstance(sha, str) and sha else None,
            "browser": version if isinstance(version, str) and version else None,
            "content": digest if isinstance(digest, str) and digest else None,
            "dsl": dsl if isinstance(dsl, str) and dsl else None,
            "dirs": " ".join(dir_parts) or None}


def _short_sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


def load_rgba(path: Path) -> np.ndarray:
    """Load a PNG as a float32 HxWx4 array in [0,1]."""
    img = Image.open(path).convert("RGBA")
    return np.asarray(img, dtype=np.float32) / 255.0


def _luma_grid(path: Path) -> str:
    """Compact 4x4 mean-luma grid (0-255 ints) of an RGBA PNG, row-major."""
    a = load_rgba(path)
    h, w = a.shape[:2]
    ys = [slice(i * h // 4, (i + 1) * h // 4) for i in range(4)]
    xs = [slice(j * w // 4, (j + 1) * w // 4) for j in range(4)]
    vals = []
    for sy in ys:
        for sx in xs:
            block = a[sy, sx]
            luma = 0.299 * block[..., 0] + 0.587 * block[..., 1] + 0.114 * block[..., 2]
            vals.append(int(round(float(luma.mean()) * 255)))
    return ".".join(str(v) for v in vals)


def _channel_diffs(a: np.ndarray, b: np.ndarray) -> str:
    d = np.abs(a - b) * 255.0
    means = d.reshape(-1, a.shape[2]).mean(axis=0)
    return "/".join(f"{m:.1f}" for m in means)


def max_abs_diff(a: np.ndarray, b: np.ndarray) -> float:
    """Max absolute per-channel difference in 8-bit units (0..255)."""
    return float(np.max(np.abs(a - b)) * 255.0)


def mean_abs_diff(a: np.ndarray, b: np.ndarray) -> float:
    """Mean absolute per-channel difference in 8-bit units (0..255)."""
    return float(np.mean(np.abs(a - b)) * 255.0)


def global_ssim(a: np.ndarray, b: np.ndarray) -> float:
    """Simple global SSIM over luminance (single-window, no Gaussian).

    Adequate as a structural gate for parity (we already have a strict per-pixel
    max-abs gate); kept dependency-free (no skimage) to match the repo's minimal
    Python toolchain.
    """
    # Rec. 601 luma, matching the harness's luma weighting.
    def luma(x):
        # Float32 reductions can give SSIM > 1 for nearly identical captures.
        x = x.astype(np.float64, copy=False)
        return 0.299 * x[..., 0] + 0.587 * x[..., 1] + 0.114 * x[..., 2]

    la, lb = luma(a).ravel(), luma(b).ravel()
    mu_a, mu_b = la.mean(), lb.mean()
    var_a, var_b = la.var(), lb.var()
    cov = ((la - mu_a) * (lb - mu_b)).mean()
    c1 = (0.01) ** 2
    c2 = (0.03) ** 2
    num = (2 * mu_a * mu_b + c1) * (2 * cov + c2)
    den = (mu_a ** 2 + mu_b ** 2 + c1) * (var_a + var_b + c2)
    return float(num / den) if den != 0 else 1.0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("golden", type=Path, help="Reference golden PNG")
    parser.add_argument("candidate", type=Path, help="TouchDesigner-rendered candidate PNG")
    parser.add_argument("--name", default=None, help="Program name for the report")
    # Default 2/255 mirrors a tight cross-backend tolerance; loosen per-program
    # for stochastic/feedback effects via --tolerance.
    parser.add_argument("--tolerance", type=float, default=2.0,
                        help="Max allowed max-abs-diff in 8-bit units (default 2)")
    parser.add_argument("--ssim-min", type=float, default=0.98,
                        help="Minimum acceptable global SSIM (default 0.98)")
    parser.add_argument("--report", type=Path, default=None, help="Write JSON report here")
    args = parser.parse_args()

    if not args.golden.exists():
        print(f"error: golden not found: {args.golden}", file=sys.stderr)
        return 2
    if not args.candidate.exists():
        print(f"error: candidate not found: {args.candidate}", file=sys.stderr)
        return 2

    a = load_rgba(args.golden)
    b = load_rgba(args.candidate)

    if a.shape != b.shape:
        print(f"error: size mismatch golden={a.shape} candidate={b.shape}", file=sys.stderr)
        if args.report:
            args.report.write_text(json.dumps({
                "name": args.name or args.golden.stem,
                "passed": False,
                "error": "size_mismatch",
                "golden_shape": list(a.shape),
                "candidate_shape": list(b.shape),
            }, indent=2) + "\n")
        return 1

    max_diff = max_abs_diff(a, b)
    mean_diff = mean_abs_diff(a, b)
    ssim = global_ssim(a, b)

    passed = (max_diff <= args.tolerance) and (ssim >= args.ssim_min)

    provenance = _golden_provenance(args.golden)
    ref_extra = ""
    if provenance.get("reference_sha"):
        ref_extra += f" ref={provenance['reference_sha'][:16]}"
    if provenance.get("content"):
        ref_extra += f" refc={provenance['content'][:16]}"
    if provenance.get("dsl"):
        ref_extra += f" dsl={provenance['dsl'][:16]}"
    if provenance.get("dirs"):
        ref_extra += f" refd={provenance['dirs']}"
    if provenance.get("browser"):
        ref_extra += f" browser={provenance['browser']}"

    report = {
        "name": args.name or args.golden.stem,
        "golden": str(args.golden),
        "candidate": str(args.candidate),
        "reference_sha": provenance.get("reference_sha"),
        "reference_content": provenance.get("content"),
        "reference_dirs": provenance.get("dirs"),
        "reference_dsl_sha256": provenance.get("dsl"),
        "reference_browser": provenance.get("browser"),
        "golden_sha256": _short_sha(args.golden),
        "candidate_sha256": _short_sha(args.candidate),
        "golden_luma_grid": _luma_grid(args.golden),
        "candidate_luma_grid": _luma_grid(args.candidate),
        "channel_mean_abs_diff": _channel_diffs(a, b),
        "shape": list(a.shape),
        "max_abs_diff": max_diff,
        "mean_abs_diff": mean_diff,
        "ssim": ssim,
        "tolerance": args.tolerance,
        "ssim_min": args.ssim_min,
        "passed": passed,
    }

    status = "PASS" if passed else "FAIL"
    print(f"[{status}] {report['name']}: max-abs-diff={max_diff:.3f} "
          f"mean-abs-diff={mean_diff:.4f} ssim={ssim:.5f} "
          f"(tol={args.tolerance}, ssim_min={args.ssim_min})")

    if args.report:
        args.report.write_text(json.dumps(report, indent=2) + "\n")
        print(f"wrote report {args.report}", file=sys.stderr)
    # The status line is the last thing printed, on stderr: a harness that
    # captures only the failing command's output tail then still carries the
    # measured numbers and both input fingerprints, not just the report-write
    # receipt. The fingerprints bind the verdict to the exact PNGs so a later
    # attempt can tell a changed golden from a changed candidate.
    print(f"[{status}] {report['name']}: max-abs-diff={max_diff:.3f} "
          f"mean-abs-diff={mean_diff:.4f} ssim={ssim:.5f} "
          f"(tol={args.tolerance}, ssim_min={args.ssim_min}) "
          f"golden={report['golden_sha256']} candidate={report['candidate_sha256']} "
          f"ch={report['channel_mean_abs_diff']} "
          f"golden_grid={report['golden_luma_grid']} "
          f"candidate_grid={report['candidate_luma_grid']}"
          f"{ref_extra}",
          file=sys.stderr)

    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
