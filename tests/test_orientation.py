import itertools
import math
import unittest

from poly_robotics.drivers.orientation import MountingError, Orientation, derive


def reading(orientation, forward=0, right=0):
    """What a hub mounted this way reads when leaning by one of these angles."""
    parts = {orientation.up: math.cos(math.radians(forward or right)),
             orientation.forward: -math.sin(math.radians(forward)),
             orientation.left: math.sin(math.radians(right))}
    vector = [0, 0, 0]
    for axis, share in parts.items():
        vector["xyz".index(axis[1])] = round(64 * share) * (1 if axis[0] == "+" else -1)
    return tuple(vector)


class OrientationTests(unittest.TestCase):
    def test_every_mounting_is_found_and_reads_lean(self):
        for axes in itertools.permutations("xyz"):
            for signs in itertools.product("+-", repeat=3):
                mounted = Orientation(*(s + a for s, a in zip(signs, axes)))
                with self.subTest(mounted=mounted):
                    found = derive(reading(mounted), reading(mounted, forward=30), reading(mounted, right=-30))
                    self.assertEqual(found, mounted)
                    for angle in (-120, -45, 10, 80, 150):
                        self.assertAlmostEqual(found.pitch(reading(mounted, forward=angle)), angle, delta=1)
                        self.assertAlmostEqual(found.roll(reading(mounted, right=angle)), angle, delta=1)

    def test_unclear_poses_are_refused(self):
        m = Orientation("+z", "+x", "+y")
        rest, forward, left = reading(m), reading(m, forward=30), reading(m, right=-30)
        for poses in ((rest, rest, left), (rest, forward, rest), (rest, forward, forward),
                      ((0, 0, 5), forward, left), ((45, 0, 45), forward, left)):
            with self.subTest(poses=poses), self.assertRaises(MountingError):
                derive(*poses)

    def test_weak_or_ambiguous_readings_give_no_angle(self):
        m = Orientation("+z", "+x", "+y")
        self.assertIsNone(m.pitch((0, 0, 0)))
        self.assertIsNone(m.roll(reading(m, forward=90)))
        with self.assertRaises(ValueError):
            Orientation("+z", "-z", "+x")


if __name__ == "__main__":
    unittest.main()
