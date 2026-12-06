"""Groundwork for exit slowdown: finds the next right-side motorway off-ramp ahead in offline-map roads.

Nothing subscribes to this yet.
"""
import math
from dataclasses import dataclass, replace

import numpy as np

from openpilot.selfdrive.navigation.renderer import EARTH_CIRCUMFERENCE, mercator
from openpilot.selfdrive.navigation.route import nearest_segment
from openpilot.selfdrive.navigation.vector_tile import Road

MATCH_DISTANCE = 20.0  # meters; the furthest the ego may be from a motorway centerline to count as on it
JUNCTION_TOLERANCE = 3.0  # meters from a link endpoint to the carriageway for it to count as a split point
CHAIN_TOLERANCE = 3.0  # meters to join carriageway pieces cut at tile edges
LEAVE_SAMPLE = 30.0  # meters along the link from the split to the point that tells exit from entrance
MAX_PIECES = 64
CHAIN_ALIGNMENT = 0.7  # minimum cosine between the path's direction and a piece that continues it


@dataclass
class Exit:
  longitude: float  # the split point
  latitude: float
  distance: float  # meters along the own carriageway from the ego's projection to the split
  road: Road  # the link


def is_link(road: Road) -> bool:
  return road.link or road.detail == 'motorway_link'


def is_carriageway(road: Road) -> bool:
  return road.detail == 'motorway' and not road.link


def tile_to_mercator(roads: list[Road], zoom: int, x: int, y: int) -> list[Road]:
  """Roads of tile (zoom, x, y) with points in normalized Web Mercator. The caller combines the tiles around the
  position this way. MVT tiles overlap by a small buffer, so carriageway pieces overlap at tile edges rather than
  meeting end to end."""
  return [replace(road, points=(road.points + np.array([x, y])) / (1 << zoom)) for road in roads]


def mercator_to_lonlat(point) -> tuple[float, float]:
  lon = point[0] * 360 - 180
  lat = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * point[1]))))
  return float(lon), float(lat)


def _to_frame(points: np.ndarray, longitude: float, latitude: float) -> np.ndarray:
  """Mercator points to east/north meters around a position."""
  origin = mercator(np.array([[longitude, latitude]]))[0]
  d = np.array(points - origin, dtype=np.float64)
  d[:, 0] = (d[:, 0] + 0.5) % 1.0 - 0.5  # wrap across the antimeridian
  scale = EARTH_CIRCUMFERENCE * math.cos(math.radians(latitude))
  return np.column_stack((d[:, 0] * scale, -d[:, 1] * scale))


def _unit(v: np.ndarray) -> np.ndarray:
  return v / max(float(np.linalg.norm(v)), 1e-12)


def _dedupe(points: list[np.ndarray]) -> np.ndarray:
  kept = [points[0]]
  for p in points[1:]:
    if np.linalg.norm(p - kept[-1]) > 1e-6:
      kept.append(p)
  return np.array(kept)


def _point_along(points: np.ndarray, distance: float) -> np.ndarray:
  """The point this far along a polyline, or its end when it is shorter."""
  for a, b in zip(points[:-1], points[1:], strict=True):
    length = float(np.linalg.norm(b - a))
    if length >= distance and length > 0:
      return a + (b - a) * (distance / length)
    distance -= length
  return points[-1]


def next_exit(roads: list[Road], longitude: float, latitude: float, bearing: float, lookahead: float) -> Exit | None:
  """The next right-side motorway off-ramp within lookahead meters ahead on the car's own carriageway.

  roads are in mercator (see tile_to_mercator), bearing is in degrees clockwise from north."""
  b = math.radians(bearing)
  heading = np.array([math.sin(b), math.cos(b)])
  carriageways = [(_to_frame(r.points, longitude, latitude)) for r in roads if is_carriageway(r)]
  links = [(r, _to_frame(r.points, longitude, latitude)) for r in roads if is_link(r)]
  origin = np.zeros(2)

  # Match the ego to the nearest carriageway
  best = None
  for k, pts in enumerate(carriageways):
    i, t, d = nearest_segment(pts[:-1], pts[1:], origin)
    if best is None or d < best[3]:
      best = (k, i, t, d)
  if best is None or best[3] > MATCH_DISTANCE:
    return None
  k = best[0]
  pts = carriageways[k]
  i, t, _ = nearest_segment(pts[:-1], pts[1:], origin)
  if np.dot(pts[i + 1] - pts[i], heading) < 0:
    pts = pts[::-1]
    i, t, _ = nearest_segment(pts[:-1], pts[1:], origin)

  # The own carriageway ahead, chained across tile edges
  used = {k}
  path = [pts[i] + t * (pts[i + 1] - pts[i])] + list(pts[i + 1:])
  direction = _unit(pts[-1] - pts[-2])
  while len(used) < MAX_PIECES and float(np.linalg.norm(np.diff(_dedupe(path), axis=0), axis=1).sum()) < lookahead:
    end = path[-1]
    found = None
    for j, other in enumerate(carriageways):
      if j in used:
        continue
      m, f, d = nearest_segment(other[:-1], other[1:], end)
      if d > CHAIN_TOLERANCE:
        continue
      unit = _unit(other[m + 1] - other[m])
      if np.dot(unit, direction) < 0:
        other = other[::-1]
        m, f, d = nearest_segment(other[:-1], other[1:], end)
        unit = _unit(other[m + 1] - other[m])
      if np.dot(unit, direction) > CHAIN_ALIGNMENT:
        found = (j, other, m, f)
        break
    if found is None:
      break
    j, other, m, f = found
    used.add(j)
    path += [other[m] + f * (other[m + 1] - other[m])] + list(other[m + 1:])
    direction = _unit(other[-1] - other[-2])
  path = _dedupe(path)
  if len(path) < 2:
    return None
  arc = np.r_[0.0, np.cumsum(np.linalg.norm(np.diff(path, axis=0), axis=1))]

  # Links that leave the path to the right
  best_exit = None
  for road, link in links:
    qualifying = []
    for end in (0, -1):
      points = link if end == 0 else link[::-1]
      junction = points[0]
      m, f, d = nearest_segment(path[:-1], path[1:], junction)
      if d > JUNCTION_TOLERANCE:
        continue
      s = float(arc[m] + f * (arc[m + 1] - arc[m]))
      if not 0 < s <= lookahead:
        continue
      tangent = _unit(path[m + 1] - path[m])
      leave = _point_along(points, LEAVE_SAMPLE) - junction
      if np.dot(leave, tangent) > 0 and np.dot(leave, np.array([tangent[1], -tangent[0]])) > 0:
        qualifying.append((s, road.points[0 if end == 0 else -1]))
    if len(qualifying) == 1 and (best_exit is None or qualifying[0][0] < best_exit[0]):
      best_exit = (*qualifying[0], road)
  if best_exit is None:
    return None
  s, point, road = best_exit
  lon, lat = mercator_to_lonlat(point)
  return Exit(lon, lat, s, road)
