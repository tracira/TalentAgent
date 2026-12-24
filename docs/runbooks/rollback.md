# Roll back a release

Images are tagged with `IMAGE_TAG`. Build releases with the commit as the tag, so there is something
to go back to:

```bash
IMAGE_TAG=$(git rev-parse --short HEAD) make stack
```

## Roll back

Start the previous image **without** its migration step:

```bash
IMAGE_TAG=<previous sha> docker compose -f deploy/compose.yaml --env-file .env --profile app up -d --no-build --no-deps api relay analytics notification invalidator
```

`--no-deps` matters. After a release that added a migration, the older image does not know the
database's revision: its `migrate` step fails (`Can't locate revision`), and Compose gives up before
starting anything that depends on it.

Do not run `alembic downgrade` to roll back. Schema changes are made in two steps (add, then later
remove), so that the previous release runs against the newer schema.

## Confirm

`curl -s localhost:8000/readyz` says `ok`, and the alerts stay quiet.

Rehearsed on a local stack, with a database revision the image did not know; there is no deployment
yet.
