import math
import random
import threading
import time
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

from PIL import Image

from core.fishing_bot import FishingBot

# Hotbar order as shown in-game: 1 2 3 4 5 6 7 8 9 0
HOTBAR_SLOTS: Tuple[str, ...] = ("1", "2", "3", "4", "5", "6", "7", "8", "9", "0")

# Android keycodes for the number row (KEYCODE_0 = 7, KEYCODE_1..9 = 8..16)
SLOT_KEYCODES = {"0": 7, **{str(n): 7 + n for n in range(1, 10)}}

MOVE_MODE_OFF = "off"
MOVE_MODE_AUTO_MONSTER = "auto_monster"
MOVE_MODE_RANDOM = "random"

# 8-way compass directions (keys, unit_dx, unit_dy in screen coordinates where +y is down)
_DIRECTIONS_8: Tuple[Tuple[Tuple[str, ...], float, float], ...] = (
    (("W",), 0.0, -1.0),
    (("W", "D"), 0.7071, -0.7071),
    (("D",), 1.0, 0.0),
    (("S", "D"), 0.7071, 0.7071),
    (("S",), 0.0, 1.0),
    (("S", "A"), -0.7071, 0.7071),
    (("A",), -1.0, 0.0),
    (("W", "A"), -0.7071, -0.7071),
)


class HotbarDetector:
    """
    Detects Roblox's centered bottom hotbar slot count (1..10) and exact tap centers
    for any 16:9 / landscape LDPlayer resolution (e.g. 1280x720, 1600x900, 1920x1080).

    Roblox centers N visible slots horizontally around (width / 2) at y ~= 0.942 * height,
    with a uniform slot pitch ~= 0.1081 * height and a white slot digit in each slot's
    top-left corner.
    """

    PITCH_RATIO = 0.1081
    CENTER_Y_RATIO = 0.942

    @classmethod
    def detect(cls, img: Image.Image) -> Optional[Tuple[int, List[Tuple[int, int]]]]:
        """Returns (slot_count, [(x, y), ...]) if a hotbar is visible, else None."""
        w, h = img.size
        if w < 200 or h < 200:
            return None

        rgb = img.convert("RGB") if img.mode != "RGB" else img
        pitch = cls.PITCH_RATIO * h
        cy = int(round(cls.CENTER_Y_RATIO * h))
        min_white = max(4, int(0.000018 * h * h))

        def _has_slot_digit(cx: float) -> bool:
            x1 = max(0, int(cx - 0.044 * h))
            x2 = min(w, int(cx - 0.022 * h))
            y1 = max(0, int(cy - 0.044 * h))
            y2 = min(h, int(cy - 0.022 * h))
            if x2 <= x1 or y2 <= y1:
                return False
            # Verify both crisp white digit pixels AND dark-gray slot backdrop (prevents white AoE flash false hits)
            white = 0
            dark = 0
            for y in range(y1, y2):
                for x in range(x1, x2):
                    r, g, b = rgb.getpixel((x, y))
                    if r > 220 and g > 220 and b > 220:
                        white += 1
                    elif max(r, g, b) < 130:
                        dark += 1
            return white >= min_white and dark >= min_white

        best_n = 0
        best_score = 0.0
        for n in range(1, 11):
            cxs = [w / 2.0 + (k - (n - 1) / 2.0) * pitch for k in range(n)]
            if cxs[0] < 0.08 * w or cxs[-1] > 0.92 * w:
                continue
            score = 0.0
            for cx in cxs:
                score += 2.0 if _has_slot_digit(cx) else -2.5
            # Penalize if there appears to be another slot immediately to the left or right
            for ghost_x in (cxs[0] - pitch, cxs[-1] + pitch):
                if 0.08 * w <= ghost_x <= 0.92 * w and _has_slot_digit(ghost_x):
                    score -= 3.0
            if score > best_score:
                best_score = score
                best_n = n

        if best_n <= 0 or best_score < 2.0:
            return None

        centers = [
            (int(round(w / 2.0 + (k - (best_n - 1) / 2.0) * pitch)), cy)
            for k in range(best_n)
        ]
        return best_n, centers


@dataclass(frozen=True)
class PortalInfo:
    """Detected glowing teleport portal / gate on the 160x90 visual obstacle grid."""

    gx: float
    gy: float
    bbox: Tuple[int, int, int, int]
    arch_bbox: Tuple[int, int, int, int]
    dist_edge: float
    ux: float
    uy: float
    cells: int


class ObstacleMap:
    """
    8-sector visual obstacle map around the player on a 160x90 grid.

    Detects arena perimeter, stuck hazards, and teleport portals so Auto Monster
    and Random Move stay on open walkable floor and steer cleanly away from:
      - Wooden fences & tree trunks (warm brown)
      - Dark green pine trees
      - Glowing neon-cyan ice crystals / spikes & solid deep-blue ice block walls
      - Large dark/slate perimeter brick walls & boulders (cluster >= 24 cells)
      - Fire braziers (orange/yellow flame)
      - Glowing cyan teleport portals / stone arch gates (hard keep-out zone)
    """

    GRID_W = 160
    GRID_H = 90
    X_MIN_RATIO = 0.14
    X_MAX_RATIO = 0.86
    Y_MIN_RATIO = 0.16
    Y_MAX_RATIO = 0.82
    PORTAL_Y_MIN = 4
    PORTAL_Y_MAX = 76
    PORTAL_RETREAT_DIST = 22.0
    PORTAL_NO_APPROACH_DIST = 42.0
    BLOCK_THRESHOLD = 0.32
    TOO_CLOSE_THRESHOLD = 0.55

    TYPE_NAMES = {
        1: "wooden fence",
        2: "pine tree",
        3: "ice crystal/wall",
        4: "brick wall",
        5: "fire brazier",
        6: "portal",
    }

    def __init__(
        self,
        grid: List[List[int]],
        scores: List[float],
        sector_types: List[set],
        portals: Optional[List[PortalInfo]] = None,
    ):
        self.grid = grid
        self.scores = scores
        self.sector_types = sector_types
        self.portals: List[PortalInfo] = list(portals) if portals else []
        self.portal: Optional[PortalInfo] = self.portals[0] if self.portals else None
        self.portal_too_close: bool = (
            self.portal is not None
            and self.portal.dist_edge <= self.PORTAL_RETREAT_DIST
        )
        self.max_score = max(scores) if scores else 0.0
        self.too_close = (
            self.max_score >= self.TOO_CLOSE_THRESHOLD or self.portal_too_close
        )

    @classmethod
    def _detect_portals_from_bytes(cls, data: bytes) -> List[PortalInfo]:
        """
        Detects glowing cyan teleport portals framed by a dark slate stone archway
        (and optional flanking mammoth-tusk pillars / fire braziers) on the 160x90 grid.
        Works from straight-on, oblique/partially-occluded, distant, close-up, bird's-eye,
        and nighttime views while ignoring snow, ice puddles, waterfalls, small crystals,
        purple-world scenery, AoE flashes, and HUD buttons.
        """
        gw, gh = cls.GRID_W, cls.GRID_H
        x_min = int(gw * cls.X_MIN_RATIO)
        x_max = int(gw * cls.X_MAX_RATIO)
        y_min = cls.PORTAL_Y_MIN
        y_max = cls.PORTAL_Y_MAX

        cyan_mask = [[False] * gw for _ in range(gh)]
        core_mask = [[False] * gw for _ in range(gh)]
        for y in range(y_min, y_max):
            off = y * gw * 3
            cm = cyan_mask[y]
            km = core_mask[y]
            for x in range(x_min, x_max):
                if x < 42 and y < 11:
                    continue
                i = off + x * 3
                r, g, b = data[i], data[i + 1], data[i + 2]
                if (
                    b >= 236
                    and g >= 218
                    and (g - r) >= 22
                    and (b - r) >= 26
                    and (b - g) <= 28
                ):
                    cm[x] = True
                    if b >= 245 and g >= 232:
                        km[x] = True

        vis = [[False] * gw for _ in range(gh)]
        found: List[PortalInfo] = []
        cx_g, cy_g = gw * 0.50, gh * 0.50

        for y in range(y_min, y_max):
            for x in range(x_min, x_max):
                if not cyan_mask[y][x] or vis[y][x]:
                    continue
                stack = [(x, y)]
                vis[y][x] = True
                pts: List[Tuple[int, int]] = []
                core_cnt = 0
                while stack:
                    px, py = stack.pop()
                    pts.append((px, py))
                    if core_mask[py][px]:
                        core_cnt += 1
                    for dy in (-1, 0, 1):
                        ny = py + dy
                        if ny < y_min or ny >= y_max:
                            continue
                        row_c = cyan_mask[ny]
                        row_v = vis[ny]
                        for dx in (-1, 0, 1):
                            nx = px + dx
                            if x_min <= nx < x_max and row_c[nx] and not row_v[nx]:
                                row_v[nx] = True
                                stack.append((nx, ny))

                cnt = len(pts)
                if cnt < 14:
                    continue
                xs = [p[0] for p in pts]
                ys = [p[1] for p in pts]
                x1, x2, y1, y2 = min(xs), max(xs), min(ys), max(ys)
                bw = x2 - x1 + 1
                bh = y2 - y1 + 1
                fill = cnt / float(bw * bh)
                core_ratio = core_cnt / float(cnt)

                # Portal energy sheet is a solid, compact, upright/nearly-square glowing doorway
                if bh < 6 or fill < 0.46 or core_ratio < 0.72 or bh < bw * 0.68:
                    continue

                pad_side = max(4, min(8, bw + 1))
                pad_top = max(3, min(6, max(3, bh // 2)))
                l_arch = l_tot = r_arch = r_tot = t_arch = t_tot = 0
                l_stone = r_stone = t_stone = 0
                fire_cnt = 0
                tusk_cnt = 0

                sy1 = max(y_min, y1 - pad_top)
                sy2 = min(y_max, y2 + 5)
                sx1 = max(x_min, x1 - pad_side - 4)
                sx2 = min(x_max, x2 + pad_side + 5)
                for ny in range(sy1, sy2):
                    off = ny * gw * 3
                    for nx in range(sx1, sx2):
                        if cyan_mask[ny][nx]:
                            continue
                        i = off + nx * 3
                        r, g, b = data[i], data[i + 1], data[i + 2]
                        # Skip pure-red UI/marker pixels
                        if r >= 170 and g <= 80 and b <= 80:
                            continue
                        # Cool slate/dark-blue stone archway (rejects purple rock where r > g + 10)
                        is_stone = (
                            r <= 122
                            and g <= 134
                            and b <= 185
                            and (r + g + b) <= 425
                            and g >= r - 8
                        )
                        # Flanking cream/bone tusk pillar that may partially overlap one side at oblique angles
                        is_tusk = (
                            115 <= r <= 238
                            and 105 <= g <= 228
                            and 75 <= b <= 185
                            and (r - b) >= 18
                            and abs(r - g) <= 28
                        )
                        is_fire = r >= 185 and g >= 85 and b <= 125 and (r - b) >= 70
                        if is_fire:
                            fire_cnt += 1
                        if is_tusk:
                            tusk_cnt += 1

                        is_frame = is_stone or is_tusk
                        if y1 <= ny <= y2:
                            if x1 - pad_side <= nx < x1:
                                l_tot += 1
                                if is_frame:
                                    l_arch += 1
                                if is_stone:
                                    l_stone += 1
                            elif x2 < nx <= x2 + pad_side:
                                r_tot += 1
                                if is_frame:
                                    r_arch += 1
                                if is_stone:
                                    r_stone += 1
                        elif y1 - pad_top <= ny < y1 and x1 - 2 <= nx <= x2 + 2:
                            t_tot += 1
                            if is_frame:
                                t_arch += 1
                            if is_stone:
                                t_stone += 1

                l_r = l_arch / max(1, l_tot)
                r_r = r_arch / max(1, r_tot)
                t_r = t_arch / max(1, t_tot)
                ring_tot = max(1, l_tot + r_tot + t_tot)
                ring_r = (l_arch + r_arch + t_arch) / ring_tot
                stone_r = (l_stone + r_stone + t_stone) / ring_tot
                framed_sides = int(l_r >= 0.30) + int(r_r >= 0.30) + int(t_r >= 0.30)

                is_portal = (
                    framed_sides >= 2
                    and ring_r >= 0.42
                    and stone_r >= 0.28
                    and (bh >= bw * 0.90 or fire_cnt >= 1 or tusk_cnt >= 8)
                ) or (
                    cnt >= 55
                    and bh >= 11
                    and bh >= bw * 0.85
                    and stone_r >= 0.30
                    and framed_sides >= 1
                )
                if not is_portal:
                    continue

                mx = sum(xs) / float(cnt)
                my = sum(ys) / float(cnt)
                arch_pad_x = max(5, int(round(bw * 0.75)))
                arch_pad_top = max(4, int(round(bh * 0.30)))
                arch_pad_bot = max(3, int(round(bh * 0.20)))
                ax1 = max(x_min, x1 - arch_pad_x)
                ax2 = min(x_max - 1, x2 + arch_pad_x)
                ay1 = max(y_min, y1 - arch_pad_top)
                ay2 = min(y_max - 1, y2 + arch_pad_bot)

                clx = min(max(cx_g, ax1), ax2)
                cly = min(max(cy_g, ay1), ay2)
                dist_edge = math.hypot(clx - cx_g, cly - cy_g)

                pdx = mx - cx_g
                pdy = my - cy_g
                pmag = math.hypot(pdx, pdy)
                if pmag > 1e-6:
                    pux, puy = pdx / pmag, pdy / pmag
                else:
                    pux, puy = 0.0, -1.0

                found.append(
                    PortalInfo(
                        gx=mx,
                        gy=my,
                        bbox=(x1, y1, x2, y2),
                        arch_bbox=(ax1, ay1, ax2, ay2),
                        dist_edge=dist_edge,
                        ux=pux,
                        uy=puy,
                        cells=cnt,
                    )
                )

        found.sort(key=lambda item: item.dist_edge)
        return found

    @classmethod
    def detect_portals(cls, img: Image.Image) -> List[PortalInfo]:
        """Detects glowing teleport portals in `img` on the 160x90 grid."""
        rgb = img.convert("RGB") if img.mode != "RGB" else img
        nearest = getattr(Image, "Resampling", Image).NEAREST
        data = rgb.resize((cls.GRID_W, cls.GRID_H), nearest).tobytes()
        return cls._detect_portals_from_bytes(data)

    @classmethod
    def build(cls, img: Image.Image) -> "ObstacleMap":
        gw, gh = cls.GRID_W, cls.GRID_H
        rgb = img.convert("RGB") if img.mode != "RGB" else img
        nearest = getattr(Image, "Resampling", Image).NEAREST
        data = rgb.resize((gw, gh), nearest).tobytes()

        x_min, x_max = int(gw * cls.X_MIN_RATIO), int(gw * cls.X_MAX_RATIO)
        y_min, y_max = int(gh * cls.Y_MIN_RATIO), int(gh * cls.Y_MAX_RATIO)
        obs = [[0] * gw for _ in range(gh)]

        for y in range(y_min, y_max):
            off = y * gw * 3
            row = obs[y]
            for x in range(x_min, x_max):
                i = off + x * 3
                r, g, b = data[i], data[i + 1], data[i + 2]
                # Ignore bright pure-red UI/markers
                if r >= 170 and g <= 75 and b <= 75:
                    continue
                # 5. Fire brazier (orange/yellow flame)
                if r >= 195 and g >= 95 and b <= 115 and (r - b) >= 95:
                    row[x] = 5
                # 2. Dark green pine tree foliage
                elif g >= r + 8 and g >= b - 4 and r <= 85 and g <= 115 and b <= 95:
                    row[x] = 2
                # 1. Brown wooden fence rails/posts & tree trunks
                elif r >= g + 6 and r >= b + 8 and 55 <= r <= 175 and g <= 145 and b <= 120:
                    row[x] = 1
                # 3. Solid deep-blue ice block wall OR glowing neon-cyan ice crystals/spikes
                elif (
                    (b >= 195 and r <= 128 and (b - r) >= 110 and g <= 215)
                    or (b >= 242 and g >= 232 and (g - r) >= 34 and (b - r) >= 40)
                ):
                    row[x] = 3
                # 4. Dark/mid slate-blue perimeter brick walls & large boulders (filtered by cluster size)
                elif r <= 102 and g <= 120 and (r + g + b) <= 395 and b <= 185:
                    row[x] = 4

        # Filter type 4 (brick walls/boulders): keep only large clusters >= 24 cells so small monsters pass
        vis = [[False] * gw for _ in range(gh)]
        for y in range(y_min, y_max):
            for x in range(x_min, x_max):
                if obs[y][x] != 4 or vis[y][x]:
                    continue
                stack = [(x, y)]
                vis[y][x] = True
                pts = []
                while stack:
                    px, py = stack.pop()
                    pts.append((px, py))
                    for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                        nx, ny = px + dx, py + dy
                        if (
                            x_min <= nx < x_max
                            and y_min <= ny < y_max
                            and obs[ny][nx] == 4
                            and not vis[ny][nx]
                        ):
                            vis[ny][nx] = True
                            stack.append((nx, ny))
                if len(pts) < 24:
                    for px, py in pts:
                        obs[py][px] = 0

        # Detect glowing teleport portals and stamp their archway footprint as hard type-6 hazards
        portals = cls._detect_portals_from_bytes(data)
        for p in portals:
            ax1, ay1, ax2, ay2 = p.arch_bbox
            for py in range(max(0, ay1), min(gh, ay2 + 1)):
                row = obs[py]
                for px in range(max(0, ax1), min(gw, ax2 + 1)):
                    row[px] = 6

        cx, cy = gw * 0.50, gh * 0.50
        sector_val = [0.0] * 8
        sector_tot = [0] * 8
        sector_types: List[set] = [set() for _ in range(8)]

        for y in range(y_min, y_max):
            row = obs[y]
            dy = y - cy
            for x in range(x_min, x_max):
                dx = x - cx
                dist = math.hypot(dx, dy)
                if dist < 6.5 or dist > 28.0:
                    continue
                ang = math.atan2(dy, dx)
                idx = int(round((ang + math.pi / 2.0) / (math.pi / 4.0))) % 8
                sector_tot[idx] += 1
                t = row[x]
                if t > 0:
                    w_close = 1.6 if dist <= 18.0 else 1.0
                    w_type = 3.5 if t == 6 else (2.8 if t in (1, 5) else 1.0)
                    sector_val[idx] += w_close * w_type
                    sector_types[idx].add(cls.TYPE_NAMES[t])

        scores = [sector_val[k] / max(1, sector_tot[k]) for k in range(8)]

        # Boost all compass sectors pointing closer to any visible portal (even beyond the 28-cell ring)
        for p in portals:
            if p.dist_edge > cls.PORTAL_NO_APPROACH_DIST:
                continue
            is_close = p.dist_edge <= cls.PORTAL_RETREAT_DIST
            dot_thr = 0.08 if is_close else 0.22
            min_score = 1.25 if is_close else 0.75
            for k, (_, ux, uy) in enumerate(_DIRECTIONS_8):
                if (ux * p.ux + uy * p.uy) > dot_thr:
                    if scores[k] < min_score:
                        scores[k] = min_score
                    sector_types[k].add("portal")

        return cls(obs, scores, sector_types, portals=portals)

    @staticmethod
    def direction_index(dx: float, dy: float) -> int:
        ang = math.atan2(dy, dx)
        return int(round((ang + math.pi / 2.0) / (math.pi / 4.0))) % 8

    def moves_toward_portal(self, dx: float, dy: float) -> bool:
        """Returns True if moving along (dx, dy) brings the player closer to any visible portal."""
        if not self.portals:
            return False
        mag = math.hypot(dx, dy)
        if mag < 1e-6:
            return False
        ux, uy = dx / mag, dy / mag
        for p in self.portals:
            if p.dist_edge > self.PORTAL_NO_APPROACH_DIST:
                continue
            dot = ux * p.ux + uy * p.uy
            thr = 0.08 if p.dist_edge <= self.PORTAL_RETREAT_DIST else 0.22
            if dot > thr:
                return True
        return False

    def is_near_portal(self, gx: float, gy: float, pad: float = 10.0) -> bool:
        """Returns True if grid point (gx, gy) lies inside or adjacent to a detected portal."""
        for p in self.portals:
            ax1, ay1, ax2, ay2 = p.arch_bbox
            if (ax1 - pad) <= gx <= (ax2 + pad) and (ay1 - pad) <= gy <= (ay2 + pad):
                return True
        return False

    def portal_blocked_indices(self) -> set:
        """Returns compass direction indices (0..7) that would move closer to a visible portal."""
        if not self.portals:
            return set()
        return {
            k
            for k, (_, ux, uy) in enumerate(_DIRECTIONS_8)
            if self.moves_toward_portal(ux, uy)
        }

    def blocked_indices(self, threshold: Optional[float] = None) -> set:
        thr = self.BLOCK_THRESHOLD if threshold is None else threshold
        blocked = {k for k, sc in enumerate(self.scores) if sc >= thr}
        if self.portals:
            blocked |= self.portal_blocked_indices()
        return blocked

    def best_safe_direction(self) -> Tuple[int, Tuple[str, ...], float, float]:
        """Returns the cleanest open compass direction (steering strictly away from any portal)."""
        def _cost(k: int) -> float:
            cost = self.scores[k] + 0.35 * (
                self.scores[(k - 1) % 8] + self.scores[(k + 1) % 8]
            )
            if self.portals:
                _, ux, uy = _DIRECTIONS_8[k]
                for p in self.portals:
                    if p.dist_edge > self.PORTAL_NO_APPROACH_DIST:
                        continue
                    dot = ux * p.ux + uy * p.uy
                    if dot > 0.0:
                        cost += 4.0 + 3.0 * dot
                    else:
                        cost += 0.6 * dot
            return cost

        best_k = min(range(8), key=_cost)
        keys, ux, uy = _DIRECTIONS_8[best_k]
        return best_k, keys, ux, uy

    def danger_labels(self) -> str:
        if self.portal_too_close:
            return "portal"
        found: set = set()
        for k, sc in enumerate(self.scores):
            if sc >= self.BLOCK_THRESHOLD:
                found |= self.sector_types[k]
        return ", ".join(sorted(found)) if found else "obstacle"

    def is_path_blocked(self, target_gx: float, target_gy: float) -> bool:
        """Checks if a portal, wall, wooden fence, tree, crystal, or ice cliff blocks (target_gx, target_gy)."""
        gw, gh = self.GRID_W, self.GRID_H
        cx, cy = gw * 0.50, gh * 0.50
        dx, dy = target_gx - cx, target_gy - cy
        dist = math.hypot(dx, dy)
        if self.is_near_portal(target_gx, target_gy):
            return True
        if dist < 1.0:
            return False
        if self.moves_toward_portal(dx, dy):
            return True

        # Ray-sample every ~1 grid cell from player toward target so thin wooden fences are never jumped over
        ux, uy = dx / dist, dy / dist
        px, py = -uy, ux
        total_hits = 0
        barrier_hits = 0  # wooden fences, pine trees, fire braziers
        steps = max(8, int(round(dist)))
        for s in range(3, steps):
            t = s / float(steps)
            sx = cx + dx * t
            sy = cy + dy * t
            cell_t = 0
            for off in (0.0, -1.0, 1.0):
                gx = int(round(sx + px * off))
                gy = int(round(sy + py * off))
                if 0 <= gx < gw and 0 <= gy < gh and self.grid[gy][gx] > 0:
                    cell_t = self.grid[gy][gx]
                    break
            if cell_t == 6:
                return True
            if cell_t > 0:
                total_hits += 1
                if cell_t in (1, 2, 5):
                    barrier_hits += 1
                if barrier_hits >= 2 or total_hits >= 4:
                    return True

        sec = self.direction_index(dx, dy)
        if self.scores[sec] >= 0.65 and dist > 12.0:
            return True
        return False


class MonsterDetector:
    """
    World-agnostic monster locator using stationary frame-difference motion detection.

    Comparing two frames taken while the character is stationary naturally ignores
    static obstacles (rocks, walls, fences, floor tiles, UI) and works in every world.
    Filtering out pure-white AoE shockwaves and warm flickering fire braziers keeps
    target locks focused on real walking monsters.
    """

    GRID_W = 160
    GRID_H = 90
    # Playfield margins (excludes Shop/Index left, Egg/Pet right, horizon/sky top, hotbar bottom)
    X_MIN_RATIO = 0.15
    X_MAX_RATIO = 0.86
    Y_MIN_RATIO = 0.33
    Y_MIN_BIRDSEYE = 0.22  # Wider upper playfield when Smart Camera sets bird's-eye view
    Y_MAX_RATIO = 0.81
    PLAYER_EXCLUDE_R = 7.8  # grid cells (~8.7% of screen height)
    AOE_FLASH_R = 20.0      # outer radius ignored when estimating global camera scroll
    PIXEL_DIFF_THRESHOLD = 55
    VIEW_DIFF_THRESHOLD = 36  # Slightly finer threshold for subtle floor/snow camera movement checks
    MAX_GLOBAL_CHANGE = 0.11  # >11% outer non-flash change means the camera scrolled

    @classmethod
    def _downsample_bytes(cls, img: Image.Image) -> bytes:
        rgb = img.convert("RGB") if img.mode != "RGB" else img
        resample = getattr(Image, "Resampling", Image).BILINEAR
        return rgb.resize((cls.GRID_W, cls.GRID_H), resample).tobytes()

    @classmethod
    def frame_change_ratio(cls, img_a: Image.Image, img_b: Image.Image) -> float:
        """Returns fraction of playfield cells that changed between two frames (for stuck detection)."""
        gw, gh = cls.GRID_W, cls.GRID_H
        ab = cls._downsample_bytes(img_a)
        bb = cls._downsample_bytes(img_b)
        x_min, x_max = int(gw * cls.X_MIN_RATIO), int(gw * cls.X_MAX_RATIO)
        y_min, y_max = int(gh * cls.Y_MIN_RATIO), int(gh * cls.Y_MAX_RATIO)
        changed = 0
        total = max(1, (x_max - x_min) * (y_max - y_min))
        thr = cls.PIXEL_DIFF_THRESHOLD
        for y in range(y_min, y_max):
            off = y * gw * 3
            for x in range(x_min, x_max):
                i = off + x * 3
                if (
                    abs(ab[i] - bb[i])
                    + abs(ab[i + 1] - bb[i + 1])
                    + abs(ab[i + 2] - bb[i + 2])
                ) >= thr:
                    changed += 1
        return changed / total

    @classmethod
    def view_change_ratio_bytes(
        cls,
        ab: bytes,
        bb: bytes,
        y_min_ratio: Optional[float] = None,
    ) -> float:
        """
        Returns fraction of outer playfield cells (excluding the player center circle)
        that changed between two downsampled RGB frames, so melee animations around the
        character do not mask a frozen/wall-stuck camera view.
        """
        gw, gh = cls.GRID_W, cls.GRID_H
        x_min, x_max = int(gw * cls.X_MIN_RATIO), int(gw * cls.X_MAX_RATIO)
        y_min_r = cls.Y_MIN_BIRDSEYE if y_min_ratio is None else y_min_ratio
        y_min, y_max = int(gh * y_min_r), int(gh * cls.Y_MAX_RATIO)
        cx_g, cy_g = gw * 0.50, gh * 0.50
        excl_r2 = cls.PLAYER_EXCLUDE_R ** 2
        thr = cls.VIEW_DIFF_THRESHOLD
        changed = 0
        total = 0
        for y in range(y_min, y_max):
            off = y * gw * 3
            dy = y - cy_g
            dy2 = dy * dy
            for x in range(x_min, x_max):
                dx = x - cx_g
                if (dx * dx + dy2) < excl_r2:
                    continue
                total += 1
                i = off + x * 3
                if (
                    abs(ab[i] - bb[i])
                    + abs(ab[i + 1] - bb[i + 1])
                    + abs(ab[i + 2] - bb[i + 2])
                ) >= thr:
                    changed += 1
        return changed / max(1, total)

    @classmethod
    def view_change_ratio(
        cls,
        img_a: Image.Image,
        img_b: Image.Image,
        y_min_ratio: Optional[float] = None,
    ) -> float:
        """Returns fraction of outer playfield cells that changed between two images."""
        return cls.view_change_ratio_bytes(
            cls._downsample_bytes(img_a),
            cls._downsample_bytes(img_b),
            y_min_ratio=y_min_ratio,
        )

    @classmethod
    def analyze_view_occlusion(cls, img: Image.Image) -> Tuple[bool, str]:
        """
        Checks if a dark wall/pillar/foreground block is obstructing the camera view
        and returns `(is_blocked, open_direction)` where `open_direction` is `"left"` or `"right"`
        (the yaw rotation direction that swings the camera toward the brighter/more open arena).
        """
        gw, gh = cls.GRID_W, cls.GRID_H
        data = cls._downsample_bytes(img)
        x_min, x_max = int(gw * cls.X_MIN_RATIO), int(gw * cls.X_MAX_RATIO)
        x_mid = gw // 2
        y_min, y_max = int(gh * 0.24), int(gh * 0.80)
        y_fg = int(gh * 0.62)

        left_dark = 0
        left_tot = 0
        right_dark = 0
        right_tot = 0
        fg_dark = 0
        fg_tot = 0

        for y in range(y_min, y_max):
            off = y * gw * 3
            is_fg = y >= y_fg
            for x in range(x_min, x_max):
                i = off + x * 3
                r, g, b = data[i], data[i + 1], data[i + 2]
                is_wall_dark = (r + g + b) < 285 and (max(r, g, b) - min(r, g, b)) < 45
                if x < x_mid:
                    left_tot += 1
                    if is_wall_dark:
                        left_dark += 1
                else:
                    right_tot += 1
                    if is_wall_dark:
                        right_dark += 1
                if is_fg:
                    fg_tot += 1
                    if is_wall_dark:
                        fg_dark += 1

        left_r = left_dark / max(1, left_tot)
        right_r = right_dark / max(1, right_tot)
        fg_r = fg_dark / max(1, fg_tot)
        # If the right side is darker/blocked, rotate LEFT away from the wall (and vice versa)
        open_dir = "left" if right_r >= left_r else "right"
        blocked = (fg_r >= 0.42) or (max(left_r, right_r) >= 0.48) or ((left_r + right_r) * 0.5 >= 0.40)
        return blocked, open_dir

    @staticmethod
    def has_fire_near(img: Image.Image, bx: int, by: int) -> bool:
        """Detects orange/yellow fire braziers or lava bowls in the neighborhood around (bx, by)."""
        rgb = img.convert("RGB") if img.mode != "RGB" else img
        w, h = rgb.size
        r_px = int(h * 0.14)
        x1 = max(int(w * 0.13), bx - r_px)
        x2 = min(int(w * 0.87), bx + r_px)
        y1 = max(int(h * 0.08), by - r_px)
        y2 = min(int(h * 0.85), by + r_px)
        if x2 <= x1 or y2 <= y1:
            return False
        fire_cnt = 0
        step = max(2, h // 180)
        for y in range(y1, y2, step):
            for x in range(x1, x2, step):
                r, g, b = rgb.getpixel((x, y))
                if r >= 200 and g >= 95 and b <= 115 and (r - b) >= 95:
                    fire_cnt += 1
                    if fire_cnt >= 12:
                        return True
        return False

    @staticmethod
    def has_npc_sign_above(img: Image.Image, bx: int, by: int) -> bool:
        """
        Detects floating Roblox 3D NPC/station billboard labels directly above (bx, by),
        such as 'DRAGON FORGE', 'SNOWFLAKE EXCHANGE', or 'FROZEN ALTAR' (bold white/cyan
        text with dark outline spanning a compact horizontal strip).
        """
        rgb = img.convert("RGB") if img.mode != "RGB" else img
        w, h = rgb.size
        x1_base = max(int(w * 0.15), int(bx - 0.11 * w))
        x2 = min(int(w * 0.85), int(bx + 0.11 * w))
        y1 = max(int(h * 0.01), int(by - 0.28 * h))
        y2 = min(int(h * 0.82), int(by + 0.02 * h))
        if x2 <= x1_base or y2 <= y1:
            return False

        top_hud_y = int(h * 0.12)
        top_hud_x = int(w * 0.24)  # keep clear of top-left Roblox menu icons
        step_y = max(1, h // 450)
        step_x = max(1, w // 960)
        max_gap = max(3, int(w * 0.008))
        text_rows = 0

        for y in range(y1, y2, step_y):
            row_x1 = max(x1_base, top_hud_x) if y < top_hud_y else x1_base
            if x2 <= row_x1:
                continue
            edges = 0
            last_kind = 0
            last_x = -999
            first_edge_x = None
            last_edge_x = None
            for x in range(row_x1, x2, step_x):
                r, g, b = rgb.getpixel((x, y))
                if r >= 200 and g >= 210 and b >= 220 and (b - r) < 40:
                    kind = 1
                elif r <= 110 and g <= 125 and b <= 145 and (r - b) < 35:
                    kind = -1
                else:
                    kind = 0
                if kind != 0:
                    if last_kind != 0 and kind != last_kind and (x - last_x) <= max_gap:
                        edges += 1
                        if first_edge_x is None:
                            first_edge_x = x
                        last_edge_x = x
                    last_kind = kind
                    last_x = x
            if first_edge_x is not None and last_edge_x is not None:
                span = (last_edge_x - first_edge_x) / w
                if edges >= 12 and span >= 0.06:
                    text_rows += 1
                    if text_rows >= 3:
                        return True
        return False

    @classmethod
    def classify_non_monster(
        cls,
        img_a: Image.Image,
        img_b: Image.Image,
        bx: int,
        by: int,
    ) -> Optional[str]:
        """Returns a reason string if (bx, by) belongs to a fire brazier or NPC/station sign."""
        if cls.has_fire_near(img_b, bx, by) or cls.has_fire_near(img_a, bx, by):
            return "fire brazier"
        if cls.has_npc_sign_above(img_b, bx, by):
            return "NPC/station sign"
        return None

    @classmethod
    def find_nearest(
        cls,
        img_a: Image.Image,
        img_b: Image.Image,
        y_min_ratio: Optional[float] = None,
    ) -> Tuple[Optional[Tuple[float, float, float, int, Tuple[int, int]]], bool, float]:
        """
        Finds the nearest moving monster in `img_b` relative to `img_a`, filtering out
        fire braziers, floating NPC/shop signs (Dragon Forge, Snowflake Exchange, etc.),
        white AoE flashes, and static obstacles.

        Returns `(target, camera_moved, global_change_ratio)` where `target` is
        `(dx_norm, dy_norm, dist_norm, blob_cells, (screen_x, screen_y))` or `None`.
        """
        target, cam_moved, global_ratio, _, _ = cls.scan_frame(
            img_a, img_b, y_min_ratio=y_min_ratio
        )
        return target, cam_moved, global_ratio

    @classmethod
    def scan_frame(
        cls,
        img_a: Image.Image,
        img_b: Image.Image,
        y_min_ratio: Optional[float] = None,
    ) -> Tuple[
        Optional[Tuple[float, float, float, int, Tuple[int, int]]],
        bool,
        float,
        Optional[Tuple[float, float, str]],
        Optional[ObstacleMap],
    ]:
        """
        Full scan returning `(monster_target, camera_moved, global_change_ratio, close_hazard, obstacle_map)`.
        Filters out fire braziers, floating NPC/station signs, and targets sitting on/behind
        perimeter obstacles (wooden fences, brick walls, pine trees, ice crystals/cliffs).
        """
        w, h = img_b.size
        gw, gh = cls.GRID_W, cls.GRID_H
        ab = cls._downsample_bytes(img_a)
        bb = cls._downsample_bytes(img_b)

        x_min, x_max = int(gw * cls.X_MIN_RATIO), int(gw * cls.X_MAX_RATIO)
        y_min_r = cls.Y_MIN_RATIO if y_min_ratio is None else y_min_ratio
        y_min, y_max = int(gh * y_min_r), int(gh * cls.Y_MAX_RATIO)
        cx_g, cy_g = gw * 0.50, gh * 0.50
        excl_r2 = cls.PLAYER_EXCLUDE_R ** 2
        aoe_r2 = cls.AOE_FLASH_R ** 2
        thr = cls.PIXEL_DIFF_THRESHOLD

        mask = [[False] * gw for _ in range(gh)]
        outer_changed = 0
        outer_total = 0

        for y in range(y_min, y_max):
            off = y * gw * 3
            dy_p = y - cy_g
            dy_p2 = dy_p * dy_p
            for x in range(x_min, x_max):
                i = off + x * 3
                ra, ga, ba = ab[i], ab[i + 1], ab[i + 2]
                rb, gb, bb_v = bb[i], bb[i + 1], bb[i + 2]
                dx_p = x - cx_g
                dist2 = dx_p * dx_p + dy_p2
                is_outer = dist2 >= aoe_r2
                if is_outer:
                    outer_total += 1
                if (abs(ra - rb) + abs(ga - gb) + abs(ba - bb_v)) < thr:
                    continue
                # Ignore pure-white shockwaves when counting camera scroll so Switch Hit AoE never blocks scanning
                if is_outer and (rb + gb + bb_v) <= 585 and (ra + ga + ba) <= 585:
                    outer_changed += 1
                if dist2 < excl_r2:
                    continue
                # Lock onto solid/textured entity body in Frame B (ignore snow trails & white AoE flashes)
                if (rb + gb + bb_v) > 555:
                    continue
                # Ignore flickering warm orange/yellow fire flames in either frame
                if (rb > 165 and (rb - bb_v) > 55) or (ra > 165 and (ra - ba) > 55):
                    continue
                mask[y][x] = True

        global_ratio = outer_changed / max(1, outer_total)
        if global_ratio > cls.MAX_GLOBAL_CHANGE:
            return None, True, global_ratio, None, None

        # Connected components with ±2 cell merge radius so monster limbs group cleanly
        visited = [[False] * gw for _ in range(gh)]
        blobs: List[Tuple[float, float, float, int, Tuple[int, int]]] = []
        for y in range(y_min, y_max):
            for x in range(x_min, x_max):
                if not mask[y][x] or visited[y][x]:
                    continue
                stack = [(x, y)]
                visited[y][x] = True
                sum_x = 0
                sum_y = 0
                cnt = 0
                while stack:
                    px, py = stack.pop()
                    sum_x += px
                    sum_y += py
                    cnt += 1
                    ny1 = max(y_min, py - 2)
                    ny2 = min(y_max, py + 3)
                    nx1 = max(x_min, px - 2)
                    nx2 = min(x_max, px + 3)
                    for ny in range(ny1, ny2):
                        row_m = mask[ny]
                        row_v = visited[ny]
                        for nx in range(nx1, nx2):
                            if row_m[nx] and not row_v[nx]:
                                row_v[nx] = True
                                stack.append((nx, ny))
                if 3 <= cnt <= 220:
                    mx = sum_x / cnt
                    my = sum_y / cnt
                    dx_norm = (mx - cx_g) / gh
                    dy_norm = (my - cy_g) / gh
                    dist_norm = math.hypot(dx_norm, dy_norm)
                    sx = int(round(mx * w / gw))
                    sy = int(round(my * h / gh))
                    blobs.append((dist_norm, dx_norm, dy_norm, cnt, (sx, sy), mx, my))

        omap = ObstacleMap.build(img_b)
        close_hazard: Optional[Tuple[float, float, str]] = None
        if blobs:
            blobs.sort(key=lambda item: item[0])
            for dist_norm, dx_norm, dy_norm, cnt, (sx, sy), mx, my in blobs:
                if omap.is_near_portal(mx, my) or omap.moves_toward_portal(dx_norm, dy_norm):
                    continue
                reason = cls.classify_non_monster(img_a, img_b, sx, sy)
                if reason is not None:
                    if close_hazard is None and dist_norm < 0.32:
                        close_hazard = (dx_norm, dy_norm, reason)
                    continue
                if omap.is_path_blocked(mx, my):
                    continue
                return (
                    (dx_norm, dy_norm, dist_norm, cnt, (sx, sy)),
                    False,
                    global_ratio,
                    close_hazard,
                    omap,
                )

        # Even if no motion blob matched, check if player is standing right under a brazier or NPC sign
        if close_hazard is None:
            px_c, py_c = w // 2, int(h * 0.42)
            center_reason = cls.classify_non_monster(img_a, img_b, px_c, py_c)
            if center_reason is not None:
                close_hazard = (0.0, -0.15, center_reason)

        return None, False, global_ratio, close_hazard, omap


def vector_to_wasd(dx: float, dy: float) -> Tuple[Tuple[str, ...], float, float]:
    """Converts a screen-space direction vector (dx, dy) into 8-way WASD keys and unit vector."""
    if dx == 0.0 and dy == 0.0:
        return ("W",), 0.0, -1.0
    keys: List[str] = []
    adx, ady = abs(dx), abs(dy)
    tan_22_5 = 0.4142
    if dy < 0 and ady > tan_22_5 * adx:
        keys.append("W")
    elif dy > 0 and ady > tan_22_5 * adx:
        keys.append("S")
    if dx < 0 and adx > tan_22_5 * ady:
        keys.append("A")
    elif dx > 0 and adx > tan_22_5 * ady:
        keys.append("D")
    if not keys:
        keys.append("D" if dx >= 0 else "A")
    key_tuple = tuple(keys)
    for d_keys, ux, uy in _DIRECTIONS_8:
        if d_keys == key_tuple:
            return d_keys, ux, uy
    mag = math.hypot(dx, dy) or 1.0
    return key_tuple, dx / mag, dy / mag


class WallStuckHelper:
    """
    Auto Monster wall-stuck recovery helper.

    Never holds `S` solely because no monster was seen while moving/roaming normally.
    Triggers a stuck check only when there is real stuck evidence for >= `timeout_sec`
    (default 5.0s):
      1) The camera/playfield view has stayed frozen/unchanged for >= `timeout_sec`; OR
      2) Character WASD movement steps failed repeatedly (`failed_walk_streak >= 2`)
         with no real movement progress for >= `timeout_sec`; OR
      3) The camera view remained continuously wall-occluded or unsettled for >= `timeout_sec`.

    Before holding `S` (`1000ms`), Auto Monster always tests moving the camera first
    (`rotate_camera`) to confirm whether it is truly stuck. If the camera moves freely
    into an open view and character walks are not failing, Hold `S` is skipped and the
    new view is scanned instead. If real stuck is confirmed, it holds `S` (`1000ms`) and
    verifies movement (with directional fallbacks if `S` itself is blocked).
    """

    VIEW_MOVED_THRESHOLD = 0.075
    CAMERA_CHECK_MOVED_THRESHOLD = 0.08
    ESCAPE_MOVED_THRESHOLD = 0.085
    MAX_BURST_ATTEMPTS = 4

    def __init__(
        self,
        timeout_sec: float = 5.0,
        hold_ms: int = 1000,
        now: Optional[float] = None,
    ):
        self.timeout_sec = max(1.0, float(timeout_sec))
        self.hold_ms = max(600, min(5000, int(hold_ms)))
        t = time.monotonic() if now is None else float(now)
        self.view_stuck_since: float = t
        self.walk_stuck_since: float = t
        self.failed_walk_streak: int = 0
        self.occluded_since: Optional[float] = None
        self.cam_unsettled_since: Optional[float] = None
        self._anchor_bytes: Optional[bytes] = None
        self.consecutive_escapes: int = 0
        self._diag_toggle: int = 0
        self._cam_check_toggle: int = 0

    def observe_frame(
        self,
        img: Image.Image,
        now: Optional[float] = None,
        y_min_ratio: Optional[float] = None,
    ) -> float:
        """Measures view change from the anchor frame without resetting on a single-frame flash."""
        t = time.monotonic() if now is None else float(now)
        cur_bytes = MonsterDetector._downsample_bytes(img)
        if self._anchor_bytes is None:
            self._anchor_bytes = cur_bytes
            self.view_stuck_since = t
            return 0.0
        return MonsterDetector.view_change_ratio_bytes(
            self._anchor_bytes, cur_bytes, y_min_ratio=y_min_ratio
        )

    def observe_pair(
        self,
        img1: Image.Image,
        img2: Image.Image,
        now: Optional[float] = None,
        y_min_ratio: Optional[float] = None,
    ) -> Tuple[float, float]:
        """
        Compares both frames of a scan pair against the anchor frame.
        Resets the stuck-view timer only when BOTH frames moved away from the anchor,
        preventing single-frame weapon AoE flashes from masking a stuck camera.
        """
        t = time.monotonic() if now is None else float(now)
        b1 = MonsterDetector._downsample_bytes(img1)
        b2 = MonsterDetector._downsample_bytes(img2)
        if self._anchor_bytes is None:
            self._anchor_bytes = b2
            self.view_stuck_since = t
            return 0.0, 0.0
        c1 = MonsterDetector.view_change_ratio_bytes(
            self._anchor_bytes, b1, y_min_ratio=y_min_ratio
        )
        c2 = MonsterDetector.view_change_ratio_bytes(
            self._anchor_bytes, b2, y_min_ratio=y_min_ratio
        )
        if min(c1, c2) >= self.VIEW_MOVED_THRESHOLD:
            self._anchor_bytes = b2
            self.view_stuck_since = t
        return c1, c2

    def observe_occlusion(self, is_occluded: bool, now: Optional[float] = None):
        """Tracks continuous wall/foreground occlusion duration."""
        t = time.monotonic() if now is None else float(now)
        if is_occluded:
            if self.occluded_since is None:
                self.occluded_since = t
        else:
            self.occluded_since = None

    def observe_camera_settled(self, settled: bool, now: Optional[float] = None):
        """Tracks if camera-scroll (`cam_moved=True`) gets stuck continuously unsettled."""
        t = time.monotonic() if now is None else float(now)
        if settled:
            self.cam_unsettled_since = None
        elif self.cam_unsettled_since is None:
            self.cam_unsettled_since = t

    def record_walk_result(self, moved: bool, now: Optional[float] = None):
        """Records whether a WASD movement step (chase, roam, or avoidance) actually moved."""
        t = time.monotonic() if now is None else float(now)
        if moved:
            self.failed_walk_streak = 0
            self.walk_stuck_since = t
        else:
            self.failed_walk_streak += 1

    def mark_chase_succeeded(self, now: Optional[float] = None):
        """Called once a monster chase visibly moved the player (clears escape escalation)."""
        t = time.monotonic() if now is None else float(now)
        self.failed_walk_streak = 0
        self.walk_stuck_since = t
        self.occluded_since = None
        self.cam_unsettled_since = None
        self.consecutive_escapes = 0

    def check_trigger(
        self,
        now: Optional[float] = None,
        current_view_change: Optional[float] = None,
    ) -> Optional[str]:
        """Returns a human-readable trigger reason if a wall-stuck check is due, else None."""
        t = time.monotonic() if now is None else float(now)
        view_stuck_elapsed = max(0.0, t - self.view_stuck_since)
        walk_stuck_elapsed = max(0.0, t - self.walk_stuck_since)
        occ_elapsed = (
            max(0.0, t - self.occluded_since)
            if self.occluded_since is not None
            else 0.0
        )
        unsettled_elapsed = (
            max(0.0, t - self.cam_unsettled_since)
            if self.cam_unsettled_since is not None
            else 0.0
        )

        camera_stuck_due = (view_stuck_elapsed >= self.timeout_sec) and (
            current_view_change is None
            or current_view_change < self.VIEW_MOVED_THRESHOLD
        )
        walk_blocked_due = (
            self.failed_walk_streak >= 2
            and walk_stuck_elapsed >= self.timeout_sec
        )
        occluded_due = occ_elapsed >= self.timeout_sec
        unsettled_due = unsettled_elapsed >= self.timeout_sec

        reasons: List[str] = []
        if camera_stuck_due:
            reasons.append(f"camera stuck {view_stuck_elapsed:.1f}s")
        if walk_blocked_due:
            reasons.append(
                f"movement blocked {self.failed_walk_streak}x ({walk_stuck_elapsed:.1f}s)"
            )
        if occluded_due:
            reasons.append(f"view occluded {occ_elapsed:.1f}s")
        if unsettled_due:
            reasons.append(f"camera unsettled {unsettled_elapsed:.1f}s")
        return " & ".join(reasons) if reasons else None

    def next_camera_check_direction(self, preferred: Optional[str] = None) -> str:
        """Picks camera rotation direction for the pre-Hold-S real-stuck verification check."""
        self._cam_check_toggle += 1
        if preferred in ("left", "right"):
            return preferred
        return "left" if (self._cam_check_toggle % 2 == 1) else "right"

    def build_escape_plan(
        self, omap: Optional[ObstacleMap] = None
    ) -> List[Tuple[Tuple[str, ...], float, float, int]]:
        """
        Builds the ordered no-monster / wall-stuck recovery sequence `(keys, ux, uy, dur_ms)`:
          1. `S`     (straight move back)
          2. `S + A` (if still stuck / no monster seen)
          3. `S + D` (if still stuck / no monster seen)
          4. `W`     (if still stuck / no monster seen after S, S+A, S+D)
        """
        move_s = (_DIRECTIONS_8[4][0], _DIRECTIONS_8[4][1], _DIRECTIONS_8[4][2], self.hold_ms)
        move_sa = (_DIRECTIONS_8[5][0], _DIRECTIONS_8[5][1], _DIRECTIONS_8[5][2], self.hold_ms)
        move_sd = (_DIRECTIONS_8[3][0], _DIRECTIONS_8[3][1], _DIRECTIONS_8[3][2], self.hold_ms)
        move_w = (_DIRECTIONS_8[0][0], _DIRECTIONS_8[0][1], _DIRECTIONS_8[0][2], self.hold_ms)
        return [move_s, move_sa, move_sd, move_w]

    def mark_camera_free(
        self,
        post_img: Optional[Image.Image] = None,
        now: Optional[float] = None,
    ):
        """Called when the pre-Hold-S camera check moved freely (not really stuck)."""
        t = time.monotonic() if now is None else float(now)
        self.view_stuck_since = t
        self.occluded_since = None
        self.cam_unsettled_since = None
        self._anchor_bytes = (
            MonsterDetector._downsample_bytes(post_img)
            if post_img is not None
            else None
        )

    def finish_escape(
        self,
        post_img: Optional[Image.Image] = None,
        now: Optional[float] = None,
    ):
        """Resets timers and anchors the post-escape view after a recovery maneuver."""
        t = time.monotonic() if now is None else float(now)
        self.view_stuck_since = t
        self.walk_stuck_since = t
        self.failed_walk_streak = 0
        self.occluded_since = None
        self.cam_unsettled_since = None
        self._anchor_bytes = (
            MonsterDetector._downsample_bytes(post_img)
            if post_img is not None
            else None
        )
        self.consecutive_escapes += 1


@dataclass
class SwitchHitConfig:
    # Slots to cycle through, in hotbar order. Slot "2" is skipped by default.
    slots: List[str] = field(
        default_factory=lambda: ["1", "3", "4", "5", "6", "7", "8", "9", "0"]
    )
    switch_delay_ms: int = 200
    auto_detect_hotbar: bool = True
    input_method: str = "tap"  # "tap" = touch the hotbar slot (recommended for Roblox Android)
    # Manual fallback hotbar slot centers (calibrated for 10 slots on 1600x900)
    slot1_x: int = 362
    slot0_x: int = 1238
    hotbar_y: int = 848
    # Optional Auto Move settings (off by default)
    move_mode: str = MOVE_MODE_OFF  # "off" | "auto_monster" | "random"
    move_step_ms: int = 350
    move_pause_ms: int = 400
    smart_camera: bool = True  # Auto bird's-eye overview & camera sweep in Auto Monster mode
    # Auto Monster wall-stuck recovery helper (tests camera movement first before holding S 1000ms)
    wall_stuck_timeout_sec: float = 5.0
    wall_escape_hold_ms: int = 1000

    def slot_xy(self, slot: str) -> Tuple[int, int]:
        pos = HOTBAR_SLOTS.index(slot)
        step = (self.slot0_x - self.slot1_x) / 9.0
        return int(round(self.slot1_x + pos * step)), int(self.hotbar_y)


class SwitchHitBot(FishingBot):
    """
    Loops through the selected hotbar slots (e.g. 1,3,4..9,0) forever at the chosen speed,
    with optional concurrent Auto Monster tracking or tethered Random Move patrol.
    """

    LOG_TAG = "SWITCH HIT"
    FARM_NAME = "Switch Hit"
    MODE = "switch_hit"

    @staticmethod
    def _resolve_tap_targets(
        cfg: SwitchHitConfig,
        slots: List[str],
        detected: Optional[Tuple[int, List[Tuple[int, int]]]],
    ) -> Tuple[List[Tuple[int, int]], str]:
        """Maps enabled slots to screen (x, y) tap coordinates."""
        if detected is not None:
            n_boxes, boxes = detected
            if n_boxes == len(HOTBAR_SLOTS):
                # Full 10-slot hotbar: map directly by slot index (so skipping '2' skips box #2)
                targets = [boxes[HOTBAR_SLOTS.index(s)] for s in slots]
                return targets, f"Auto-detected {n_boxes} slots (using {len(targets)} selected)"
            if n_boxes == len(slots):
                # e.g. user removed slot 2 in-game so 9 boxes are visible matching 9 enabled slots
                return boxes, f"Auto-detected {n_boxes} visible slots (matched all {n_boxes})"
            if n_boxes < len(slots):
                return boxes, f"Auto-detected {n_boxes} visible slots (tapping all {n_boxes})"
            # n_boxes > len(slots) and < 10: skip indices that are disabled if in range
            selected_idx = [HOTBAR_SLOTS.index(s) for s in slots if HOTBAR_SLOTS.index(s) < n_boxes]
            targets = [boxes[i] for i in selected_idx] if selected_idx else boxes
            return targets, f"Auto-detected {n_boxes} slots (tapping {len(targets)})"

        targets = [cfg.slot_xy(s) for s in slots]
        return targets, f"Manual X={cfg.slot1_x}..{cfg.slot0_x}, Y={cfg.hotbar_y}"

    @staticmethod
    def _build_cycle_script(
        cfg: SwitchHitConfig,
        slots: List[str],
        tap_targets: Optional[List[Tuple[int, int]]] = None,
    ) -> str:
        """
        Builds a sequential ADB shell script for one full hotbar cycle.

        Taps are always sent sequentially (never overlapped with `&`), because
        overlapping `input tap` calls collide in Android's InputDispatcher and get
        dropped by Roblox.
        """
        delay_sec = max(0, cfg.switch_delay_ms) / 1000.0
        parts: List[str] = []
        if cfg.input_method == "key":
            for slot in slots:
                parts.append(f"input keyevent {SLOT_KEYCODES[slot]};")
                if delay_sec > 0:
                    parts.append(f"sleep {delay_sec:.3f} 2>/dev/null || true;")
        else:
            coords = tap_targets if tap_targets is not None else [cfg.slot_xy(s) for s in slots]
            for x, y in coords:
                parts.append(f"input tap {int(x)} {int(y)};")
                if delay_sec > 0:
                    parts.append(f"sleep {delay_sec:.3f} 2>/dev/null || true;")
        return " ".join(parts)

    @staticmethod
    def _pick_patrol_step(
        est_x: float,
        est_y: float,
        base_step_ms: int,
        last_dir_idx: Optional[int],
        blocked_dirs: Optional[set] = None,
    ) -> Tuple[int, Tuple[str, ...], float, float, int]:
        """
        Picks a smooth tethered patrol step around the starting point (0, 0),
        avoiding any directions listed in `blocked_dirs` (fences, walls, trees, crystals).
        """
        blocked = blocked_dirs or set()
        open_dirs = [i for i in range(len(_DIRECTIONS_8)) if i not in blocked]
        if not open_dirs:
            open_dirs = list(range(len(_DIRECTIONS_8)))

        max_radius = max(700.0, base_step_ms * 3.0)
        dist = math.hypot(est_x, est_y)
        if dist > max_radius:
            angle = math.atan2(-est_y, -est_x) + random.uniform(-0.75, 0.75)
            hx, hy = math.cos(angle), math.sin(angle)
            # Pick the open direction best aligned with returning home
            dir_idx = max(
                open_dirs,
                key=lambda i: _DIRECTIONS_8[i][1] * hx + _DIRECTIONS_8[i][2] * hy,
            )
            keys, ux, uy = _DIRECTIONS_8[dir_idx]
        else:
            candidates = list(open_dirs)
            if last_dir_idx is not None and len(candidates) > 1:
                opp = (last_dir_idx + 4) % len(_DIRECTIONS_8)
                if opp in candidates:
                    candidates.remove(opp)
            dir_idx = random.choice(candidates)
            keys, ux, uy = _DIRECTIONS_8[dir_idx]

        dur_ms = int(round(base_step_ms * random.uniform(0.75, 1.25)))
        dur_ms = max(120, min(2000, dur_ms))
        return dir_idx, keys, ux, uy, dur_ms

    def _execute_wall_escape(
        self,
        index: int,
        wall_helper: WallStuckHelper,
        reason: str,
        pre_img: Image.Image,
        omap: Optional[ObstacleMap],
        use_smart_cam: bool,
        scan_y_min: Optional[float],
        stop_event: threading.Event,
        tag: str,
    ) -> Tuple[bool, bool, float, float, Tuple[float, float]]:
        """
        First verifies whether the character is truly stuck by attempting to move the camera
        (`rotate_camera`) and checking whether the view responds freely.
          - If the camera moves freely into a non-occluded view and character walks have not
            repeatedly failed, skips Hold `S` and resumes scanning the new camera view.
          - Otherwise confirms real stuck and holds `S` (`1000ms` default) to pull back out
            of the wall/tree/corner, with post-move verification and directional fallbacks
            if `S` itself is blocked.

        Returns `(ok_not_stopped, did_hold_escape, delta_x, delta_y, last_unit)`.
        """
        # Step 1: Always test moving the camera FIRST before holding S!
        _, occ_open_dir = MonsterDetector.analyze_view_occlusion(pre_img)
        check_dir = wall_helper.next_camera_check_direction(occ_open_dir)
        self.on_log(
            f"{tag} Wall-stuck check ({reason}) — testing camera movement ({check_dir}) first..."
        )
        pre_cam_bytes = MonsterDetector._downsample_bytes(pre_img)
        ok_rot, _ = self.controller.rotate_camera(
            index, check_dir, duration_ms=420, stop_event=stop_event
        )
        if stop_event.is_set():
            return False, False, 0.0, 0.0, (0.0, 1.0)
        if not self._sleep_interruptible(stop_event, 0.18, step_sec=0.05):
            return False, False, 0.0, 0.0, (0.0, 1.0)

        ok_chk, after_cam_img, _ = self.controller.capture_pil_image(index)
        if stop_event.is_set():
            return False, False, 0.0, 0.0, (0.0, 1.0)

        cam_delta = 0.0
        still_occluded = False
        if ok_chk and after_cam_img is not None:
            after_cam_bytes = MonsterDetector._downsample_bytes(after_cam_img)
            cam_delta = MonsterDetector.view_change_ratio_bytes(
                pre_cam_bytes, after_cam_bytes, y_min_ratio=scan_y_min
            )
            still_occluded, _ = MonsterDetector.analyze_view_occlusion(after_cam_img)

            # Camera moved freely + open view + walks not repeatedly blocked => NOT really stuck
            if (
                ok_rot
                and cam_delta >= WallStuckHelper.CAMERA_CHECK_MOVED_THRESHOLD
                and not still_occluded
                and wall_helper.failed_walk_streak < 2
            ):
                self.on_log(
                    f"{tag} Wall-stuck check: camera moved ({cam_delta * 100:.0f}%) — not stuck, scanning new view (skipped Hold S)."
                )
                wall_helper.mark_camera_free(post_img=after_cam_img)
                if not self._sleep_interruptible(stop_event, 0.18, step_sec=0.05):
                    return False, False, 0.0, 0.0, (0.0, 1.0)
                return True, False, 0.0, 0.0, (0.0, 1.0)

            pre_img = after_cam_img
            omap = ObstacleMap.build(after_cam_img)

        if not ok_rot or cam_delta < WallStuckHelper.CAMERA_CHECK_MOVED_THRESHOLD:
            confirm_detail = f"camera could not move ({cam_delta * 100:.0f}% change)"
        elif still_occluded:
            confirm_detail = "view still occluded after camera move"
        else:
            confirm_detail = f"character movement blocked {wall_helper.failed_walk_streak}x"

        # Step 2: Confirmed real stuck -> full no-monster recovery sequence: S -> S+A -> S+D -> W
        # Stops early as soon as a valid monster is spotted, and skips any step that moves closer to a portal.
        plan = wall_helper.build_escape_plan(omap)
        cur_omap: Optional[ObstacleMap] = omap
        dx_total = 0.0
        dy_total = 0.0
        last_unit = (0.0, 1.0)
        ref_bytes = MonsterDetector._downsample_bytes(pre_img)
        post_img: Optional[Image.Image] = None
        any_moved = False
        monster_spotted = False
        logged_clear = False
        tried_labels: List[str] = []

        for keys, ux, uy, dur_ms in plan:
            step_label = "+".join(keys)
            if cur_omap is not None and cur_omap.moves_toward_portal(ux, uy):
                self.on_log(
                    f"{tag} Wall-stuck helper: skipping {step_label} (portal in that direction — will not move closer)."
                )
                continue

            if not tried_labels:
                self.on_log(
                    f"{tag} Wall-stuck confirmed ({confirm_detail}) — holding long move {step_label} ({dur_ms}ms)."
                )
            else:
                prev_label = tried_labels[-1]
                self.on_log(
                    f"{tag} Wall-stuck helper: still stuck / no monster after {prev_label} — trying {step_label} ({dur_ms}ms)."
                )
            tried_labels.append(step_label)

            ok_m, msg_m = self.controller.hold_movement_keys(
                index, list(keys), dur_ms, stop_event=stop_event
            )
            if stop_event.is_set():
                return False, True, dx_total, dy_total, last_unit
            if ok_m:
                dx_total += ux * dur_ms
                dy_total += uy * dur_ms
                last_unit = (ux, uy)
            else:
                self.on_log(f"{tag} [WARN] Wall-stuck helper move failed: {msg_m}")
                break

            # Brief settle so Roblox camera finishes pulling back before scanning for monsters
            if not self._sleep_interruptible(stop_event, 0.20, step_sec=0.05):
                return False, True, dx_total, dy_total, last_unit

            ok_p1, img_p1, _ = self.controller.capture_pil_image(index)
            if stop_event.is_set():
                return False, True, dx_total, dy_total, last_unit
            if not ok_p1 or img_p1 is None:
                any_moved = True
                break

            post_img = img_p1
            cur_bytes = MonsterDetector._downsample_bytes(img_p1)
            moved_r = MonsterDetector.view_change_ratio_bytes(
                ref_bytes, cur_bytes, y_min_ratio=scan_y_min
            )
            if moved_r >= WallStuckHelper.ESCAPE_MOVED_THRESHOLD:
                any_moved = True
            ref_bytes = cur_bytes

            # Quick 2-frame monster check so we stop immediately once a monster is visible
            if not self._sleep_interruptible(stop_event, 0.25, step_sec=0.05):
                return False, True, dx_total, dy_total, last_unit
            ok_p2, img_p2, _ = self.controller.capture_pil_image(index)
            if stop_event.is_set():
                return False, True, dx_total, dy_total, last_unit
            if ok_p2 and img_p2 is not None:
                post_img = img_p2
                cur_bytes2 = MonsterDetector._downsample_bytes(img_p2)
                moved_r = max(
                    moved_r,
                    MonsterDetector.view_change_ratio_bytes(
                        ref_bytes, cur_bytes2, y_min_ratio=scan_y_min
                    ),
                )
                ref_bytes = cur_bytes2
                tgt_chk, cam_m_chk, _, _, omap_chk = MonsterDetector.scan_frame(
                    img_p1, img_p2, y_min_ratio=scan_y_min
                )
                if cam_m_chk:
                    # Camera still settling; take one quick follow-up frame
                    if not self._sleep_interruptible(stop_event, 0.18, step_sec=0.05):
                        return False, True, dx_total, dy_total, last_unit
                    ok_p3, img_p3, _ = self.controller.capture_pil_image(index)
                    if stop_event.is_set():
                        return False, True, dx_total, dy_total, last_unit
                    if ok_p3 and img_p3 is not None:
                        post_img = img_p3
                        tgt_chk, _, _, _, omap_chk = MonsterDetector.scan_frame(
                            img_p2, img_p3, y_min_ratio=scan_y_min
                        )
                cur_omap = omap_chk if omap_chk is not None else ObstacleMap.build(post_img)
                occ_post, _ = MonsterDetector.analyze_view_occlusion(post_img)
                if tgt_chk is not None and not occ_post:
                    monster_spotted = True
                    any_moved = True
                    logged_clear = True
                    self.on_log(
                        f"{tag} Wall-stuck helper: cleared wall via {step_label} ({moved_r * 100:.0f}% view change, monster spotted)."
                    )
                    break
            else:
                cur_omap = ObstacleMap.build(post_img)

        broke_free = monster_spotted or any_moved
        if use_smart_cam and not stop_event.is_set():
            self.controller.zoom_camera(
                index, "out", duration_ms=280, stop_event=stop_event
            )
            if stop_event.is_set():
                return False, True, dx_total, dy_total, last_unit
            need_rot = not broke_free
            open_dir = "right"
            if post_img is not None:
                occ, open_dir = MonsterDetector.analyze_view_occlusion(post_img)
                need_rot = need_rot or occ
            if need_rot:
                self.controller.rotate_camera(
                    index, open_dir, duration_ms=460, stop_event=stop_event
                )
                if stop_event.is_set():
                    return False, True, dx_total, dy_total, last_unit
                ok_p2, img_after_cam, _ = self.controller.capture_pil_image(index)
                if stop_event.is_set():
                    return False, True, dx_total, dy_total, last_unit
                if ok_p2 and img_after_cam is not None:
                    post_img = img_after_cam

        wall_helper.finish_escape(post_img=post_img)
        if not logged_clear:
            seq_label = " → ".join(tried_labels) if tried_labels else "S → S+A → S+D → W"
            if any_moved:
                self.on_log(
                    f"{tag} Wall-stuck helper: finished {seq_label} recovery (view moved); resuming scan."
                )
            elif tried_labels:
                self.on_log(
                    f"{tag} Wall-stuck helper: finished {seq_label} recovery (view unchanged); resuming scan."
                )
            else:
                self.on_log(
                    f"{tag} Wall-stuck helper: all recovery steps skipped to avoid portal; resuming scan."
                )
        if not self._sleep_interruptible(stop_event, 0.22, step_sec=0.05):
            return False, True, dx_total, dy_total, last_unit
        return True, True, dx_total, dy_total, last_unit

    def _run_movement_loop(
        self,
        index: int,
        cfg: SwitchHitConfig,
        stop_event: threading.Event,
        tag: str,
    ):
        """
        Companion thread for optional Auto Monster / Random Move.

        Uses evdev WASD keys (never touching the touchscreen) so hotbar Switch Hit
        taps keep firing nonstop at full speed in parallel.
        """
        mode = cfg.move_mode
        base_step = max(120, min(2000, int(cfg.move_step_ms)))
        pause_sec = max(0.0, min(60.0, cfg.move_pause_ms / 1000.0))

        est_x = 0.0
        est_y = 0.0
        last_dir_idx: Optional[int] = None
        last_unit = (0.0, -1.0)
        miss_scans = 0
        stuck_count = 0
        same_zone_chases = 0
        pre_move_frame: Optional[Image.Image] = None
        pre_walk_frame: Optional[Image.Image] = None
        last_move_was_chase = False
        move_count = 0
        sweep_dir = "right"
        use_smart_cam = (mode == MOVE_MODE_AUTO_MONSTER) and bool(cfg.smart_camera)
        scan_y_min = MonsterDetector.Y_MIN_BIRDSEYE if use_smart_cam else None

        dev = self.controller.detect_keyboard_device(index, use_cache=True, stop_event=stop_event)
        if stop_event.is_set():
            return
        if dev:
            self.on_log(f"{tag} Move engine ready ({mode}, device={dev}).")
        else:
            self.on_log(f"{tag} Move engine ready ({mode}, keycombination fallback).")

        wall_helper = WallStuckHelper(
            timeout_sec=cfg.wall_stuck_timeout_sec,
            hold_ms=cfg.wall_escape_hold_ms,
        )

        try:
            while not stop_event.is_set():
                if mode == MOVE_MODE_RANDOM:
                    # Check surrounding obstacles & portals so Random Move never walks into fences, walls, trees, crystals, or portals
                    blocked_dirs: set = set()
                    escape_step = None
                    omap_r: Optional[ObstacleMap] = None
                    ok_r, img_r, _ = self.controller.capture_pil_image(index)
                    if stop_event.is_set():
                        break
                    if ok_r and img_r is not None:
                        omap_r = ObstacleMap.build(img_r)
                        blocked_dirs = omap_r.blocked_indices(0.30)
                        if omap_r.too_close:
                            e_idx, e_keys, eux, euy = omap_r.best_safe_direction()
                            e_dur = (
                                max(550, int(base_step * 1.5))
                                if omap_r.portal_too_close
                                else max(400, int(base_step * 1.2))
                            )
                            escape_step = (e_idx, e_keys, eux, euy, e_dur, omap_r.danger_labels())

                    if escape_step is not None:
                        dir_idx, keys, ux, uy, dur_ms, d_lbl = escape_step
                        self.on_log(
                            f"{tag} Near {d_lbl} — steering clear {'+'.join(keys)} ({dur_ms}ms)."
                        )
                    else:
                        dir_idx, keys, ux, uy, dur_ms = self._pick_patrol_step(
                            est_x, est_y, base_step, last_dir_idx, blocked_dirs=blocked_dirs
                        )
                        if omap_r is not None and omap_r.moves_toward_portal(ux, uy):
                            dir_idx, keys, ux, uy = omap_r.best_safe_direction()
                    last_dir_idx = dir_idx
                    ok_m, msg_m = self.controller.hold_movement_keys(
                        index, list(keys), dur_ms, stop_event=stop_event
                    )
                    if stop_event.is_set():
                        break
                    if ok_m:
                        est_x += ux * dur_ms
                        est_y += uy * dur_ms
                        move_count += 1
                        if escape_step is None and (move_count == 1 or move_count % 20 == 0):
                            self.on_log(f"{tag} Random patrol step #{move_count}: {'+'.join(keys)} ({dur_ms}ms)")
                    else:
                        self.on_log(f"{tag} [WARN] {msg_m}")
                        if not self._sleep_interruptible(stop_event, 1.0):
                            break
                        continue

                    wait_s = pause_sec if pause_sec > 0 else 0.05
                    if not self._sleep_interruptible(stop_event, wait_s):
                        break
                    continue

                # ==================== AUTO MONSTER MODE ====================
                t0 = time.monotonic()
                ok1, img1, err1 = self.controller.capture_pil_image(index)
                if stop_event.is_set():
                    break
                if not ok1 or img1 is None:
                    self.on_log(f"{tag} [WARN] Monster scan capture failed ({err1}); retrying...")
                    if not self._sleep_interruptible(stop_event, 0.8):
                        break
                    continue

                # Visual walk verification for pure WASD steps (chase, roam, obstacle dodge)
                if pre_walk_frame is not None:
                    walk_ratio = MonsterDetector.view_change_ratio(
                        pre_walk_frame, img1, y_min_ratio=scan_y_min
                    )
                    wall_helper.record_walk_result(moved=(walk_ratio >= 0.045), now=t0)
                    pre_walk_frame = None

                # Visual stuck check against previous pre-move frame (immediate recovery on 1st collision)
                if pre_move_frame is not None and last_move_was_chase:
                    moved_ratio = MonsterDetector.frame_change_ratio(pre_move_frame, img1)
                    if moved_ratio < 0.045:
                        stuck_count += 1
                    else:
                        stuck_count = 0
                        wall_helper.mark_chase_succeeded(now=t0)
                    pre_move_frame = None

                c1 = wall_helper.observe_frame(img1, now=t0, y_min_ratio=scan_y_min)

                if stuck_count >= 1:
                    # If already stuck past the 5s threshold, check camera movement first before Hold S
                    stuck_count = 0
                    omap_s = ObstacleMap.build(img1)
                    wall_reason = wall_helper.check_trigger(
                        now=t0,
                        current_view_change=c1,
                    )
                    if wall_reason is not None:
                        ok_esc, did_escape, edx, edy, e_unit = self._execute_wall_escape(
                            index=index,
                            wall_helper=wall_helper,
                            reason=wall_reason,
                            pre_img=img1,
                            omap=omap_s,
                            use_smart_cam=use_smart_cam,
                            scan_y_min=scan_y_min,
                            stop_event=stop_event,
                            tag=tag,
                        )
                        if not ok_esc or stop_event.is_set():
                            break
                        if did_escape:
                            est_x += edx
                            est_y += edy
                            last_unit = e_unit
                        miss_scans = 0
                        same_zone_chases = 0
                        pre_move_frame = None
                        pre_walk_frame = None
                        last_move_was_chase = False
                        continue

                    # Steer immediately into the cleanest open direction from ObstacleMap (strictly away from portals)
                    if omap_s.max_score >= 0.20 or omap_s.portals:
                        _, e_keys, eux, euy = omap_s.best_safe_direction()
                    else:
                        px, py = last_unit
                        side = random.choice((-1.0, 1.0))
                        e_keys, eux, euy = vector_to_wasd((-py * side) - 0.5 * px, (px * side) - 0.5 * py)
                    if omap_s.moves_toward_portal(eux, euy):
                        _, e_keys, eux, euy = omap_s.best_safe_direction()
                    e_dur = max(350, min(700, int(base_step * 1.25)))
                    self.on_log(
                        f"{tag} Stuck/blocked ({omap_s.danger_labels()}) — steering clear {'+'.join(e_keys)} ({e_dur}ms)."
                    )
                    ok_e, _ = self.controller.hold_movement_keys(
                        index, list(e_keys), e_dur, stop_event=stop_event
                    )
                    if stop_event.is_set():
                        break
                    if ok_e:
                        est_x += eux * e_dur
                        est_y += euy * e_dur
                    if use_smart_cam:
                        _, open_dir = MonsterDetector.analyze_view_occlusion(img1)
                        self.controller.rotate_camera(
                            index, open_dir, duration_ms=380, stop_event=stop_event
                        )
                        if stop_event.is_set():
                            break
                    elif ok_e:
                        pre_walk_frame = img1
                    if not self._sleep_interruptible(stop_event, 0.2):
                        break
                    continue

                # Ensure at least ~0.25s elapsed between Frame A and Frame B so monsters move visibly
                cap1_elapsed = time.monotonic() - t0
                if cap1_elapsed < 0.25:
                    if not self._sleep_interruptible(stop_event, 0.25 - cap1_elapsed, step_sec=0.05):
                        break

                ok2, img2, err2 = self.controller.capture_pil_image(index)
                if stop_event.is_set():
                    break
                if not ok2 or img2 is None:
                    if not self._sleep_interruptible(stop_event, 0.5):
                        break
                    continue

                target, cam_moved, _, close_hazard, omap = MonsterDetector.scan_frame(
                    img1, img2, y_min_ratio=scan_y_min
                )

                now_scan = time.monotonic()
                wall_helper.observe_camera_settled(not cam_moved, now=now_scan)
                if not cam_moved:
                    wall_helper.observe_pair(img1, img2, now=now_scan, y_min_ratio=scan_y_min)
                    occ_now, _ = MonsterDetector.analyze_view_occlusion(img2)
                    wall_helper.observe_occlusion(occ_now, now=now_scan)

                wall_reason = wall_helper.check_trigger(
                    now=now_scan,
                    current_view_change=c1 if cam_moved else None,
                )
                if wall_reason is not None:
                    ok_esc, did_escape, edx, edy, e_unit = self._execute_wall_escape(
                        index=index,
                        wall_helper=wall_helper,
                        reason=wall_reason,
                        pre_img=img2,
                        omap=omap if omap is not None else ObstacleMap.build(img2),
                        use_smart_cam=use_smart_cam,
                        scan_y_min=scan_y_min,
                        stop_event=stop_event,
                        tag=tag,
                    )
                    if not ok_esc or stop_event.is_set():
                        break
                    if did_escape:
                        est_x += edx
                        est_y += edy
                        last_unit = e_unit
                    miss_scans = 0
                    stuck_count = 0
                    same_zone_chases = 0
                    pre_move_frame = None
                    pre_walk_frame = None
                    last_move_was_chase = False
                    continue

                if cam_moved:
                    # Camera was still scrolling/settling; wait briefly and scan again
                    if not self._sleep_interruptible(stop_event, 0.2):
                        break
                    continue

                # Proactive boundary / portal retreat if player is close to a portal, wall, fence, tree, crystal, or cliff
                # (unless a valid reachable monster is already in a clear open direction away from any portal!)
                if omap is not None and omap.too_close:
                    target_is_clear = False
                    if target is not None:
                        t_sec = ObstacleMap.direction_index(target[0], target[1])
                        target_is_clear = (
                            omap.scores[t_sec] < ObstacleMap.BLOCK_THRESHOLD
                            and not omap.moves_toward_portal(target[0], target[1])
                        )
                    if not target_is_clear:
                        _, s_keys, sux, suy = omap.best_safe_direction()
                        s_dur = (
                            max(550, int(base_step * 1.5))
                            if omap.portal_too_close
                            else max(420, int(base_step * 1.25))
                        )
                        if omap.portal_too_close:
                            self.on_log(
                                f"{tag} Avoiding portal — moving away {'+'.join(s_keys)} ({s_dur}ms)."
                            )
                        else:
                            self.on_log(
                                f"{tag} Avoiding {omap.danger_labels()} — moving clear {'+'.join(s_keys)} ({s_dur}ms)."
                            )
                        ok_s, _ = self.controller.hold_movement_keys(
                            index, list(s_keys), s_dur, stop_event=stop_event
                        )
                        if stop_event.is_set():
                            break
                        if ok_s:
                            est_x += sux * s_dur
                            est_y += suy * s_dur
                        did_rot = False
                        if use_smart_cam and omap.portal_too_close and omap.portal is not None:
                            rot_dir = "left" if omap.portal.ux >= 0 else "right"
                            self.controller.rotate_camera(
                                index, rot_dir, duration_ms=480, stop_event=stop_event
                            )
                            if stop_event.is_set():
                                break
                            did_rot = True
                        elif use_smart_cam and omap.scores[0] >= ObstacleMap.TOO_CLOSE_THRESHOLD:
                            rot_dir = "left" if omap.scores[1] + omap.scores[2] >= omap.scores[6] + omap.scores[7] else "right"
                            self.controller.rotate_camera(
                                index, rot_dir, duration_ms=420, stop_event=stop_event
                            )
                            if stop_event.is_set():
                                break
                            did_rot = True
                        last_move_was_chase = False
                        pre_move_frame = None
                        pre_walk_frame = img2 if (ok_s and not did_rot) else None
                        miss_scans = 0
                        if not self._sleep_interruptible(stop_event, 0.22):
                            break
                        continue

                if target is not None:
                    dx_n, dy_n, dist_n, _cnt, (tx, ty) = target
                    keys, ux, uy = vector_to_wasd(dx_n, dy_n)
                    # Final safety guard: never walk closer to a visible portal even if a target survived filtering
                    if omap is not None and omap.moves_toward_portal(ux, uy):
                        target = None

                if target is not None:
                    miss_scans = 0
                    dx_n, dy_n, dist_n, _cnt, (tx, ty) = target
                    keys, ux, uy = vector_to_wasd(dx_n, dy_n)

                    # Anti-camp safety net: if an animating non-monster stays unkillable right in front
                    # of the player across 3 consecutive chases in the same direction, back away!
                    same_dir = (ux * last_unit[0] + uy * last_unit[1]) > 0.70
                    if last_move_was_chase and same_dir and dist_n < 0.26:
                        same_zone_chases += 1
                    else:
                        same_zone_chases = 0

                    if same_zone_chases >= 3:
                        same_zone_chases = 0
                        last_move_was_chase = False
                        pre_move_frame = None
                        pre_walk_frame = None
                        away_x = -ux - 0.45 * uy
                        away_y = -uy + 0.45 * ux
                        a_keys, aux, auy = vector_to_wasd(away_x, away_y)
                        if omap is not None and omap.moves_toward_portal(aux, auy):
                            _, a_keys, aux, auy = omap.best_safe_direction()
                        a_dur = max(450, int(base_step * 1.3))
                        self.on_log(
                            f"{tag} Skipping stationary non-monster — backing away {'+'.join(a_keys)} ({a_dur}ms)."
                        )
                        ok_a, _ = self.controller.hold_movement_keys(
                            index, list(a_keys), a_dur, stop_event=stop_event
                        )
                        if stop_event.is_set():
                            break
                        if ok_a:
                            est_x += aux * a_dur
                            est_y += auy * a_dur
                        if use_smart_cam:
                            self.controller.rotate_camera(
                                index, sweep_dir, duration_ms=450, stop_event=stop_event
                            )
                            if stop_event.is_set():
                                break
                        elif ok_a:
                            pre_walk_frame = img2
                        if not self._sleep_interruptible(stop_event, 0.25):
                            break
                        continue

                    # Scale step time proportionally to on-screen distance so we stop on the monster
                    dur_ms = int(round(dist_n * base_step * 2.6))
                    dur_ms = max(140, min(int(base_step * 1.45), dur_ms))
                    pre_move_frame = img2
                    last_unit = (ux, uy)
                    last_move_was_chase = True
                    ok_m, msg_m = self.controller.hold_movement_keys(
                        index, list(keys), dur_ms, stop_event=stop_event
                    )
                    if stop_event.is_set():
                        break
                    if ok_m:
                        est_x += ux * dur_ms
                        est_y += uy * dur_ms
                        move_count += 1
                        pre_walk_frame = img2
                        if move_count == 1 or move_count % 10 == 0:
                            self.on_log(
                                f"{tag} Chasing monster at ({tx},{ty}) -> {'+'.join(keys)} ({dur_ms}ms)"
                            )
                        # Periodic zoom-out refresh in case brushing near a wall pushed camera in
                        if use_smart_cam and move_count % 12 == 0:
                            self.controller.zoom_camera(
                                index, "out", duration_ms=220, stop_event=stop_event
                            )
                            pre_walk_frame = None
                    else:
                        self.on_log(f"{tag} [WARN] {msg_m}")
                    # Brief settle pause so camera stops before next diff scan
                    if not self._sleep_interruptible(stop_event, max(0.18, pause_sec * 0.5)):
                        break
                else:
                    same_zone_chases = 0
                    miss_scans += 1
                    last_move_was_chase = False
                    pre_move_frame = None

                    # Actively move AWAY if standing next to a fire brazier or NPC/station sign
                    if close_hazard is not None:
                        hx, hy, h_reason = close_hazard
                        away_keys, aux, auy = vector_to_wasd(-hx, -hy if (hx or hy) else 1.0)
                        if omap is not None and omap.moves_toward_portal(aux, auy):
                            _, away_keys, aux, auy = omap.best_safe_direction()
                        a_dur = max(420, int(base_step * 1.25))
                        self.on_log(
                            f"{tag} Avoiding {h_reason} — moving away {'+'.join(away_keys)} ({a_dur}ms)."
                        )
                        ok_a, _ = self.controller.hold_movement_keys(
                            index, list(away_keys), a_dur, stop_event=stop_event
                        )
                        if stop_event.is_set():
                            break
                        if ok_a:
                            est_x += aux * a_dur
                            est_y += auy * a_dur
                        if use_smart_cam:
                            rot_dir = "left" if hx >= 0 else "right"
                            self.controller.rotate_camera(
                                index, rot_dir, duration_ms=400, stop_event=stop_event
                            )
                            if stop_event.is_set():
                                break
                        miss_scans = 0
                        if not self._sleep_interruptible(stop_event, 0.25):
                            break
                        continue
                    if use_smart_cam:
                        blocked, open_dir = MonsterDetector.analyze_view_occlusion(img2)
                        if blocked:
                            # Wall/pillar blocking view — immediately swing camera toward open arena
                            sweep_dir = open_dir
                            self.on_log(
                                f"{tag} Smart Camera: view blocked — rotating {open_dir} + zoom out."
                            )
                            self.controller.rotate_camera(
                                index, open_dir, duration_ms=420, stop_event=stop_event
                            )
                            if stop_event.is_set():
                                break
                            self.controller.zoom_camera(
                                index, "out", duration_ms=240, stop_event=stop_event
                            )
                            if not self._sleep_interruptible(stop_event, 0.25):
                                break
                            continue

                        if miss_scans == 1:
                            sweep_dir = open_dir
                            self.controller.rotate_camera(
                                index, sweep_dir, duration_ms=380, stop_event=stop_event
                            )
                            if stop_event.is_set():
                                break
                            if not self._sleep_interruptible(stop_event, 0.22):
                                break
                            continue
                        if miss_scans == 2:
                            self.controller.rotate_camera(
                                index, sweep_dir, duration_ms=380, stop_event=stop_event
                            )
                            if stop_event.is_set():
                                break
                            self.controller.zoom_camera(
                                index, "out", duration_ms=200, stop_event=stop_event
                            )
                            if not self._sleep_interruptible(stop_event, 0.22):
                                break
                            continue

                    if miss_scans >= (3 if use_smart_cam else 2):
                        # No moving monsters visible around us -> roam gently on clear open floor (never closer to portals)
                        miss_scans = 0
                        roam_blocked = omap.blocked_indices(0.30) if omap is not None else set()
                        dir_idx, keys, ux, uy, dur_ms = self._pick_patrol_step(
                            est_x, est_y, base_step, last_dir_idx, blocked_dirs=roam_blocked
                        )
                        if omap is not None and omap.moves_toward_portal(ux, uy):
                            dir_idx, keys, ux, uy = omap.best_safe_direction()
                        last_dir_idx = dir_idx
                        last_unit = (ux, uy)
                        ok_m, _ = self.controller.hold_movement_keys(
                            index, list(keys), dur_ms, stop_event=stop_event
                        )
                        if stop_event.is_set():
                            break
                        if ok_m:
                            est_x += ux * dur_ms
                            est_y += uy * dur_ms
                            pre_walk_frame = img2
                    if not self._sleep_interruptible(stop_event, pause_sec):
                        break
        except Exception as exc:
            if not stop_event.is_set():
                self.on_log(f"{tag} [WARN] Auto-move error: {exc}")
        finally:
            self.controller.release_movement_keys(index)

    def _run_loop(
        self,
        index: int,
        cfg: SwitchHitConfig,
        stop_event: threading.Event,
        prev_threads: Optional[List[threading.Thread]] = None,
    ):
        tag = f"[SWITCH HIT #{index}]"
        move_thread: Optional[threading.Thread] = None
        try:
            if not self._wait_previous_workers(stop_event, prev_threads):
                return

            slots = [s for s in HOTBAR_SLOTS if s in cfg.slots]
            if not slots:
                self.on_log(f"{tag} [ERROR] No hotbar slots selected.")
                return

            wait_s = max(0.0, min(60.0, cfg.move_pause_ms / 1000.0))
            cam_tag = ", Smart Cam" if cfg.smart_camera else ""
            move_label = {
                MOVE_MODE_OFF: "Off",
                MOVE_MODE_AUTO_MONSTER: (
                    f"Auto Monster ({cfg.move_step_ms}ms, wait {wait_s:.1f}s{cam_tag}, "
                    f"wall-back {cfg.wall_stuck_timeout_sec:.0f}s)"
                ),
                MOVE_MODE_RANDOM: f"Random Move ({cfg.move_step_ms}ms, wait {wait_s:.1f}s)",
            }.get(cfg.move_mode, "Off")
            self.on_log(
                f"{tag} Started | Slots: {' > '.join(slots)} | Delay: {cfg.switch_delay_ms}ms | Move: {move_label}"
            )

            ok_conn, conn_msg = self.controller.connect_adb(index, stop_event=stop_event)
            if not ok_conn:
                if not stop_event.is_set():
                    self.on_log(f"{tag} [ERROR] {conn_msg}")
                    self.on_log(f"{tag} Cannot start without an active ADB connection.")
                stop_event.set()
                return

            detected = None
            screen_size: Tuple[int, int] = (1600, 900)
            if cfg.auto_detect_hotbar and cfg.input_method != "key":
                self._set_worker_state(stop_event, "DETECTING HOTBAR...", force=True)
                ok_img, img, err_img = self.controller.capture_pil_image(index)
                if ok_img and img is not None:
                    screen_size = img.size
                    detected = HotbarDetector.detect(img)
                    if detected is not None:
                        w, h = img.size
                        self.on_log(
                            f"{tag} Hotbar detected on {w}x{h}: {detected[0]} slot(s) at Y={detected[1][0][1]}."
                        )
                    else:
                        self.on_log(
                            f"{tag} [WARN] Could not auto-detect hotbar on {img.size[0]}x{img.size[1]}; using manual coordinates."
                        )
                else:
                    self.on_log(
                        f"{tag} [WARN] Screen capture failed ({err_img}); using manual coordinates."
                    )
            elif cfg.move_mode == MOVE_MODE_AUTO_MONSTER and cfg.smart_camera:
                ok_img, img, _ = self.controller.capture_pil_image(index)
                if ok_img and img is not None:
                    screen_size = img.size

            tap_targets, target_desc = self._resolve_tap_targets(cfg, slots, detected)
            self.on_log(f"{tag} Targets: {target_desc}")

            # One-time bird's-eye overview camera setup before starting hotbar taps (zero touch conflict)
            if (
                cfg.move_mode == MOVE_MODE_AUTO_MONSTER
                and cfg.smart_camera
                and not stop_event.is_set()
            ):
                self._set_worker_state(stop_event, "SETTING CAMERA...", force=True)
                ok_cam, cam_msg = self.controller.set_camera_overview(
                    index, screen_size=screen_size, stop_event=stop_event
                )
                if stop_event.is_set():
                    return
                if ok_cam:
                    self.on_log(f"{tag} Smart Camera: {cam_msg}.")
                else:
                    self.on_log(f"{tag} [WARN] Smart Camera setup: {cam_msg}")

            # Start optional concurrent movement thread after hotbar detection completes
            if cfg.move_mode in (MOVE_MODE_AUTO_MONSTER, MOVE_MODE_RANDOM) and not stop_event.is_set():
                move_thread = threading.Thread(
                    target=self._run_movement_loop,
                    args=(index, cfg, stop_event, tag),
                    daemon=True,
                )
                move_thread.start()

            script = self._build_cycle_script(cfg, slots, tap_targets=tap_targets)
            per_switch = max(cfg.switch_delay_ms / 1000.0, 0.0) + 0.5
            timeout_sec = max(10.0, len(tap_targets) * per_switch + 8.0)
            fail_count = 0

            state_suffix = (
                " · HUNT"
                if cfg.move_mode == MOVE_MODE_AUTO_MONSTER
                else (" · ROAM" if cfg.move_mode == MOVE_MODE_RANDOM else "")
            )

            while not stop_event.is_set():
                with self._lock:
                    self.loop_count += 1
                    cycle = self.loop_count
                self._set_worker_state(
                    stop_event, f"SWITCHING #{cycle}{state_suffix}", force=True
                )

                ok, out = self.controller.adb_shell(
                    index, script, timeout=timeout_sec, stop_event=stop_event
                )
                if stop_event.is_set():
                    self.controller._abort_android_input(
                        index, "input keyevent" if cfg.input_method == "key" else "input tap"
                    )
                    break

                if not ok:
                    fail_count += 1
                    self.on_log(f"{tag} [WARN] Switch cycle failed: {out}")
                    if fail_count >= 5:
                        self.on_log(f"{tag} [ERROR] Too many failures in a row. Stopping.")
                        break
                    if not self._sleep_interruptible(stop_event, 1.0):
                        break
                    continue

                fail_count = 0
                with self._lock:
                    self.catch_count += 1
                    done = self.catch_count
                if done == 1 or done % 25 == 0:
                    self.on_log(f"{tag} Completed {done} switch cycle(s).")

                if cfg.switch_delay_ms <= 0 and not self._sleep_interruptible(stop_event, 0.02):
                    break
        except Exception as exc:
            self.on_log(f"{tag} [ERROR] Unexpected error: {exc}")
        finally:
            stop_event.set()
            if move_thread is not None and move_thread.is_alive():
                move_thread.join(timeout=1.5)
            if cfg.move_mode != MOVE_MODE_OFF:
                self.controller.release_movement_keys(index)

            emit_idle = False
            loops = 0
            catches = 0
            with self._lock:
                if self._worker_thread is threading.current_thread():
                    self.running = False
                    self.current_state = "IDLE"
                    loops = self.loop_count
                    catches = self.catch_count
                    self._last_emitted = ("IDLE", loops, catches)
                    emit_idle = True
            if emit_idle:
                try:
                    self.on_state_change("IDLE", loops, catches)
                except Exception:
                    pass
            self.on_log(f"{tag} Switch Hit stopped.")
