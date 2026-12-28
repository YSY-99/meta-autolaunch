# Meta Autolaunch

Drop creatives into a folder. Once a day the robot picks what to test, builds ad sets, checks the budget, creates everything in Meta Ads and prints a report.

Works for products with a website conversion: e-commerce, subscriptions, courses, lead generation. No benchmarks or "best practices" inside: every number in the config is a neutral sample for you to replace.

[Русская версия](README.ru.md)

> **Status:** based on the logic of a launcher we use every day, rewritten for general use. This version has been tested on a Meta simulator, not yet on a live account. Start with one ad set in the default `PAUSED` mode and check it in Ads Manager.

## Try it in one minute

No Meta access needed. The demo runs two days of launches in a fake account. You need Python 3.9+.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python -m autolaunch demo
```

On Windows the second line is `.venv\Scripts\activate`.

## What happens every day

```
settle     what really happened if the last run died halfway
select     what may launch, what is too early, what is already tested
compose    N creatives per ad set, never two of one concept
budget     how many ad sets fit under the spend cap
place      which account is least loaded and has room on its page
create     campaign -> ad set (off) -> ads
verify     read each ad set back and compare its key fields with the plan
turn on    only in ACTIVE mode, only after the check
report
```

Three words used everywhere:

- **Cell**: a funnel and a language. Each cell has its own copy, countries and accounts.
- **Lane**: a creative type by priority, for example new ones first, then the backlog.
- **Part**: ad sets go into one campaign per cell and account until it is full, then the next part opens.

## Connect your account

```bash
cp config.example.yaml config.yaml
cp copy.example.yaml copy.yaml
export META_TOKEN=...
python -m autolaunch check
python -m autolaunch plan
python -m autolaunch run
```

| Command | What it does |
|---|---|
| `demo` | Runs in a fake account. Needs nothing |
| `check` | Validates the config and counts creatives. Does not call Meta |
| `plan` | Reads Meta and prints the plan. Creates nothing in Meta |
| `run` | Creates objects, but only with `mode: live`. Otherwise same as `plan` |

What to fill in. Until every `REPLACE_ME` is gone, the robot refuses to start and lists what is missing.

| What | Where |
|---|---|
| Meta token with `ads_management` and `ads_read` | environment variable `META_TOKEN` |
| Ad account, page, Instagram | `accounts` |
| Pixel and event | `funnels` |
| Attribution window | `accounts.*.attribution` |
| Advertiser and payer, required for the EU | `accounts.*.dsa` |
| Countries, for every cell | `geo` |
| Link and texts | `copy.yaml` |
| Budgets and limits | `launch`, `limits` |
| Name prefix | `naming`; the full format is in `autolaunch/naming.py` |

The robot does not read `.env` by itself: set the variable in your shell or scheduler. All accounts must use one currency; it is compared with Meta on every run.

## Creatives

Folder: `creatives/<funnel>/<language>/`. File name: `<concept>_<variant number>`, then the size if you have several.

```
creatives/funnel_a/en/founder_1.jpg
creatives/funnel_a/en/founder_2.jpg            same concept, another variant
creatives/funnel_a/en/review_1_1080x1350.png   two sizes of one image
creatives/funnel_a/en/review_1_1080x1920.png   become one ad
creatives/funnel_a/en/unboxing_1.mp4
```

Sizes are merged for images in 9:16, 4:5, 1:1, 16:9 and 1.91:1. Videos stay separate ads and need ffmpeg for covers.

Do not rename files after launch: the name is how the robot remembers a creative.

Scores are optional. Put them in `scores.csv` (see `scores.example.csv`): higher score, earlier launch.

### Videos

Put `.mp4` or `.mov` files in the same folder. Nothing to configure and no extra upload service: files go from your computer straight to Meta.

1. Up to 50 MB goes in one request. Larger files go in chunks, and Meta says which chunk to send next.
2. If a chunk hits a temporary network or Meta error, only that chunk is sent again.
3. The robot waits up to 10 minutes until Meta finishes processing. An ad made too early may be refused.
4. The cover is the frame at 0.5 s, cut by [ffmpeg](https://ffmpeg.org). Install it before launching videos.
5. A file is uploaded once per ad account, then reused.

The code is in `meta_client.py` (`upload_video`) and `builder.py` (`upload`).

## Rules

- **Select.** A new creative passes if it is not banned and not already running in the robot's own campaigns. A second attempt needs all of this: the old ad was turned off, it spent something but less than `retry_below`, and attempts are left. Ads rejected by Meta are not relaunched.
- **Compose.** One lane and one format per ad set, no repeated concepts. A share of ad sets (`explore_share`) is filled at random, because scores are sometimes wrong.
- **Budget.** Room = cap - yesterday's spend - what the robot's own ad sets may still add. An ad set that is on counts with its full budget. One that waits for you counts too.
- **Place.** The least loaded account of the cell, if its page still has ad slots.
- **Start.** The account's next midnight, so the first day is a full day.

The cap is a planning limit. The robot does not see increases you make elsewhere today, and Meta may spend more than a daily budget on some days. Keep an account spending limit in Meta as well.

## Two modes

| `launch.status` | What happens |
|---|---|
| `PAUSED` (default) | Ad sets are created off. You check them and turn on the ones you approve. Delete the rest: waiting ad sets hold budget |
| `ACTIVE` | Verified ad sets turn on by themselves and **start spending at account midnight** |

In both modes the campaign itself is on. Turn a campaign off and the robot stops adding to it until you turn it back on. Archive it and the robot opens the next part.

## Safety

- No spend data, no launch. Unknown is not zero.
- Every ad set is created off and checked before it is turned on. If a run breaks halfway, the unfinished ad set is off.
- An ad set with a wrong pixel, budget, bid, countries, start time, attribution or missing ads is renamed to `FAILED ...`, and its creatives go back to the queue. Do not turn those on.
- A creative that breaks an ad set goes to the back of the queue, so it does not hold up the rest. The report names it.
- An auth or rate limit error stops the run at once. Other errors stop it after `fail_stop` in a row.
- Writes are never retried blindly: Meta can create an object and still return an error.
- The report goes to the console or the cron log. Connect a messenger in `notify.py` before you use `ACTIVE`.
- If the report says `MAY BE ON`, Meta did not confirm the last step. Check that ad set right away.
- `state/autolaunch.db` is the robot's memory. Delete it and old creatives may launch again.
- Two runs at once are blocked on macOS and Linux, not on Windows.

## Going live

1. Get a clean `check`.
2. Read `plan` for a few days and compare it with what you would launch by hand.
3. Set `mode: live`, keep `status: PAUSED`, one ad set a day. Check pixel, page, countries, copy, link, attribution and budget in Ads Manager.
4. Only then consider `status: ACTIVE`, and raise the limits slowly.
5. Schedule one run a day, a few hours before account midnight:

```
0 18 * * * cd /path/to/meta-autolaunch && META_TOKEN=... .venv/bin/python -m autolaunch run >> autolaunch.log 2>&1
```

## Adapting it

| File | What it owns |
|---|---|
| `catalog.py` | Where files come from. Plug in Google Drive or your database here |
| `selection.py` | Selection rules and ad set composition |
| `budget.py` | How many ad sets today |
| `placement.py` | Account choice |
| `builder.py` | Campaign, ad set and ad fields; verification |
| `naming.py` | Names |
| `meta_client.py` | Every call to Meta |
| `notify.py` | Report. Plug in Slack or Telegram here |
| `runner.py`, `store.py` | Order of steps; ledger |

Tests: `python -m pytest`.

Not a developer? Open the folder in Claude Code, Codex or Cursor and paste:

> Read README.md and config.example.yaml. Ask me one question at a time about my product, accounts, countries, budget and naming, then fill in config.yaml and copy.yaml. Do not ask for my Meta token in chat. Keep mode: dry. Finish with `python -m autolaunch check`.

## What is not included

- Anything after launch: pausing losers, changing budgets or bids.
- Creative scoring: the kit reads ready scores.
- Campaign budget optimization (CBO): each ad set has its own budget.
- App install campaigns, catalog ads and Meta instant forms.
- Extra advertiser verification that some countries require.

MIT License. Not affiliated with Meta.
