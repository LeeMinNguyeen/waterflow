"""Adds the recurring items' due transactions (add_due_recurring() in the database). Logs in as recurring_login,
which can do nothing else."""
import os
import sys

from sqlalchemy import create_engine, text


def main() -> int:
    engine = create_engine(os.environ["RECURRING_DATABASE_URL"])
    with engine.begin() as c:
        n = c.execute(text("select add_due_recurring()")).scalar()
    print(f"added {n} recurring transaction{'' if n == 1 else 's'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
