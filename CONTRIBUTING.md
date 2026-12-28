# Contributing

Bug reports and small, focused pull requests are welcome. For a larger change, open an issue first
so that we can agree on the shape of it. By taking part you agree to the
[code of conduct](CODE_OF_CONDUCT.md).

## Set up

You need Python 3.12, [uv](https://docs.astral.sh/uv/) and Docker.

```bash
make install   # dependencies from the lockfile
make secret    # a random TA_JWT_SECRET in .env
make up        # Postgres, Redis and Kafka, then the migrations
make model     # the pinned embedding model
make run       # the API on :8000
make assistant # the job-search page on :8080, in a second terminal
```

`make help` lists every target.

## Before a pull request

| Command | What it checks |
| --- | --- |
| `make check` | What CI runs, except migration rollback and the image build |
| `make test-unit` | Tests that need no services |
| `make alerts-test` | Alert rules and their tests, if you touched `deploy/prometheus/` |

## What a change should include

- A test that fails without it.
- A new record in [`docs/adr/`](docs/adr/) if it settles a design question
  ([template](docs/adr/0000-template.md)).
- An updated runbook in [`docs/runbooks/`](docs/runbooks/) if it changes how the service is run.
- For any performance or ranking number: the report in the repository that it comes from.

Leave out secrets, datasets and database dumps. The Kaggle data is CC BY-SA 4.0 and must not be
committed. A new dependency needs a license that works with this project; add it to
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## License

What you contribute is released under the [MIT License](LICENSE).
