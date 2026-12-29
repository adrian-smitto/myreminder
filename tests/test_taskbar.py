import unittest

from queryminder.monitors import Rect
from queryminder.taskbar import MIN_WIDTH, START_SPACE, Taskbar, monitor_names, strip_rect

BAR = Rect(2560, 1392, 5120, 1440)


def bar(left, primary=False):
    return Taskbar(1, Rect(left, 1392, left + 100, 1440), Rect(left, 0, left + 100, 1440), primary)


class StripTests(unittest.TestCase):
    def test_place(self):
        self.assertEqual(strip_rect(BAR, 110, 300, 4), Rect(4710, 1396, 5010, 1436))

    def test_stays_on_the_bar(self):
        r = strip_rect(BAR, 99999, 300, 4)
        self.assertEqual((r.left, r.width), (2560 + START_SPACE, 300))
        self.assertEqual(strip_rect(BAR, -50, 300, 4).right, 5120)
        self.assertEqual(strip_rect(BAR, 0, 99999, 4).left, 2560 + START_SPACE)
        self.assertEqual(strip_rect(BAR, 0, 5, 4).width, MIN_WIDTH)

    def test_names(self):
        names = [n for n, _ in monitor_names([bar(0, True), bar(2560), bar(-1920)])]
        self.assertEqual(names, ["Left monitor", "Middle monitor (main)", "Right monitor"])


if __name__ == "__main__":
    unittest.main()
