# Back up and restore Postgres

Postgres holds everything that cannot be rebuilt. Redis and Kafka are not backed up.

**A dump contains candidates' profile text.** Keep it where the database itself could be kept;
`data/` is ignored by Git.

## Back up

```bash
mkdir -p data/backups && dc exec -T postgres pg_dump -U talent -d talent -Fc > data/backups/talent-$(date +%F).dump
```

## Restore

Restore beside the live database first, and check it:

```bash
dc exec -T postgres createdb -U talent talent_restore
```

```bash
dc exec -T postgres pg_restore -U talent -d talent_restore --exit-on-error < data/backups/talent-2026-01-01.dump
```

```bash
dc exec postgres psql -U talent -d talent_restore -c "select (select count(*) from jobs) jobs, (select count(*) from candidates) candidates, (select count(*) from applications) applications"
```

Then switch over:

```bash
dc stop api relay analytics notification invalidator
```

```bash
dc exec postgres psql -U talent -d postgres -c "alter database talent rename to talent_broken" -c "alter database talent_restore rename to talent"
```

Restart Redis so that nothing cached from the newer database is served (it saves nothing):

```bash
dc restart redis
```

```bash
dc up -d api relay analytics notification invalidator
```

Events that were unpublished at the time of the dump are sent again; counts and notifications
recognise what the restored database already holds. What happened after the dump is gone. Drop
`talent_broken` only once you are sure.

Rehearsed on a local stack: the counts after switching matched the ones before the dump.
