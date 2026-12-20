"""Generate the Neutron logo mark: assets/neutron_logo.png (512x512, rounded dark tile).

Run with:  python scripts/make_logo.py

The mark mirrors the vector logo in assets/neutron_logo.svg: three glowing
elliptical orbits (one vertical, two diagonal), three shaded electrons, and a
faint dashed outer ring, on a dark rounded-square tile.
"""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "assets" / "neutron_logo.png"

SIZE = 512  # output pixels (square)
SS = 2  # supersampling factor
CORNER = 0.20  # tile corner radius (fraction of half-size)
SCALE = 0.80  # atom size relative to the tile half-size

# Scene (in atom units, atom spans roughly [-1, 1])
ORBIT_ANGLES = (90.0, 35.0, 145.0)
ORBIT_A, ORBIT_B = 0.88, 0.30
ORBIT_HALF_W = 0.010
ELECTRONS = ((0.02, 0.44), (-0.40, -0.30), (0.40, -0.30))
ELECTRON_R = 0.155
RING_R, RING_HALF_W, RING_DASHES = 0.93, 0.006, 48

# Palette
TILE_TOP = np.array([26.0, 31.0, 40.0])
TILE_BOTTOM = np.array([12.0, 14.0, 19.0])
GLOW = np.array([255.0, 128.0, 78.0])
ORBIT = np.array([247.0, 152.0, 110.0])
DASH = np.array([232.0, 124.0, 88.0])
C0 = np.array([255.0, 234.0, 212.0])
C1 = np.array([250.0, 160.0, 114.0])
C2 = np.array([184.0, 78.0, 48.0])


def ellipse_distance(px: np.ndarray, py: np.ndarray, a: float, b: float, angle_deg: float) -> np.ndarray:
    """Approximate distance from each point to an ellipse (first-order, O(1) per point)."""
    th = math.radians(angle_deg)
    c, s = math.cos(th), math.sin(th)
    u = px * c + py * s
    v = -px * s + py * c
    f = np.sqrt((u / a) ** 2 + (v / b) ** 2)
    g = np.sqrt((u / (a * a)) ** 2 + (v / (b * b)) ** 2)
    return np.abs(f - 1.0) * f / np.maximum(g, 1e-9)


def render() -> Image.Image:
    n = SIZE * SS
    xs = ((np.arange(n) + 0.5) / n) * 2.0 - 1.0
    ys = 1.0 - ((np.arange(n) + 0.5) / n) * 2.0
    gx, gy = np.meshgrid(xs, ys)
    X, Y = gx.ravel(), gy.ravel()
    px = 2.0 / n

    # --- rounded-square tile mask (signed distance) ---
    qx = np.abs(X) - (1.0 - CORNER)
    qy = np.abs(Y) - (1.0 - CORNER)
    outside = np.hypot(np.maximum(qx, 0.0), np.maximum(qy, 0.0))
    inside = np.minimum(np.maximum(qx, qy), 0.0)
    sd = outside + inside - CORNER
    tile_a = np.clip(-sd / px + 0.5, 0.0, 1.0)

    # --- tile background: subtle vertical gradient + soft ambient warmth ---
    t = np.clip((Y + 1.0) / 2.0, 0.0, 1.0)[:, None]
    rgb = TILE_TOP * (1.0 - t) + TILE_BOTTOM * t
    r0 = np.hypot(X, Y) / SCALE
    ambient = np.exp(-(r0 / 0.95) ** 2) * 0.10
    rgb = rgb + ambient[:, None] * GLOW

    # --- scene coordinates (atom scaled to fit the tile) ---
    sx, sy = X / SCALE, Y / SCALE
    scene_px = px / SCALE

    # 1) faint dashed outer ring
    r = np.hypot(sx, sy)
    ang = np.arctan2(sy, sx)
    ring_a = np.clip(1.0 - (np.abs(r - RING_R) - RING_HALF_W) / scene_px, 0.0, 1.0)
    ring_a *= (((ang / (2.0 * math.pi) * RING_DASHES) % 1.0) < 0.55) * 0.38
    rgb = rgb * (1.0 - ring_a[:, None]) + DASH * ring_a[:, None]

    # 2) three glowing elliptical orbits
    d_orbit = np.full(n * n, np.inf)
    for angle in ORBIT_ANGLES:
        d_orbit = np.minimum(d_orbit, ellipse_distance(sx, sy, ORBIT_A, ORBIT_B, angle))

    line_a = np.clip((ORBIT_HALF_W + scene_px * 0.5 - d_orbit) / scene_px, 0.0, 1.0)
    glow = np.exp(-(np.maximum(d_orbit - ORBIT_HALF_W, 0.0) / 0.035) ** 2) * 0.40
    glow += np.exp(-(d_orbit / 0.09) ** 2) * 0.18
    rgb = rgb + glow[:, None] * GLOW
    rgb = rgb * (1.0 - line_a[:, None]) + ORBIT * line_a[:, None]

    # 3) glowing electrons on top
    lx, ly, lz = -0.45, 0.55, 0.70
    ln = math.sqrt(lx * lx + ly * ly + lz * lz)
    lx, ly, lz = lx / ln, ly / ln, lz / ln
    for cx, cy in ELECTRONS:
        dx, dy = sx - cx, sy - cy
        rr = np.hypot(dx, dy)
        halo = np.exp(-(np.maximum(rr - ELECTRON_R, 0.0) / 0.05) ** 2) * 0.45
        halo += np.exp(-(rr / 0.14) ** 2) * 0.20
        rgb = rgb + halo[:, None] * GLOW

        body_a = np.clip((ELECTRON_R - rr) / scene_px + 0.5, 0.0, 1.0)
        q = np.clip(rr / ELECTRON_R, 0.0, 1.0)
        nz = np.sqrt(np.clip(1.0 - q * q, 0.0, 1.0))
        diff = np.clip((dx / ELECTRON_R) * lx + (dy / ELECTRON_R) * ly + nz * lz, 0.0, 1.0)
        lo = np.clip(diff / 0.55, 0.0, 1.0)[:, None]
        hi = np.clip((diff - 0.55) / 0.45, 0.0, 1.0)[:, None]
        body = np.where(diff[:, None] < 0.55, C2 * (1.0 - lo) + C1 * lo, C1 * (1.0 - hi) + C0 * hi)
        body = np.clip(body + (C0 * 0.35) * (diff ** 6)[:, None], 0.0, 255.0)
        rgb = rgb * (1.0 - body_a[:, None]) + body * body_a[:, None]

    rgb = np.clip(rgb, 0.0, 255.0).reshape(n, n, 3)
    a = tile_a.reshape(n, n, 1)
    rgba = np.concatenate([rgb * a, a * 255.0], axis=2)  # premultiplied -> straight alpha

    # box-filter downsample by SS
    rgba = rgba.reshape(SIZE, SS, SIZE, SS, 4).mean(axis=(1, 3))
    alpha = rgba[..., 3:4] / 255.0
    straight = np.where(alpha > 0, rgba[..., :3] / np.maximum(alpha, 1e-6), 0.0)
    out = np.concatenate([np.clip(straight, 0, 255), np.clip(rgba[..., 3:4], 0, 255)], axis=2)
    return Image.fromarray(np.round(out).astype(np.uint8), "RGBA")


if __name__ == "__main__":
    OUT.parent.mkdir(parents=True, exist_ok=True)
    render().save(OUT)
    print(f"Saved {OUT}")
