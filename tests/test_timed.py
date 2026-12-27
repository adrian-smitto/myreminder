import datetime as dt
import unittest

from queryminder import model

D = dt.date(2026, 12, 24)
AM10, PM3 = dt.datetime(2026, 12, 24, 10), dt.datetime(2026, 12, 24, 15)
EMPTY = "## Today\n\n## Rest\n\n## Done\n"


def daily(due, last=None):
    tail = f" ✅ {last}" if last else ""
    return f"## Today\n\n- [ ] exercise ⏰ 11:00 🔁 every day 📅 {due}{tail}\n\n## Rest\n\n## Done\n"


def only(text):
    return model.today_items(text)[0].timed


class TypedTests(unittest.TestCase):
    def test_forms(self):
        for raw, label, hm in [
            ("exercise by 11am", "exercise", (11, 0)),
            ("excercise - (by 11am)", "excercise", (11, 0)),
            ("take vitamin (by 9pm)", "take vitamin", (21, 0)),
            ("x by 12am", "x", (23, 59)),
            ("x by midnight", "x", (23, 59)),
            ("x by 12:30 p.m.", "x", (12, 30)),
            ("x by 21:15", "x", (21, 15)),
            ("stand by me by noon", "stand by me", (12, 0)),
        ]:
            t = model.parse_typed(raw, AM10)
            self.assertIsNotNone(t, raw)
            self.assertEqual((t.label, t.time, t.daily), (label, dt.time(*hm), True), raw)

    def test_not_a_time(self):
        for raw in ("stand by me", "read by 9", "x by 13pm", "by 11am", "goodbye 11am"):
            self.assertIsNone(model.parse_typed(raw, AM10), raw)

    def test_once_and_already_passed(self):
        self.assertFalse(model.parse_typed("x by 3pm once", AM10).daily)
        self.assertEqual(model.parse_typed("x by 11am", AM10).due, D)
        self.assertEqual(model.parse_typed("x by 11am", PM3).due, D + dt.timedelta(days=1))

    def test_round_trips(self):
        for raw in ("x by 11 AM", "x by 9:30 PM once"):
            t = model.parse_typed(raw, AM10)
            self.assertEqual(model.typed_form(t, D), raw)
            self.assertEqual(model.parse_timed(t.render()), t)


class TypedDayTests(unittest.TestCase):
    NOW = dt.datetime(2026, 12, 27, 15)  # a Sunday

    def check(self, raw, label, due, hm=(12, 0), repeat="once"):
        t = model.parse_typed(raw, self.NOW)
        self.assertIsNotNone(t, raw)
        self.assertEqual((t.label, t.due, t.time, t.repeat), (label, dt.date(*due), dt.time(*hm), repeat), raw)

    def test_days(self):
        for day in ("monday 12pm", "Mon 12pm", "monday at noon", "12pm monday", "12pm on Monday", "next monday 12pm",
                    "dec 28 12pm", "December 28th, 12pm", "28 dec 12:00", "12/28 12pm", "12pm 2026-12-28",
                    "tomorrow 12pm"):
            self.check(f"move nest by {day}", "move nest", (2026, 12, 28))
            self.check(f"move nest - (by {day})", "move nest", (2026, 12, 28))
        self.check("x by jan 5 3pm", "x", (2027, 1, 5), (15, 0))
        self.check("x by jan 5 2028 3pm", "x", (2028, 1, 5), (15, 0))
        self.check("x by feb 29 3pm", "x", (2028, 2, 29), (15, 0))

    def test_today(self):
        self.check("x by sunday 5pm", "x", (2026, 12, 27), (17, 0))
        self.check("x by sunday 2pm", "x", (2027, 1, 3), (14, 0))  # passed: next week
        self.check("x by today 2pm", "x", (2026, 12, 27), (14, 0))  # said today: late right away

    def test_day_without_time_is_the_end_of_the_day(self):
        for day in ("friday", "jan 1", "2027-01-01"):
            self.check(f"x by {day}", "x", (2027, 1, 1), (23, 59))

    def test_day_with_repeat(self):
        self.check("x by jan 4 3pm daily", "x", (2027, 1, 4), (15, 0), "daily")
        self.check("x by jan 2 3pm weekdays", "x", (2027, 1, 4), (15, 0), "weekdays")

    def test_ordinary_text_is_left_alone(self):
        for raw in ("cut by 1/2", "dry by sun", "a book by may", "pass by at noon", "x by feb 30 3pm", "x by 5 3pm",
                    "x by someday 3pm", "song by friday night band", "x by 2026-13-40 3pm"):
            self.assertIsNone(model.parse_typed(raw, self.NOW), raw)

    def test_edit_shows_and_changes_the_day(self):
        text = "## Today\n- [ ] nest ⏰ 12:00 📅 2026-12-28\n## Done\n"

        def edit(new):
            return only(model.rename_item(text, "today", "nest ⏰ 12:00", new, self.NOW))

        self.assertEqual(model.typed_form(only(text), self.NOW.date()), "nest by Dec 28 12 PM")
        self.assertEqual(edit("the nest by Dec 28 12 PM").due, dt.date(2026, 12, 28))
        self.assertEqual(edit("nest by friday 12pm").due, dt.date(2027, 1, 1))
        for due in ("2026-12-20", "2028-01-01"):  # late, and more than a year away
            t = only(text.replace("2026-12-28", due))
            self.assertEqual(model.parse_typed(model.typed_form(t, self.NOW.date()), self.NOW), t)


class DailyTests(unittest.TestCase):
    def test_overdue_from_the_deadline_on(self):
        t = only(daily(D))
        self.assertFalse(t.overdue(AM10))
        self.assertTrue(t.overdue(dt.datetime(2026, 12, 24, 11)))

    def test_tick_and_undo(self):
        text = model.complete_daily(daily(D), "exercise ⏰ 11:00", PM3)
        t = only(text)
        self.assertTrue(t.done_today(PM3))
        self.assertFalse(t.overdue(PM3))
        self.assertEqual(model.complete_daily(text, "exercise ⏰ 11:00", PM3), text)  # ticking twice
        self.assertFalse(t.done_today(PM3 + dt.timedelta(days=1)))
        self.assertTrue(t.overdue(PM3 + dt.timedelta(days=1)))
        self.assertEqual(model.reopen_daily(text, "exercise ⏰ 11:00", D), daily(D))

    def test_missed_day_stays_overdue_until_ticked(self):
        missed = daily("2026-12-22")
        self.assertTrue(only(missed).overdue(AM10))
        t = only(model.complete_daily(missed, "exercise ⏰ 11:00", AM10))
        self.assertEqual(t.due, D)  # today's own deadline is still open
        self.assertFalse(t.overdue(AM10))
        self.assertTrue(only(model.complete_daily(missed, "exercise ⏰ 11:00", PM3)).done_today(PM3))

    def test_ticked_in_obsidian_or_without_date(self):
        self.assertTrue(only(model.settle_timed(daily(D).replace("[ ]", "[x]"), AM10)).done_today(AM10))
        text = "## Today\n- [ ] a ⏰ 09:00\n- [ ] plain\n## Done\n"
        self.assertEqual(only(model.settle_timed(text, AM10)).due, D)
        self.assertIn("- [ ] plain\n", model.settle_timed(text, AM10))

    def test_same_text_at_two_times(self):
        text = EMPTY
        for raw in ("vitamin by 11am", "vitamin by 9pm"):
            text, outcome, _ = model.add_to_today(text, raw, (), AM10)
            self.assertEqual(outcome, "added")
        self.assertEqual(model.add_to_today(text, "Vitamin by 9pm", (), AM10)[1], "exists")
        text = model.complete_daily(text, "vitamin ⏰ 11:00", AM10)
        state = {i.text: i.timed.done_today(AM10) for i in model.today_items(text)}
        self.assertEqual(state, {"vitamin ⏰ 11:00": True, "vitamin ⏰ 21:00": False})


class WeekdayTests(unittest.TestCase):
    FRI, SAT, MON = dt.date(2026, 12, 25), dt.date(2026, 12, 26), dt.date(2026, 12, 28)

    def at(self, day, hour):
        return dt.datetime.combine(day, dt.time(hour))

    def test_typed(self):
        for rep in ("weekdays", "every weekday", "mon-fri", "Monday to Friday"):
            t = model.parse_typed(f"teeth (by 11am) {rep}", self.at(self.SAT, 9))
            self.assertEqual((t.label, t.repeat, t.due), ("teeth", "weekdays", self.MON), rep)
            self.assertEqual(model.parse_timed(t.render()), t)
            self.assertEqual(model.typed_form(t, self.SAT), "teeth by 11 AM weekdays")
        self.assertEqual(model.parse_typed("x by 11am weekdays", self.at(self.FRI, 15)).due, self.MON)

    def text(self, due):
        return f"## Today\n- [ ] teeth ⏰ 11:00 🔁 every weekday 📅 {due}\n## Done\n"

    def test_weekend_is_skipped(self):
        t = only(model.complete_daily(self.text(self.FRI), "teeth ⏰ 11:00", self.at(self.FRI, 9)))
        self.assertEqual(t.due, self.MON)
        self.assertFalse(t.overdue(self.at(self.SAT, 20)))
        self.assertTrue(t.overdue(self.at(self.MON, 11)))

    def test_missed_friday_ticked_on_saturday_morning(self):
        self.assertTrue(only(self.text(self.FRI)).overdue(self.at(self.SAT, 9)))
        t = only(model.complete_daily(self.text(self.FRI), "teeth ⏰ 11:00", self.at(self.SAT, 9)))
        self.assertEqual(t.due, self.MON)

    def test_change_repeat(self):
        text = self.text(self.SAT).replace("every weekday", "every day")
        self.assertEqual(only(model.set_repeat(text, "teeth ⏰ 11:00", "weekdays", self.at(self.SAT, 9))).due, self.MON)
        late = self.text(self.FRI)
        self.assertEqual(only(model.set_repeat(late, "teeth ⏰ 11:00", "daily", self.at(self.SAT, 9))).due, self.FRI)

    def test_weekdays_to_daily_on_a_weekend_does_not_wait_for_monday(self):
        sunday = self.SAT + dt.timedelta(days=1)
        for hour, due in ((9, self.SAT), (15, sunday)):
            now = self.at(self.SAT, hour)
            menu = model.set_repeat(self.text(self.MON), "teeth ⏰ 11:00", "daily", now)
            edited = model.rename_item(self.text(self.MON), "today", "teeth ⏰ 11:00", "teeth by 11am daily", now)
            self.assertEqual((only(menu).due, only(edited).due), (due, due))

    def test_change_repeat_after_ticking_does_not_reopen_today(self):
        done = model.complete_daily(self.text(self.FRI), "teeth ⏰ 11:00", self.at(self.FRI, 9))
        t = only(model.set_repeat(done, "teeth ⏰ 11:00", "daily", self.at(self.FRI, 10)))
        self.assertEqual(t.due, self.SAT)
        self.assertTrue(t.done_today(self.at(self.FRI, 10)))

    def test_edit_to_weekdays_skips_the_weekend(self):
        text = self.text(self.SAT).replace("every weekday", "every day")
        out = model.rename_item(text, "today", "teeth ⏰ 11:00", "teeth by 11am mon-fri", self.at(self.SAT, 9))
        self.assertEqual(only(out).due, self.MON)


class EditTests(unittest.TestCase):
    def test_one_time_item_done_seen_by_other_devices_and_readded(self):
        text, _, _ = model.add_to_today(EMPTY, "call bank by 11am once", (), AM10)
        text, completion = model.complete_item(text, "call bank ⏰ 11:00", today=D)
        (seen,) = model.done_on(text, D)
        self.assertEqual(seen.done_block, completion.done_block)
        self.assertIn("- [ ] call bank ⏰ 11:00 📅 2026-12-24\n", model.undo_completion(text, seen))
        later = AM10 + dt.timedelta(days=3)
        again, outcome, _ = model.add_to_today(text, "call bank by 11am once", (), later)
        self.assertEqual((outcome, only(again).due), ("from_done", later.date()))

    def test_edit_sets_changes_and_removes_time(self):
        text = "## Today\n- [ ] run\n## Done\n"
        text = model.rename_item(text, "today", "run", "run by 11am", AM10)
        self.assertTrue(only(text).daily)
        text = model.rename_item(text, "today", "run ⏰ 11:00", "run by 5pm", AM10)
        self.assertEqual(only(text).text, "run ⏰ 17:00")
        text = model.rename_item(text, "today", "run ⏰ 17:00", "run", AM10)
        self.assertEqual(text, "## Today\n- [ ] run\n## Done\n")

    def test_renaming_does_not_clear_overdue(self):
        text = model.rename_item(daily("2026-12-23"), "today", "exercise ⏰ 11:00", "gym by 11am", PM3)
        self.assertEqual(only(text).due, dt.date(2026, 12, 23))

    def test_reorder_skips_timed(self):
        text = "## Today\n- [ ] t ⏰ 09:00\n- [ ] a\n- [ ] b\n## Done\n"
        out = model.reorder_item(text, "today", "b", 1, 0)
        self.assertEqual([i.text for i in model.today_items(out)], ["t ⏰ 09:00", "b", "a"])


if __name__ == "__main__":
    unittest.main()
