# Dead letters

`DeadLetters`: a consumer gave up on a message and put it in `<topic>.<group>.dlq`. It is kept for
7 days. The consumer carries on with the rest.

## Look

The topic in the alert names the group. List the messages and why they failed; this changes nothing:

```bash
make dlq-replay GROUP=analytics TOPIC=talent.job.v1 DRY=1
```

`reason=not a valid event` means the message could not be read: replaying it will fail again.
Anything else is the type of the last error. In `dc logs <service>`, the `handling failed` lines give
the event id and that type for each attempt.

## Fix

Repair the cause first, then send them back:

```bash
make dlq-replay GROUP=analytics TOPIC=talent.job.v1
```

Replaying is safe to repeat. The other consumers of the topic see the messages again and skip what
they have already done. A replay remembers where it got to.

## Confirm

No new messages arrive in the dead-letter topic. The alert clears about 5 minutes after the last one;
it does not mean the earlier ones were replayed.
