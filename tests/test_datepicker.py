import calendar
import datetime as dt
import unittest

from queryminder.datepicker import WEEKS, month_weeks, move_selection, shift_month

D = dt.date


class ShiftMonthTests(unittest.TestCase):
    def test_within_year(self):
        self.assertEqual(shift_month(2026, 3, 2), (2026, 5))
        self.assertEqual(shift_month(2026, 3, -2), (2026, 1))

    def test_across_years(self):
        self.assertEqual(shift_month(2026, 12, 1), (2027, 1))
        self.assertEqual(shift_month(2026, 1, -1), (2025, 12))
        self.assertEqual(shift_month(2026, 11, 14), (2028, 1))


class MonthWeeksTests(unittest.TestCase):
    def test_always_six_full_weeks_starting_on_first_weekday(self):
        for year, month in ((2026, 2), (2026, 11), (2015, 2), (2027, 8)):
            for first in (calendar.SUNDAY, calendar.MONDAY):
                weeks = month_weeks(year, month, first)
                self.assertEqual(len(weeks), WEEKS)
                days = [d for w in weeks for d in w]
                self.assertTrue(all(len(w) == 7 for w in weeks))
                self.assertEqual(days[0].weekday(), first)
                self.assertTrue(all(b - a == dt.timedelta(days=1) for a, b in zip(days, days[1:])))
                month_days = [d for d in days if (d.year, d.month) == (year, month)]
                self.assertEqual(len(month_days), calendar.monthrange(year, month)[1])

    def test_sunday_start(self):
        weeks = month_weeks(2026, 11, calendar.SUNDAY)
        self.assertEqual(weeks[0][0], D(2026, 11, 1))  # 1 Nov 2026 is a Sunday


class MoveSelectionTests(unittest.TestCase):
    def test_days(self):
        self.assertEqual(move_selection(D(2026, 11, 30), days=7), D(2026, 12, 7))

    def test_months_clamp_day(self):
        self.assertEqual(move_selection(D(2027, 1, 31), months=1), D(2027, 2, 28))
        self.assertEqual(move_selection(D(2026, 12, 15), months=-1), D(2026, 11, 15))

    def test_never_before_today(self):
        today = D(2026, 11, 18)
        self.assertEqual(move_selection(D(2026, 11, 20), days=-7, today=today), today)
        self.assertEqual(move_selection(D(2026, 12, 5), months=-1, today=today), today)


if __name__ == "__main__":
    unittest.main()
