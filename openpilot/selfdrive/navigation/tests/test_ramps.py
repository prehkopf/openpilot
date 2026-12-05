import math
import unittest

import numpy as np

from openpilot.selfdrive.navigation.ramps import is_carriageway, is_link, mercator_to_lonlat, next_exit, tile_to_mercator
from openpilot.selfdrive.navigation.renderer import EARTH_CIRCUMFERENCE, mercator
from openpilot.selfdrive.navigation.vector_tile import Road, decode_roads

ORIGIN = (-84.1, 33.95)  # Gwinnett
SCALE = EARTH_CIRCUMFERENCE * math.cos(math.radians(ORIGIN[1]))


def varint(value):
  output = bytearray()
  while value > 127:
    output.append((value & 127) | 128)
    value >>= 7
  output.append(value)
  return bytes(output)


def field(number, value):
  if isinstance(value, bytes):
    return varint(number << 3 | 2) + varint(len(value)) + value
  return varint(number << 3) + varint(value)


def zigzag(v):
  return (v << 1) ^ (v >> 31)


def line_geometry(points):
  commands = [9, zigzag(points[0][0]), zigzag(points[0][1]), ((len(points) - 1) << 3) | 2]
  for (x0, y0), (x1, y1) in zip(points[:-1], points[1:], strict=True):
    commands += [zigzag(x1 - x0), zigzag(y1 - y0)]
  return b''.join(varint(v) for v in commands)


def road(points_en, detail='motorway', link=False):
  m = mercator(np.array([ORIGIN]))[0] + np.array(points_en, dtype=np.float64) * [1, -1] / SCALE
  return Road(m, 'highway', detail, False, False, link)


def to_en(lon, lat):
  return (mercator(np.array([[lon, lat]]))[0] - mercator(np.array([ORIGIN]))[0]) * [1, -1] * SCALE


MOTORWAY = [(0, -500), (0, 1000)]
OPPOSITE = [(-25, 1000), (-25, -500)]


def exit_for(link, extra=None, lookahead=1000, bearing=0, ego=ORIGIN, rotate=False):
  parts = [(MOTORWAY, 'motorway', False), (OPPOSITE, 'motorway', False), (link, 'motorway_link', False)] if extra is None else extra
  roads = []
  for points, detail, flag in parts:
    if rotate:
      points = [(n, -e) for e, n in points]
    roads.append(road(points, detail, flag))
  return next_exit(roads, ego[0], ego[1], bearing, lookahead)


class TestRamps(unittest.TestCase):
  def test_predicates(self):
    self.assertTrue(is_link(road(MOTORWAY, 'motorway_link')))
    self.assertTrue(is_link(road(MOTORWAY, 'motorway', link=True)))
    self.assertTrue(is_carriageway(road(MOTORWAY)))
    self.assertFalse(is_carriageway(road(MOTORWAY, 'motorway', link=True)))

  def test_exit_ahead(self):
    for link in ([(0, 300), (15, 400), (40, 500)], [(40, 500), (15, 400), (0, 300)]):
      found = exit_for(link)
      self.assertIsNotNone(found)
      self.assertAlmostEqual(found.distance, 300, delta=3)
      e, n = to_en(found.longitude, found.latitude)
      self.assertAlmostEqual(e, 0, delta=3)
      self.assertAlmostEqual(n, 300, delta=3)

  def test_entrance(self):
    self.assertIsNone(exit_for([(40, 100), (15, 200), (0, 300)]))

  def test_opposite_carriageway(self):
    self.assertIsNone(exit_for([(-25, 300), (-40, 200), (-65, 100)]))

  def test_passed(self):
    self.assertIsNone(exit_for([(0, -100), (15, 0), (40, 100)]))

  def test_beyond_lookahead(self):
    self.assertIsNone(exit_for([(0, 300), (15, 400), (40, 500)], lookahead=200))

  def test_left_exit(self):
    self.assertIsNone(exit_for(None, [(MOTORWAY, 'motorway', False), ([(0, 300), (-15, 400), (-40, 500)], 'motorway_link', False)]))

  def test_two_exits(self):
    found = exit_for(None, [(MOTORWAY, 'motorway', False), (OPPOSITE, 'motorway', False),
                            ([(0, 600), (15, 700), (40, 800)], 'motorway_link', False),
                            ([(0, 300), (15, 400), (40, 500)], 'motorway_link', False)])
    self.assertAlmostEqual(found.distance, 300, delta=3)

  def test_link_flag(self):
    found = exit_for(None, [(MOTORWAY, 'motorway', False), ([(0, 300), (15, 400), (40, 500)], 'motorway', True)])
    self.assertIsNotNone(found)
    self.assertAlmostEqual(found.distance, 300, delta=3)

  def test_tile_edge(self):
    found = exit_for(None, [([(0, -500), (0, 410)], 'motorway', False), ([(0, 390), (0, 1000)], 'motorway', False),
                            ([(0, 600), (15, 700), (40, 800)], 'motorway_link', False)])
    self.assertIsNotNone(found)
    self.assertAlmostEqual(found.distance, 600, delta=3)

  def test_eastbound(self):
    found = exit_for([(0, 300), (15, 400), (40, 500)], bearing=90, rotate=True)
    self.assertIsNotNone(found)
    self.assertAlmostEqual(found.distance, 300, delta=3)

  def test_ego_off_motorway(self):
    lon, lat = ORIGIN[0] + 100 / SCALE * 360, ORIGIN[1]
    self.assertIsNone(exit_for([(0, 300), (15, 400), (40, 500)], ego=(lon, lat)))

  def test_decoded_tile(self):
    zoom = 15
    x, y = (int(v) for v in np.floor(mercator(np.array([ORIGIN]))[0] * 2 ** zoom))
    keys = ['kind', 'kind_detail', 'is_link']

    def feature(tags, points):
      return field(2, field(2, bytes(tags)) + field(3, 2) + field(4, line_geometry(points)))

    layer = field(15, 2) + field(1, b'roads')
    layer += feature([0, 0, 1, 1], [(2048, 4000), (2048, 100)])  # motorway
    layer += feature([0, 0, 1, 2], [(2048, 2048), (2300, 1700)])  # exit link
    layer += feature([0, 0, 1, 1, 2, 3], [(2300, 2600), (2048, 2400)])  # entrance flagged by is_link
    layer += b''.join(field(3, k.encode()) for k in keys)
    layer += b''.join(field(4, v) for v in (field(1, b'highway'), field(1, b'motorway'), field(1, b'motorway_link'), field(7, 1)))
    layer += field(5, 4096)
    roads = decode_roads(field(3, layer))
    self.assertEqual([r.link for r in roads], [False, False, True])
    roads = tile_to_mercator(roads, zoom, x, y)

    ego = mercator_to_lonlat((np.array([x, y]) + np.array([2048, 3600]) / 4096) / 2 ** zoom)
    found = next_exit(roads, ego[0], ego[1], 0, 2000)
    self.assertIsNotNone(found)
    expected = (3600 - 2048) / 4096 / 2 ** zoom * EARTH_CIRCUMFERENCE * math.cos(math.radians(ego[1]))
    self.assertAlmostEqual(found.distance, expected, delta=3)
    self.assertEqual(found.road.detail, 'motorway_link')


if __name__ == '__main__':
  unittest.main()
