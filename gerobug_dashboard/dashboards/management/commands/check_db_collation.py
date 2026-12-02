from django.core.management.base import BaseCommand
from django.db import connection


class Command(BaseCommand):
    help = "Rebuild the indexes once when the database collation library changed"

    def handle(self, *args, **options):
        with connection.cursor() as cursor:
            try:
                cursor.execute(
                    "SELECT datname, datcollversion, pg_database_collation_actual_version(oid) "
                    "FROM pg_database WHERE datname = current_database()")
                name, recorded, actual = cursor.fetchone()
            except Exception as e:
                self.stdout.write(f"[WARNING] Could not read the database collation version: {e}")
                return
            if (recorded or None) == (actual or None):
                self.stdout.write("[LOG] Database collation unchanged")
                return
            self.stdout.write(
                f"[WARNING] Database collation changed from {recorded or 'none'} to {actual or 'none'}, "
                "rebuilding every index")
            quoted = connection.ops.quote_name(name)
            try:
                cursor.execute(f"REINDEX DATABASE {quoted}")
                if actual:
                    cursor.execute(f"ALTER DATABASE {quoted} REFRESH COLLATION VERSION")
                else:
                    cursor.execute(
                        "UPDATE pg_database SET datcollversion = NULL WHERE datname = current_database()")
            except Exception as e:
                self.stdout.write(f"[ERROR] Rebuilding the indexes failed, it is retried on the next start: {e}")
                return
            self.stdout.write("[LOG] Indexes rebuilt and collation version refreshed")
