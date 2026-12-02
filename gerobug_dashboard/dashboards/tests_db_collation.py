from io import StringIO
from pathlib import Path
from unittest import mock

from django.core.management import call_command
from django.test import SimpleTestCase, TestCase


class FakeCursor:
    def __init__(self, row, fail_on=None):
        self.row = row
        self.fail_on = fail_on
        self.executed = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, sql, params=None):
        self.executed.append(sql)
        if self.fail_on and sql.startswith(self.fail_on):
            raise RuntimeError("boom")

    def fetchone(self):
        return self.row


def run_with(cursor):
    out = StringIO()
    fake = mock.Mock()
    fake.cursor.return_value = cursor
    fake.ops.quote_name.side_effect = lambda name: f'"{name}"'
    with mock.patch("dashboards.management.commands.check_db_collation.connection", fake):
        call_command("check_db_collation", stdout=out)
    return out.getvalue()


class CheckDbCollationLiveTests(TestCase):
    def test_a_database_created_by_this_image_is_left_alone(self):
        out = StringIO()
        call_command("check_db_collation", stdout=out)
        self.assertIn("Database collation unchanged", out.getvalue())


class CheckDbCollationTests(SimpleTestCase):
    def test_matching_versions_run_no_reindex(self):
        cursor = FakeCursor(("gerobug_db", "2.41", "2.41"))
        out = run_with(cursor)
        self.assertIn("unchanged", out)
        self.assertEqual(len(cursor.executed), 1)

    def test_no_version_on_either_side_runs_no_reindex(self):
        cursor = FakeCursor(("gerobug_db", None, None))
        run_with(cursor)
        self.assertEqual(len(cursor.executed), 1)

    def test_glibc_data_under_musl_rebuilds_and_clears_the_recorded_version(self):
        cursor = FakeCursor(("gerobug_db", "2.41", None))
        out = run_with(cursor)
        self.assertIn("changed from 2.41 to none", out)
        self.assertEqual(cursor.executed[1], 'REINDEX DATABASE "gerobug_db"')
        self.assertEqual(cursor.executed[2],
                         "UPDATE pg_database SET datcollversion = NULL WHERE datname = current_database()")
        self.assertFalse(any("REFRESH COLLATION VERSION" in s for s in cursor.executed))
        self.assertIn("Indexes rebuilt", out)

    def test_a_changed_glibc_version_rebuilds_and_refreshes(self):
        cursor = FakeCursor(("gerobug_db", "2.36", "2.41"))
        run_with(cursor)
        self.assertTrue(cursor.executed[1].startswith("REINDEX DATABASE"))
        self.assertEqual(cursor.executed[2], 'ALTER DATABASE "gerobug_db" REFRESH COLLATION VERSION')

    def test_a_failed_reindex_keeps_the_old_version_so_the_next_start_retries(self):
        cursor = FakeCursor(("gerobug_db", "2.41", None), fail_on="REINDEX")
        out = run_with(cursor)
        self.assertIn("[ERROR]", out)
        self.assertFalse(any(s.startswith(("ALTER DATABASE", "UPDATE pg_database")) for s in cursor.executed))

    def test_an_unreadable_version_does_not_stop_the_start(self):
        cursor = FakeCursor(None, fail_on="SELECT")
        out = run_with(cursor)
        self.assertIn("[WARNING] Could not read", out)


class EntrypointOrderTests(SimpleTestCase):
    def test_the_collation_check_runs_before_migrations(self):
        text = (Path(__file__).resolve().parent.parent / "docker-entrypoint.sh").read_text()
        self.assertIn("python manage.py check_db_collation", text)
        self.assertLess(text.index("check_db_collation"), text.index("makemigrations"))
        self.assertLess(text.index("check_db_collation"), text.index("manage.py migrate"))


class UpdaterTests(SimpleTestCase):
    def setUp(self):
        text = (Path(__file__).resolve().parents[2] / "gerobug.sh").read_text()
        self.update = text[text.index("Gerobug Updater"):text.index("Gerobug Restarter")]

    def test_a_failed_pull_stops_before_the_rebuild(self):
        self.assertIn('if ! git fetch origin "$GEROBUG_BRANCH"; then', self.update)
        self.assertIn('if ! git merge --ff-only "origin/$GEROBUG_BRANCH"; then', self.update)
        self.assertLess(self.update.index("Could not fetch"), self.update.index("docker compose down"))
        self.assertLess(self.update.index("Could not pull"), self.update.index("docker compose down"))

    def test_copied_files_are_saved_and_restored_before_the_pull(self):
        self.assertLess(self.update.index('git checkout -- "${GEROBUG_COPIED[@]}"'), self.update.index("git merge --ff-only"))
        self.assertLess(self.update.index("cp -r --parents"), self.update.index('git checkout -- "${GEROBUG_COPIED[@]}"'))
        self.assertLess(self.update.index("PG_VERSION"), self.update.index("cp -r --parents"))

    def test_a_failed_merge_puts_the_saved_files_back(self):
        failed = self.update[self.update.index("! git merge --ff-only"):self.update.index("Could not pull")]
        self.assertIn('cp -r "$GEROBUG_SAVED/." .', failed)

    def test_a_database_version_change_stops_before_the_pull(self):
        self.assertIn('git show "origin/$GEROBUG_BRANCH:docker-compose.yml"', self.update)
        self.assertLess(self.update.index("PG_VERSION"), self.update.index("git merge --ff-only"))
