# Database migrations

Database migrations are handled with Alembic.
To start a new migration, first create a new `SQLModel` class to represent
the table.
See `backend/app/models/core.py` for examples.

Then, create the migration script (with the services started with `make dev`)
with:

```sh
docker compose exec backend alembic revision --autogenerate -m "Describe the change here"
```

This will create a new Python script in `backend/app/alembic/versions`.

To run the script and apply the changes, execute:

```sh
docker compose exec backend alembic upgrade head
```

<!-- TODO: needs human review -->

Keep one migration per PR, amending it as the PR changes.
A dev database that already ran the earlier version won't run it again,
so roll it back and apply the new one with:

```sh
make redo-db-migration
```

This loses what the migration added, e.g., rows in its new tables.
It runs the amended `downgrade`, so that has to work on what the earlier
`upgrade` made.
