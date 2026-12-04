# Machine plane — how it gets used, and the open question

**Status: open decision, not settled design.** Nothing here is implemented. Written to be
picked up cold.

## The framing that landed

The machine plane is a **dashcam, not a dashboard.** Nobody watches it. It records
continuously so that when something happens, the record already exists. A dashcam you have to
switch on before the crash is worthless.

That reframes what was built and why the rigour was not overkill. If the record is only ever
read *after* something has gone wrong, it has to be trustworthy retroactively, with no way to
check at the time — which is precisely what the chain and the off-box notarization provide.
Nine rounds of "can this be faked" were the right price for a record read at the worst moment.

It also means **"only when I need it" makes always-on capture the hard requirement**, not the
optional one. Everything you would want to look at is in the past — the period you did not
know you would care about.

## The open question

**What would actually make someone open it?** Not hypothetically. The answer sets the window
size, the window size sets the disk cost and the retention design, and everything else follows.

Two shapes, with different consequences:

- *"my agent did something odd in the last few hours"* — short window, simple page, light
  retention;
- *"what happened while I was away for a week"* — long window, retention becomes load-bearing.

## The three options

| Option | What it gives | Cost |
| --- | --- | --- |
| Always on, keep everything | true black box | unbounded disk; a permanent record of everything the agent has done |
| **Always on, rolling window** | answers "recently", bounded | cannot answer "in March"; window size is the whole design |
| Armed on demand | nothing for surprises | useless for the only case that matters |

The rolling window is the likely answer for a personal machine: predictable cost, bounded
exposure, and it always has the recent past available.

## What it would require

| Piece | State |
| --- | --- |
| recorder as a service | **not built** — currently a manual oneshot, never enabled, by design |
| retention / rotation | design only (§3.4) — and now load-bearing, because a rolling window *is* a retention policy |
| notarization on cadence | mechanism built and deployed; nothing drives it |
| a page | `view.py` exists (236 lines, ranked exceptions, coverage drawn as gaps); nothing renders it |

Three of the four exist in some form. The genuinely new work is making the recorder a service
and settling retention. §3.4 turned out to be the centre of this rather than a footnote.

## The cost worth stating plainly

Continuous recording on the machine someone actually works on. Metadata, not content —
commands, files touched, connections — but continuous. That is a real choice and it belongs to
the operator, not to the implementer.

## What is *not* being proposed

- No dashboard, no daily-use surface, no notifications.
- No audit claim. The product reports OFF-BOX NOTARIZED and says so.
- Nothing that requires watching. If it needs attention to be useful, it has been designed wrong.
